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
