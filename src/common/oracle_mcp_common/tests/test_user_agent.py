"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from enum import Enum

import pytest

from oracle_mcp_common import build_additional_user_agent


def test_server_only_uses_package_metadata_and_ignores_environment(monkeypatch):
    monkeypatch.setenv("OCI_MCP_INTEGRATION", "codex-plugin")
    assert build_additional_user_agent("oracle.oci-cloud-mcp-server", "2.4.0") == "oci-cloud-mcp/2.4.0"


@pytest.mark.parametrize(
    ("project", "expected"),
    [
        ("oracle.example-mcp", "example-mcp"),
        ("example-mcp-server", "example-mcp"),
        ("example.oracle.test-server-tools", "example.oracle.test-server-tools"),
    ],
)
def test_only_removes_leading_namespace_and_trailing_server(project, expected):
    assert build_additional_user_agent(project, "1.0rc1+build.2") == f"{expected}/1.0rc1+build.2"


def test_tool_precedes_integration():
    result = build_additional_user_agent(
        "oracle.oci-cloud-mcp-server", "2.4.0", tool_name="invoke_oci_api", integration="codex-plugin"
    )
    assert result == "oci-cloud-mcp/2.4.0 mcp-tool/invoke_oci_api mcp-integration/codex-plugin"


@pytest.mark.parametrize("tool_name", [None, "", "two words", "a/b", "a\r\nb", "a\n", "café", "a" * 129])
def test_missing_or_invalid_tool_keeps_valid_integration(tool_name):
    result = build_additional_user_agent("example", "1.0", tool_name=tool_name, integration="console-ai")
    assert result == "example/1.0 mcp-integration/console-ai"


@pytest.mark.parametrize("integration", ["x", "3rd-party", "example-client-2", "a" * 64])
def test_integration_names_need_no_registration(integration):
    result = build_additional_user_agent("example", "1", integration=integration)
    assert result == f"example/1 mcp-integration/{integration}"


@pytest.mark.parametrize(
    "integration",
    [
        None,
        "",
        "-plugin",
        "Codex-Plugin",
        " console-ai",
        "console ai",
        "codex-plugin\n",
        "client\r\nother",
        "my_app",
        "my.app",
        "my/app",
        "café",
        "a" * 65,
    ],
)
def test_missing_or_invalid_integration_keeps_valid_tool(integration):
    result = build_additional_user_agent(
        "example", "1.0", tool_name="List_2.0-items", integration=integration
    )
    assert result == "example/1.0 mcp-tool/List_2.0-items"


def test_string_enum_labels_use_the_validated_values():
    class Tool(str, Enum):
        INVOKE = "invoke_oci_api"

    class Integration(str, Enum):
        CODEX = "codex-plugin"

    result = build_additional_user_agent("example", "1", tool_name=Tool.INVOKE, integration=Integration.CODEX)
    assert result == "example/1 mcp-tool/invoke_oci_api mcp-integration/codex-plugin"


@pytest.mark.parametrize("name", ["x", "x" * 128])
def test_tool_name_length_limits_are_inclusive(name):
    assert build_additional_user_agent("example", "1", tool_name=name) == f"example/1 mcp-tool/{name}"
