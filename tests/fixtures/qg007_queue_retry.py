"""Representative queue submissions for the QG007 public audit."""

from queue import Full as QueueFull, Queue
import time


def retry(target: Queue, item: object) -> None:
    while True:
        submitted = False
        try:
            target.put_nowait(item)
        except QueueFull:
            pass
        else:
            submitted = True
        if submitted:
            return


def retry_with_continue(target: Queue, item: object) -> None:
    while True:
        try:
            target.put_nowait(item)
        except QueueFull:
            pass
        else:
            break
        continue


def drop(target: Queue, item: object) -> None:
    try:
        target.put_nowait(item)
    except QueueFull:
        pass


def wait_then_exit(target: Queue, item: object) -> None:
    while True:
        try:
            target.put_nowait(item)
        except QueueFull:
            pass
        time.sleep(0.01)
        break


def replace_request(target: Queue, items) -> None:
    while True:
        item = next(items)
        try:
            target.put_nowait(item)
        except QueueFull:
            pass
        else:
            break


def foreign_full(target: Queue, item: object, QueueFull: type[Exception]) -> None:
    while True:
        try:
            target.put_nowait(item)
        except QueueFull:
            pass
        else:
            break
