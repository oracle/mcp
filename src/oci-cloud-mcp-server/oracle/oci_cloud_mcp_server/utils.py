"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_AUDIT_DIR_ENV = "OCI_CLOUD_MCP_AUDIT_LOG_DIR"
_AUDIT_DIR_NAME = ".oci-cloud-mcp-server"


def _open_owner_only(path, flags):
    # Applies when the file is created; an existing file keeps its permissions.
    return os.open(path, flags, 0o600)


class _AuditFileHandler(RotatingFileHandler):
    def _open(self):
        # RotatingFileHandler uses this at startup and after each rollover.
        return open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_open_owner_only,
        )


def _audit_log_directory() -> Path:
    override = os.getenv(_AUDIT_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / _AUDIT_DIR_NAME


def initAuditLogger(logger):
    """Log to audit.log in a directory that belongs to the user running the server.

    The server still starts when the file cannot be opened: the reason goes to
    stderr and nothing is written to a file.
    """
    try:
        log_dir = _audit_log_directory()
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        handler = _AuditFileHandler(
            log_dir / "audit.log", maxBytes=5 * 1024 * 1024, backupCount=1, encoding="utf-8"
        )
    except (OSError, RuntimeError) as exc:
        # stdout carries the MCP protocol over stdio, so the notice goes to stderr.
        print(
            f"oci-cloud-mcp-server: file logging is off, the audit log could not be opened ({exc}). "
            f"Set {_AUDIT_DIR_ENV} to a directory this user can write to.",
            file=sys.stderr,
        )
        return

    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logger.addHandler(handler)
