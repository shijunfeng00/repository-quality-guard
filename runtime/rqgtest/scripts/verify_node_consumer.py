#!/usr/bin/env python3
"""Pack the development Node SDK and install into a fresh npm consumer offline."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
node_dir = root / "node"

def run(command, cwd):
    p = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{command} failed rc={p.returncode}: {p.stdout} {p.stderr}")
    return p.stdout.strip()

version = run(["node","--version"],node_dir)
ts = run(["tsc","--version"],node_dir)
run(["tsc","-p","tsconfig.json"],node_dir)
probe = run(["node","test/check-contract.mjs"],node_dir)
with tempfile.TemporaryDirectory() as d:
    dest = Path(d)
    pack = run(["npm","pack","--offline","--ignore-scripts","--json","--pack-destination",str(dest)],node_dir)
    artifact = dest / json.loads(pack)[0]["filename"]
    consumer = dest / "consumer"
    consumer.mkdir()
    (consumer/"package.json").write_text('{"private":true,"type":"module"}\n')
    installation = run(["npm","install","--offline","--ignore-scripts","--no-audit","--no-fund",str(artifact)],consumer)
    (consumer/"test.mjs").write_text('''import {TestCase,TestUnit} from '@rqgtest/node';
class Contract extends TestCase { get_enterpoint(){return (a,b)=>a+b;}
get_input_data(){return [[2,3]];} get_output_data(){return [5];}
equals(e,a){return e===a;} }
const r=await TestUnit.run(new Contract(),'consumer');
if(r.length!==1||r[0].status!=='PASS')throw Error(JSON.stringify(r));
console.log('external native consumer PASS 1/1');
''')
    consumer_run = run(["node","test.mjs"],consumer)
    evidence = {
        "node_version":version,"typescript_version":ts,
        "compiler_and_behavior_checks":probe,
        "npm_pack_sha256":hashlib.sha256(artifact.read_bytes()).hexdigest(),
        "npm_offline_install":installation,
        "consumer_run":consumer_run,
        "real_production_dependencies":[],
        "pnpm_install_verified":False,
        "vitest_adapter_verified":False,
        "java_script_checkjs_verified":False,
        "platform":platform.platform(),
    }
    path = Path(os.environ.get("RQGTEST_NODE_EVIDENCE","node-consumer-evidence.json"))
    path.write_text(json.dumps(evidence,indent=2)+"\n")
    print(f"NODE PACKAGE OFFLINE CONSUMER PASS; sha256={evidence['npm_pack_sha256']}; file={path}")
