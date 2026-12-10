"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from unittest.mock import MagicMock

import oci
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "", "false", "TRUE", "1", " true ", "true"])
async def test_tool_annotations_and_availability(server_with_write_setting, setting):
    configured_server = server_with_write_setting(setting)
    read = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    destructive = dict(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)
    additive = dict(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

    expected = {
        "list_container_repositories": read,
        "get_container_repository": read,
        "create_container_repository": additive,
    }
    if setting == "true":
        expected["delete_container_repository"] = destructive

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
    sdk.get_container_repository.return_value.data = oci.artifacts.models.ContainerRepository(id="sample")
    monkeypatch.setattr(configured_server, "get_ocir_client", lambda: sdk)

    async with Client(configured_server.mcp) as client:
        result = await client.call_tool("get_container_repository", {"repository_id": "sample"})

    assert result.structured_content["id"] == "sample"
    sdk.get_container_repository.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("delete_container_repository", {"repository_id": "sample"}),
    ],
)
async def test_denied_write_never_constructs_oci_client(
    server_with_write_setting, monkeypatch, name, arguments
):
    configured_server = server_with_write_setting(None)
    get_client = MagicMock()
    monkeypatch.setattr(configured_server, "get_ocir_client", get_client)

    async with Client(configured_server.mcp) as client:
        with pytest.raises(ToolError, match=f"Unknown tool: {name!r}"):
            await client.call_tool(name, arguments)

    with pytest.raises(ToolError, match="ORACLE_MCP_ENABLE_RESTRICTED_WRITES"):
        getattr(configured_server, name)(**arguments)

    get_client.assert_not_called()
