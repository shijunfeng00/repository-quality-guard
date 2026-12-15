"""异常路径独立源码与真实 Git 审计输入。"""

SOURCE = """import logging

logger = logging.getLogger(__name__)


def nested_raise(work):
    try:
        work()
    except Exception:
        logger.error("failed")
        def retry():
            raise ValueError("retry")
        return_value = 1
    return 2


def split_raise(work, retry):
    try:
        work()
    except Exception:
        logger.error("failed")
        if retry:
            raise
    return 2


def logged_sentinel(work, retry):
    try:
        work()
    except Exception:
        print("failed")
        if retry:
            raise
        return None
    return 2


def direct_sentinel(work):
    try:
        work()
    except Exception:
        return None
    return 2


def raises_all(work, retry):
    try:
        work()
    except Exception:
        logger.error("failed")
        if retry:
            raise
        else:
            raise RuntimeError("failed") from None


def separate_log(work, retry):
    try:
        work()
    except Exception:
        if retry:
            logger.error("failed")
            raise
    return 2


def nested_log(work):
    try:
        work()
    except Exception:
        def report():
            logger.error("failed")
    return 2


def structured_failure(work):
    try:
        work()
    except Exception:
        logger.error("failed")
        return {"ok": False, "reason": "unavailable"}
    return {"ok": True}


def open_cleanup(work, cleanup):
    try:
        work()
    except Exception:
        logger.error("failed")
        try:
            cleanup()
        finally:
            raise
    return 2


def unreachable_log(work):
    try:
        work()
    except Exception:
        if False:
            logger.error("failed")
    return 2


def loop_continue(items, work):
    for item in items:
        try:
            work(item)
        except Exception:
            logger.error("failed")
            continue


def loop_break(items, work):
    for item in items:
        try:
            work(item)
        except Exception:
            logger.error("failed")
            break
"""
