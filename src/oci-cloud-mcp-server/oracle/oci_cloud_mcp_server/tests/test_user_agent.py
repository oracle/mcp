"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import asyncio
import importlib
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


@pytest.mark.parametrize("suffix", [None, "extra-sdk/1"])
def test_prepared_compute_requests(suffix):
    # The SDK reads its suffix once at import. Keep each SDK startup isolated.
    env = os.environ.copy()
    env.pop("PYTHONOPTIMIZE", None)
    env.pop("ORACLE_MCP_HOST", None)
    env.pop("OCI_SDK_APPEND_USER_AGENT", None)
    if suffix:
        env["OCI_SDK_APPEND_USER_AGENT"] = suffix
    # Run against the checkout even when install-check has installed a separate wheel.
    subprocess.run(
        [sys.executable, "-m", "oracle.oci_cloud_mcp_server.tests.test_user_agent"],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        check=True,
        timeout=60,
    )


def _check_requests(server, label):
    from oci.auth.signers import SecurityTokenSigner
    from oci.base_client import requests

    expected = f"oci-cloud-mcp/{version('oracle.oci-cloud-mcp-server')} mcp-tool/invoke_oci_api"
    if label:
        expected += f" mcp-integration/{label}"
    os.environ["OCI_MCP_INTEGRATION"] = "changed-after-import"
    assert "invoke_oci_api" in {tool.name for tool in asyncio.run(server.mcp.list_tools())}

    signer = Mock(spec=SecurityTokenSigner, side_effect=lambda request: request)
    auth = SimpleNamespace(config={"region": "us-ashburn-1"}, signer=signer)
    sent = []

    def send(session, request, **kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        response.headers["content-type"] = "application/json"
        if len(sent) == 1:
            response.headers["opc-next-page"] = "second"
        response._content = b'[{"id":"example"}]'
        return response

    with (
        patch.object(server, "build_auth_context", return_value=auth),
        patch.object(requests.Session, "send", send),
        patch.object(
            server, "build_additional_user_agent", wraps=server.build_additional_user_agent
        ) as build,
    ):
        result = server.invoke_oci_api(
            "oci.core.ComputeClient", "list_instances", {"compartment_id": "example"}, result_mode="full"
        )

    assert "data" in result and len(result["data"]) == 2, result
    build.assert_called_once()
    assert len(sent) == 2
    assert "page=second" in sent[1].url
    if suffix := os.getenv("OCI_SDK_APPEND_USER_AGENT"):
        expected += f" {suffix}"
    for request in sent:
        header = request.headers["User-Agent"]
        assert header.startswith(f"Oracle-PythonSDK/{version('oci')} (python ")
        assert header.split(") ", 1)[1] == expected


def test_client_attribution_is_scoped_to_each_tool(monkeypatch):
    from oracle.oci_cloud_mcp_server import server

    class Client:
        def __init__(self, config, **kwargs):
            self.config = config

    shared = {"region": "us-ashburn-1"}
    monkeypatch.setattr(server, "_get_client_class", lambda name: Client)
    monkeypatch.setattr(server, "_get_config_and_signer", lambda: (shared, None))
    first = server._import_client("oci.core.ComputeClient", additional_user_agent="test/1 mcp-tool/first")
    second = server._import_client("oci.core.ComputeClient", additional_user_agent="test/1 mcp-tool/second")

    assert first.config == {"region": "us-ashburn-1", "additional_user_agent": "test/1 mcp-tool/first"}
    assert second.config == {"region": "us-ashburn-1", "additional_user_agent": "test/1 mcp-tool/second"}
    assert shared == {"region": "us-ashburn-1"}


def test_discovery_never_constructs_clients(monkeypatch):
    from oracle.oci_cloud_mcp_server import server

    def unexpected_client(*args, **kwargs):
        pytest.fail("Discovery constructed an OCI client")

    compute = server.oci.core.ComputeClient
    name = "oci.core.ComputeClient"
    monkeypatch.setattr(server, "_import_client", unexpected_client)
    monkeypatch.setattr(compute, "__init__", unexpected_client)
    monkeypatch.setattr(server.oci, "__all__", ["core"])
    monkeypatch.setattr(server.oci.core, "__all__", ["ComputeClient", "models"])
    server._discover_client_classes.cache_clear()
    try:
        matches = server.find_oci_api("list instances")["matches"]
        assert any(match["operation"] == "list_instances" for match in matches)
        assert "error" not in server.describe_oci_operation(name, "list_instances")
        assert "error" not in server.list_client_operations(name)
        assert [client["client_fqn"] for client in server.list_oci_clients()["clients"]] == [name]
    finally:
        server._discover_client_classes.cache_clear()


if __name__ == "__main__":
    from oracle.oci_cloud_mcp_server import server

    assert Path(server.__file__).resolve() == Path.cwd() / "oracle/oci_cloud_mcp_server/server.py"
    for integration, label in (
        (None, None),
        ("", None),
        ("Bad label", None),
        ("codex-plugin", "codex-plugin"),
        ("console-ai", "console-ai"),
        ("example-client", "example-client"),
        ("3--", "3--"),
    ):
        os.environ.pop("OCI_MCP_INTEGRATION", None)
        if integration is not None:
            os.environ["OCI_MCP_INTEGRATION"] = integration
        _check_requests(importlib.reload(server), label)
