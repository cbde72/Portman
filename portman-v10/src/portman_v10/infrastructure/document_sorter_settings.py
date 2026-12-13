"""Atomare lokale Einstellungen, unabhängig vom Quell- und Zielverzeichnis."""
from dataclasses import asdict
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from portman_v10.application.document_sorter_settings import SorterSettings


class JsonSorterSettingsStore:
    def __init__(self, path: Path | None = None):
        if path is None:
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home()/"AppData"/"Local") if os.name == "nt" else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")
            path = base/"Portman"/"DokumentSortierer"/"einstellungen.json"
        self.path = path

    def load(self, default: SorterSettings):
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (OSError,ValueError) as failure:
            raise ValueError("Gespeicherte Einstellungen sind nicht lesbar; Standardwerte werden verwendet.") from failure
        try:
            if not isinstance(payload,dict) or payload.get("version") != 1:
                raise ValueError("Unbekanntes Einstellungsformat")
            settings = SorterSettings(payload["source"],payload["target_base"],payload["recursive"])
            settings.validate()
            return settings
        except (KeyError,ValueError,TypeError) as failure:
            raise ValueError("Gespeicherte Einstellungen sind ungültig; Standardwerte werden verwendet.") from failure

    def save(self, settings: SorterSettings):
        settings.validate()
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode="w",encoding="utf-8",dir=self.path.parent,prefix=".einstellungen-",suffix=".tmp",delete=False) as output:
                temporary = Path(output.name)
                json.dump({"version":1,**asdict(settings)},output,ensure_ascii=False,indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary,self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
