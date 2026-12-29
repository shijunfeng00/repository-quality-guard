"""Capture opt-in partition recomputation diagnostics around a measured sample."""

import logging
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar


_ACTIVE_WORK = ContextVar("graph_analysis_work")


class AnalysisWorkHandler(logging.Handler):
    """Collect recomputation batches under their production cache names."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.partitions = defaultdict(list)

    def emit(self, record):
        if _ACTIVE_WORK.get(None) is self:
            layer, paths = record.args
            self.partitions[layer].append(paths)


@contextmanager
def observe_analysis_work():
    """Keep real work observable until the sample and its oracle finish."""
    logger = logging.getLogger("rqg.analysis_work")
    handler = AnalysisWorkHandler()
    prior_level = logger.level
    token = _ACTIVE_WORK.set(handler)
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prior_level)
        _ACTIVE_WORK.reset(token)


def analysis_work(layer):
    """Return batches of recomputed partitions for one analysis layer."""
    return _ACTIVE_WORK.get().partitions[layer]


def definition_work():
    """Return the source paths whose definition rules were recomputed."""
    return sorted(
        partition.removeprefix("definitions:")
        for (partition,) in analysis_work("definition-graph-rules")
        if partition.startswith("definitions:")
    )
