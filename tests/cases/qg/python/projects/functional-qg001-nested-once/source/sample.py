def outer(value):
    def transform(item):
        return item + 1
    return transform(value)
