from dataclasses import dataclass, field
@dataclass(frozen=True, slots=True)
class Snapshot:
    source: int
    derived: int = field(init=False)
    def __post_init__(self):
        object.__setattr__(self, 'derived', self.source + 1)
