"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import ctypes
import errno
import logging
import os
import stat
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_AUDIT_DIR_ENV = "OCI_CLOUD_MCP_AUDIT_LOG_DIR"
_AUDIT_DIR_NAME = ".oci-cloud-mcp-server"
_NOTICE_PREFIX = "oci-cloud-mcp-server:"
# Ownership and permission bits are checked where they exist; Windows only opens the file.
_POSIX = os.name == "posix"

# macOS sys/acl.h uses extended ACLs independently of the POSIX mode bits.
_ACL_TYPE_EXTENDED = 0x100
_ACL_FIRST_ENTRY = 0
_ACL_NEXT_ENTRY = -1
_ACL_EXTENDED_DENY = 2
_ON_MACOS = sys.platform == "darwin"


def _notice(message: str) -> None:
    # stdout carries the MCP protocol over stdio, so notices go to stderr.
    print(f"{_NOTICE_PREFIX} {message}", file=sys.stderr)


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
        raise OSError(error, "Unable to inspect audit path ACL", str(path))

    try:
        entry = pointer()
        tag = ctypes.c_uint()
        entry_id = _ACL_FIRST_ENTRY
        while libc.acl_get_entry(acl, entry_id, ctypes.byref(entry)) == 0:
            if libc.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                raise OSError(ctypes.get_errno(), "Unable to read audit path ACL entry", str(path))
            if tag.value != _ACL_EXTENDED_DENY:
                raise PermissionError(f"Audit path must not have an ACL that grants access: {path}")
            entry_id = _ACL_NEXT_ENTRY
        # macOS reports EINVAL when no entries remain in a valid ACL.
        if ctypes.get_errno() != errno.EINVAL:
            raise OSError(ctypes.get_errno(), "Unable to enumerate audit path ACL", str(path))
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


def _open_audit_file(path, flags):
    if not _POSIX:
        return os.open(path, flags, 0o600)

    # The mode applies only at creation, so an existing file is checked and tightened below.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_nlink != 1:
            raise PermissionError(f"Audit log must be a regular file owned by the server user: {path}")
        _check_macos_acl(fd, path)
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _audit_log_directory() -> Path:
    """Return the log directory under a parent path that no other user can change.

    The handler reopens and rotates the log by path for as long as the server
    runs, so the path is resolved once and every directory above the log
    directory must be one whose entries only root or the server user can
    replace. A later change to a symlink in the configured path has no effect.
    """
    override = os.getenv(_AUDIT_DIR_ENV)
    directory = Path(override).expanduser() if override else Path.home() / _AUDIT_DIR_NAME
    if not directory.is_absolute() or directory.name in {"", ".."}:
        raise ValueError(f"{_AUDIT_DIR_ENV} must name an absolute directory path")

    parent = directory.parent.resolve(strict=True)
    if _POSIX:
        for ancestor in reversed((parent, *parent.parents)):
            metadata = ancestor.lstat()
            mode = metadata.st_mode
            # A sticky directory lets others create entries, not replace those
            # owned by root or the server user.
            if (
                not stat.S_ISDIR(mode)
                or metadata.st_uid not in {0, os.geteuid()}
                or (mode & 0o022 and not mode & stat.S_ISVTX)
            ):
                raise PermissionError(
                    f"Audit log parent path is not controlled by root or the server user: {ancestor}"
                )
            _check_directory_acl(ancestor)
    return parent / directory.name


def _check_audit_directory(log_dir: Path) -> None:
    if not _POSIX:
        return
    # lstat: a symlink in place of the directory is refused, not followed.
    metadata = log_dir.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022:
        raise PermissionError(
            f"Audit log directory must be owned by the server user and writable by no one else: {log_dir}"
        )
    _check_directory_acl(log_dir)


class _AuditFileHandler(RotatingFileHandler):
    """Rotating file log that stops, with one notice, when the file can no longer be used."""

    _stopped = False
    _reported_record_error = False

    def _open(self):
        # RotatingFileHandler uses this at startup and after each rollover.
        return open(
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
            opener=_open_audit_file,
        )

    def emit(self, record: logging.LogRecord) -> None:
        if self._stopped:
            return
        super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:
        # The default handler prints the failed record, which can carry OCI error
        # text, to stderr on every failure. Report the cause once, without the record.
        error = sys.exc_info()[1]
        if isinstance(error, OSError):
            self._stopped = True
            try:
                if self.stream is not None:
                    self.stream.close()
            except OSError:
                pass
            self.stream = None
            _notice(
                f"file logging stopped, the audit log could not be written ({error.strerror or type(error).__name__}). "
                "Later log records are discarded."
            )
        elif not self._reported_record_error:
            self._reported_record_error = True
            _notice(f"a log record could not be written ({type(error).__name__}) and was discarded.")


def initAuditLogger(logger):
    """Log to audit.log in a directory that belongs to the user running the server.

    The server still starts when the log cannot be used: the reason goes to
    stderr once and the logger's records are discarded.
    """
    try:
        log_dir = _audit_log_directory()
        log_dir.mkdir(mode=0o700, exist_ok=True)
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
    except (OSError, RuntimeError, ValueError) as exc:
        _notice(
            f"file logging is off, the audit log could not be used ({exc}). "
            f"Set {_AUDIT_DIR_ENV} to a directory owned by this user."
        )
        # Without a handler, logging's last resort would print warnings and errors,
        # which carry OCI error text, to stderr.
        logger.addHandler(logging.NullHandler())
        return

    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logger.addHandler(handler)
