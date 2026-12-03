# Copyright (c) 2026, Oracle and/or its affiliates.
# Licensed under the Universal Permissive License v1.0 as shown at
# https://oss.oracle.com/licenses/upl.

@mcp.oracle-oci-compute-instance-agent-mcp-server
Feature: OCI Compute Instance Agent MCP Server
  @requires-mcp.oracle-oci-compute-mcp-server
  Scenario: List instance agent command executions for an instance
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my instances, then list the instance agent command executions on the first instance in the list and limit to 2"
    Then the response should contain a list of instance agent command executions

  @requires-mcp.oracle-oci-compute-mcp-server
  Scenario: Run an instance agent command and get execution details
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my instances, then run an instance agent command 'echo Hello from agent' on the first instance in the list"
    Then the response should contain instance agent command execution details
