import ast
def decode(stmt: ast.stmt):
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return stmt.value
    return None
