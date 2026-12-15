class Record(dict):
    def get(self) -> int:
        return 42

def read(value: Record) -> int:
    return value.get()
