class Box:
    async def value(self):
        local: int

    def __init__(self):
        old = self.__annotations__
        self.__annotations__ = {}
