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
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from oracle.oci_cloud_mcp_server import utils

AUDIT_LOG_DIR_ENV = "OCI_CLOUD_MCP_AUDIT_LOG_DIR"


posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and permission bits")
macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")


def _file_handlers(logger):
    return [handler for handler in logger.handlers if isinstance(handler, logging.FileHandler)]


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def audit_logger():
    # A detached logger, as server.py creates it: no parent handlers to fall back on.
    logger = logging.Logger("oci-cloud-audit-test", level="INFO")
    yield logger
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv(AUDIT_LOG_DIR_ENV, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def test_default_location_is_under_the_users_home(home, audit_logger):
    utils.initAuditLogger(audit_logger)
    audit_logger.info("hello")

    log_file = home / ".oci-cloud-mcp-server" / "audit.log"
    assert "hello" in log_file.read_text(encoding="utf-8")


@posix_only
def test_directory_and_file_are_owner_only(home, audit_logger):
    old_umask = os.umask(0)
    try:
        utils.initAuditLogger(audit_logger)
    finally:
        os.umask(old_umask)

    log_dir = home / ".oci-cloud-mcp-server"
    assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((log_dir / "audit.log").stat().st_mode) == 0o600


@posix_only
def test_rollover_keeps_the_new_file_owner_only(home, audit_logger):
    utils.initAuditLogger(audit_logger)
    old_umask = os.umask(0)
    try:
        audit_logger.handlers[0].doRollover()
    finally:
        os.umask(old_umask)

    log_dir = home / ".oci-cloud-mcp-server"
    assert (log_dir / "audit.log.1").exists()
    assert stat.S_IMODE((log_dir / "audit.log").stat().st_mode) == 0o600


def test_directory_can_be_set_by_environment(home, tmp_path, monkeypatch, audit_logger):
    directory = tmp_path / "elsewhere" / "logs"
    directory.parent.mkdir(mode=0o700)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    utils.initAuditLogger(audit_logger)
    audit_logger.info("hello")

    assert "hello" in (directory / "audit.log").read_text(encoding="utf-8")
    assert not (home / ".oci-cloud-mcp-server").exists()


def test_server_starts_without_a_file_log_when_the_directory_is_unusable(
    tmp_path, monkeypatch, audit_logger, capsys
):
    # A regular file where the directory should be: mkdir fails on every platform.
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(blocker))

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert AUDIT_LOG_DIR_ENV in captured.err


def test_server_starts_without_a_file_log_when_the_file_cannot_be_opened(
    home, monkeypatch, audit_logger, capsys
):
    def refuse(path, flags):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(utils, "_open_audit_file", refuse)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "Permission denied" in capsys.readouterr().err


def test_server_starts_without_a_file_log_when_there_is_no_home(monkeypatch, audit_logger, capsys):
    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.delenv(AUDIT_LOG_DIR_ENV, raising=False)
    monkeypatch.setattr(Path, "home", no_home)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "home directory" in capsys.readouterr().err


@posix_only
def test_existing_permissive_log_and_backup_are_restricted(home, audit_logger):
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir(mode=0o755)
    log_dir.chmod(0o755)
    for name in ("audit.log", "audit.log.1"):
        (log_dir / name).write_text("earlier run\n", encoding="utf-8")
        (log_dir / name).chmod(0o644)

    utils.initAuditLogger(audit_logger)

    assert _mode(log_dir / "audit.log") == 0o600
    assert _mode(log_dir / "audit.log.1") == 0o600

    audit_logger.info("hello")
    _file_handlers(audit_logger)[0].doRollover()

    assert "hello" in (log_dir / "audit.log.1").read_text(encoding="utf-8")
    assert _mode(log_dir / "audit.log") == 0o600
    assert _mode(log_dir / "audit.log.1") == 0o600


@posix_only
@pytest.mark.parametrize("mode", [0o770, 0o777, 0o1777])
def test_directory_writable_by_others_is_not_used(home, audit_logger, capsys, mode):
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir()
    log_dir.chmod(mode)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert not (log_dir / "audit.log").exists()
    assert "writable by no one else" in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("name", ["audit.log", "audit.log.1"])
