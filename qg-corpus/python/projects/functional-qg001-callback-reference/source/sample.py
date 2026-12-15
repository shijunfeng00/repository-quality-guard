def _callback(value):
    return value + 1

def consume(fn):
    return fn

def main():
    return consume(_callback)
