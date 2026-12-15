"""Resolve persistent runtime data outside the source checkout."""
import os
import stat
from pathlib import Path


def data_dir() -> Path:
    configured = os.environ.get("SOVEREIGNSWARM_DATA_DIR")
    default_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    root = Path(configured).expanduser() if configured else default_root / "sovereignswarm"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)

    metadata = root.lstat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise PermissionError("Runtime data path must be a real directory, not a symlink")
    if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
        raise PermissionError("Runtime data directory must be owned by the service user")
    if os.name != "nt":
        # This is the application-owned data directory, not an arbitrary parent.
        # Tighten existing permissions rather than retaining group/world access.
        os.chmod(root, 0o700)
        metadata = root.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise PermissionError("Runtime data directory must have private 0700 permissions")
    return root


def data_file(name: str) -> str:
    if not name or Path(name).name != name:
        raise ValueError("Runtime data filenames must be simple names")
    return str(data_dir() / name)
