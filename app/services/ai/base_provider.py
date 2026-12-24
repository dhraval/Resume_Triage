from typing import Protocol


class AIProvider(Protocol):
    def complete_json(self, *, system: str, user: str, operation: str) -> dict: ...
