"""Resolve persistent runtime data outside the source checkout."""
import os
from pathlib import Path

def data_dir() -> Path:
    configured = os.environ.get("SOVEREIGNSWARM_DATA_DIR")
    default_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    root = Path(configured).expanduser() if configured else default_root / "sovereignswarm"
    root.mkdir(parents=True, exist_ok=True)
    return root

def data_file(name: str) -> str:
    if not name or Path(name).name != name:
        raise ValueError("Runtime data filenames must be simple names")
    return str(data_dir() / name)
