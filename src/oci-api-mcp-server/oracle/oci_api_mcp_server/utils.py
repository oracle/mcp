"""
Copyright (c) 2025, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import ctypes
import errno
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import stat
import sys


# macOS sys/acl.h uses extended ACLs independently of the POSIX mode bits.
_ACL_TYPE_EXTENDED = 0x100
_ACL_FIRST_ENTRY = 0
_ACL_NEXT_ENTRY = -1
_ACL_EXTENDED_DENY = 2
_ON_MACOS = sys.platform == "darwin"
_AUDIT_DIR_ENV = "OCI_API_MCP_AUDIT_LOG_DIR"


def _check_macos_acl(fd: int, path: str | Path) -> None:
    if not _ON_MACOS:
        return

    libc = ctypes.CDLL(None, use_errno=True)
    pointer = ctypes.c_void_p
    libc.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_uint)
    libc.acl_get_fd_np.restype = pointer
    libc.acl_get_entry.argtypes = (pointer, ctypes.c_int, ctypes.POINTER(pointer))
    libc.acl_get_tag_type.argtypes = (pointer, ctypes.POINTER(ctypes.c_uint))
    libc.acl_free.argtypes = (pointer,)

    acl = libc.acl_get_fd_np(fd, _ACL_TYPE_EXTENDED)
    if acl is None:
        error = ctypes.get_errno()
        if error == errno.ENOENT:  # No ACL is attached to the file.
            return
        raise OSError(error, "Unable to inspect audit path ACL", path)

    try:
        entry = pointer()
        tag = ctypes.c_uint()
        entry_id = _ACL_FIRST_ENTRY
        while libc.acl_get_entry(acl, entry_id, ctypes.byref(entry)) == 0:
            if libc.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                raise OSError(ctypes.get_errno(), "Unable to read audit path ACL entry", path)
            if tag.value != _ACL_EXTENDED_DENY:
                raise PermissionError(f"Audit path must not have an ACL that grants access: {path}")
            entry_id = _ACL_NEXT_ENTRY
        # macOS reports EINVAL when no entries remain in a valid ACL.
        if ctypes.get_errno() != errno.EINVAL:
            raise OSError(ctypes.get_errno(), "Unable to enumerate audit path ACL", path)
    finally:
        libc.acl_free(acl)


def _check_directory_acl(path: Path) -> None:
    if not _ON_MACOS:
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _check_macos_acl(fd, path)
    finally:
        os.close(fd)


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
        _check_macos_acl(fd, path)
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


class _AuditFileHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        if getattr(record, "audit_write_required", False):
            raise RuntimeError("Unable to write the pre-execution OCI audit record") from None
        super().handleError(record)

    def _open(self):
        # RotatingFileHandler uses this for both startup and reopening after rollover.
        return open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_open_audit_file,
        )


def _audit_log_directory() -> Path:
    override = os.getenv(_AUDIT_DIR_ENV)
    if override is None:
        home = Path.home().resolve()
        metadata = home.stat()
        if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022:
            raise PermissionError(f"Audit log requires an owner-controlled home directory: {home}")
        _check_directory_acl(home)
        return home / ".oci-api-mcp-server"

    directory = Path(override)
    if not directory.is_absolute() or directory.name in {"", ".."}:
        raise ValueError(f"{_AUDIT_DIR_ENV} must name an absolute directory path")

    # Resolve parent aliases once and use the checked path for every rollover.
    parent = directory.parent.resolve(strict=True)
    for ancestor in reversed((parent, *parent.parents)):
        metadata = ancestor.lstat()
        mode = metadata.st_mode
        # Sticky directories permit writes without allowing other users to
        # replace entries owned by the server account or root.
        if (
            not stat.S_ISDIR(mode)
            or metadata.st_uid not in {0, os.geteuid()}
            or (mode & 0o022 and not mode & stat.S_ISVTX)
        ):
            raise PermissionError(f"Audit log parent path is not controlled by root or the server: {ancestor}")
        _check_directory_acl(ancestor)
    return parent / directory.name


def initAuditLogger(logger):
    if sys.platform not in ("linux", "darwin"):
        raise RuntimeError("OCI API MCP audit logging requires Linux or macOS")

    log_dir = _audit_log_directory()
    log_dir.mkdir(mode=0o700, exist_ok=True)
    metadata = log_dir.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise PermissionError(f"Audit log directory must be owned by the server user with mode 0700: {log_dir}")
    _check_directory_acl(log_dir)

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
