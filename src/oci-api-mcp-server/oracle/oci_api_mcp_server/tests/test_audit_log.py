"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import io
import logging
import os
import stat
import subprocess

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
import oracle.oci_api_mcp_server.server as server
from oracle.oci_api_mcp_server.utils import initAuditLogger

SECRET_MARKER = "synthetic-audit-secret"


@pytest.fixture
def audit_records(monkeypatch):
    records = io.StringIO()
    handler = logging.StreamHandler(records)
    monkeypatch.setattr(server.logger, "handlers", [handler])
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "outcome", "executed"),
    [
        ("compute instance list --display-name {secret}", "success", True),
        ("compute instance list '{secret}\nforged audit record'", "success", True),
        ("compute instance terminate --instance-id={secret}", "denied", False),
        ("compute instance list --query '{secret}", "invalid_command", False),
        ("--{secret} compute instance list", "denied", False),
    ],
)
async def test_run_audits_outcome_without_request_data(
    monkeypatch, audit_records, command, outcome, executed
):
    monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
    monkeypatch.setenv("OCI_CONFIG_PROFILE", f"{SECRET_MARKER}-profile")
    command = command.format(secret=SECRET_MARKER)

    def run_cli(argv, **kwargs):
        assert executed
        assert SECRET_MARKER in argv[-1]
        assert "action=run_oci_command outcome=accepted" in audit_records.getvalue()
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(server.subprocess, "run", run_cli)
    async with Client(server.mcp) as client:
        result = await client.call_tool("run_oci_command", {"command": command})

    assert ("returncode" in result.data) is executed
    audit_log = audit_records.getvalue()
    assert SECRET_MARKER not in audit_log
    assert "forged audit record" not in audit_log
    assert f"action=run_oci_command outcome={outcome}" in audit_log
    assert ("action=run_oci_command outcome=accepted" in audit_log) is executed


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_path", [True, False])
async def test_help_audits_outcome_without_command_or_cli_error(
    monkeypatch, audit_records, valid_path
):
    def fail_cli(argv, **kwargs):
        assert valid_path
        raise subprocess.CalledProcessError(2, argv, stderr=SECRET_MARKER)

    monkeypatch.setattr(server.subprocess, "run", fail_cli)
    async with Client(server.mcp) as client:
        if valid_path:
            result = await client.call_tool(
                "get_oci_command_help", {"command": f"compute {SECRET_MARKER}"}
            )
            assert SECRET_MARKER in result.structured_content["result"]
        else:
            with pytest.raises(ToolError, match="command paths only"):
                await client.call_tool(
                    "get_oci_command_help", {"command": f"compute --query '{SECRET_MARKER}"}
                )

    audit_log = audit_records.getvalue()
    assert SECRET_MARKER not in audit_log
    outcome = "cli_error" if valid_path else "invalid_command"
    assert f"action=get_oci_command_help outcome={outcome}" in audit_log


@pytest.fixture
def audit_destination(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path / ".oci-api-mcp-server" / "audit.log"


@pytest.fixture
def audit_logger():
    logger = logging.Logger("audit-test", level=logging.INFO)
    yield logger
    for handler in logger.handlers:
        handler.close()


def test_audit_log_permissions_on_creation_and_rotation(audit_destination, audit_logger):
    previous_umask = os.umask(0)
    try:
        initAuditLogger(audit_logger)
        assert stat.S_IMODE(audit_destination.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(audit_destination.stat().st_mode) == 0o600

        audit_logger.info("first event")
        audit_logger.handlers[0].maxBytes = audit_destination.stat().st_size + 1
        audit_logger.info("second event")
    finally:
        os.umask(previous_umask)

    rotated_log = audit_destination.with_suffix(".log.1")
    assert "first event" in rotated_log.read_text()
    assert "second event" in audit_destination.read_text()
    assert stat.S_IMODE(rotated_log.stat().st_mode) == 0o600
    assert stat.S_IMODE(audit_destination.stat().st_mode) == 0o600


def test_audit_log_restricts_existing_regular_files(audit_destination, audit_logger):
    audit_destination.parent.mkdir(mode=0o700)
    rotated_log = audit_destination.with_suffix(".log.1")
    for path in (audit_destination, rotated_log):
        path.write_text("previous audit event\n")
        path.chmod(0o644)

    initAuditLogger(audit_logger)
    audit_logger.info("current audit event")

    assert stat.S_IMODE(audit_destination.stat().st_mode) == 0o600
    assert stat.S_IMODE(rotated_log.stat().st_mode) == 0o600
    assert "previous audit event" in audit_destination.read_text()
    assert "current audit event" in audit_destination.read_text()
    assert rotated_log.read_text() == "previous audit event\n"


@pytest.mark.parametrize("entry", ["directory", "active", "backup"])
def test_audit_log_rejects_symlinks(audit_destination, audit_logger, tmp_path, entry):
    unrelated_file = tmp_path / "unrelated"
    unrelated_file.write_text("unrelated contents")
    unrelated_file.chmod(0o644)
    if entry == "directory":
        audit_destination.parent.symlink_to(tmp_path, target_is_directory=True)
    else:
        audit_destination.parent.mkdir(mode=0o700)
        log = audit_destination if entry == "active" else audit_destination.with_suffix(".log.1")
        log.symlink_to(unrelated_file)

    with pytest.raises(OSError):
        initAuditLogger(audit_logger)

    assert unrelated_file.read_text() == "unrelated contents"
    assert stat.S_IMODE(unrelated_file.stat().st_mode) == 0o644


@pytest.mark.parametrize("insecure_home", [True, False])
def test_audit_log_requires_private_destination(audit_destination, audit_logger, insecure_home):
    audit_destination.parent.mkdir(mode=0o700)
    if insecure_home:
        audit_destination.parent.parent.chmod(0o770)
    else:
        audit_destination.parent.chmod(0o755)

    with pytest.raises(PermissionError):
        initAuditLogger(audit_logger)

    assert not audit_destination.exists()


def test_audit_log_rejects_hard_links(audit_destination, audit_logger, tmp_path):
    unrelated_file = tmp_path / "unrelated"
    unrelated_file.write_text("unrelated contents")
    unrelated_file.chmod(0o644)
    audit_destination.parent.mkdir(mode=0o700)
    audit_destination.hardlink_to(unrelated_file)

    with pytest.raises(PermissionError):
        initAuditLogger(audit_logger)

    assert unrelated_file.read_text() == "unrelated contents"
    assert stat.S_IMODE(unrelated_file.stat().st_mode) == 0o644
