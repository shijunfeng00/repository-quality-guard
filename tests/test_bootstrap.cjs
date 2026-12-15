const { test } = require('node:test');
const assert = require('node:assert/strict');
const { mkdtempSync, mkdirSync, writeFileSync, readFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

test('bootstrap selects this platform asset and delegates verification to deploy', () => {
  const root = mkdtempSync(path.join(tmpdir(), 'rqg-bootstrap-test-'));
  const bundle = path.join(root, 'bundle');
  mkdirSync(path.join(bundle, 'runtime'), { recursive: true });
  const capture = path.join(root, 'args.json');
  writeFileSync(path.join(bundle, 'runtime', 'deploy.py'), 'import json,sys\nopen(sys.argv[1]+"/args.json","w").write(json.dumps(sys.argv[1:]))\n');
  const assets = path.join(root, 'assets');
  const triple = {
    'linux:x64': 'x86_64-unknown-linux-gnu',
    'linux:arm64': 'aarch64-unknown-linux-gnu',
    'darwin:x64': 'x86_64-apple-darwin',
    'darwin:arm64': 'aarch64-apple-darwin',
    'win32:x64': 'x86_64-pc-windows-msvc',
  }[process.platform + ':' + process.arch];
  assert.ok(triple, 'the test host must have a supported target');
  const target = path.join(assets, triple);
  const executable = process.platform === 'win32' ? 'rqg-graph.exe' : 'rqg-graph';
  mkdirSync(target, { recursive: true });
  writeFileSync(path.join(target, executable), 'fixture');
  const result = spawnSync(process.execPath, [path.join(__dirname, '../bootstrap/install.cjs'),
    '--bundle', bundle, '--destination', root, '--asset-root', assets,
    '--manifest', path.join(root, 'manifest.json'), '--manifest-sha256', 'a'.repeat(64),
    '--python', process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3')], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  const args = JSON.parse(readFileSync(path.join(bundle, 'args.json'), 'utf8'));
  assert.ok(args.includes(path.join(target, executable)));
  assert.ok(args.includes('--graph-manifest-sha256'));
  assert.ok(args.includes('a'.repeat(64)));
});
test('bootstrap refuses unsupported or missing platform assets', () => {
  const root = mkdtempSync(path.join(tmpdir(), 'rqg-bootstrap-test-'));
  const result = spawnSync(process.execPath, [path.join(__dirname, '../bootstrap/install.cjs'),
    '--bundle', root, '--destination', root, '--asset-root', root,
    '--manifest', path.join(root, 'missing'), '--manifest-sha256', 'a'.repeat(64)], { encoding: 'utf8' });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /RQG bootstrap:.*ENOENT|unsupported platform or libc/);
});
