/** Native Vitest scope: do not import unselected test modules or silently accept absent files. */
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {writeFileSync, existsSync, rmSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {join, dirname} from 'node:path';
const root=dirname(fileURLToPath(new URL('../package.json',import.meta.url)));
const marker=join(root,'test','fixtures','.not-selected-import-marker');
const excluded=join(root,'test','fixtures','not-selected-scope.test.mjs');
const vitest=join(root,'node_modules','vitest','vitest.mjs');
const run=(path)=>spawnSync(process.execPath,[vitest,'run',path,'--reporter=dot','--maxWorkers=1','--no-file-parallelism','--pool=forks'],{cwd:root,encoding:'utf8'});
try {
  writeFileSync(excluded, `import {writeFileSync} from 'node:fs';\nwriteFileSync(${JSON.stringify(marker)},'unwanted module loaded');\n`);
  const selected=run('test/fixtures/real-vitest.test.mjs');
  assert.equal(selected.status,0,selected.stdout+selected.stderr);
  assert.equal(existsSync(marker),false,'Unselected test module must not load');
  const missing=run('test/fixtures/non-existent-case.test.mjs');
  assert.notEqual(missing.status,0,'Missing test file must not succeed');
  assert.equal(existsSync(marker),false,'No unexpected module load during invalid selection');
  console.log('Node file scope selected/unselected/missing: 3/3 PASS');
} finally {
  rmSync(excluded,{force:true});
  rmSync(marker,{force:true});
}
