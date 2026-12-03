"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from behave import then
from codex_runner import result_strings


def require_compute_instance(context, tool):
    result = context.result
    result.require_call(tool)
    for index, call in enumerate(result.calls):
        if call["tool"] != tool or call["server"] != "oracle-oci-compute-instance-agent-mcp-server":
            continue
        identifier = call["arguments"].get("instance_id")
        for previous in result.calls[:index]:
            if (
                previous["server"] == "oracle-oci-compute-mcp-server"
                and previous["tool"] == "list_instances"
                and isinstance(identifier, str)
                and identifier
                and identifier in result_strings(previous["result"])
            ):
                return
    raise AssertionError(f"{tool} must use an instance ID from a preceding successful Compute listing")


@then("the response should contain a list of instance agent command executions")
def step_impl_list_agent_command_executions(context):
    require_compute_instance(context, "list_instance_agent_command_executions")
    result = context.result
    assert result.text, "Response is empty."
    content = result.text.lower()
    assert (
        "ocid1.instanceagentcommand" in content
        or "instance agent command" in content
        or "command executions" in content
    ), "List of instance agent command executions not found."


@then("the response should contain instance agent command execution details")
def step_impl_get_agent_command_execution_details(context):
    require_compute_instance(context, "run_instance_agent_command")
    result = context.result
    assert result.text, "Response is empty."
    content = result.text.lower()
    assert (
        "hello from agent" in content
        or "exit code" in content
        or "succeeded" in content
    ), "Instance agent command execution details not found."
