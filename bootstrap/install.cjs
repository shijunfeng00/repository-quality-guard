#!/usr/bin/env node
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { createHash } = require('node:crypto');
const { spawnSync } = require('node:child_process');

async function downloadAsset(url, destination, expectedSha256, maximumBytes) {
  if (!/^[0-9a-f]{64}$/.test(expectedSha256)) throw new Error('invalid asset SHA256');
  const signal = AbortSignal.timeout(10 * 60 * 1000);
  for (let redirects = 0; redirects <= 5; redirects += 1) {
    if (url.protocol !== 'https:' || url.username || url.password) {
      throw new Error('release assets require HTTPS without URL credentials');
    }
    const response = await fetch(url, { redirect: 'manual', signal });
    if ([301, 302, 303, 307, 308].includes(response.status)) {
      await response.body?.cancel();
      const location = response.headers.get('location');
      if (!location) throw new Error('asset redirect is missing Location');
      url = new URL(location, url);
      continue;
    }
    if (!response.ok || !response.body) {
      await response.body?.cancel();
      throw new Error('asset download failed: HTTP ' + response.status);
    }
    const advertisedSize = response.headers.get('content-length');
    if (advertisedSize !== null && (!/^\d+$/.test(advertisedSize) || Number(advertisedSize) > maximumBytes)) {
      await response.body.cancel();
      throw new Error('release asset exceeds download size limit');
    }
    const file = fs.openSync(destination, 'wx');
    const digest = createHash('sha256');
    let bytes = 0;
    try {
      for await (const chunk of response.body) {
        bytes += chunk.byteLength;
        if (bytes > maximumBytes) throw new Error('release asset exceeds download size limit');
        digest.update(chunk);
        let offset = 0;
        while (offset < chunk.byteLength) offset += fs.writeSync(file, chunk, offset);
      }
      if (digest.digest('hex') !== expectedSha256) throw new Error('release asset SHA256 mismatch');
    } finally {
      fs.closeSync(file);
    }
    return;
  }
  throw new Error('too many release asset redirects');
}

function installSource(argv) {
  const [mode, directory, ...options] = argv;
  if (!directory || directory.startsWith('--')) throw new Error('missing source directory');
  const { values } = require('node:util').parseArgs({
    args: options,
    options: {
      destination: { type: 'string', multiple: true },
      python: { type: 'string', multiple: true },
      profile: { type: 'string', multiple: true },
      build_type: { type: 'string', multiple: true },
      tag: { type: 'string', multiple: true },
    },
  });
  for (const [name, items] of Object.entries(values)) {
    if (items.length !== 1 || !items[0]) throw new Error('expected one value for --' + name);
  }
  const build = values.build_type?.[0];
  if (build && !['fat-lto', 'thin-lto', 'debug'].includes(build)) {
    throw new Error('expected --build_type=fat-lto|thin-lto|debug');
  }
  const profile = values.profile?.[0];
  const tag = values.tag?.[0];
  if (tag && (mode !== '--github' || !/^v[0-9]+\.[0-9]+\.[0-9]+$/.test(tag))) {
    throw new Error('--tag requires --github and an exact release tag such as v0.22.9');
  }
  let python = values.python?.[0] || (process.platform === 'win32' ? 'python' : 'python3');
  const destination = mode === '--github' ? directory : values.destination?.[0];
  if (mode === '--github' && values.destination) throw new Error('duplicate destination');
  if (profile && !destination) throw new Error('--source with --profile requires --destination');
  const temporary = mode === '--github' ? fs.mkdtempSync(path.join(os.tmpdir(), 'rqg-source-')) : null;
  try {
    const root = temporary || fs.realpathSync(directory);
    if (temporary) {
      const args = ['clone', '--depth', '1'];
      if (tag) args.push('--branch', tag);
      args.push('--', 'https://github.com/shijunfeng00/repository-quality-guard.git', root);
      const clone = spawnSync('git', args, { stdio: 'inherit' });
      if (clone.error) throw clone.error;
      if (clone.status !== 0) return clone.status ?? 1;
      const checkout = spawnSync('git', ['-C', root, 'rev-parse', 'HEAD'], {encoding: 'utf8'});
      if (checkout.error) throw checkout.error;
      if (checkout.status !== 0) return checkout.status ?? 1;
      console.error('RQG source ' + (tag || 'HEAD') + ' ' + checkout.stdout.trim());
    }
    const installer = path.join(root, 'scripts', 'install_source.py');
    const installArgs = [installer];
    if (build) installArgs.push('--build_type=' + build);
    // Older explicitly tagged releases have a separate deployment entrypoint.
    const combined = fs.existsSync(path.join(root, 'runtime', 'install_tools.py'));
    if (destination && combined) installArgs.push('--destination', destination);
    if (profile && combined) installArgs.push('--profile', profile);
    let result = spawnSync(python, installArgs, { stdio: 'inherit' });
    if (result.error?.code === 'ENOENT' && !values.python && python === 'python3') {
      python = 'python';
      result = spawnSync(python, installArgs, { stdio: 'inherit' });
    }
    if (result.error) throw result.error;
    if (combined || result.status !== 0 || !destination) return result.status ?? 1;
    const command = [path.join(root, 'runtime', 'deploy.py'), root, destination];
    if (profile) command.push('--profile', profile);
    const deployed = spawnSync(python, command, { stdio: 'inherit' });
    if (deployed.error) throw deployed.error;
    return deployed.status ?? 1;
  } finally {
    if (temporary) fs.rmSync(temporary, { recursive: true, force: true });
  }
}

