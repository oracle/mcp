"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import logging
import os
import stat
from pathlib import Path

import pytest
from oracle.oci_cloud_mcp_server import utils

AUDIT_LOG_DIR_ENV = "OCI_CLOUD_MCP_AUDIT_LOG_DIR"


posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and permission bits")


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
