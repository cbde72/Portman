"""Benutzereinstellungen der eigenständigen Dokumentablage."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SorterSettings:
    source: str
    target_base: str
    recursive: bool = True

    def validate(self):
        if not isinstance(self.source,str) or not self.source.strip() or not isinstance(self.target_base,str) or not self.target_base.strip():
            raise ValueError("Quellordner und Zielbasis dürfen nicht leer sein.")
        if type(self.recursive) is not bool:
            raise ValueError("Die Unterordner-Einstellung muss ein Wahrheitswert sein.")


class SorterSettingsStore(Protocol):
    def load(self, default: SorterSettings) -> SorterSettings: ...
    def save(self, settings: SorterSettings) -> None: ...
