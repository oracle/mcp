"""
Copyright (c) 2025, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import importlib.metadata
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
from unittest.mock import ANY, MagicMock, patch

import click
import pytest
from click.testing import CliRunner
from fastmcp import Client
from fastmcp.exceptions import ToolError
from oci.config import DEFAULT_LOCATION
from oci_cli import cli_root, cli_util, dynamic_loader, final_command_processor
from oci_cli.cli_root import cli as oci_cli
import oracle.oci_api_mcp_server.server as server
from oracle.oci_api_mcp_server import __project__
from oracle.oci_api_mcp_server.denylist import Denylist
from oracle.oci_api_mcp_server.server import mcp

__version__ = importlib.metadata.version(__project__)
user_agent_name = __project__.split("oracle.", 1)[1].split("-server", 1)[0]
USER_AGENT = f"{user_agent_name}/{__version__}"
OCI_CLI = server._OCI_CLI_BASE_COMMAND[0]
DENYLIST_GENERATOR_PATH = Path(__file__).parents[5] / "scripts" / "oci-api-denylist-generator.py"
DENYLIST_GENERATOR = runpy.run_path(str(DENYLIST_GENERATOR_PATH))


class TestOCITools:
    @pytest.fixture
    def mock_download_process(self):
        with patch("oracle.oci_api_mcp_server.server.subprocess.Popen") as mock_popen:
            process = mock_popen.return_value.__enter__.return_value
            process.stderr = BytesIO()
            process.wait.return_value = 0
            yield mock_popen, process

    @pytest.fixture(autouse=True)
    def clear_oci_cli_auth(self, monkeypatch):
        for name in (
            "OCI_CLI_AUTH",
            "OCI_CLI_CONFIG_FILE",
            "OCI_CONFIG_FILE",
            "OCI_CONFIG_PROFILE",
            "OCI_MCP_AUTH_TYPE",
            "OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN_PATH",
            "OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN",
        ):
            monkeypatch.delenv(name, raising=False)
        # These tests mock OCI CLI execution, so use an explicit auth type instead
        # of relying on a developer machine's default OCI profile for auto resolution.
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", "api_key")

    @pytest.mark.asyncio
    async def test_get_oci_command_help_advertises_usage_guidance(self):
        async with Client(mcp) as client:
            tools = await client.list_tools()

        tool = next(tool for tool in tools if tool.name == "get_oci_command_help")
        assert tool.description is not None
        assert "Only provide the command _after_ 'oci'" in tool.description
        assert "Options and option values are not accepted" in tool.description
        assert "remove the final token and try again" in tool.description
        assert "psql db-system-collection list-db-systems" in tool.description

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_success(self, mock_run):
        mock_result = MagicMock()
        mock_result.stdout = "Help output"
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (
                await client.call_tool("get_oci_command_help", {"command": "compute instance list"})
            ).structured_content["result"]

            assert result == "Help output"
            assert mock_run.call_args.kwargs["env"]["OCI_SDK_APPEND_USER_AGENT"] == USER_AGENT
            mock_run.assert_called_once_with(
                [
                    OCI_CLI,
                    "--cli-rc-file",
                    os.devnull,
                    "compute",
                    "instance",
                    "list",
                    "--help",
                ],
                env=ANY,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_accepts_hyphenated_command_path(self, mock_run):
        mock_result = MagicMock()
        mock_result.stdout = "Help output"
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (
                await client.call_tool(
                    "get_oci_command_help",
                    {
                        "command": (
                            "recovery protected-database-collection "
                            "list-protected-databases"
                        )
                    },
                )
            ).structured_content["result"]

            assert result == "Help output"
            mock_run.assert_called_once_with(
                [
                    OCI_CLI,
                    "--cli-rc-file",
                    os.devnull,
                    "recovery",
                    "protected-database-collection",
                    "list-protected-databases",
                    "--help",
                ],
                env=ANY,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            "compute instance terminate --opc-client-request-id",
            'compute instance list --display-name "Shared Services"',
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_rejects_options(self, mock_run, command):
        mock_run.return_value.stdout = "Help output"

        async with Client(mcp) as client:
            with pytest.raises(ToolError, match="command paths only"):
                await client.call_tool("get_oci_command_help", {"command": command})

        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command", "error"),
        [
            ("", "command paths only"),
            ("oci compute instance list", "Do not include the 'oci' executable"),
            ("compute 'unterminated", "command paths only"),
            ("compute instance/list", "command paths only"),
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_rejects_invalid_command_paths(
        self, mock_run, command, error
    ):
        mock_run.return_value.stdout = "Help output"

        async with Client(mcp) as client:
            with pytest.raises(ToolError, match=error):
                await client.call_tool("get_oci_command_help", {"command": command})

        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_rejects_denylisted_command(self, mock_run):
        mock_run.return_value.stdout = "Help output"

        async with Client(mcp) as client:
            with pytest.raises(ToolError, match="denied by denylist"):
                await client.call_tool(
                    "get_oci_command_help", {"command": "compute instance terminate"}
                )

        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_command_help_failure(self, mock_run):
        mock_result = MagicMock()
        mock_result.stdout = "Some output"
        mock_result.stderr = "Some error"
        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=1,
            cmd=[
                OCI_CLI,
                "--cli-rc-file",
                os.devnull,
                "compute",
                "instance",
                "list",
                "--help",
            ],
            output=mock_result.stdout,
            stderr=mock_result.stderr,
        )

        async with Client(mcp) as client:
            result = (
                await client.call_tool("get_oci_command_help", {"command": "compute instance list"})
            ).structured_content["result"]

            assert "Error: Some error" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize("region_override", [None, "us-phoenix-1"])
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_success(self, mock_run, monkeypatch, tmp_path, region_override):
        command = "compute instance list"
        config_file = tmp_path / "oci_config"
        config_file.write_text("[TEST]\nregion=us-ashburn-1\n")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(config_file))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "TEST")
        if region_override is None:
            monkeypatch.delenv("OCI_CLI_REGION", raising=False)
        else:
            monkeypatch.setenv("OCI_CLI_REGION", region_override)

        mock_result = MagicMock()
        mock_result.stdout = '{"key": "value"}'
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

            assert result == {
                "command": command,
                "output": json.loads(mock_result.stdout),
                "error": mock_result.stderr,
                "returncode": mock_result.returncode,
            }

        mock_run.assert_called_once()
        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            str(config_file),
            "--profile",
            "TEST",
            "--auth",
            "api_key",
            "compute",
            "instance",
            "list",
        ]
        assert mock_run.call_args.kwargs["env"].get("OCI_CLI_REGION") == region_override

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_string_success(self, mock_run):
        command = "compute instance list"

        mock_result = MagicMock()
        mock_result.stdout = "This is not JSON"
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

            assert result == {
                "command": command,
                "output": mock_result.stdout,
                "error": mock_result.stderr,
                "returncode": mock_result.returncode,
            }

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_preserves_quoted_arguments(self, mock_run, monkeypatch, tmp_path):
        command = 'compute instance list --display-name "Shared Services"'
        config_file = tmp_path / "oci_config"
        config_file.write_text("[DEFAULT]\ntenancy=ocid1.tenancy\n")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(config_file))

        mock_result = MagicMock()
        mock_result.stdout = "This is not JSON"
        mock_result.stderr = ""
        mock_result.returncode = 0
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

            assert result == {
                "command": command,
                "output": mock_result.stdout,
                "error": mock_result.stderr,
                "returncode": mock_result.returncode,
            }
            mock_run.assert_called_once_with(
                [
                    OCI_CLI,
                    "--cli-rc-file",
                    os.devnull,
                    "--config-file",
                    str(config_file),
                    "--profile",
                    "DEFAULT",
                    "--auth",
                    "api_key",
                    "compute",
                    "instance",
                    "list",
                    "--display-name",
                    "Shared Services",
                ],
                env=ANY,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_uses_security_token_for_direct_session_profile(
        self, mock_run, monkeypatch, tmp_path
    ):
        monkeypatch.delenv("OCI_MCP_AUTH_TYPE")
        config_file = tmp_path / "oci_config"
        config_file.write_text("[SESSION]\nsecurity_token_file=/tmp/session-token\n")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(config_file))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "SESSION")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        mock_run.assert_called_once_with(
            [
                OCI_CLI,
                "--cli-rc-file",
                os.devnull,
                "--config-file",
                str(config_file),
                "--profile",
                "SESSION",
                "--auth",
                "security_token",
                "compute",
                "instance",
                "list",
            ],
            env=ANY,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            shell=False,
        )
        assert mock_run.call_args.kwargs["env"]["OCI_SDK_APPEND_USER_AGENT"] == USER_AGENT

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_uses_resolved_config_file_over_cli_config_env(
        self, mock_run, monkeypatch, tmp_path
    ):
        monkeypatch.delenv("OCI_MCP_AUTH_TYPE")
        inspected_config = tmp_path / "inspected_config"
        inspected_config.write_text("[SESSION]\nsecurity_token_file=/tmp/session-token\n")
        cli_config = tmp_path / "cli_config"
        cli_config.write_text("[SESSION]\ntenancy=ocid1.tenancy\n")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(inspected_config))
        monkeypatch.setenv("OCI_CLI_CONFIG_FILE", str(cli_config))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "SESSION")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            str(inspected_config),
            "--profile",
            "SESSION",
            "--auth",
            "security_token",
            "compute",
            "instance",
            "list",
        ]

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_uses_api_key_for_profile_with_inherited_session_token(
        self, mock_run, monkeypatch, tmp_path
    ):
        monkeypatch.delenv("OCI_MCP_AUTH_TYPE")
        config_file = tmp_path / "oci_config"
        config_file.write_text(
            "[DEFAULT]\nsecurity_token_file=/tmp/session-token\n\n[API_KEY]\ntenancy=ocid1.tenancy\n"
        )
        monkeypatch.setenv("OCI_CONFIG_FILE", str(config_file))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "API_KEY")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            str(config_file),
            "--profile",
            "API_KEY",
            "--auth",
            "api_key",
            "compute",
            "instance",
            "list",
        ]

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_defers_to_oci_cli_auth_override(
        self, mock_run, monkeypatch, tmp_path
    ):
        config_file = tmp_path / "oci_config"
        config_file.write_text("[SESSION]\nsecurity_token_file=/tmp/session-token\n")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(config_file))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "SESSION")
        monkeypatch.setenv("OCI_CLI_AUTH", "api_key")
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", "resource_principal")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            str(config_file),
            "--profile",
            "SESSION",
            "compute",
            "instance",
            "list",
        ]

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_unclassifiable_auto_profile(
        self, mock_run, monkeypatch, tmp_path
    ):
        monkeypatch.delenv("OCI_MCP_AUTH_TYPE")
        monkeypatch.setenv("OCI_CONFIG_FILE", str(tmp_path / "missing_config"))
        monkeypatch.setenv("OCI_CONFIG_PROFILE", "MISSING")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": "compute instance list"})).data

        assert "Unable to resolve OCI_MCP_AUTH_TYPE=auto" in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("auth_type", "cli_auth"),
        [
            ("api_key", "api_key"),
            ("security_token", "security_token"),
            ("instance_principal", "instance_principal"),
            ("resource_principal", "resource_principal"),
            ("oke_workload_identity", "oke_workload_identity"),
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_maps_supported_mcp_auth_types(
        self, mock_run, monkeypatch, auth_type, cli_auth
    ):
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", auth_type)
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            DEFAULT_LOCATION,
            "--profile",
            "DEFAULT",
            "--auth",
            cli_auth,
            "compute",
            "instance",
            "list",
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "auth_type",
        [
            "identity_domain_upst",
            "instance_principal_delegation",
            "resource_principal_delegation",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_mcp_auth_types_without_cli_equivalents(
        self, mock_run, monkeypatch, auth_type
    ):
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", auth_type)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": "compute instance list"})).data

        assert f"OCI_MCP_AUTH_TYPE={auth_type!r}" in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_translates_oke_token_path_for_cli(self, mock_run, monkeypatch):
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", "oke_workload_identity")
        monkeypatch.setenv("OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN_PATH", "/var/run/secrets/token")
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            await client.call_tool("run_oci_command", {"command": "compute instance list"})

        assert (
            mock_run.call_args.kwargs["env"]["OCI_KUBERNETES_SERVICE_ACCOUNT_TOKEN_PATH"]
            == "/var/run/secrets/token"
        )

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_inline_oke_token(self, mock_run, monkeypatch):
        secret = "not-a-token"
        monkeypatch.setenv("OCI_MCP_AUTH_TYPE", "oke_workload_identity")
        monkeypatch.setenv("OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN", secret)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": "compute instance list"})).data

        assert "OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN is not supported" in result["error"]
        assert secret not in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            "compute instance list --auth=api_key",
            "compute instance list --auth-purpose service-principal",
            "compute instance list --profile OTHER",
            "compute instance list --config-file=/tmp/config",
            "--region us-phoenix-1 compute instance list",
            "compute instance list --region=us-phoenix-1",
            "generative-ai imported-model create-from-objectstorage -- --region us-phoenix-1",
            "--debug compute instance list",
            "compute instance list --debug=true",
            "compute instance list -d",
            "compute instance list --display-name -daily",
            "compute instance list -- --display-name -daily -d",
            "compute instance list -- --display-name -daily --debug",
            "compute instance list -- --display-name -daily --region us-phoenix-1",
            "compute instance list -- -c ocid1.compartment.oc1..example --display-name -daily -d",
            (
                "compute instance list -- -c ocid1.compartment.oc1..example "
                "--display-name -daily --region=us-phoenix-1"
            ),
            "compute instance list -cocid1.compartment.oc1..example -- --display-name -daily",
            "compute instance list -- -cocid1.compartment.oc1..example --display-name -daily -d",
            (
                "compute instance list -- -cocid1.compartment.oc1..example "
                "--display-name -daily --region=us-phoenix-1"
            ),
            "compute instance list -- --page --display-name -d",
            "compute instance list -- -- --display-name -daily",
            "compute instance list --opc-request-id -- --display-name -daily",
            "compute instance list --opc-request-id -demo -d",
            "compute instance list --opc-request-id=-demo -d",
            "-dd compute instance list",
            "compute -hd instance list",
            "compute instance -dh list",
            "--cli-rc-file /tmp/other-rc compute instance list",
            "--defaults-file=/tmp/other-rc compute instance list",
            "compute instance list --endpoint https://example.invalid",
            "compute instance list --federation-endpoint https://example.invalid",
            "--proxy http://127.0.0.1:8080 compute instance list",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_server_managed_global_options(self, mock_run, command):
        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {"error": "OCI command contains a server-managed global option"}
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "options",
        [
            ["--opc-request-id", "-demo"],
            ["--opc-request-id=-demo"],
            ["--display-name=-daily"],
            ["--", "--display-name", "-daily"],
            ["--", "-c", "ocid1.compartment.oc1..example", "--display-name", "-daily"],
            ["--", "-cocid1.compartment.oc1..example", "--display-name", "-daily"],
            [
                "--output",
                "json",
                "--",
                "--compartment-id",
                "ocid1.compartment.oc1..example",
                "--all",
                "--sort-by=DISPLAYNAME",
                "--display-name",
                "-daily",
            ],
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_accepts_dash_prefixed_option_value(self, mock_run, options):
        args = ["compute", "instance", "list", *options]
        command = " ".join(args)
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {"command": command, "output": {}, "error": "", "returncode": 0}
        mock_run.assert_called_once()
        assert mock_run.call_args.args[0][-len(args):] == args

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_keeps_model_import_source_and_api_regions_separate(
        self, mock_run, monkeypatch
    ):
        operator_region = "us-ashburn-1"
        source_region = "us-phoenix-1"
        args = [
            "generative-ai",
            "imported-model",
            "create-from-objectstorage",
            "--from-json",
            json.dumps(
                {
                    "compartmentId": "ocid1.compartment.oc1..example",
                    "namespace": "example-namespace",
                    "bucketName": "example-bucket",
                    "prefixName": "example-model",
                    "region": source_region,
                }
            ),
        ]
        monkeypatch.setenv("OCI_CLI_REGION", operator_region)
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": shlex.join(args)})).data

        assert result["returncode"] == 0
        mock_run.assert_called_once()
        cli_args = mock_run.call_args.args[0]
        assert cli_args[-len(args):] == args
        cli_region = mock_run.call_args.kwargs["env"]["OCI_CLI_REGION"]
        assert cli_region == operator_region

        # Run the forwarded arguments through the pinned CLI with a fake SDK client.
        dynamic_loader.load_service("generative-ai")
        sdk_client = MagicMock()
        with (
            patch.dict(os.environ, {"OCI_CLI_REGION": cli_region}, clear=True),
            # The CLI replaces Click's error formatter during invocation.
            patch.object(click.UsageError, "show", click.UsageError.show),
            patch.object(cli_root, "check_key_for_security"),
            patch.object(cli_util, "build_client", return_value=sdk_client) as build_client,
            patch.object(cli_util, "render_response"),
        ):
            cli_result = CliRunner().invoke(oci_cli, cli_args[1:])

        assert cli_result.exit_code == 0, cli_result.output
        build_client.assert_called_once()
        assert build_client.call_args.args[2].obj["region"] == operator_region
        sdk_client.create_imported_model.assert_called_once()
        request = sdk_client.create_imported_model.call_args.kwargs["create_imported_model_details"]
        assert request["dataSource"]["region"] == source_region

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_failure(self, mock_run):
        command = "compute instance list"

        mock_result = MagicMock()
        mock_result.stdout = "Some output"
        mock_result.stderr = "Some error"
        mock_result.returncode = 1

        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=mock_result.returncode,
            cmd=[OCI_CLI, "--cli-rc-file", os.devnull] + command.split(),
            output=mock_result.stdout,
            stderr=mock_result.stderr,
        )

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

            assert result == {
                "command": command,
                "output": mock_result.stdout,
                "error": mock_result.stderr,
                "returncode": mock_result.returncode,
            }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            "raw-request --http-method GET --target-uri https://169.254.169.254",
            "--raw-output raw-request --http-method=GET --target-uri=https://example.com",
            "--connection-timeout 5 raw-request --http-method GET --target-uri https://example.com",
            "--realm-specific-endpoint raw-request --http-method GET --target-uri https://example.com",
            "--opc-request-id request123 raw-request --http-method GET --target-uri https://example.com",
            "--enable-propagation True raw-request --http-method GET --target-uri https://example.com",
            "-h raw-request --http-method GET --target-uri https://example.com",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_denies_raw_request(self, mock_run, command):
        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert "error" in result
        assert "denied by denylist" in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command_path", "object_name", "file_option"),
        [
            ("os object get", "example.txt", "--file -"),
            ("--opc-request-id request123 os object get", "example.txt", "--file=-"),
            ("os object get", "--file", "--file -"),
            ("os object get", "--from-json", "--file=-"),
            ("--opc-client-request-id get os object get", "example.txt", "--file -"),
        ],
    )
    async def test_run_oci_command_downloads_object_to_stdout(
        self, mock_download_process, command_path, object_name, file_option
    ):
        command = f"{command_path} --bucket-name raw-request --name {object_name} {file_option}"
        mock_popen, process = mock_download_process
        process.stdout = BytesIO(b"Object text\n")

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {"command": command, "output": "Object text\n", "error": "", "returncode": 0}
        expected_args = [
            *shlex.split(command_path), "--no-multipart", "--bucket-name", "raw-request",
            "--name", object_name, *shlex.split(file_option),
        ]
        mock_popen.assert_called_once()
        assert mock_popen.call_args.args[0][-len(expected_args) :] == expected_args

    @pytest.mark.asyncio
    async def test_run_oci_command_returns_text_when_json_integer_exceeds_limit(
        self, mock_download_process
    ):
        command = "os object get --bucket-name bucket --name example.txt --file -"
        output = "8" * (sys.int_info.default_max_str_digits + 1)
        _, process = mock_download_process
        process.stdout = BytesIO(output.encode("ascii"))

        previous_limit = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(sys.int_info.default_max_str_digits)
        try:
            async with Client(mcp) as client:
                result = (await client.call_tool("run_oci_command", {"command": command})).data
        finally:
            sys.set_int_max_str_digits(previous_limit)

        assert result == {"command": command, "output": output, "error": "", "returncode": 0}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("over_limit", [False, True])
    async def test_run_oci_command_limits_download_bytes(self, monkeypatch, over_limit):
        # Two UTF-8 bytes per character make a character limit insufficient.
        size = 1024 * 1024 + int(over_limit)
        child = (
            "import sys; "
            f"sys.stdout.buffer.write(bytes.fromhex('c3a9') * ({size} // 2) + b'x' * ({size} % 2))"
        )
        monkeypatch.setattr(server, "_OCI_CLI_BASE_COMMAND", (sys.executable, "-c", child))
        command = "os object get --bucket-name bucket --name example.txt --file -"
        real_popen = subprocess.Popen
        spawned = []

        def record_child(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            process.kill = MagicMock(wraps=process.kill)
            spawned.append(process)
            return process

        monkeypatch.setattr(subprocess, "Popen", record_child)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        if over_limit:
            assert set(result) == {"error"}
            assert "1 MiB" in result["error"]
            spawned[0].kill.assert_called_once()
        else:
            assert result == {
                "command": command,
                "output": "\u00e9" * (size // 2),
                "error": "",
                "returncode": 0,
            }
            spawned[0].kill.assert_not_called()
        assert len(spawned) == 1
        assert spawned[0].returncode is not None
        assert spawned[0].stdout.closed and spawned[0].stderr.closed

    @pytest.mark.asyncio
    async def test_run_oci_command_decodes_utf8_and_drains_stderr(self, monkeypatch):
        child = (
            "import os, sys, threading; "
            "timeout = threading.Timer(15, os._exit, args=(2,)); timeout.start(); "
            "sys.stderr.buffer.write(b'd' * (128 * 1024)); sys.stderr.buffer.flush(); "
            "sys.stdout.buffer.write(bytes.fromhex('636166c3a90a')); timeout.cancel()"
        )
        monkeypatch.setattr(server, "_OCI_CLI_BASE_COMMAND", (sys.executable, "-c", child))
        # Simulate an ASCII subprocess default regardless of the test runner's locale.
        monkeypatch.setattr(subprocess, "_text_encoding", lambda: "ascii")
        command = "os object get --bucket-name bucket --name example.txt --file -"

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result["output"] == "caf\u00e9\n"
        assert result["returncode"] == 0
        assert result["error"].startswith("d")
        assert result["error"].endswith("[OCI CLI stderr truncated]")
        assert len(result["error"]) < 128 * 1024

    @pytest.mark.asyncio
    async def test_run_oci_command_rejects_invalid_utf8_download(self, mock_download_process):
        mock_popen, process = mock_download_process
        process.stdout = BytesIO(b"\xff")
        command = "os object get --bucket-name bucket --name example --file -"

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {"error": "Object Storage download output is not valid UTF-8."}
        mock_popen.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("stdout", "output"),
        [(b"", ""), (b"Partial text \xe2\x82", "Partial text \ufffd")],
        ids=["empty-stdout", "incomplete-utf8"],
    )
    async def test_run_oci_command_preserves_download_cli_failure(
        self, mock_download_process, stdout, output
    ):
        _, process = mock_download_process
        process.stdout = BytesIO(stdout)
        process.stderr = BytesIO(b"Object download failed\n")
        process.wait.return_value = 1
        command = "os object get --bucket-name bucket --name example --file -"

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {
            "command": command,
            "output": output,
            "error": "Object download failed\n",
            "returncode": 1,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command_path", "file_option", "destination_name"),
        [
            ("os object get", "--file {destination}", "existing"),
            ("os object get", "--file={destination}", "relative"),
            ("os object get", "--file {destination}", "symlink"),
            ("os object get", "--file {destination}", "new"),
            ("os object get", "--file - --file={destination}", "existing"),
            ("--opc-request-id=request123 os object get", "--file={destination}", "existing"),
            ("os object -- get", "--file={destination}", "existing"),
            ("os object get", "--file", "existing"),
            ("os object get", "--file - --from-json '{}'", "existing"),
            ("os object get", "", "existing"),
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_unsupported_object_file_destination(
        self, mock_run, mock_download_process, monkeypatch, tmp_path, command_path, file_option,
        destination_name
    ):
        monkeypatch.chdir(tmp_path)
        existing = tmp_path / "existing file.txt"
        existing.write_bytes(b"original contents")
        symlink = tmp_path / "symlink.txt"
        symlink.symlink_to(existing)
        new_file = tmp_path / "new.txt"
        destinations = {
            "existing": existing,
            "relative": Path(existing.name),
            "symlink": symlink,
            "new": new_file,
        }
        file_option = file_option.replace(
            "{destination}", shlex.quote(str(destinations[destination_name]))
        )
        command = f"{command_path} --bucket-name bucket --name example.txt {file_option}".strip()

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert set(result) == {"error"}
        assert "use --file -" in result["error"]
        mock_run.assert_not_called()
        mock_download_process[0].assert_not_called()
        assert existing.read_bytes() == b"original contents"
        assert symlink.is_symlink()
        assert not new_file.exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command_path", "options", "error"),
        [
            ("bulk-download", "--download-dir {directory}", "bulk-download is not supported"),
            ("bulk-download", "--dest-dir={directory}", "bulk-download is not supported"),
            ("sync", "--dest-dir={directory}", "sync supports uploads only"),
            ("sync", "--from-json '{}'", "sync supports uploads only"),
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_object_download_directories(
        self, mock_run, tmp_path, command_path, options, error
    ):
        existing = tmp_path / "example.txt"
        existing.write_bytes(b"original contents")
        options = options.replace("{directory}", shlex.quote(str(tmp_path)))
        command = f"os object {command_path} --bucket-name bucket {options}"

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert set(result) == {"error"}
        assert error in result["error"]
        mock_run.assert_not_called()
        assert existing.read_bytes() == b"original contents"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra_options", ["", " --dry-run"], ids=["sync", "dry-run"])
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_object_sync_delete(
        self, mock_run, mock_download_process, extra_options
    ):
        command = f"os object sync --bucket-name bucket --src-dir example --delete{extra_options}"

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert set(result) == {"error"}
        assert "--delete" in result["error"]
        mock_run.assert_not_called()
        mock_download_process[0].assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "operation",
        [
            "list",
            "sync --src-dir example --dry-run --prefix --dest-dir",
            "sync --src-dir example --dry-run --prefix --delete",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_preserves_ordinary_object_storage_command(
        self, mock_run, operation
    ):
        command = f"os object {operation} --bucket-name raw-request"
        mock_run.return_value = MagicMock(stdout='{"data": []}', stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result == {"command": command, "output": {"data": []}, "error": "", "returncode": 0}
        mock_run.assert_called_once()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_disables_cli_aliases(self, mock_run):
        command = "rr --http-method GET --target-uri https://example.com"
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert result["returncode"] == 0
        assert mock_run.call_args.args[0] == [
            OCI_CLI,
            "--cli-rc-file",
            os.devnull,
            "--config-file",
            DEFAULT_LOCATION,
            "--profile",
            "DEFAULT",
            "--auth",
            "api_key",
            "rr",
            "--http-method",
            "GET",
            "--target-uri",
            "https://example.com",
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            "-hh compute instance terminate --instance-id ocid1.instance.oc1..example",
            "compute -hh instance terminate --instance-id ocid1.instance.oc1..example",
            "compute instance -hh terminate --instance-id ocid1.instance.oc1..example",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_denies_clustered_short_flags(self, mock_run, command):
        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert "denied by denylist" in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            "os object bulk-delete --namespace n --bucket-name b --force",
            "os object bulk-upload",
            "ocvs cluster delete --cluster-id ocid1.cluster.oc1..example --force",
            "generative-ai api-key delete --api-key-id ocid1.generativeaiapikey.oc1..example",
            "budgets budget budget update --budget-id ocid1.budget.oc1..example",
            (
                "mysql db-system controlled-update "
                "--db-system-id ocid1.mysqldbsystem.oc1..example"
            ),
            "session export",
            "session terminate",
        ],
    )
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_denies_canonical_destructive_actions(
        self, mock_run, command
    ):
        async with Client(mcp) as client:
            result = (await client.call_tool("run_oci_command", {"command": command})).data

        assert "denied by denylist" in result["error"]
        mock_run.assert_not_called()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_rejects_bulk_download(self, mock_run, mock_download_process):
        async with Client(mcp) as client:
            result = (
                await client.call_tool("run_oci_command", {"command": "os object bulk-download"})
            ).data

        assert set(result) == {"error"}
        assert "bulk-download is not supported" in result["error"]
        mock_run.assert_not_called()
        mock_download_process[0].assert_not_called()

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_allows_session_validate(self, mock_run):
        mock_run.return_value = MagicMock(stdout="{}", stderr="", returncode=0)

        async with Client(mcp) as client:
            result = (
                await client.call_tool("run_oci_command", {"command": "session validate"})
            ).data

        assert result["returncode"] == 0
        mock_run.assert_called_once()
        assert mock_run.call_args.args[0][-2:] == ["session", "validate"]

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_commands_success(self, mock_run):
        mock_result = MagicMock()
        mock_result.stdout = "OCI commands output"
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        async with Client(mcp) as client:
            result = (await client.read_resource("resource://oci-api-commands"))[0].text

            assert result == "OCI commands output"
            assert mock_run.call_args.kwargs["env"]["OCI_SDK_APPEND_USER_AGENT"] == USER_AGENT
            mock_run.assert_called_once_with(
                [OCI_CLI, "--cli-rc-file", os.devnull, "--help"],
                env=ANY,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_get_oci_commands_failure(self, mock_run):
        mock_result = MagicMock()
        mock_result.stderr = "Some error"
        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=1,
            cmd=[OCI_CLI, "--cli-rc-file", os.devnull, "--help"],
            output=None,
            stderr=mock_result.stderr,
        )

        async with Client(mcp) as client:
            result = (await client.read_resource("resource://oci-api-commands"))[0].text

            assert "error" in result

    @pytest.mark.asyncio
    @patch("oracle.oci_api_mcp_server.server.subprocess.run")
    async def test_run_oci_command_denied(self, mock_run):
        async with Client(mcp) as client:
            result = (
                await client.call_tool("run_oci_command", {"command": "compute instance terminate"})
            ).data

            assert "error" in result
            assert any("denied by denylist" in value for value in result.values())
            mock_run.assert_not_called()

    @pytest.mark.parametrize(
        ("command", "normalized"),
        [
            ("compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--debug compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--raw-output compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--no-retry compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--config-file /tmp/config compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--connection-timeout 5 compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--realm-specific-endpoint compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("--proxy http://127.0.0.1:8080 compute instance terminate", "compute instance terminate"),
            ("--opc-request-id request123 compute instance terminate", "compute instance terminate"),
            ("--enable-propagation=True compute instance terminate", "compute instance terminate"),
            ("-dd compute instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("compute -dd instance terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("compute instance -dd terminate --instance-id ocid1.instance.oc1..example", "compute instance terminate"),
            ("compute --proxy http://127.0.0.1:8080 instance terminate", "compute instance terminate"),
            ("compute instance --proxy http://127.0.0.1:8080 terminate", "compute instance terminate"),
        ],
    )
    def test_denylist_preserves_command_words_after_global_options(self, command, normalized):
        denylist = Denylist(MagicMock())

        assert denylist.remove_params_from_command(command) == normalized

    @pytest.mark.parametrize(
        "command",
        [
            "--debug compute instance terminate --instance-id ocid1.instance.oc1..example",
            "--raw-output compute instance terminate --instance-id ocid1.instance.oc1..example",
            "--no-retry compute instance terminate --instance-id ocid1.instance.oc1..example",
        ],
    )
    def test_denylist_blocks_destructive_commands_after_valueless_global_options(self, command):
        denylist = Denylist(MagicMock())
        denylist.denylist = ["compute instance terminate"]

        assert denylist.isCommandInDenyList(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "compute --proxy http://127.0.0.1:8080 instance terminate",
            "compute instance --proxy http://127.0.0.1:8080 terminate",
            "-dd compute instance terminate --instance-id ocid1.instance.oc1..example",
            "compute -dd instance terminate --instance-id ocid1.instance.oc1..example",
            "compute instance -dd terminate --instance-id ocid1.instance.oc1..example",
        ],
    )
    def test_denylist_blocks_commands_with_interspersed_global_options(self, command):
        denylist = Denylist(MagicMock())
        denylist.denylist = ["compute instance terminate"]

        assert denylist.isCommandInDenyList(command) is True

    def test_denylist_blocks_raw_request(self):
        denylist = Denylist(MagicMock())

        for command in (
            "raw-request --http-method GET --target-uri https://example.com",
            "--connection-timeout 5 raw-request --http-method GET --target-uri https://example.com",
            "--realm-specific-endpoint raw-request --http-method GET --target-uri https://example.com",
            "--federation-endpoint https://example.com raw-request --http-method GET --target-uri https://example.com",
            "--proxy http://127.0.0.1:8080 raw-request --http-method GET --target-uri https://example.com",
            "--opc-request-id request123 raw-request --http-method GET --target-uri https://example.com",
            "--auth-purpose service-principal raw-request --http-method GET --target-uri https://example.com",
            "--enable-propagation True raw-request --http-method GET --target-uri https://example.com",
            "-d raw-request --http-method GET --target-uri https://example.com",
        ):
            assert denylist.isCommandInDenyList(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "--future-global-option value raw-request --http-method GET",
            "--future-global-option=value raw-request --http-method GET",
            "-x raw-request --http-method GET",
            "--proxy",
        ],
    )
    def test_denylist_fails_closed_for_ambiguous_leading_options(self, command):
        denylist = Denylist(MagicMock())

        assert denylist.isCommandInDenyList(command) is True

    def test_denylist_global_options_match_oci_cli_metadata(self):
        cli_flags = {option for param in oci_cli.params if param.is_flag for option in param.opts}
        cli_options_with_values = {
            option for param in oci_cli.params if not param.is_flag for option in param.opts
        }

        assert Denylist._global_flags_without_values == cli_flags
        assert Denylist._global_options_with_values == cli_options_with_values

    def test_instance_list_option_grammar_matches_pinned_cli(self, monkeypatch):
        dynamic_loader.load_service("compute")
        compute = oci_cli.commands["compute"]
        instance_list = compute.commands["instance"].commands["list"]

        # Apply the CLI's startup shortcuts to the lazily loaded command.
        for param in instance_list.params:
            monkeypatch.setattr(param, "opts", param.opts.copy())
        with patch.object(cli_util, "collect_commands", return_value=[instance_list]):
            final_command_processor.add_shortcuts()

        flags = {option for param in instance_list.params if param.is_flag for option in param.opts}
        value_options = [param for param in instance_list.params if not param.is_flag]

        assert server._INSTANCE_LIST_FLAGS == flags
        assert server._INSTANCE_LIST_OPTIONS_WITH_VALUES == {
            option for param in value_options for option in param.opts
        }
        assert all(param.nargs == 1 for param in value_options)

    def test_denylist_does_not_scan_option_values_as_command_words(self):
        denylist = Denylist(MagicMock())

        command = "os object get --bucket-name raw-request --name safe --file -"

        assert denylist.remove_params_from_command(command) == "os object get"
        assert denylist.isCommandInDenyList(command) is False


class TestDenylist:
    def test_missing_denylist_fails_closed(self, tmp_path):
        missing_denylist = tmp_path / "missing-denylist"

        with pytest.raises(RuntimeError, match="Denylist file not found"):
            Denylist(MagicMock(), str(missing_denylist))

    @pytest.mark.parametrize(
        "command",
        [
            "db cloud-vm-cluster get-update --update-id update-id",
            "db cloud-vm-cluster list-update-histories --cloud-vm-cluster-id cluster-id",
            "devops repository create-or-update-git-branch-details",
            "devops project cancel-cascading-delete --project-id project-id",
            (
                "db autonomous-database "
                "create-autonomous-database-undelete-autonomous-database-details"
            ),
        ],
    )
    def test_reviewed_denylist_excludes_read_cancel_and_create_commands(self, command):
        denylist = Denylist(MagicMock())

        assert denylist.isCommandInDenyList(command) is False

    @pytest.mark.parametrize(
        "command_path",
        [
            ("os", "object", "bulk-delete"),
            ("os", "object", "bulk-upload"),
            ("ocvs", "cluster", "delete"),
            ("generative-ai", "api-key", "delete"),
            ("budgets", "budget", "budget", "update"),
            ("mysql", "db-system", "controlled-update"),
            ("fn", "function", "update", "archive-function"),
            ("fn", "function", "update", "container-function"),
            ("fn", "function", "update", "pbf-function"),
            ("session", "export"),
            ("session", "terminate"),
        ],
    )
    def test_destructive_action_regressions_are_canonical_cli_paths(self, command_path):
        dynamic_loader.load_service(command_path[0])
        command = oci_cli

        for command_word in command_path:
            assert isinstance(command, click.Group)
            command = click.Group.get_command(command, None, command_word)
            assert command is not None

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("fn function update archive-function", True),
            ("fn function update container-function", True),
            ("fn function update pbf-function", True),
            ("fn function get", False),
            ("fn function list", False),
            ("fn function updater archive-function", False),
            ("fn function create container-function", False),
            ("db patch get-db-home", False),
            ("fleet-apps-management fleet-apps-management-operations patch get", False),
            ("data-safe masking-policy upload", False),
            ("data-catalog glossary export", False),
            ("os object bulk-delete", True),
            ("data-safe alert alerts-update", True),
            ("identity-domains mapped-attribute patch", True),
            ("os object resume-put", True),
            ("service-catalog service-catalog-association bulk-replace", True),
            ("devops repository create-or-update-git-branch-details", False),
            ("db cloud-vm-cluster get-update", False),
            ("devops project cancel-cascading-delete", False),
            (
                "db autonomous-database "
                "create-autonomous-database-undelete-autonomous-database-details",
                False,
            ),
        ],
    )
    def test_denylist_generator_classifies_compound_actions(self, command, expected):
        assert DENYLIST_GENERATOR["is_denied_command"](command) is expected

    @pytest.mark.parametrize("variant", ["archive-function", "container-function", "pbf-function"])
    def test_packaged_denylist_blocks_function_update_variants(self, variant):
        command = f"fn function update {variant} --function-id example-function"
        assert Denylist(MagicMock()).isCommandInDenyList(command)

    def test_denylist_generator_preserves_mandatory_commands(self):
        assert DENYLIST_GENERATOR["get_denied_commands"]([]) == [
            "fn function update",
            "os object bulk-upload",
            "raw-request",
            "session export",
        ]

    def test_denylist_generator_does_not_follow_output_symlinks(self, tmp_path):
        target = tmp_path / "target"
        output = tmp_path / "denylist"
        target.write_text("keep me")
        try:
            output.symlink_to(target)
        except OSError:
            pytest.skip("Symbolic links are not available")

        DENYLIST_GENERATOR["write_file"](output, "replacement")

        assert target.read_text() == "keep me"
        assert output.read_text() == "replacement"
        assert not output.is_symlink()

    def test_packaged_denylist_matches_classified_cli_commands(self):
        expected = DENYLIST_GENERATOR["get_denied_commands"](
            DENYLIST_GENERATOR["get_canonical_commands"]()
        )
        packaged = Denylist(MagicMock()).denylist
        generated = Denylist(MagicMock(), str(DENYLIST_GENERATOR_PATH.with_name("denylist"))).denylist

        assert packaged == expected
        assert generated == packaged


class TestServer:
    def test_oci_cli_uses_server_environment(self):
        assert Path(OCI_CLI).parent == Path(server.sys.executable).parent
        assert importlib.metadata.version("oci-cli") == server._OCI_CLI_VERSION
        assert f"oci-cli=={server._OCI_CLI_VERSION}" in importlib.metadata.requires(__project__)

    @patch("oracle.oci_api_mcp_server.server.importlib.metadata.version")
    @patch("oracle.oci_api_mcp_server.server.shutil.which")
    def test_resolve_oci_cli_success(self, mock_which, mock_version):
        mock_which.return_value = "/server-environment/bin/oci"
        mock_version.return_value = server._OCI_CLI_VERSION

        assert server._resolve_oci_cli() == "/server-environment/bin/oci"

    @patch("oracle.oci_api_mcp_server.server.importlib.metadata.version")
    @patch("oracle.oci_api_mcp_server.server.shutil.which", return_value=None)
    def test_resolve_oci_cli_fails_when_executable_is_missing(self, _, mock_version):
        with pytest.raises(RuntimeError, match="OCI CLI 3.96.0 is required"):
            server._resolve_oci_cli()

        mock_version.assert_not_called()

    @patch("oracle.oci_api_mcp_server.server.importlib.metadata.version", return_value="3.89.2")
    @patch("oracle.oci_api_mcp_server.server.shutil.which", return_value="/server/bin/oci")
    def test_resolve_oci_cli_fails_when_version_mismatches(self, *_):
        with pytest.raises(RuntimeError, match="OCI CLI 3.96.0 is required"):
            server._resolve_oci_cli()

    @patch("oracle.oci_api_mcp_server.server.initAuditLogger")
    @patch("oracle.oci_api_mcp_server.server.mcp.run")
    @patch("os.getenv")
    def test_main_without_host_and_port(self, mock_getenv, mock_mcp_run, mock_init_audit_logger):
        mock_getenv.return_value = None

        server.main()
        mock_mcp_run.assert_called_once_with()
        mock_init_audit_logger.assert_called_once_with(server.logger)

    @patch("os.getenv")
    def test_main_with_host_and_port(self, mock_getenv):
        mock_getenv.side_effect = lambda x: {"ORACLE_MCP_HOST": "1.2.3.4", "ORACLE_MCP_PORT": "8888"}.get(x)

        with pytest.raises(RuntimeError, match="stdio transport only"):
            server.main()

    @patch("os.getenv")
    def test_main_with_only_host(self, mock_getenv):
        mock_getenv.side_effect = lambda x: {"ORACLE_MCP_HOST": "1.2.3.4"}.get(x)

        with pytest.raises(RuntimeError, match="stdio transport only"):
            server.main()

    @patch("os.getenv")
    def test_main_with_only_port(self, mock_getenv):
        mock_getenv.side_effect = lambda x: {"ORACLE_MCP_PORT": "8888"}.get(x)

        with pytest.raises(RuntimeError, match="stdio transport only"):
            server.main()
