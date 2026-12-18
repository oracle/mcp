"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import logging
import os
import stat
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_AUDIT_DIR_ENV = "OCI_CLOUD_MCP_AUDIT_LOG_DIR"
_AUDIT_DIR_NAME = ".oci-cloud-mcp-server"
# Ownership and permission bits are checked where they exist; Windows only opens the file.
_POSIX = os.name == "posix"


def _open_audit_file(path, flags):
    if not _POSIX:
        return os.open(path, flags, 0o600)

    # The mode applies only at creation, so an existing file is checked and tightened below.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_nlink != 1:
            raise PermissionError(f"Audit log must be a regular file owned by the server user: {path}")
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _check_audit_directory(log_dir: Path) -> None:
    if not _POSIX:
        return
    metadata = log_dir.stat()
    # Another user who can write here could replace the log between rollovers.
    if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022:
        raise PermissionError(
            f"Audit log directory must be owned by the server user and writable by no one else: {log_dir}"
        )


class _AuditFileHandler(RotatingFileHandler):
    def _open(self):
        # RotatingFileHandler uses this at startup and after each rollover.
        return open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_open_audit_file,
        )


def _audit_log_directory() -> Path:
    override = os.getenv(_AUDIT_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / _AUDIT_DIR_NAME


def initAuditLogger(logger):
    """Log to audit.log in a directory that belongs to the user running the server.

    The server still starts when the log cannot be used: the reason goes to
    stderr once and the logger's records are discarded.
    """
    try:
        log_dir = _audit_log_directory()
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_audit_directory(log_dir)

        # Check and restrict a backup left by an earlier run before accepting records.
        try:
            backup_fd = _open_audit_file(log_dir / "audit.log.1", os.O_RDONLY)
        except FileNotFoundError:
            pass
        else:
            os.close(backup_fd)

        handler = _AuditFileHandler(
            log_dir / "audit.log", maxBytes=5 * 1024 * 1024, backupCount=1, encoding="utf-8"
        )
    except (OSError, RuntimeError) as exc:
        # stdout carries the MCP protocol over stdio, so the notice goes to stderr.
        print(
            f"oci-cloud-mcp-server: file logging is off, the audit log could not be used ({exc}). "
            f"Set {_AUDIT_DIR_ENV} to a directory owned by this user.",
            file=sys.stderr,
        )
        # Without a handler, logging's last resort would print warnings and errors,
        # which carry OCI error text, to stderr.
        logger.addHandler(logging.NullHandler())
        return

    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logger.addHandler(handler)
