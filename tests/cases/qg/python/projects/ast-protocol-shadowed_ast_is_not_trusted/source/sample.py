import ast
class Fake:
    AST = object
    Assign = str
ast = Fake()
def consume(value: ast.AST):
    return isinstance(value, ast.Assign)
