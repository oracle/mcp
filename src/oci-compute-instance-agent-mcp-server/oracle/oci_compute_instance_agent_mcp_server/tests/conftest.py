"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import importlib.util
import sys
from unittest.mock import MagicMock

import pytest

from oracle.oci_compute_instance_agent_mcp_server import server


@pytest.fixture
def server_with_write_setting(monkeypatch):
    def load_server(setting):
        # Import a fresh module so each setting is applied at server initialization.
        spec = importlib.util.spec_from_file_location(f"{server.__package__}._test_server", server.__file__)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        with monkeypatch.context() as environment:
            if setting is None:
                environment.delenv("ORACLE_MCP_ENABLE_RESTRICTED_WRITES", raising=False)
            else:
                environment.setenv("ORACLE_MCP_ENABLE_RESTRICTED_WRITES", setting)
            spec.loader.exec_module(module)
        return module

    return load_server


@pytest.fixture
def write_enabled_server(server_with_write_setting):
    return server_with_write_setting("true")


@pytest.fixture
def mock_write_client_factory(write_enabled_server, monkeypatch):
    get_client = MagicMock()
    monkeypatch.setattr(write_enabled_server, "get_compute_instance_agent_client", get_client)
    return get_client