def test_symlinked_log_is_not_followed(home, tmp_path_factory, audit_logger, capsys, name):
    target = tmp_path_factory.mktemp("target") / "other-file"
    target.write_text("unrelated\n", encoding="utf-8")
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir(mode=0o700)
    (log_dir / name).symlink_to(target)

    utils.initAuditLogger(audit_logger)
    audit_logger.error("secret detail")

    assert _file_handlers(audit_logger) == []
    assert target.read_text(encoding="utf-8") == "unrelated\n"
    assert "file logging is off" in capsys.readouterr().err


@posix_only
def test_hard_linked_log_is_not_used(home, audit_logger, capsys):
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir(mode=0o700)
    (log_dir / "audit.log").write_text("", encoding="utf-8")
    os.link(log_dir / "audit.log", home / "second-name")

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "regular file owned by the server user" in capsys.readouterr().err


def test_records_are_discarded_when_file_logging_is_off(tmp_path, monkeypatch, audit_logger, capsys):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(blocker))

    utils.initAuditLogger(audit_logger)
    capsys.readouterr()

    audit_logger.warning("circuit breaker: secret detail")
    audit_logger.error("Error invoking OCI API: secret detail")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_checks_are_skipped_where_posix_permissions_do_not_exist(home, monkeypatch, audit_logger):
    # Windows: no ownership or mode checks, the file is only opened.
    monkeypatch.setattr(utils, "_POSIX", False)
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir()
    log_dir.chmod(0o777)

    utils.initAuditLogger(audit_logger)
    audit_logger.info("hello")

    assert "hello" in (log_dir / "audit.log").read_text(encoding="utf-8")


# Parent path: every directory above the log directory must be one whose
# entries only root or the server user can replace.


@pytest.mark.parametrize("value", ["relative/logs", "/"])
def test_configured_directory_must_be_an_absolute_destination(monkeypatch, audit_logger, capsys, value):
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, value)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "absolute directory path" in capsys.readouterr().err


def test_missing_parent_is_not_created(home, tmp_path, monkeypatch, audit_logger, capsys):
    directory = tmp_path / "missing" / "logs"
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert not directory.parent.exists()
    assert "file logging is off" in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("unsafe", ["parent", "grandparent"])
def test_parent_writable_by_others_is_not_used(tmp_path, monkeypatch, audit_logger, capsys, unsafe):
    grandparent = tmp_path / "grandparent"
    parent = grandparent / "parent"
    parent.mkdir(mode=0o700, parents=True)
    grandparent.chmod(0o700)
    {"parent": parent, "grandparent": grandparent}[unsafe].chmod(0o770)
    directory = parent / "logs"
    directory.mkdir(mode=0o700)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert not (directory / "audit.log").exists()
    assert "not controlled by root or the server user" in capsys.readouterr().err


@posix_only
def test_sticky_parent_is_accepted(tmp_path, monkeypatch, audit_logger):
    # Like /tmp: others may create entries, not replace the server user's.
    parent = tmp_path / "shared"
    parent.mkdir()
    parent.chmod(0o1777)
    directory = parent / "logs"
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    utils.initAuditLogger(audit_logger)
    audit_logger.info("hello")

    assert _mode(directory) == 0o700
    assert "hello" in (directory / "audit.log").read_text(encoding="utf-8")


@posix_only
def test_symlink_in_place_of_the_directory_is_not_followed(tmp_path, monkeypatch, audit_logger, capsys):
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    directory = tmp_path / "logs"
    directory.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert list(target.iterdir()) == []
    assert "writable by no one else" in capsys.readouterr().err


@posix_only
def test_symlinked_parent_replaced_after_startup_does_not_move_the_log(tmp_path, monkeypatch, audit_logger):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for parent in (first, second):
        (parent / "logs").mkdir(mode=0o700, parents=True)
        parent.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(first, target_is_directory=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(link / "logs"))

    utils.initAuditLogger(audit_logger)
    audit_logger.info("before")

    # The configured path now leads somewhere else.
    link.unlink()
    link.symlink_to(second, target_is_directory=True)

    handler = _file_handlers(audit_logger)[0]
    handler.doRollover()
    audit_logger.info("after")
    handler.close()
    audit_logger.info("after reopen")

    assert "before" in (first / "logs" / "audit.log.1").read_text(encoding="utf-8")
    assert "after reopen" in (first / "logs" / "audit.log").read_text(encoding="utf-8")
    assert list((second / "logs").iterdir()) == []


