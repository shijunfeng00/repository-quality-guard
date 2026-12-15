"""正常返回全集的公开验收：完整正例、闭合负例、缺来源与多形参分账。"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query
from test_support.contract_return_completion_fixtures import RETURN_COVERAGE_SOURCES

class CompleteReturnCoverageCase(TestCase):
    """入口开放不撤销局部证书；任何漏掉的正常返回均不能签全集。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process='main'))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for source in RETURN_COVERAGE_SOURCES:
            with TemporaryDirectory(prefix='rqg-return-coverage-') as directory:
                (Path(directory) / 'case.py').write_text(source, encoding='utf-8')
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(['--contract-evidence', '--repo', directory, '--symbol', 'case.consume', '--file', 'case.py'])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield 'MUST_ALL_RETURNS'
        yield 'UNUSED_ALL_RETURNS'
        yield 'OPAQUE_RETURN'
        yield 'IMPLICIT_NONE'
        yield 'DISTINCT_FORMALS'

    def equals(self, expected, actual):
        if not actual == 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result['coverage']['usage_closure']
        if not closure['whole_program_unused'] == 'NOT_PROVEN':
            return False
        if not closure['all_path_must'] == 'NOT_PROVEN':
            return False
        if 'producer_return_inventories' not in closure or 'selected_consumer_invocations' not in closure:
            return False
        inventories = closure['producer_return_inventories']
        scopes = closure['consumer_scopes']
        if not (inventories and scopes):
            return False
        rows = [scope['producer_return_coverage'] for scope in scopes]
        aggregate = closure['selected_consumer_invocations']
        if expected in ('OPAQUE_RETURN', 'IMPLICIT_NONE'):
            if not any((row['native_return_count'] == 2 and row['selected_return_count'] == 1 and (row['status'] == 'OPEN') for row in inventories)):
                return False
            return aggregate['status'] == 'OPEN' and aggregate['normal_return_must'] == 'NOT_PROVEN'
        if not all((row['status'] == 'CLOSED' and row['dispatch_coverage'] == 'CLOSED_IN_THIS_PLAN' for row in inventories)):
            return False
        if not all((row['status'] == 'CLOSED' for row in rows)):
            return False
        if not aggregate['status'] == 'CLOSED':
            return False
        if expected == 'MUST_ALL_RETURNS':
            return all((len(row['source_ids']) == 2 and row['normal_return_must'] == 'PROVEN' and (row['all_local_paths_must'] == 'PROVEN') for row in rows))
        if expected == 'UNUSED_ALL_RETURNS':
            if not any((row['boundary']['kind'] == 'CALL_ARGUMENT_BINDING' for row in result['usage_witnesses'])):
                return False
            return aggregate['unused_in_selected_consumer_invocations'] == 'PROVEN'
        by_binding = {scope['binding_index']: scope['producer_return_coverage'] for scope in scopes}
        if not set(by_binding) == {0, 1}:
            return False
        if not all((row['producer_count'] == 2 for row in by_binding.values())):
            return False
        if not all(({item['status'] for item in row['formal_delivery_ledger']} == {'PROVEN', 'NOT_REACHED_IN_THIS_PLAN'} for row in by_binding.values())):
            return False
        return by_binding[0]['normal_return_must'] == 'PROVEN' and by_binding[1]['unused_in_selected_consumer_invocations'] == 'PROVEN'
