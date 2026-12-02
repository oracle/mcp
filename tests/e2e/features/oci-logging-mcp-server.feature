# Copyright (c) 2026, Oracle and/or its affiliates.
# Licensed under the Universal Permissive License v1.0 as shown at
# https://oss.oracle.com/licenses/upl.


@mcp.oracle-oci-logging-mcp-server
Feature: OCI Logging MCP Server
  Scenario: List the logging tools available in the agent
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "What logging mcp tools do you have"
    Then the response should contain a list of logging tools available

  Scenario: List log groups
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my log groups"
    Then the response should contain a list of log groups

  Scenario: Get log group details
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list my log groups, then get the details of the first log group in the list"
    Then the response should contain the details of a log group

  Scenario: List logs in a log group
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "list the logs in log group ocid1.loggroup.oc1..mock-lg-1"
    Then the response should contain a list of logs

  Scenario: Get log details
    Given the mock OCI services are running
    And the Codex CLI is configured with OCI tools
    When I send a request with the prompt "get the details of log ocid1.log.oc1..mock-log-1 in log group ocid1.loggroup.oc1..mock-lg-1"
    Then the response should contain the details of a log