@posix_only
def test_parent_made_unsafe_after_startup_cannot_redirect_a_checked_path(tmp_path, monkeypatch, audit_logger):
    # The handler keeps the resolved path it checked, not the configured one.
    parent = tmp_path / "parent"
    (parent / "logs").mkdir(mode=0o700, parents=True)
    parent.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(parent, target_is_directory=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(link / "logs"))

    utils.initAuditLogger(audit_logger)

    handler = _file_handlers(audit_logger)[0]
    assert Path(handler.baseFilename) == (parent / "logs" / "audit.log").resolve()
    assert "link" not in Path(handler.baseFilename).parts


# Runtime failures: one notice, no record contents, later records discarded.


def test_rollover_failure_stops_the_log_with_one_notice(home, audit_logger, capsys):
    utils.initAuditLogger(audit_logger)
    handler = _file_handlers(audit_logger)[0]
    handler.maxBytes = 1

    def fail():
        raise PermissionError(errno.EACCES, "Permission denied", handler.baseFilename)

    handler.doRollover = fail

    audit_logger.error("first secret detail")
    audit_logger.error("second secret detail")
    audit_logger.warning("third secret detail")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("file logging stopped") == 1
    assert len(captured.err.strip().splitlines()) == 1
    assert "Permission denied" in captured.err
    assert "secret detail" not in captured.err
    assert handler.stream is None


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory permissions")
def test_read_only_directory_during_rollover_keeps_records_off_stderr(home, audit_logger, capsys):
    utils.initAuditLogger(audit_logger)
    handler = _file_handlers(audit_logger)[0]
    audit_logger.info("written")
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.chmod(0o500)
    handler.maxBytes = 1
    try:
        audit_logger.error("first secret detail")
        audit_logger.error("second secret detail")
    finally:
        log_dir.chmod(0o700)

    captured = capsys.readouterr()
    assert captured.err.count("file logging stopped") == 1
    assert "secret detail" not in captured.err
    assert captured.out == ""


def test_write_failure_stops_the_log_with_one_notice(home, audit_logger, capsys):
    utils.initAuditLogger(audit_logger)
    handler = _file_handlers(audit_logger)[0]

    class FullDisk:
        def write(self, text):
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            pass

        def seek(self, offset, whence=0):
            return 0

        def tell(self):
            return 0

        def close(self):
            raise OSError(errno.EIO, "Input/output error")

    handler.stream.close()
    handler.stream = FullDisk()

    audit_logger.error("first secret detail")
    audit_logger.error("second secret detail")

    captured = capsys.readouterr()
    assert captured.err.count("file logging stopped") == 1
    assert "No space left on device" in captured.err
    assert "secret detail" not in captured.err


def test_record_that_cannot_be_formatted_is_reported_once_without_its_contents(home, audit_logger, capsys):
    utils.initAuditLogger(audit_logger)

    audit_logger.error("secret detail %s %s", "only-one-argument")
    audit_logger.error("secret detail %s %s", "only-one-argument")
    audit_logger.info("still logging")

    captured = capsys.readouterr()
    assert captured.err.count("could not be written") == 1
    assert "secret detail" not in captured.err
    assert "only-one-argument" not in captured.err
    log_file = home / ".oci-cloud-mcp-server" / "audit.log"
    assert "still logging" in log_file.read_text(encoding="utf-8")


# macOS ACLs: an ACL can grant access that the mode bits do not show.

_ALLOW = 1
_DENY = 2


def _fake_libc(monkeypatch, entries):
    """A libc whose ACL for every path holds the given entry tags."""
    remaining = []

    def get_fd(fd, acl_type):
        remaining[:] = entries
        if not entries:
            ctypes.set_errno(errno.ENOENT)
            return None
        return 1

    def get_entry(acl, entry_id, entry):
        if not remaining:
            ctypes.set_errno(errno.EINVAL)
            return -1
        return 0

    def get_tag_type(entry, tag):
        tag._obj.value = remaining.pop(0)
        return 0

    libc = Mock()
    libc.acl_get_fd_np.side_effect = get_fd
    libc.acl_get_entry.side_effect = get_entry
    libc.acl_get_tag_type.side_effect = get_tag_type
    monkeypatch.setattr(utils, "_ON_MACOS", True)
    monkeypatch.setattr(utils.ctypes, "CDLL", lambda *args, **kwargs: libc)
    return libc


