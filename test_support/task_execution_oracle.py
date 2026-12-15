"""以实际 CPython Task 执行结果区分调度、进入、完成与取消。"""

from __future__ import annotations

import argparse
import asyncio
import json


async def task_execution_observation(mode: str) -> tuple[str, ...]:
    """运行固定标准 Task 原例；不调用 Graph，也不制造分析证书。"""
    from asyncio.tasks import _PyTask

    events = []
    parent = asyncio.current_task()
    barrier = asyncio.Event()

    async def worker():
        """记录 body 是否进入、属于哪个 Task 及最后的退出方式。"""
        events.append(
            "same_task" if asyncio.current_task() is parent else "independent_task"
        )
        try:
            await barrier.wait()
            if mode == "exception":
                raise ValueError("fixed oracle exception")
            events.append("normal_completion")
        except asyncio.CancelledError:
            events.append("body_cancelled")
            raise
        except ValueError:
            events.append("exceptional_completion")
            raise

    pending = worker()
    if mode == "constructed_only":
        pending.close()
        return tuple(events)
    if mode == "direct_await":
        barrier.set()
        await pending
        return tuple(events)
    if mode == "explicit_loop":

        class DormantLoop:
            """实际接受回调但不执行它，证明显式 loop 不属于默认调度前提。"""

            def get_debug(self):
                return False

            def call_soon(self, callback, *args, context=None):
                return None

            def call_exception_handler(self, context):
                return None

        task = _PyTask(pending, loop=DormantLoop())
        events.append("task_created")
        events.append(
            "normal_return_without_body" if not task.done() else "unexpected_completion"
        )
        pending.close()
        del task
        return tuple(events)
    task = _PyTask(pending, loop=asyncio.get_running_loop())
    events.append("task_created")
    if mode == "cancel_before_entry":
        task.cancel()
    elif mode == "cancel_after_suspend":
        await asyncio.sleep(0)
        task.cancel()
    else:
        barrier.set()
    try:
        await task
    except asyncio.CancelledError:
        events.append("await_cancelled")
    except ValueError:
        events.append("await_exception")
    return tuple(events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=(
            "normal",
            "exception",
            "cancel_before_entry",
            "cancel_after_suspend",
            "direct_await",
            "constructed_only",
            "explicit_loop",
        ),
    )
    options = parser.parse_args()
    print(json.dumps(asyncio.run(task_execution_observation(options.mode))))
