class Box:
    def __init__(self):
        old = self.__dict__
        self.__dict__ = {}