async function main(argv) {
  if (argv[0] === '--source' || argv[0] === '--github') return installSource(argv);
  if (argv.length === 1 && argv[0] === '--help') {
    console.log('rqg-bootstrap (--github <destination> [--tag vX.Y.Z] | --source <trusted-checkout> [--destination DIR]) [--python <interpreter>] [--build_type=fat-lto|thin-lto|debug] [--profile NAME_OR_DIR]\n' +
      'rqg-bootstrap --bundle DIR --destination DIR --manifest-sha256 HEX ' +
      '(--release-url URL | --asset-root DIR --manifest FILE) [--profile NAME_OR_DIR] [--python PATH]');
    return 0;
  }
  const names = new Set(['--bundle', '--destination', '--asset-root', '--manifest', '--manifest-sha256', '--release-url', '--python', '--profile']);
  const args = {};
  for (let i = 0; i < argv.length; i += 2) {
    const name = argv[i];
    if (!names.has(name) || args[name] !== undefined || !argv[i + 1] || argv[i + 1].startsWith('--')) {
      throw new Error('expected named options with one value each');
    }
    args[name] = argv[i + 1];
  }
  for (const required of ['--bundle', '--destination', '--manifest-sha256']) {
    if (!args[required]) throw new Error('missing ' + required);
  }
  if (args['--release-url']) {
    if (args['--asset-root'] || args['--manifest']) throw new Error('release-url cannot be combined with local assets');
  } else {
    for (const required of ['--asset-root', '--manifest']) {
      if (!args[required]) throw new Error('missing ' + required);
    }
  }
  const linuxLibc = process.report?.getReport()?.header?.glibcVersionRuntime;
  const platform = {
    'linux:x64': linuxLibc ? 'x86_64-unknown-linux-gnu' : null,
    'linux:arm64': linuxLibc ? 'aarch64-unknown-linux-gnu' : null,
    'darwin:x64': 'x86_64-apple-darwin',
    'darwin:arm64': 'aarch64-apple-darwin',
    'win32:x64': 'x86_64-pc-windows-msvc',
  }[process.platform + ':' + process.arch];
  if (!platform) throw new Error('unsupported platform or libc');
  const executable = process.platform === 'win32' ? 'rqg-graph.exe' : 'rqg-graph';
  let temporary = null;
  try {
    let asset;
    let manifest;
    if (args['--release-url']) {
      const release = new URL(args['--release-url']);
      if (release.search || release.hash) throw new Error('release-url must be a release asset directory');
      if (!release.pathname.endsWith('/')) release.pathname += '/';
      temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'rqg-release-'));
      manifest = path.join(temporary, 'build-manifest.json');
      asset = path.join(temporary, executable);
      const assetName = 'rqg-graph-' + platform;
      await downloadAsset(new URL(assetName + '.json', release), manifest, args['--manifest-sha256'], 1024 * 1024);
      const record = JSON.parse(fs.readFileSync(manifest, 'utf8'));
      if (record.schema !== 'rqg.local-codex-build-record.v1' || record.host_and_target_triple !== platform) {
        throw new Error('release manifest schema or target mismatch');
      }
      await downloadAsset(new URL(assetName + (process.platform === 'win32' ? '.exe' : ''), release), asset, record.binary_sha256, 2 * 1024 * 1024 * 1024);
    } else {
      asset = path.join(args['--asset-root'], platform, executable);
      manifest = args['--manifest'];
      if (!fs.statSync(asset).isFile()) throw new Error('platform asset is not a file');
    }
    const deploy = path.join(args['--bundle'], 'runtime', 'deploy.py');
    const command = [deploy, args['--bundle'], args['--destination'], '--graph-asset', asset,
      '--graph-manifest', manifest, '--graph-manifest-sha256', args['--manifest-sha256']];
    if (args['--profile']) command.push('--profile', args['--profile']);
    const result = spawnSync(args['--python'] || (process.platform === 'win32' ? 'python' : 'python3'), command, { stdio: 'inherit' });
    if (result.error) throw result.error;
    return result.status === null ? 1 : result.status;
  } finally {
    if (temporary !== null) fs.rmSync(temporary, { recursive: true, force: true });
  }
}

main(process.argv.slice(2)).then(status => { process.exitCode = status; }).catch(error => {
  console.error('RQG bootstrap: ' + error.message);
  process.exitCode = 1;
});
