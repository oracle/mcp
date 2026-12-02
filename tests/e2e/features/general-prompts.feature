# Copyright (c) 2025, Oracle and/or its affiliates.
# Licensed under the Universal Permissive License v1.0 as shown at
# https://oss.oracle.com/licenses/upl.


Feature: OCI MCP Servers
  @mcp-catalog
  Scenario: List the tools available in the agent
    Given the mock OCI services are running
    Then Codex should discover tools from every configured MCP server

