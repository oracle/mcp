"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import ctypes
import errno
import io
import logging
import os
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
import oracle.oci_api_mcp_server.server as server
import oracle.oci_api_mcp_server.utils as audit_utils
from oracle.oci_api_mcp_server.utils import initAuditLogger

SECRET_MARKER = "synthetic-audit-secret"
AUDIT_LOG_DIR_ENV = "OCI_API_MCP_AUDIT_LOG_DIR"


@pytest.fixture(autouse=True)
def clear_audit_directory_override(monkeypatch):
    monkeypatch.delenv(AUDIT_LOG_DIR_ENV, raising=False)


@pytest.fixture
def audit_records(monkeypatch):
    records = io.StringIO()
    handler = logging.StreamHandler(records)
    monkeypatch.setattr(server.logger, "handlers", [handler])
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "outcome", "executed", "command_path"),
    [
        ("compute instance list --display-name {secret}", "success", True, "compute instance list"),
        ("compute instance list '{secret}\nforged audit record'", "success", True, "compute instance list"),
        ("compute instance terminate --instance-id={secret}", "denied", False, "compute instance terminate"),
        ("compute instance list --query '{secret}", "invalid_command", False, "unknown"),
        ("compute instance list --help '{secret}\x00'", "invalid_command", False, "unknown"),
        ("--{secret} compute instance list", "denied", False, "unknown"),
        ("--query compute network vcn list --display-name {secret}", "success", True, "network vcn list"),
        (
            "compute --opc-request-id={secret} instance list --query={secret}",
            "success",
            True,
            "compute instance list",
        ),
        ("compute {secret} instance list --display-name {secret}", "success", True, "compute"),
        ("'{secret} compute instance list' --display-name {secret}", "success", True, "unknown"),
        ("compute --{secret} instance list --display-name {secret}", "success", True, "compute"),
        ("os object get --bucket-name bucket --name {secret} --file -", "success", True, "os object get"),
        (
            "os object get --bucket-name bucket --name object --file {secret}",
            "invalid_command",
            False,
            "os object get",
        ),
    ],
)
async def test_run_audits_outcome_without_request_data(
    monkeypatch, audit_records, command, outcome, executed, command_path
):
    monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
    monkeypatch.setenv("OCI_CONFIG_PROFILE", f"{SECRET_MARKER}-profile")
    command = command.format(secret=SECRET_MARKER)

    def run_cli(argv, env, **kwargs):
        assert executed
        assert any(SECRET_MARKER in arg for arg in argv)
        assert "action=run_oci_command outcome=accepted" in audit_records.getvalue()
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(server.subprocess, "run", run_cli)
    monkeypatch.setattr(server, "_run_object_download", run_cli)
    async with Client(server.mcp) as client:
        result = await client.call_tool("run_oci_command", {"command": command})

    assert ("returncode" in result.data) is executed
    audit_log = audit_records.getvalue()
    assert SECRET_MARKER not in audit_log
    assert "forged audit record" not in audit_log
    assert f"action=run_oci_command outcome={outcome} command_path={command_path!r}" in audit_log
    assert ("action=run_oci_command outcome=accepted" in audit_log) is executed


@pytest.mark.asyncio
async def test_failed_download_audits_exit_code_without_output(monkeypatch, audit_records):
    monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
    download = Mock(return_value=subprocess.CompletedProcess([], 7, "partial text", SECRET_MARKER))
    monkeypatch.setattr(server, "_run_object_download", download)
    command = "os object get --bucket-name bucket --name object --file -"

    async with Client(server.mcp) as client:
        result = (await client.call_tool("run_oci_command", {"command": command})).data

    assert result["returncode"] == 7
    assert result["error"] == SECRET_MARKER
    audit_log = audit_records.getvalue()
    assert "action=run_oci_command outcome=accepted command_path='os object get'" in audit_log
    assert "action=run_oci_command outcome=cli_error command_path='os object get' returncode=7" in audit_log
    assert SECRET_MARKER not in audit_log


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
    command_path = "compute" if valid_path else "unknown"
    assert f"action=get_oci_command_help outcome={outcome} command_path={command_path!r}" in audit_log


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


@pytest.fixture
def server_audit_handler(audit_destination, monkeypatch):
    monkeypatch.setattr(server.logger, "handlers", [])
    monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
    initAuditLogger(server.logger)
    handler = server.logger.handlers[0]
    yield handler
    handler.close()


