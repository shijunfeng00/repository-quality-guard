"""Independent authored source for the public native projection contract."""

SOURCE = """def target(value, optional=7):
    return value

def caller(value):
    a = target(value)
    b = target(value, optional=8)
    return a + b

async def coordinator(release):
    async def worker():
        await release.wait()
        return 42
    return await worker()
"""


def call_start_byte(row):
    """按公开调用范围排序既有证据。"""
    return row["call_range"]["start_byte"]
