class Box:
    def __setattr__(self, name, value):
        object.__setattr__(self, 'value', value)
    def __init__(self):
        self.seed = 0
        old = self.value
        self.value = 1
