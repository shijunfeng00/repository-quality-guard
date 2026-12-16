"""Real native traces across changing sources, duplicate paths and bounded cycles."""

import argparse
import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class CallFrontierCase(TestCase):
    """The same source location must reflect the current graph at each depth."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        parser = argparse.ArgumentParser()
        add_arguments(parser)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "graph.ts"
            source.write_text(
                "export function leaf(){return 1;}\n"
                "export function left(){return leaf();}\n"
                "export function right(){return leaf();}\n"
                "export function root(){return left()+right();}\n"
            )
            stamp = source.stat()
            for depth in (1, 5, 5, 5, 5):
                with redirect_stdout(io.StringIO()):
                    yield (
                        (
                            parser.parse_args(
                                [
                                    "--repo",
                                    directory,
                                    "--file",
                                    "graph.ts",
                                    "--line",
                                    "4",
                                    "--trace",
                                    "--depth",
                                    str(depth),
                                ]
                            ),
                        ),
                        {},
                    )
                if depth == 5:
                    text = source.read_text()
                    if "return leaf();" in text:
                        source.write_text(
                            text.replace("return leaf();", "return root();", 1)
                        )
                        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    def get_output_data(self):
        yield 0, 0
        yield 2, 0
        yield 1, 1
        yield 0, 2
        yield 0, 2

    def equals(self, expected, actual):
        trace = sys.stdout.getvalue()
        upstream, _, downstream = trace.partition("▶ 当前帧")
        paths = ("root → left → ", "root → right → ")
        counts = tuple(
            sum(downstream.count(path + name) for path in paths)
            for name in ("leaf", "root")
        )
        return (
            actual == 0
            and counts == expected
            and "出度 2" in trace
            and sum(upstream.count(path + "root") for path in paths) == expected[1]
        )
