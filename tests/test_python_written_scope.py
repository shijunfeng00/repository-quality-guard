"""Check existing Python reference receipts without claiming global entry closure."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import query_graph


class PythonNativeWrittenScopeCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        same = "def target():\n    return 1\ndef direct():\n    return target() + target()\n"
        cases = (
            ("same", {"sample.py": same}, "sample.target"),
            (
                "reflect",
                {"sample.py": same + "def dynamic(n):\n    return globals()[n]()\n"},
                "sample.target",
            ),
            (
                "unclassified",
                {
                    "sample.py": "def target():\n    return 1\ndef direct():\n    return target()\ndef pass_value():\n    return target\n"
                },
                "sample.target",
            ),
            (
                "from_plain",
                {
                    "service.py": "def consume():\n    return 11\n",
                    "client.py": "from service import consume\ndef direct():\n    return consume() + consume()\n",
                },
                "service.consume",
            ),
            (
                "from_alias",
                {
                    "service.py": "def consume():\n    return 11\n",
                    "client.py": "from service import consume as run\ndef direct():\n    return run() + run()\n",
                },
                "service.consume",
            ),
            (
                "module",
                {
                    "service.py": "def consume():\n    return 11\n",
                    "client.py": "import service\ndef direct():\n    return service.consume() + service.consume()\n",
                },
                "service.consume",
            ),
        )
        for name, files, target in cases:
            with TemporaryDirectory(prefix="rqg-c32-written-") as directory:
                root = Path(directory)
                for path, content in files.items():
                    (root / path).write_text(content, encoding="utf-8")
                if name == "reflect":
                    execution = subprocess.run(
                        [
                            "python3",
                            "-c",
                            "import sample; print(sample.direct(), sample.dynamic('target'))",
                        ],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    if not (execution.stdout.strip() == "2 1"):
                        raise AssertionError(
                            "Fixture precondition failed: execution.stdout.strip() == '2 1'"
                        )
                yield (
                    (root, "calls"),
                    {
                        "direction": "incoming",
                        "target_fqn": target,
                    },
                )

    def get_output_data(self):
        yield (
            True,
            2,
            0,
            "exhaustive",
            "90b46484e1eabc298e3176e0d6d5f0a54a01d0294d8c1a02ae196a8aab914ba4",
            "90b46484e1eabc298e3176e0d6d5f0a54a01d0294d8c1a02ae196a8aab914ba4",
        )
        yield (
            True,
            2,
            0,
            "exhaustive",
            "48b299d089fd9879e70e52cebb6fb6179507867647dc71db9986b566c215af60",
            "48b299d089fd9879e70e52cebb6fb6179507867647dc71db9986b566c215af60",
        )
        yield (
            True,
            1,
            1,
            "exhaustive",
            "bbff8f505486b9f2c50fa066137fc766508a46d1bdc25b9e29d27140c2d79f75",
            "bbff8f505486b9f2c50fa066137fc766508a46d1bdc25b9e29d27140c2d79f75",
        )
        yield (
            True,
            2,
            0,
            "exhaustive",
            "b1ff08a9be4c2cea2f42f3bb9737816fcdbd128af4ff1c97e7f8abbaafbcd664",
            "24d49be213fa759f25455bb74774c6b684897f3b4e6333681c2a8952c3caa6ad",
        )
        yield (
            False,
            2,
            0,
            "exhaustive",
            "34fda95cedd8c04170e6fa5787024eabc4c811292d2cc692eb1c67173271ec84",
            "24d49be213fa759f25455bb74774c6b684897f3b4e6333681c2a8952c3caa6ad",
        )
        yield (
            True,
            2,
            0,
            "open",
            "ab29874f58c7dc1e2a39ae9ffe91dc463cd7dc2a241cd6e9b512cb4af95cf988",
            "24d49be213fa759f25455bb74774c6b684897f3b4e6333681c2a8952c3caa6ad",
        )

    def equals(self, expected, actual):
        complete, count, unclassified, dispatch, source_hash, target_hash = expected
        (entry,) = actual.coverage["entry_coverage"]
        refs = entry["reference_invocations"]
        sites = refs["sites"]
        return (
            entry["entry_inventory"] == "open"
            and entry["written_caller_inventory"] == "unknown"
            and entry["written_caller_scope"] is None
            and "external_and_reflective_entries_not_certified" in entry["open_reasons"]
            and entry["source_snapshot_sha256"] == actual.snapshot["sha256"]
            and (
                refs["native_reference_query_complete"],
                len(sites),
                refs["unclassified_reference_count"],
                sites[0]["dispatch_coverage"] if sites else None,
            )
            == (complete, count, unclassified, dispatch)
            and len(
                {
                    (site["source_path"], site["call_range"]["start_byte"])
                    for site in sites
                }
            )
            == len(sites)
            and entry["source_sha256"] == target_hash
            and all(site["source_sha256"] == source_hash for site in sites)
        )