_CLI_CALLS = [
    (server.run_oci_command, ("compute instance list",)),
    (server.run_oci_command, ("os object get --bucket-name bucket --name object --file -",)),
    (server.get_oci_command_help, ("compute instance list",)),
    (server.get_oci_commands, ()),
]


@pytest.mark.parametrize(("invoke", "args"), _CLI_CALLS)
def test_failed_pre_execution_audit_write_blocks_cli(
    audit_destination, server_audit_handler, monkeypatch, invoke, args
):
    server.logger.info("previous event")
    server_audit_handler.maxBytes = audit_destination.stat().st_size + 1
    monkeypatch.setattr(server_audit_handler, "_open", Mock(side_effect=PermissionError("cannot reopen")))
    launch = Mock(return_value=subprocess.CompletedProcess([], 0, "{}", ""))
    spawn = Mock()
    monkeypatch.setattr(server.subprocess, "run", launch)
    monkeypatch.setattr(server.subprocess, "Popen", spawn)

    with pytest.raises(RuntimeError, match="Unable to write the pre-execution OCI audit record"):
        invoke(*args)

    launch.assert_not_called()
    spawn.assert_not_called()


@pytest.mark.parametrize(("invoke", "args"), _CLI_CALLS)
def test_cli_launch_failure_audits_fixed_error(monkeypatch, audit_records, invoke, args):
    monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
    monkeypatch.setattr(server.subprocess, "run", Mock(side_effect=OSError(SECRET_MARKER)))
    monkeypatch.setattr(server.subprocess, "Popen", Mock(side_effect=OSError(SECRET_MARKER)))

    with pytest.raises(OSError, match="Unable to launch the OCI CLI") as error:
        invoke(*args)

    records = audit_records.getvalue()
    assert f"action={invoke.__name__} outcome=accepted" in records
    assert f"action={invoke.__name__} outcome=launch_error" in records
    assert SECRET_MARKER not in records
    assert SECRET_MARKER not in str(error.value)


def test_failed_completion_audit_preserves_cli_result(
    audit_destination, server_audit_handler, monkeypatch
):
    def launch(argv, **kwargs):
        server_audit_handler.maxBytes = audit_destination.stat().st_size + 1
        monkeypatch.setattr(server_audit_handler, "_open", Mock(side_effect=OSError("cannot reopen")))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(server.subprocess, "run", launch)
    assert server.run_oci_command("compute instance list")["returncode"] == 0


def test_windows_audit_startup_reports_unsupported_platform(
    audit_destination, audit_logger, monkeypatch
):
    monkeypatch.setattr(audit_utils, "sys", SimpleNamespace(platform="win32"))

    with pytest.raises(RuntimeError, match="requires Linux or macOS"):
        initAuditLogger(audit_logger)

    assert not audit_destination.exists()
    assert not audit_logger.handlers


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


def test_configured_audit_directory_keeps_private_modes(audit_destination, audit_logger, monkeypatch):
    directory = audit_destination.parent.parent / "configured"
    active = directory / "audit.log"
    backup = directory / "audit.log.1"
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    initAuditLogger(audit_logger)
    audit_logger.info("first event")
    audit_logger.handlers[0].doRollover()
    audit_logger.info("second event")

    assert not audit_destination.exists()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(active.stat().st_mode) == stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert "first event" in backup.read_text()
    assert "second event" in active.read_text()


@pytest.mark.parametrize("value", ["", "relative/logs", "/"])
def test_configured_audit_directory_requires_absolute_destination(
    audit_destination, audit_logger, monkeypatch, value
):
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, value)

    with pytest.raises(ValueError, match=AUDIT_LOG_DIR_ENV):
        initAuditLogger(audit_logger)

    assert not audit_destination.exists()


