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


@pytest.fixture
def audit_logger():
    logger = logging.getLogger("oci-cloud-audit-test")
    logger.setLevel(logging.INFO)
    logger.propagate = False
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_directory_and_file_are_owner_only(home, audit_logger):
    old_umask = os.umask(0)
    try:
        utils.initAuditLogger(audit_logger)
    finally:
        os.umask(old_umask)

    log_dir = home / ".oci-cloud-mcp-server"
    assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((log_dir / "audit.log").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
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

    assert audit_logger.handlers == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert AUDIT_LOG_DIR_ENV in captured.err


def test_server_starts_without_a_file_log_when_the_file_cannot_be_opened(
    home, monkeypatch, audit_logger, capsys
):
    def refuse(path, flags):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(utils, "_open_owner_only", refuse)

    utils.initAuditLogger(audit_logger)

    assert audit_logger.handlers == []
    assert "Permission denied" in capsys.readouterr().err


def test_server_starts_without_a_file_log_when_there_is_no_home(monkeypatch, audit_logger, capsys):
    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.delenv(AUDIT_LOG_DIR_ENV, raising=False)
    monkeypatch.setattr(Path, "home", no_home)

    utils.initAuditLogger(audit_logger)

    assert audit_logger.handlers == []
    assert "home directory" in capsys.readouterr().err
