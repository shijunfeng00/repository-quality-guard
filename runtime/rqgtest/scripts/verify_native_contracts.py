#!/usr/bin/env python3
"""Repository-only native contract proof; not used by installed SDKs."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sources = root / "docs/contracts/native-probes/cpp"
checks = []
for compiler in ("g++", "clang++"):
    version = subprocess.run([compiler, "--version"], capture_output=True, text=True, check=True).stdout.splitlines()[0]
    with tempfile.TemporaryDirectory() as temp:
        for name, expect in (("good", 0), ("wrong-behavior", 0), ("missing-oracle", 1), ("wrong-entry", 1), ("wrong-oracle", 1)):
            src = sources / (name + ".cpp")
            exe = Path(temp) / name
            cmd = [compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)]
            p = subprocess.run(cmd, capture_output=True, text=True)
            if (p.returncode == 0) != (expect == 0):
                raise RuntimeError(f"Unexpected compile verdict {cmd}, rc={p.returncode}: {p.stderr}")
            if expect != 0 and not ("error:" in p.stderr and
                                    ("equals" in p.stderr if name == "missing-oracle" else "static assertion" in p.stderr or "static_assert" in p.stderr)):
                raise RuntimeError("Compiler rejected for unexpected reason: " + p.stderr)
            out = ""
            if expect == 0:
                r = subprocess.run([str(exe)], capture_output=True, text=True)
                if r.returncode != 0 or ("CPP PASS 2/2" if name == "good" else "CPP observed expected FAIL 2/2") not in r.stdout:
                    raise RuntimeError(f"Actual behavior failed: {name} {r.returncode}: {r.stdout} {r.stderr}")
                out = r.stdout.strip()
            checks.append({"compiler": version, "test": name, "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(), "command":cmd, "compile_rc": p.returncode, "expect_compile_success":expect==0, "diagnostic":p.stderr[:600] if p.returncode else "", "runtime":out})
        refactor_src = sources / "good.cpp"
        exe = Path(temp) / "good-refactor"
        cmd = [compiler,"-std=c++17","-Wall","-Wextra","-Werror","-DRQGTEST_REFACTOR",str(refactor_src),"-o",str(exe)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:raise RuntimeError(p.stderr)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        if r.returncode != 0 or "CPP PASS 2/2" not in r.stdout:raise RuntimeError(r.stderr)
        checks.append({"compiler":version,"test":"good-refactored-internals","command":cmd,"compile_rc":0,"runtime":r.stdout.strip()})
out = Path(os.environ.get("RQGTEST_NATIVE_EVIDENCE", "native-probe-evidence.json"))
out.write_text(json.dumps({"tool":"real GCC/Clang C++17 executable compile and run","system":platform.platform(),"checks":checks},ensure_ascii=False,indent=2)+"\n")
print(f"CPP PROBES {len(checks)}/{len(checks)} verified; evidence={out}")
