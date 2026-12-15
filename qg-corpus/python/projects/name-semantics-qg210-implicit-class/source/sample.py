class Box:
    def __init__(self):
        old = self.__class__
        self.__class__ = old
