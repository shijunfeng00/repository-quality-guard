class Contract: pass
class Alternative: pass
def consume(value: Contract):
    return isinstance(value, Alternative)
