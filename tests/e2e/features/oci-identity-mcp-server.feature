# Copyright (c) 2026, Oracle and/or its affiliates.
# Licensed under the Universal Permissive License v1.0 as shown at
# https://oss.oracle.com/licenses/upl.


@mcp.oracle-oci-identity-mcp-server
Feature: OCI Identity MCP Server
  Scenario: List the identity tools available in the agent
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "What identity mcp tools do you have"
    Then the response should contain a list of identity tools available

  Scenario: List compartments
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my compartments"
    Then the response should contain a list of compartments

  Scenario: Get tenancy details
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "get my tenancy details"
    Then the response should contain the details of a tenancy

  Scenario: List availability domains
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list availability domains"
    Then the response should contain a list of availability domains

  Scenario: Get current user
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "show me my user details"
    Then the response should contain the details of a user

  Scenario: List subscribed regions
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my subscribed regions"
    Then the response should contain a list of regions
