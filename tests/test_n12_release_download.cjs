'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const https = require('node:https');
const { createHash } = require('node:crypto');
const { spawn } = require('node:child_process');

async function releaseFixture(t, scenario) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rqg-download-test-'));
  const bundle = path.join(root, 'bundle');
  const temporary = path.join(root, 'temporary');
  fs.mkdirSync(path.join(bundle, 'runtime'), { recursive: true });
  fs.mkdirSync(temporary);
  fs.writeFileSync(path.join(bundle, 'runtime', 'deploy.py'),
    'import json,pathlib,sys\n' +
    'args=sys.argv[1:]\n' +
    'asset=pathlib.Path(args[args.index("--graph-asset")+1])\n' +
    'manifest=pathlib.Path(args[args.index("--graph-manifest")+1])\n' +
    'pathlib.Path(args[1],"observed.json").write_text(json.dumps({"asset":asset.read_text(),"record":json.loads(manifest.read_text()),"args":args}))\n' +
    (scenario === 'deploy-failure' ? 'raise SystemExit(7)\n' : ''));
  const triple = {
    'linux:x64': 'x86_64-unknown-linux-gnu',
    'linux:arm64': 'aarch64-unknown-linux-gnu',
    'darwin:x64': 'x86_64-apple-darwin',
    'darwin:arm64': 'aarch64-apple-darwin',
    'win32:x64': 'x86_64-pc-windows-msvc',
  }[process.platform + ':' + process.arch];
  assert.ok(triple);
  const asset = Buffer.from('downloaded graph fixture\n');
  const record = {
    schema: 'rqg.local-codex-build-record.v1',
    host_and_target_triple: scenario === 'wrong-target' ? 'unsupported-target' : triple,
    binary_sha256: createHash('sha256').update(asset).digest('hex'),
  };
  const manifest = Buffer.from(JSON.stringify(record));
  const digest = createHash('sha256').update(manifest).digest('hex');
  const requests = [];
  const credentials = path.join(__dirname, '../test_support/tls');
  const server = https.createServer({
    key: fs.readFileSync(path.join(credentials, 'release-test-key.pem')),
    cert: fs.readFileSync(path.join(credentials, 'release-test-cert.pem')),
  }, (request, response) => {
    requests.push(request.url);
    if (scenario === 'not-found') {
      response.writeHead(404).end();
    } else if (request.url.startsWith('/release/') && scenario === 'redirect') {
      response.writeHead(302, { Location: request.url.replace('/release/', '/assets/') }).end();
    } else if (scenario === 'downgrade') {
      response.writeHead(302, { Location: 'http://127.0.0.1/invalid' }).end();
    } else if (request.url.endsWith('.json')) {
      response.end(scenario === 'bad-manifest' ? Buffer.concat([manifest, Buffer.from(' ')]) : manifest);
    } else {
      response.end(scenario === 'bad-binary' ? Buffer.from('corrupt download') : asset);
    }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(async () => {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    fs.rmSync(root, { recursive: true, force: true });
  });
  return { root, bundle, temporary, triple, record, digest, requests,
    certificate: path.join(credentials, 'release-test-cert.pem'),
    url: `https://127.0.0.1:${server.address().port}/release` };
}

async function invokeBootstrap(fixture, extra = []) {
  const args = [path.join(__dirname, '../bootstrap/install.cjs'),
    '--bundle', fixture.bundle, '--destination', fixture.root,
    '--release-url', fixture.url, '--manifest-sha256', fixture.digest,
    '--python', process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3'), ...extra];
  const child = spawn(process.execPath, args, { env: { ...process.env,
    NODE_EXTRA_CA_CERTS: fixture.certificate, TMPDIR: fixture.temporary,
    TMP: fixture.temporary, TEMP: fixture.temporary }, stdio: ['ignore', 'pipe', 'pipe'] });
  let output = '';
  child.stdout.on('data', chunk => { output += chunk; });
  child.stderr.on('data', chunk => { output += chunk; });
  const code = await new Promise((resolve, reject) => {
    child.on('error', reject);
    child.on('close', resolve);
  });
  return { code, output };
}

for (const scenario of ['direct', 'redirect']) {
  test('verified release download and cleanup: ' + scenario, async t => {
    const fixture = await releaseFixture(t, scenario);
    const result = await invokeBootstrap(fixture, ['--profile', 'requested-profile']);
    assert.equal(result.code, 0, result.output);
    const observed = JSON.parse(fs.readFileSync(path.join(fixture.root, 'observed.json'), 'utf8'));
    assert.equal(observed.asset, 'downloaded graph fixture\n');
    assert.deepEqual(observed.record, fixture.record);
    assert.ok(observed.args.includes('requested-profile'));
    assert.ok(observed.args.includes(fixture.digest));
    assert.deepEqual(fs.readdirSync(fixture.temporary), []);
    assert.ok(fixture.requests[0].endsWith('rqg-graph-' + fixture.triple + '.json'));
  });
}

for (const [scenario, message, requestCount] of [
  ['bad-manifest', /SHA256 mismatch/, 1],
  ['bad-binary', /SHA256 mismatch/, 2],
  ['wrong-target', /target mismatch/, 1],
  ['not-found', /HTTP 404/, 1],
  ['downgrade', /require HTTPS/, 1],
]) {
  test('release rejection leaves no partial installation: ' + scenario, async t => {
    const fixture = await releaseFixture(t, scenario);
    const result = await invokeBootstrap(fixture);
    assert.equal(result.code, 1);
    assert.match(result.output, message);
    assert.equal(fs.existsSync(path.join(fixture.root, 'observed.json')), false);
    assert.deepEqual(fs.readdirSync(fixture.temporary), []);
    assert.equal(fixture.requests.length, requestCount);
  });
}

test('deploy failure is propagated and downloaded files are removed', async t => {
  const fixture = await releaseFixture(t, 'deploy-failure');
  const result = await invokeBootstrap(fixture);
  assert.equal(result.code, 7, result.output);
  assert.deepEqual(fs.readdirSync(fixture.temporary), []);
});

test('remote and local asset sources cannot be mixed', async t => {
  const fixture = await releaseFixture(t, 'direct');
  const result = await invokeBootstrap(fixture, ['--asset-root', fixture.root]);
  assert.equal(result.code, 1);
  assert.match(result.output, /cannot be combined/);
  assert.deepEqual(fixture.requests, []);
  assert.deepEqual(fs.readdirSync(fixture.temporary), []);
});
