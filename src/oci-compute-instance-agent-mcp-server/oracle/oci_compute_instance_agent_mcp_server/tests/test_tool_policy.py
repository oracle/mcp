"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from unittest.mock import MagicMock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "", "false", "TRUE", "1", " true ", "true"])
async def test_tool_annotations_and_availability(server_with_write_setting, setting):
    configured_server = server_with_write_setting(setting)
    read = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    destructive = dict(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

    expected = {
        "list_instance_agent_command_executions": read,
    }
    if setting == "true":
        expected["run_instance_agent_command"] = destructive

    async with Client(configured_server.mcp) as client:
        tools = await client.list_tools()

    assert {
        tool.name: tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else None
        for tool in tools
    } == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "true"])
async def test_read_in_both_modes(server_with_write_setting, monkeypatch, setting):
    configured_server = server_with_write_setting(setting)
    sdk = MagicMock()
    sdk.list_instance_agent_command_executions.return_value.data = []
    sdk.list_instance_agent_command_executions.return_value.has_next_page = False
    monkeypatch.setattr(configured_server, "get_compute_instance_agent_client", lambda: sdk)

    async with Client(configured_server.mcp) as client:
        result = await client.call_tool(
            "list_instance_agent_command_executions",
            {"compartment_id": "compartment", "instance_id": "sample"},
        )

    assert result.structured_content == {"result": []}
    sdk.list_instance_agent_command_executions.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        (
            "run_instance_agent_command",
            {
                "compartment_id": "compartment",
                "instance_id": "sample",
                "display_name": "test",
                "script": "",
                "execution_time_out_in_seconds": 30,
            },
        ),
    ],
)
async def test_denied_write_never_constructs_oci_client(
    server_with_write_setting, monkeypatch, name, arguments
):
    configured_server = server_with_write_setting(None)
    get_client = MagicMock()
    monkeypatch.setattr(configured_server, "get_compute_instance_agent_client", get_client)

    async with Client(configured_server.mcp) as client:
        with pytest.raises(ToolError, match=f"Unknown tool: {name!r}"):
            await client.call_tool(name, arguments)

    with pytest.raises(ToolError, match="ORACLE_MCP_ENABLE_RESTRICTED_WRITES"):
        getattr(configured_server, name)(**arguments)

    get_client.assert_not_called()
