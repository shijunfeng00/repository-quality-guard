def consume(fn):
    return fn

def outer(value):
    def callback(item):
        return item + 1
    return consume(callback)
