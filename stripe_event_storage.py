"""Private SQLite storage boundary for payment webhook state."""
from __future__ import annotations

import os
import stat
import sqlite3
from pathlib import Path


def connect_private_sqlite(database_path: str) -> sqlite3.Connection:
    """Open a regular SQLite database with owner-only permissions.

    Symlinks and non-regular existing targets are rejected. Newly created
    databases use mode 0600; the parent directory is created with mode 0700
    when absent. Existing parent-directory ownership/ACLs remain an operator
    responsibility.
    """
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("A durable webhook database path is required")
    path = Path(database_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    parent_metadata = path.parent.lstat()
    if not stat.S_ISDIR(parent_metadata.st_mode):
        raise ValueError("Webhook database parent must be a real directory, not a symlink")
    if hasattr(os, "geteuid") and parent_metadata.st_uid != os.geteuid():
        raise ValueError("Webhook database parent must be owned by the service user")
    try:
        os.chmod(path.parent, 0o700, follow_symlinks=False)
    except (NotImplementedError, TypeError):
        if os.name != "nt":
            raise ValueError("Cannot enforce private webhook database directory permissions")
        os.chmod(path.parent, 0o700)
    verified_parent = path.parent.lstat()
    if not stat.S_ISDIR(verified_parent.st_mode):
        raise ValueError("Webhook database parent changed during validation")
    if os.name != "nt" and stat.S_IMODE(verified_parent.st_mode) & 0o077:
        raise ValueError("Webhook database parent must not be accessible by group or other users")

    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError:
        try:
            metadata = path.lstat()
        except FileNotFoundError as exc:
            raise ValueError("Webhook database path changed during validation") from exc
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Webhook database must be a regular file, not a symlink or special file")
        os.chmod(path, 0o600)
    else:
        os.close(descriptor)

    connection = sqlite3.connect(str(path), timeout=10)
    try:
        os.chmod(path, 0o600)
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection
    except Exception:
        connection.close()
        raise
