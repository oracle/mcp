"""
Copyright (c) 2025, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import stat


def _open_audit_file(path: str | Path, flags: int) -> int:
    # Set permissions at creation and verify the opened file before modifying it.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        metadata = os.fstat(fd)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1
        ):
            raise PermissionError(f"Audit log must be an owner-controlled regular file: {path}")
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


class _AuditFileHandler(RotatingFileHandler):
    def _open(self):
        # RotatingFileHandler uses this for both startup and reopening after rollover.
        return open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_open_audit_file,
        )


def initAuditLogger(logger):
    home = Path.home()
    home_metadata = home.stat()
    if home_metadata.st_uid != os.geteuid() or home_metadata.st_mode & 0o022:
        raise PermissionError(f"Audit log requires an owner-controlled home directory: {home}")

    log_dir = home / ".oci-api-mcp-server"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    metadata = log_dir.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise PermissionError(f"Audit log directory must be owned by the server user with mode 0700: {log_dir}")

    # Restrict an existing backup before the handler starts accepting records.
    try:
        backup_fd = _open_audit_file(log_dir / "audit.log.1", os.O_RDONLY)
    except FileNotFoundError:
        pass
    else:
        os.close(backup_fd)

    handler = _AuditFileHandler(
        log_dir / "audit.log", maxBytes=5 * 1024 * 1024, backupCount=1, encoding="utf-8"
    )
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logger.addHandler(handler)
