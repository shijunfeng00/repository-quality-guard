"""N07-C2 Guard and identity boundary acceptance cases."""

import json

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import execute_query
from test_support.contract_usage_fixture import (
    contract_usage_inputs,
    contract_usage_outputs,
    contract_query_observation,
    usage_boundary_matches,
)


class RequiredFieldGuardDominanceCase(TestCase):
    """C07-19: the required field-presence arm must dominate the exact read."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-19",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-19",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not usage_boundary_matches(expected, actual):
            return False
        result = json.loads(actual["stdout"])
        witnesses = [
            item
            for item in result["usage_witnesses"]
            if item.get("boundary", {}).get("kind") == "FIELD_READ"
            and item.get("field") == "id"
        ]
        if not (len(witnesses) == 1):
            return False
        witness = witnesses[0]
        if not (witness["proof"] == "SOURCE_BOUND_MAY"):
            return False
        if not (witness["guard"] == "GUARDED"):
            return False
        if not (isinstance(witness["guard_proof"].get("guard_id"), int)):
            return False
        if not (isinstance(witness["guard_proof"].get("control_edge_id"), int)):
            return False
        if not (result["violations"] == []):
            return False
        return True


class RequiredFieldGuardBypassCase(TestCase):
    """C07-20: a feasible path bypassing the required guard must remain a violation."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-20",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-20",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not usage_boundary_matches(expected, actual):
            return False
        result = json.loads(actual["stdout"])
        witnesses = [
            item
            for item in result["usage_witnesses"]
            if item.get("boundary", {}).get("kind") == "FIELD_READ"
            and item.get("field") == "id"
        ]
        if not (len(witnesses) == 1):
            return False
        if not (witnesses[0]["guard"] != "GUARDED"):
            return False
        if not (
            any(
                (
                    item.get("kind") == "GUARD_BYPASS_PATH"
                    for item in result["violations"]
                )
            )
        ):
            return False
        return True


class ReboundFieldIdentityRemainsUnknownCase(TestCase):
    """C07-21: rebinding after the guard must not retain the old producer identity."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-21",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-21",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not (actual["return_code"] == 0):
            return False
        result = json.loads(actual["stdout"])
        if not (result["schema"] == "rqg.graph.contract_evidence.v1"):
            return False
        if not (result["provider"] == "bifrost-native"):
            return False
        if not (result["source_snapshot"]["sha256"]):
            return False
        if not (result["provider_run"]["sha256"]):
            return False
        if not usage_boundary_matches(expected, actual):
            return False
        if not (
            not any(
                (
                    item.get("boundary", {}).get("kind") == "FIELD_READ"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        if not (
            any(
                (
                    item.get("boundary", {}).get("kind") == "CALL_ARGUMENT_BINDING"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        if not (
            not any((item.get("guard") == "GUARDED" for item in result["witnesses"]))
        ):
            return False
        return True


class DynamicMappingFieldIdentityRemainsUnknownCase(TestCase):
    """C07-22: a custom mapping wrapper is not the original TypedDict artifact."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-22",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-22",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not (actual["return_code"] == 0):
            return False
        result = json.loads(actual["stdout"])
        if not (result["schema"] == "rqg.graph.contract_evidence.v1"):
            return False
        if not (result["provider"] == "bifrost-native"):
            return False
        if not (result["source_snapshot"]["sha256"]):
            return False
        if not (result["provider_run"]["sha256"]):
            return False
        if not (
            not any(
                (
                    item.get("boundary", {}).get("kind") == "FIELD_READ"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        if not (
            not any((item.get("guard") == "GUARDED" for item in result["witnesses"]))
        ):
            return False
        return True


class ReboundFormalStillHasCallArgumentBoundaryCase(TestCase):
    """C07-23: formal rebinding does not erase the earlier call-argument delivery."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-23",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-23",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not usage_boundary_matches(expected, actual):
            return False
        result = json.loads(actual["stdout"])
        if not (
            any(
                (
                    item.get("boundary", {}).get("kind") == "CALL_ARGUMENT_BINDING"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        if not (
            not any(
                (
                    item.get("boundary", {}).get("kind") == "FIELD_READ"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        return True


class OptionalTypedDictFieldDoesNotRequireGuardCase(TestCase):
    """C07-24: optional TypedDict field reads remain observable without Guard."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-24",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-24",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not usage_boundary_matches(expected, actual):
            return False
        result = json.loads(actual["stdout"])
        witnesses = [
            item
            for item in result["witnesses"]
            if item.get("usage_boundary", {}).get("kind") == "FIELD_READ"
        ]
        if not (len(witnesses) == 1):
            return False
        if not (witnesses[0]["guard"] == "NOT_REQUIRED"):
            return False
        if witnesses[0]["guard_proof"]["required"] is not False:
            return False
        if not (result["violations"] == []):
            return False
        return True


class QueueMethodNameDoesNotInferEffectCase(TestCase):
    """C07-25: queue.put spelling must not produce an Effect lifecycle claim."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-25",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-25",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        if not usage_boundary_matches(expected, actual):
            return False
        result = json.loads(actual["stdout"])
        if not (result["effects"] == []):
            return False
        if not (result["witnesses"] == []):
            return False
        if not (result["coverage"]["sink_effects"] == "NOT_EVALUATED"):
            return False
        if not (
            any(
                (
                    item.get("boundary", {}).get("kind") == "CALL_ARGUMENT_BINDING"
                    for item in result["usage_witnesses"]
                )
            )
        ):
            return False
        return True