@pytest.mark.parametrize("unsafe_path", ["leaf-mode", "ancestor-mode", "leaf-symlink"])
def test_configured_audit_directory_rejects_unsafe_paths(
    audit_destination, audit_logger, monkeypatch, unsafe_path
):
    home = audit_destination.parent.parent
    parent = home / "parent"
    parent.mkdir(mode=0o700)
    directory = parent / "logs"
    if unsafe_path == "leaf-mode":
        directory.mkdir(mode=0o755)
    elif unsafe_path == "ancestor-mode":
        parent.chmod(0o770)
        directory.mkdir(mode=0o700)
    else:
        directory.symlink_to(home, target_is_directory=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    with pytest.raises(PermissionError):
        initAuditLogger(audit_logger)

    assert not (directory / "audit.log").exists()
    assert not audit_destination.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_configured_audit_directory_rejects_access_granting_ancestor_acl(
    audit_destination, audit_logger, monkeypatch
):
    home = audit_destination.parent.parent
    parent = home / "configured-parent"
    parent.mkdir(mode=0o700)
    directory = parent / "logs"
    subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(parent)], check=True)
    monkeypatch.setenv(AUDIT_LOG_DIR_ENV, str(directory))

    with pytest.raises(PermissionError, match="ACL"):
        initAuditLogger(audit_logger)

    assert not directory.exists()
    assert not audit_destination.exists()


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


@pytest.mark.parametrize("failed_call", ["acl_get_fd_np", "acl_get_entry", "acl_get_tag_type"])
def test_audit_log_fails_closed_when_macos_acl_cannot_be_read(
    audit_destination, audit_logger, monkeypatch, failed_call
):
    def fail(*args):
        ctypes.set_errno(errno.EIO)
        return None if failed_call == "acl_get_fd_np" else -1

    libc = Mock()
    libc.acl_get_fd_np.return_value = 1
    libc.acl_get_entry.return_value = 0
    getattr(libc, failed_call).side_effect = fail
    monkeypatch.setattr(audit_utils, "_ON_MACOS", True)
    monkeypatch.setattr(audit_utils.ctypes, "CDLL", lambda *args, **kwargs: libc)

    with pytest.raises(OSError, match="audit path ACL") as error:
        initAuditLogger(audit_logger)

    assert error.value.errno == errno.EIO
    assert not audit_destination.exists()
    assert not audit_logger.handlers


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
@pytest.mark.parametrize("entry", ["home", "directory", "active", "backup"])
def test_audit_log_rejects_inherited_macos_acl(tmp_path, monkeypatch, audit_logger, entry):
    home = tmp_path / "home"
    log_dir = home / ".oci-api-mcp-server"
    destinations = {
        "home": home,
        "directory": log_dir,
        "active": log_dir / "audit.log",
        "backup": log_dir / "audit.log.1",
    }
    target = destinations[entry]
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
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
        if entry in ("home", "directory"):
            target.mkdir(mode=0o700)
        else:
            target.touch(mode=0o600)
    finally:
        subprocess.run(["/bin/chmod", "-N", str(target.parent)], check=True)

    with pytest.raises(PermissionError, match="ACL"):
        initAuditLogger(audit_logger)

    assert not audit_logger.handlers
    if entry in ("active", "backup"):
        assert target.read_bytes() == b""


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_audit_log_accepts_deny_only_macos_acl(audit_destination, audit_logger, tmp_path):
    subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(tmp_path)], check=True)
    try:
        initAuditLogger(audit_logger)
        audit_logger.info("owner audit event")
        assert "owner audit event" in audit_destination.read_text()
    finally:
        subprocess.run(["/bin/chmod", "-N", str(tmp_path)], check=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
@pytest.mark.asyncio
async def test_inherited_macos_acl_on_rotation_blocks_request(
    audit_destination, server_audit_handler, monkeypatch
):
    server.logger.info("first audit event")
    server_audit_handler.maxBytes = audit_destination.stat().st_size + 1
    log_dir = audit_destination.parent
    subprocess.run(
        ["/bin/chmod", "+a", "everyone allow read,file_inherit", str(log_dir)], check=True
    )
    try:
        # Only mock the CLI boundary. The request and logging paths are real.
        with monkeypatch.context() as cli_patch:
            launch = Mock(return_value=subprocess.CompletedProcess([], 0, "{}", ""))
            cli_patch.setattr(server.subprocess, "run", launch)
            async with Client(server.mcp) as client:
                with pytest.raises(ToolError, match="Unable to write the pre-execution OCI audit record"):
                    await client.call_tool("run_oci_command", {"command": "compute instance list"})
            launch.assert_not_called()
    finally:
        subprocess.run(["/bin/chmod", "-N", str(log_dir)], check=True)

    assert "first audit event" in audit_destination.with_suffix(".log.1").read_text()
    assert audit_destination.read_bytes() == b""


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
