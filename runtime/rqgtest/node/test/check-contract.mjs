import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const root=resolve(fileURLToPath(new URL('..',import.meta.url)));
const tsc=process.env.TSC || 'tsc';
const version=spawnSync(tsc,['--version'],{encoding:'utf8'});
if(version.status!==0)throw Error('Native TypeScript compiler required; no fake verdict');
const cases=[
 ['good',true,null],
 ['missing-method',false,'TS2515'],
 ['wrong-return',false,'TS2416'],
 ['wrong-entrypoint',false,'TS2416'],
 ['wrong-input',false,'TS2416'],
 ['wrong-expected',false,'TS2416'],
 ['indirect-case',true,null]
];
let checks=0;
for(const [name,expectedSuccess,diagnostic] of cases){
 const file=`test/fixtures/${name}.ts`;
 const p=spawnSync(tsc,['--noEmit','--target','es2022','--module','nodenext','--moduleResolution','nodenext','--strict',file],{cwd:root,encoding:'utf8'});
 const passed=p.status===0;
 const output=p.stdout+p.stderr;
 if(p.error || passed!==expectedSuccess || (diagnostic && !output.includes(diagnostic)))
   throw Error(`${name}: expected ${expectedSuccess?'compile':'compile-fail'} ${diagnostic??''}; rc=${p.status}\n${output}`);
 checks++;
 console.log(`TS ${name}: ${passed?'compiled':'rejected'} (expected)`);
}
for(const mode of ['correct','broken','refactor']){
 const run=spawnSync('node',['test/fixtures/behavior.mjs',mode],{cwd:root,encoding:'utf8'});
 if(run.status!==0)throw Error(`${mode} failed rc ${run.status}: ${run.stdout} ${run.stderr}`);
 checks++;
 console.log(`Node actual behavior ${mode}: ${run.stdout.trim()}`);
}
const negatives=spawnSync('node',['test/fixtures/runtime-negative.mjs'],{cwd:root,encoding:'utf8'});
if(negatives.status!==0) throw Error(`Runtime contract negatives failed: ${negatives.stderr}`);
checks++;
console.log(negatives.stdout.trim());
console.log(`NODE CONTRACT PROBES ${checks}/${checks} PASS (${version.stdout.trim()})`);
