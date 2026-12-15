import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const cwd = resolve(fileURLToPath(new URL('..', import.meta.url)));
const matrix = [
  ['good', true, ''],
  ['missing-method', false, 'TS2515'],
  ['wrong-entry', false, 'TS2416'],
  ['wrong-oracle', false, 'TS2416'],
];
for (const [name, expectPass, diagnostic] of matrix) {
  const r = spawnSync(process.env.TSC || 'tsc', [
    '--allowJs', '--checkJs', '--noEmit', '--strict', '--skipLibCheck',
    '--typeRoots', 'test/fixtures/empty-types', '--target', 'es2022',
    '--module', 'nodenext', '--moduleResolution', 'nodenext',
    `test/fixtures/js/${name}.mjs`,
  ], {cwd, encoding:'utf8'});
  if (r.error || (r.status === 0) !== expectPass || (diagnostic && !(r.stdout + r.stderr).includes(diagnostic))) {
    throw new Error(`checkJs ${name} unexpected: rc=${r.status}\n${r.stdout}${r.stderr}`);
  }
  console.log(`checkJs ${name}: ${expectPass ? 'accepted' : 'rejected as intended'}`);
}
console.log('JS STATIC CONTRACT 4/4 PASS');
