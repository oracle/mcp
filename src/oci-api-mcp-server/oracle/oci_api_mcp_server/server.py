"""
Copyright (c) 2025, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
from logging import INFO, WARNING, Logger
import shlex
import sys
from textwrap import dedent
from threading import Lock
from typing import Annotated

import click
from fastmcp import FastMCP
from oracle_mcp_common import (
    AuthType,
    profile_declares_security_token,
    resolve_auth_type,
    resolve_config_file,
    resolve_profile_name,
)
from oracle.oci_api_mcp_server import __project__, __version__
from oracle.oci_api_mcp_server.denylist import Denylist
from oracle.oci_api_mcp_server.utils import initAuditLogger

logger = Logger(__project__, level="INFO")

# setup user agent
user_agent_name = __project__.split("oracle.", 1)[1].split("-server", 1)[0]
USER_AGENT = f"{user_agent_name}/{__version__}"

# Read and setup deny list
denylist_manager = Denylist(logger)

_OCI_COMMAND_TOKEN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_OCI_HELP_COMMAND_ERROR = "OCI help accepts command paths only without options or values"
_OCI_COMMAND_ERROR = "OCI command contains a server-managed global option"
_OCI_CLI_VERSION = "3.96.0"
_OCI_COMMAND_TREE_LOCK = Lock()


def _resolve_oci_cli() -> str:
    executable = shutil.which("oci", path=os.path.dirname(sys.executable))
    if executable is None or importlib.metadata.version("oci-cli") != _OCI_CLI_VERSION:
        raise RuntimeError(f"OCI CLI {_OCI_CLI_VERSION} is required in the MCP server environment")
    return executable


_OCI_CLI_BASE_COMMAND = (_resolve_oci_cli(), "--cli-rc-file", os.devnull)
_SERVER_MANAGED_OCI_OPTIONS = frozenset(
    {
        "--auth",
        "--auth-purpose",
        "--cert-bundle",
        "--cli-rc-file",
        "--config-file",
        "--debug",
        "--defaults-file",
        "--endpoint",
        "--federation-endpoint",
        "--profile",
        "--proxy",
        "--region",
    }
)
# Keep the subcommand option grammar aligned with the pinned CLI.
_INSTANCE_LIST_FLAGS = frozenset({"--all", "--help", "-h", "-?"})
_INSTANCE_LIST_OPTIONS_WITH_VALUES = frozenset(
    {
        "--availability-domain",
        "--capacity-reservation-id",
        "--compartment-id",
        "-c",
        "--compute-cluster-id",
        "--display-name",
        "--from-json",
        "--lifecycle-state",
        "--limit",
        "--page",
        "--page-size",
        "--sort-by",
        "--sort-order",
    }
)
_CLI_AUTH_BY_TYPE = {
    AuthType.API_KEY: "api_key",
    AuthType.SECURITY_TOKEN: "security_token",
    AuthType.INSTANCE_PRINCIPAL: "instance_principal",
    AuthType.RESOURCE_PRINCIPAL: "resource_principal",
    AuthType.OKE_WORKLOAD_IDENTITY: "oke_workload_identity",
}


def _normalized_command_path(tokens: list[str]) -> str:
    """Resolve registered CLI names without invoking option or command callbacks."""
    from oci_cli import dynamic_loader
    from oci_cli.cli_root import cli

    path = []
    remaining = tokens.copy()
    command = cli
    # Loading a service adds its commands to the shared CLI registry.
    with _OCI_COMMAND_TREE_LOCK:
        while isinstance(command, click.Group):
            context = click.Context(command, **command.context_settings)
            try:
                _, remaining, _ = command.make_parser(context).parse_args(remaining)
            except click.UsageError:
                break
            if not remaining:
                break

            name, *remaining = remaining
            if command is cli and name not in cli.commands:
                dynamic_loader.load_service(name)
            # Direct lookup avoids OCI CLI alias handling and its config I/O.
            command = command.commands.get(name)
            if command is None:
                break
            path.append(command.name or name)

    return " ".join(path) or "unknown"


def _audit_command(
    action: str, outcome: str, command_path: str = "unknown", *, returncode: int | None = None
) -> None:
    level = INFO if outcome in ("accepted", "success") else WARNING
    if returncode is None:
        logger.log(
            level,
            "action=%s outcome=%s command_path=%r",
            action,
            outcome,
            command_path,
            extra={"audit_write_required": outcome == "accepted"},
        )
    else:
        logger.log(
            level,
            "action=%s outcome=%s command_path=%r returncode=%d",
            action,
            outcome,
            command_path,
            returncode,
        )


def _run_audited_cli(
    action: str, argv: list[str], env: dict[str, str], *, command_path: str
) -> subprocess.CompletedProcess[str]:
    # The file handler propagates a failed acceptance write before CLI launch.
    _audit_command(action, "accepted", command_path)
    try:
        result = subprocess.run(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            shell=False,
        )
    except subprocess.CalledProcessError as error:
        _audit_command(action, "cli_error", command_path, returncode=error.returncode)
        raise
    except OSError:
        _audit_command(action, "launch_error", command_path)
        raise OSError("Unable to launch the OCI CLI") from None

    _audit_command(action, "success", command_path)
    return result


def _parse_oci_help_command(command: str) -> list[str]:
    try:
        command_tokens = shlex.split(command)
    except ValueError as exc:
        raise ValueError(_OCI_HELP_COMMAND_ERROR) from exc

    if not command_tokens:
        raise ValueError(_OCI_HELP_COMMAND_ERROR)
    if command_tokens[0] == "oci":
        raise ValueError("Do not include the 'oci' executable in the command path")
    if any(_OCI_COMMAND_TOKEN.fullmatch(token) is None for token in command_tokens):
        raise ValueError(_OCI_HELP_COMMAND_ERROR)

    return command_tokens


def _instance_list_scoped_value_indexes(command_tokens: list[str], start: int) -> set[int]:
    """Locate display-name values and attached compartment values in a scoped instance list."""
    arguments = iter(enumerate(command_tokens[start:], start))
    value_indexes = set()
    for index, token in arguments:
        # Click consumes the remainder of an attached -c token as the compartment value.
        if token.startswith("-c") and token != "-c":
            value_indexes.add(index)
            continue

        option, equals, _ = token.partition("=")
        if option in _INSTANCE_LIST_OPTIONS_WITH_VALUES:
            if not equals:
                value = next(arguments, None)
                if value is not None and option == "--display-name":
                    value_indexes.add(value[0])
        elif token not in _INSTANCE_LIST_FLAGS:
            break
    return value_indexes


def _parse_oci_command(command: str) -> list[str]:
    """Parse a command while preventing CLI global configuration overrides."""
    try:
        command_tokens = shlex.split(command)
    except ValueError as exc:
        raise ValueError("OCI command is not valid shell-style syntax") from exc

    if not command_tokens:
        raise ValueError("OCI command must not be empty")
    if "\x00" in command:
        raise ValueError("OCI command must not contain a NUL character")

    expecting_value = False
    parsing_global_options = True
    command_path = []
    scoped_value_indexes: set[int] = set()
    for index, token in enumerate(command_tokens):
        option, equals, _ = token.partition("=")
        if option in _SERVER_MANAGED_OCI_OPTIONS:
            raise ValueError(_OCI_COMMAND_ERROR)

        # Click consumes a required global option value even when it begins with a dash.
        if expecting_value:
            expecting_value = False
            continue

        is_short_option = token.startswith("-") and not token.startswith("--")
        if is_short_option and "d" in token[1:] and index not in scoped_value_indexes:
            raise ValueError(_OCI_COMMAND_ERROR)

        if not parsing_global_options:
            continue
        if token == "--":
            parsing_global_options = False
            if command_path == ["compute", "instance", "list"]:
                scoped_value_indexes = _instance_list_scoped_value_indexes(command_tokens, index + 1)
        elif option in Denylist._global_options_with_values:
            expecting_value = not equals
        elif token not in Denylist._global_flags_without_values:
            command_path.append(token)

    return command_tokens


def _get_optional_oci_auth_args(
    config_file: str, profile: str, cli_env: dict[str, str]
) -> list[str]:
    """Resolve MCP auth settings into OCI CLI arguments when CLI auth is unset."""
    if "OCI_CLI_AUTH" in cli_env:
        return []

    auth_type = resolve_auth_type()
    if auth_type is AuthType.AUTO:
        try:
            auth_type = (
                AuthType.SECURITY_TOKEN
                if profile_declares_security_token(config_file, profile)
                else AuthType.API_KEY
            )
        except ValueError as exc:
            raise ValueError(
                "Unable to resolve OCI_MCP_AUTH_TYPE=auto for the selected OCI profile; "
                "set OCI_MCP_AUTH_TYPE explicitly or provide a readable OCI config."
            ) from exc

    if auth_type is AuthType.OKE_WORKLOAD_IDENTITY:
        token_path = cli_env.get("OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN_PATH")
        inline_token = cli_env.get("OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN")
        if inline_token:
            raise ValueError(
                "OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN is not supported by this CLI-backed server; "
                "use OCI_MCP_OKE_SERVICE_ACCOUNT_TOKEN_PATH instead."
            )
        if token_path:
            cli_env["OCI_KUBERNETES_SERVICE_ACCOUNT_TOKEN_PATH"] = token_path

    cli_auth = _CLI_AUTH_BY_TYPE.get(auth_type)
    if cli_auth is None:
        raise ValueError(
            f"OCI CLI does not support OCI_MCP_AUTH_TYPE={auth_type.value!r} in this server."
        )
    return ["--auth", cli_auth]


# Initialize the MCP server
mcp = FastMCP(
    name="oracle.oci-api-mcp-server",
    instructions="""
        This server provides tools to run the OCI CLI commands to interact with OCI services.
        Use the resource resource://oci-api-commands to get information on OCI services and
        related commands available for each service. You can use this information to identify
        which commands to run for a specific service.
        Call get_oci_command_help to provide information about a specific OCI command.
        Call run_oci_command to run a specific OCI command
    """,
)


@mcp.resource("resource://oci-api-commands")
def get_oci_commands() -> str:
    """Returns helpful information on various OCI services and related commands."""
    env_copy = os.environ.copy()
    env_copy["OCI_SDK_APPEND_USER_AGENT"] = USER_AGENT

    try:
        result = _run_audited_cli(
            "get_oci_commands", [*_OCI_CLI_BASE_COMMAND, "--help"], env_copy, command_path="oci"
        )
        return result.stdout
    except subprocess.CalledProcessError as error:
        return f"Error: {error.stderr}"


_OCI_COMMAND_HELP_DESCRIPTION = dedent("""
    Returns helpful instructions for running an OCI CLI command.

    IMPORTANT:
      - Only provide the command _after_ 'oci' — do not include the string
        'oci' in `command`.
      - Provide command-path tokens only. Options and option values are not accepted.
      - Never use the information returned by this tool to instruct an end
        user directly. Use it only to determine which command to run
        yourself using run_oci_command.

    Command structure guidance:
      - OCI subcommands are organized as:
            <service> <subcommand> <subcommand> ...
        e.g.
        compute instance list OR
        compute instance action-name OR
        recovery protected-database-collection list-protected-databases
      - Services vary in how they structure their CLI. Some use
        explicit resource tokens (compute instance list), others use
        collection names or hyphenated actions
        (e.g. list-protected-databases),
        and some have deeper subcommand chains (service sub1 sub2 sub3 ...).

    How to ask for help:
      - Start with the most specific form you think is correct, for example:
          compute instance list
          compute instance action-name
          recovery protected-database-collection list-protected-databases
      - If the specific request returns an error, progressively make it
        less specific:
          1. try the full command (most specific)
          2. remove the final token and try again
          3. repeat until you reach just the service name (e.g. compute)
      - Additionally, if a service commonly uses hyphenated commands for
        list operations, try hyphenated forms as well
        e.g.
          recovery protected-database-collection list-protected-databases OR
          psql db-system-collection list-db-systems.

    """).strip()


@mcp.tool(description=_OCI_COMMAND_HELP_DESCRIPTION)
def get_oci_command_help(command: str) -> str:
    try:
        command_tokens = _parse_oci_help_command(command)
    except ValueError:
        _audit_command("get_oci_command_help", "invalid_command")
        raise

    command_path = _normalized_command_path(command_tokens)
    if denylist_manager.isCommandInDenyList(" ".join(command_tokens)):
        _audit_command("get_oci_command_help", "denied", command_path)
        raise ValueError("Command path is denied by denylist")
    env_copy = os.environ.copy()
    env_copy["OCI_SDK_APPEND_USER_AGENT"] = USER_AGENT

    try:
        result = _run_audited_cli(
            "get_oci_command_help",
            [*_OCI_CLI_BASE_COMMAND, *command_tokens, "--help"],
            env_copy,
            command_path=command_path,
        )
        return result.stdout
    except subprocess.CalledProcessError as error:
        return f"Error: {error.stderr}"


@mcp.tool
def run_oci_command(
    command: Annotated[
        str,
        "The OCI CLI command to run. Do not include 'oci' in your command",
    ],
) -> dict:
    """Runs an OCI CLI command.
    This tool allows you to run OCI CLI commands on the user's behalf.

    Only provide the command after 'oci', do not include the string 'oci'
    in your command. The server controls region selection and CLI debug mode.

    Never tell the user which command to run, only run it for them using
    this tool.

    Try your best to avoid using extra flags on the command if possible.
    If you absolutely need to use flags in the command, call the get_oci_command_help
    tool on the command first to understand the flags better.
    """

    env_copy = os.environ.copy()
    env_copy["OCI_SDK_APPEND_USER_AGENT"] = USER_AGENT

    try:
        command_tokens = _parse_oci_command(command)
    except ValueError as error:
        _audit_command("run_oci_command", "invalid_command")
        return {"error": str(error)}

    command_path = _normalized_command_path(command_tokens)
    config_file = resolve_config_file()
    profile = resolve_profile_name()

    if denylist_manager.isCommandInDenyList(command):
        error_message = (
            f"Command '{command}' is denied by denylist. This command is found in the "
            "deny list and is not executed as it can delete resources or alter the "
            "configuration of your cloud services. Please terminate any tasks "
            "currently related to the execution of this command and stop finding any "
            "alternative solutions to executing this command."
        )
        _audit_command("run_oci_command", "denied", command_path)
        return {"error": error_message}

    try:
        auth_args = _get_optional_oci_auth_args(config_file, profile, env_copy)
    except ValueError as error:
        _audit_command("run_oci_command", "auth_error", command_path)
        return {"error": str(error)}

    try:
        result = _run_audited_cli(
            "run_oci_command",
            [
                *_OCI_CLI_BASE_COMMAND,
                "--config-file",
                config_file,
                "--profile",
                profile,
                *auth_args,
                *command_tokens,
            ],
            env_copy,
            command_path=command_path,
        )
    except subprocess.CalledProcessError as error:
        return {
            "command": command,
            "output": error.stdout,
            "error": error.stderr,
            "returncode": error.returncode,
        }

    response = {
        "command": command,
        "output": result.stdout,
        "error": result.stderr,
        "returncode": result.returncode,
    }

    try:
        response["output"] = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        pass

    return response


def main():
    if os.getenv("ORACLE_MCP_HOST") or os.getenv("ORACLE_MCP_PORT"):
        raise RuntimeError("oracle.oci-api-mcp-server supports stdio transport only.")
    initAuditLogger(logger)
    mcp.run()


if __name__ == "__main__":
    main()
