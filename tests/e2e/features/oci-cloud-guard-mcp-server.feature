# Copyright (c) 2026, Oracle and/or its affiliates.
# Licensed under the Universal Permissive License v1.0 as shown at
# https://oss.oracle.com/licenses/upl.


@mcp.oracle-oci-cloud-guard-mcp-server
Feature: OCI Cloud Guard MCP Server
  Scenario: List the Cloud Guard tools available in the agent
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "What cloud guard mcp tools do you have"
    Then the response should contain a list of cloud guard tools available

  Scenario: List Cloud Guard problems
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my active Cloud Guard problems"
    Then the response should contain a list of cloud guard problems

  Scenario: Get Cloud Guard problem details
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my active Cloud Guard problems, then get the details of the first problem in the list"
    Then the response should contain the details of a cloud guard problem
