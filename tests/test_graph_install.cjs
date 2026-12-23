'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { spawnSync } = require('node:child_process');

test('real deploy verifies native identity, preserves the old install on rejection and seals the new asset', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rqg-native-install-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const source = path.join(__dirname, '..');
  const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const env = { ...process.env, PYTHONDONTWRITEBYTECODE: '1', RQG_OFFLINE_ONLY: '1' };
  const setup = spawnSync(python, ['-m', 'test_support.graph_install_fixture', source, root], { cwd: source, env, encoding: 'utf8' });
  assert.equal(setup.status, 0, setup.stderr);
  const fixture = JSON.parse(setup.stdout);
  const original = fs.readFileSync(fixture.manifest);
  const validRecord = JSON.parse(original);
  const old = path.join(fixture.destination, 'old-installation.txt');
  const hostAgents = path.join(root, 'host/AGENTS.md');

  const invalidRecords = [
    [{ source_head: '0'.repeat(40) }, /source_head identity/],
    [{ source_tree: '0'.repeat(40) }, /source_tree mismatch/],
    [{ graph_subtree_tree: '0'.repeat(40) }, /graph_subtree_tree mismatch/],
    [{ bifrost_gitlink: '0'.repeat(40) }, /bifrost_gitlink mismatch/],
    [{ cargo_lock_sha256: '0'.repeat(64) }, /Cargo.lock SHA256 mismatch/],
    [{ bifrost_overlay_manifest_sha256: '0'.repeat(64) }, /overlay identity mismatch/],
    [{ bifrost_overlay_files: {} }, /overlay files mismatch/],
    [{ bifrost_source_tree: '0'.repeat(40) }, /Bifrost restored tree mismatch/],
    [{ features: [] }, /flow feature contract/],
    [{ release_version: 'wrong-version' }, /release version mismatch/],
    [{ host_and_target_triple: 'unsupported-target' }, /platform or libc mismatch/],
    [{ binary_sha256: '0'.repeat(64) }, /asset SHA256 mismatch/],
  ];
  if (process.platform === 'linux') invalidRecords.push([{ glibc_max_symbol_version: '999.0' }, /requires a newer glibc/]);
  for (const [fields, message] of invalidRecords) {
    const raw = Buffer.from(JSON.stringify({ ...validRecord, ...fields }));
    fs.writeFileSync(fixture.manifest, raw);
    const invocation = spawnSync(python, [path.join(source, 'runtime/deploy.py'), fixture.bundle, fixture.destination,
      '--graph-asset', fixture.asset, '--graph-manifest', fixture.manifest,
      '--graph-manifest-sha256', createHash('sha256').update(raw).digest('hex')], { env, encoding: 'utf8' });
    assert.notEqual(invocation.status, 0, JSON.stringify(fields));
    assert.match(invocation.stderr, message);
    assert.equal(fs.readFileSync(old, 'utf8'), 'previous installation\n');
    assert.equal(fs.readFileSync(hostAgents, 'utf8'), 'existing host instructions\n');
    assert.deepEqual(fs.readdirSync(path.dirname(fixture.destination)), ['repository-quality-guard']);
  }

  fs.writeFileSync(fixture.manifest, original);
  const mismatchedDigest = spawnSync(python, [path.join(source, 'runtime/deploy.py'), fixture.bundle, fixture.destination,
    '--graph-asset', fixture.asset, '--graph-manifest', fixture.manifest, '--graph-manifest-sha256', '0'.repeat(64)], { env, encoding: 'utf8' });
  assert.notEqual(mismatchedDigest.status, 0);
  assert.match(mismatchedDigest.stderr, /manifest SHA256 mismatch/);
  assert.equal(fs.readFileSync(old, 'utf8'), 'previous installation\n');

  const graphSource = path.join(fixture.bundle, 'runtime/rqggraph/src/main.rs');
  const originalGraphSource = fs.readFileSync(graphSource);
  fs.appendFileSync(graphSource, '\n// changed native source input\n');
  const changedSource = spawnSync(python, [path.join(source, 'runtime/deploy.py'), fixture.bundle, fixture.destination,
    '--graph-asset', fixture.asset, '--graph-manifest', fixture.manifest,
    '--graph-manifest-sha256', createHash('sha256').update(original).digest('hex')], { env, encoding: 'utf8' });
  assert.notEqual(changedSource.status, 0);
  assert.match(changedSource.stderr, /Graph files differ/);
  assert.equal(fs.readFileSync(old, 'utf8'), 'previous installation\n');
  fs.writeFileSync(graphSource, originalGraphSource);

  // A Python-only commit may reuse the original native artifact and original
  // build record. Native identity must not force a new Store compilation.
  fs.writeFileSync(path.join(fixture.bundle, 'python_only.py'), 'ANSWER = 42\n');
  const gitEnv = { ...env, GIT_AUTHOR_NAME: 'RQG fixture', GIT_AUTHOR_EMAIL: 'fixture@example.invalid',
    GIT_COMMITTER_NAME: 'RQG fixture', GIT_COMMITTER_EMAIL: 'fixture@example.invalid' };
  for (const args of [['add', 'python_only.py'], ['commit', '--no-gpg-sign', '-m', 'python consumer only']]) {
    const git = spawnSync('git', ['-C', fixture.bundle, ...args], { env: gitEnv, encoding: 'utf8' });
    assert.equal(git.status, 0, git.stderr);
  }

  const installed = spawnSync(python, [path.join(source, 'runtime/deploy.py'), fixture.bundle, fixture.destination,
    '--graph-asset', fixture.asset, '--graph-manifest', fixture.manifest,
    '--graph-manifest-sha256', createHash('sha256').update(original).digest('hex')], { env, encoding: 'utf8' });
  assert.equal(installed.status, 0, installed.stderr);
  assert.match(installed.stdout.trim().split('\n').at(-1), /^[a-f0-9]{20}$/);
  assert.equal(fs.existsSync(old), false);
  assert.equal(fs.readFileSync(hostAgents, 'utf8'), 'existing host instructions\n');
  const executable = process.platform === 'win32' ? 'rqg-graph.exe' : 'rqg-graph';
  const binary = path.join(fixture.destination, 'runtime/bin', executable);
  assert.equal(fs.readFileSync(binary, 'utf8'), 'native installation payload\n');
  assert.deepEqual(fs.readFileSync(path.join(fixture.destination, 'runtime/bin/BUILD-MANIFEST.json')), original);
  if (process.platform !== 'win32') assert.equal(fs.statSync(binary).mode & 0o111, 0o111);
  for (const excluded of ['runtime/rqggraph', 'runtime/rqgtest', 'test_support', 'tests/cases/qg', 'bootstrap', 'maintainer', '.git', '.bifrost']) {
    assert.equal(fs.existsSync(path.join(fixture.destination, excluded)), false, excluded);
  }
  const manifest = fs.readFileSync(path.join(fixture.destination, 'metadata/MANIFEST.sha256'), 'utf8');
  assert.ok(manifest.includes('runtime/bin/' + executable));
  assert.ok(manifest.includes('runtime/bin/BUILD-MANIFEST.json'));
  const policy = JSON.parse(fs.readFileSync(path.join(fixture.destination, 'installed/POLICY.json'), 'utf8'));
  assert.equal(policy.profile_name, '');
  assert.deepEqual(policy.disabled_rules, []);

  fs.appendFileSync(path.join(fixture.destination, 'runtime/bin/BUILD-MANIFEST.json'), ' ');
  const integrity = spawnSync(python, ['-c',
    'import json,sys\nfrom pathlib import Path\nfrom runtime.src.integrity import verify_release_integrity\n' +
    'root=Path(sys.argv[1])\nlock=dict(line.split("=",1) for line in (root/"metadata/RELEASE.lock").read_text().splitlines())\n' +
    'result=verify_release_integrity({"REPO_QUALITY_GUARD_HOME":str(root),"REPO_QUALITY_GUARD_RELEASE_SEAL":lock["manifest_sha256"]})\n' +
    'print(json.dumps({"passed":result.passed,"issues":result.issues}))\n', fixture.destination], { cwd: source, env, encoding: 'utf8' });
  assert.equal(integrity.status, 0, integrity.stderr);
  const checked = JSON.parse(integrity.stdout);
  assert.equal(checked.passed, false);
  assert.ok(checked.issues.some(issue => issue.includes('runtime/bin/BUILD-MANIFEST.json')));
});
