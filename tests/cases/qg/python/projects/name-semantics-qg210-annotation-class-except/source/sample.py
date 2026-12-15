class Box:
    try:
        1 / 0
    except ZeroDivisionError:
        value: int

    def __init__(self):
        old = self.__annotations__
        self.__annotations__ = {}
