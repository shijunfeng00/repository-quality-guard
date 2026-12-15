import ast as syntax
def decode(stmt: syntax.stmt):
    return isinstance(stmt, syntax.Assign)