@posix_only
@pytest.mark.parametrize("entries", [[], [_DENY], [_DENY, _DENY]])
def test_paths_without_an_access_granting_acl_are_accepted(home, monkeypatch, audit_logger, entries):
    libc = _fake_libc(monkeypatch, entries)

    utils.initAuditLogger(audit_logger)
    audit_logger.info("hello")

    assert "hello" in (home / ".oci-cloud-mcp-server" / "audit.log").read_text(encoding="utf-8")
    assert libc.acl_get_fd_np.called


@posix_only
@pytest.mark.parametrize("entries", [[_ALLOW], [_DENY, _ALLOW]])
def test_access_granting_acl_turns_file_logging_off(home, monkeypatch, audit_logger, capsys, entries):
    libc = _fake_libc(monkeypatch, entries)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "ACL that grants access" in capsys.readouterr().err
    assert libc.acl_free.called


@posix_only
@pytest.mark.parametrize("failed_call", ["acl_get_fd_np", "acl_get_entry", "acl_get_tag_type"])
def test_acl_that_cannot_be_read_turns_file_logging_off(home, monkeypatch, audit_logger, capsys, failed_call):
    def fail(*args):
        ctypes.set_errno(errno.EIO)
        return None if failed_call == "acl_get_fd_np" else -1

    libc = _fake_libc(monkeypatch, [_DENY])
    getattr(libc, failed_call).side_effect = fail

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "audit path ACL" in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("entry", ["active", "backup"])
def test_access_granting_acl_on_a_log_file_turns_file_logging_off(
    home, monkeypatch, audit_logger, capsys, entry
):
    log_dir = home / ".oci-cloud-mcp-server"
    log_dir.mkdir(mode=0o700)
    name = {"active": "audit.log", "backup": "audit.log.1"}[entry]
    (log_dir / name).write_text("earlier run\n", encoding="utf-8")

    def only_files(fd, acl_type):
        # Directories carry no ACL; regular files carry one that grants access.
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return 1
        ctypes.set_errno(errno.ENOENT)
        return None

    libc = _fake_libc(monkeypatch, [_ALLOW])
    libc.acl_get_fd_np.side_effect = only_files
    libc.acl_get_entry.side_effect = lambda *args: 0
    libc.acl_get_tag_type.side_effect = lambda entry, tag: setattr(tag._obj, "value", _ALLOW) or 0

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert (log_dir / name).read_text(encoding="utf-8") == "earlier run\n"
    assert "ACL that grants access" in capsys.readouterr().err


@macos_only
@pytest.mark.parametrize("entry", ["parent", "directory", "active", "backup"])
def test_inherited_macos_acl_turns_file_logging_off(tmp_path, monkeypatch, audit_logger, capsys, entry):
    parent = tmp_path / "parent"
    log_dir = parent / "logs"
    targets = {
        "parent": parent,
        "directory": log_dir,
        "active": log_dir / "audit.log",
        "backup": log_dir / "audit.log.1",
    }
    target = targets[entry]
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(log_dir))
    subprocess.run(
        [
            "/bin/chmod",
            "+a",
            "everyone allow read,execute,file_inherit,directory_inherit",
            str(target.parent),
        ],
        check=True,
    )
    try:
        if entry in ("parent", "directory"):
            target.mkdir(mode=0o700)
        else:
            target.touch(mode=0o600)
    finally:
        subprocess.run(["/bin/chmod", "-N", str(target.parent)], check=True)

    utils.initAuditLogger(audit_logger)

    assert _file_handlers(audit_logger) == []
    assert "ACL" in capsys.readouterr().err


@macos_only
def test_deny_only_macos_acl_is_accepted(tmp_path, monkeypatch, audit_logger):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(parent / "logs"))
    subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(parent)], check=True)
    try:
        utils.initAuditLogger(audit_logger)
        audit_logger.info("hello")
        assert "hello" in (parent / "logs" / "audit.log").read_text(encoding="utf-8")
    finally:
        subprocess.run(["/bin/chmod", "-N", str(parent)], check=True)
