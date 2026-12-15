class Box:
    def __getattr_static__(self, name):
        return 0
    def __init__(self):
        old = self.value
        self.value = 1
