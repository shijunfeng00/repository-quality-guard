"""调用点求值与被调完成性的公开正反验收；原生未知路径必须保持 OPEN。"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query
from test_support.contract_return_completion_fixtures import COMPLETION_BODIES

class NativeCallCompletionCase(TestCase):
    """普通返回可组合；前置异常、循环、递归、隐式执行与开放派发分别核查。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process='main'))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for helpers, body in COMPLETION_BODIES:
            with TemporaryDirectory(prefix='rqg-native-completion-') as directory:
                source = 'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\ndef produce() -> Payload:\n    return {"id": 1}\n' + helpers + 'def consume(data: Payload, problem, callback):\n' + body + 'def run(problem, callback):\n    return consume(produce(), problem, callback)\n'
                (Path(directory) / 'case.py').write_text(source, encoding='utf-8')
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(['--contract-evidence', '--repo', directory, '--symbol', 'case.consume', '--file', 'case.py'])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield 'NORMAL'
        yield 'ARGUMENT_THROW'
        yield 'LOOP'
        yield 'RECURSION'
        yield 'IMPLICIT_TRUTH'
        yield 'OPEN_CALLBACK'
        yield 'CHAIN_NORMAL'
        yield 'MUTUAL_RECURSION'

    def equals(self, expected, actual):
        if not actual == 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result['coverage']['usage_closure']
        if not closure['whole_program_unused'] == 'NOT_PROVEN':
            return False
        if not closure['all_path_must'] == 'NOT_PROVEN':
            return False
        controls = [cert['control'] for scope in closure['consumer_scopes'] for cert in scope['certificates']]
        if not controls:
            return False
        if any(('call_completion' not in control for control in controls)):
            return False
        calls = [call for control in controls for call in control['call_completion']]
        if not calls:
            return False
        if expected in ('NORMAL', 'CHAIN_NORMAL'):
            if not all((call['caller_evaluation'] == 'PROVEN_AT_CALL_POINT' and call['normal_completion'] == 'PROVEN' for call in calls)):
                return False
            if not any((control['all_local_paths_must'] == 'PROVEN' and (not control['pre_observation_call_completion_open']) and (not control['pre_observation_runtime_execution_open']) and (not control['exceptional_exit_bypass']) for control in controls)):
                return False
            return closure['selected_consumer_invocations']['all_local_paths_must'] == 'PROVEN'
        if not all((control['all_local_paths_must'] != 'PROVEN' for control in controls)):
            return False
        if expected == 'ARGUMENT_THROW':
            if not any((call['normal_completion'] == 'PROVEN' for call in calls)):
                return False
            return any((edge['kind'] == 'EXCEPTIONAL_RETURN' and edge['caller_evaluation'] == 'PROVEN_AT_CALL_POINT' for control in controls for edge in control['matched_return_edges']))
        if expected in ('LOOP', 'RECURSION', 'MUTUAL_RECURSION'):
            if not all((call['normal_completion'] != 'PROVEN' for call in calls)):
                return False
            return any((call['normal_return_absent'] == 'PROVEN' for call in calls))
        if expected == 'IMPLICIT_TRUTH':
            return any((call['normal_completion'] == 'PROVEN' for call in calls)) and any((control['pre_observation_runtime_execution_open'] and control['runtime_execution_gaps_before_observation'] for control in controls))
        return any((call['caller_evaluation'] == 'OPEN' and call['open_reasons'] for call in calls))
