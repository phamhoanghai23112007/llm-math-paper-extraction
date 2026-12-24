from dataclasses import dataclass
from pathlib import Path

@dataclass
class FewShotExample:
    label:      str
    body:       str
    image_path: Path | None = None
    note:       str         = ""