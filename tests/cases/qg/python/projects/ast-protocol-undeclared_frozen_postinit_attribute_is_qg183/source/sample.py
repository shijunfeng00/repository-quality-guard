from dataclasses import dataclass
@dataclass(frozen=True, slots=True)
class Snapshot:
    source: int
    def __post_init__(self):
        object.__setattr__(self, 'invented', self.source + 1)
