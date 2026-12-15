"""通过公开 Graph 查询验证工作区 exports 子路径、遮蔽和开放边界。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.evidence_lookup import GraphQueryResult, query_graph


class WorkspaceSubpathExportsCase(StatefulTestCase):
    """同一原生解析身份贯通 package exports、barrel 与调用边。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 分别执行原 imports 与 incoming 查询。"""
        return query_graph

    def get_input_data(self):
        """固定直接映射正例，独立保留作用域遮蔽、缺失和条件分支反例。"""
        for variant in ("exact", "shadowed", "missing", "conditional", "path_override"):
            with TemporaryDirectory(prefix="rqg-package-subpath-") as directory:
                root = Path(directory)
                target = root / "packages/runtime/src/runs/send-command.ts"
                target.parent.mkdir(parents=True)
                target.write_text(
                    "export function applySend(value: number) { return value; }\n",
                    encoding="utf-8",
                )
                (target.parent.parent / "runs.ts").write_text(
                    'export { applySend } from "./runs/send-command";\n',
                    encoding="utf-8",
                )
                exported = {"./runs": "./src/runs.ts"}
                if variant == "conditional":
                    exported = {
                        "./runs": {
                            "import": "./src/runs.ts",
                            "require": "./src/other.ts",
                        }
                    }
                    (target.parent.parent / "other.ts").write_text(
                        "export function applySend(value: number) { return value + 1; }\n",
                        encoding="utf-8",
                    )
                (root / "packages/runtime/package.json").write_text(
                    json.dumps({"name": "runtime", "exports": exported}),
                    encoding="utf-8",
                )
                specifier = (
                    "runtime/missing" if variant == "missing" else "runtime/runs"
                )
                parameters = (
                    "applySend: (value: number) => number, value: number"
                    if variant == "shadowed"
                    else "value: number"
                )
                (root / "client.ts").write_text(
                    f'import {{ applySend }} from "{specifier}";\n'
                    f"export function route({parameters}) {{ return applySend(value); }}\n",
                    encoding="utf-8",
                )
                if variant == "path_override":
                    (root / "tsconfig.json").write_text(
                        json.dumps(
                            {
                                "compilerOptions": {
                                    "paths": {"runtime/runs": ["./override.ts"]}
                                }
                            }
                        ),
                        encoding="utf-8",
                    )
                    (root / "override.ts").write_text(
                        "export function applySend(value: number) { return value + 2; }\n",
                        encoding="utf-8",
                    )
                yield None, (root, "imports"), {"file": "client.ts"}
                yield (
                    None,
                    (root, "calls"),
                    {
                        "direction": "incoming",
                        "target_fqn": "applySend",
                        "file": "packages/runtime/src/runs/send-command.ts",
                    },
                )

    def get_output_data(self):
        """保持五个原 exports/遮蔽/缺失/条件/paths 场景的期望。"""
        exported = ("packages/runtime/src/runs.ts",)
        contracts = (
            (
                exported,
                (("client.ts", 2, "packages/runtime/src/runs/send-command.ts"),),
            ),
            (exported, ()),
            ((), ()),
            ((), ()),
            (("override.ts",), ()),
        )
        for contract in contracts:
            observations = []
            yield "imports", None, observations
            yield "calls", contract, observations

    def equals(self, expected, actual):
        """保持同快照、导入唯一性、OPEN 入口和原源码调用边条件。"""
        phase, contract, observations = expected
        if not isinstance(actual, GraphQueryResult):
            return False
        if phase == "imports":
            observations.append(actual)
            return True
        if len(observations) != 1:
            return False
        imports, calls = observations[0], actual
        if imports.snapshot["sha256"] != calls.snapshot["sha256"]:
            return False
        imported = [row for row in imports.records if row["source_path"] == "client.ts"]
        if len(imported) != 1:
            return False
        targets = tuple(imported[0]["resolution"]["target_files"])
        edges = tuple(
            (
                row["source_path"],
                row["call_range"]["start_line"],
                row["callee"]["source_path"],
            )
            for row in calls.records
            if row["source_path"] == "client.ts"
        )
        if not all(
            row["entry_inventory"] == "open" for row in calls.coverage["entry_coverage"]
        ):
            return False
        return contract == (targets, edges)
