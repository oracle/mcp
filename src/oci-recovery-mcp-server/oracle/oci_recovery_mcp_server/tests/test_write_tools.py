"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.

Contracts and safeguards for the four Recovery Service write tools.
"""

import json
import logging
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import oci
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

from oracle.oci_recovery_mcp_server import clients, logging_setup, telemetry, write_tools
from oracle.oci_recovery_mcp_server.app import mcp

COMPARTMENT = "ocid1.compartment.oc1..example"
TENANCY = "ocid1.tenancy.oc1..example"
POLICY = "ocid1.protectionpolicy.oc1..example"
RSS = "ocid1.recoveryservicesubnet.oc1..example"
VCN = "ocid1.vcn.oc1..example"
SUBNET = "ocid1.subnet.oc1..example"
NSG = "ocid1.networksecuritygroup.oc1..example"


@pytest.fixture
def recovery_client(monkeypatch):
    client = MagicMock()
    client.delete_protection_policy.return_value = SimpleNamespace(headers={})
    client.delete_recovery_service_subnet.return_value = SimpleNamespace(headers={})
    monkeypatch.setattr(clients, "get_recovery_client", lambda *a, **kw: client)
    return client


def test_create_protection_policy_passes_sdk_details_and_returns_model(recovery_client):
    resource = oci.recovery.models.ProtectionPolicy(
        id=POLICY,
        compartment_id=COMPARTMENT,
        display_name="test-policy",
        backup_retention_period_in_days=14,
    )
    recovery_client.create_protection_policy.return_value = SimpleNamespace(data=resource)

    result = write_tools.create_protection_policy(
        COMPARTMENT,
        "test-policy",
        14,
        must_enforce_cloud_locality=True,
        freeform_tags={"purpose": "test"},
        defined_tags={"ns": {"key": "value"}},
        opc_retry_token="stable-token",
        region="us-ashburn-1",
    )

    details = recovery_client.create_protection_policy.call_args.args[0]
    assert isinstance(details, oci.recovery.models.CreateProtectionPolicyDetails)
    assert (
        details.compartment_id,
        details.display_name,
        details.backup_retention_period_in_days,
    ) == (COMPARTMENT, "test-policy", 14)
    assert details.must_enforce_cloud_locality is True
    assert details.freeform_tags == {"purpose": "test"}
    assert details.defined_tags == {"ns": {"key": "value"}}
    assert recovery_client.create_protection_policy.call_args.kwargs == {"opc_retry_token": "stable-token"}
    assert result.id == POLICY


def test_create_recovery_service_subnet_passes_sdk_details_and_returns_model(
    recovery_client,
):
    resource = oci.recovery.models.RecoveryServiceSubnet(
        id=RSS,
        compartment_id=COMPARTMENT,
        display_name="test-rss",
        vcn_id=VCN,
        subnets=[SUBNET],
    )
    recovery_client.create_recovery_service_subnet.return_value = SimpleNamespace(data=resource)

    result = write_tools.create_recovery_service_subnet(
        COMPARTMENT,
        "test-rss",
        VCN,
        [SUBNET],
        nsg_ids=[NSG],
        freeform_tags={"purpose": "test"},
        defined_tags={"ns": {"key": "value"}},
        opc_retry_token="stable-token",
        region="us-ashburn-1",
    )

    details = recovery_client.create_recovery_service_subnet.call_args.args[0]
    assert isinstance(details, oci.recovery.models.CreateRecoveryServiceSubnetDetails)
    assert (
        details.compartment_id,
        details.display_name,
        details.vcn_id,
        details.subnets,
    ) == (COMPARTMENT, "test-rss", VCN, [SUBNET])
    assert details.nsg_ids == [NSG]
    assert details.freeform_tags == {"purpose": "test"}
    assert details.defined_tags == {"ns": {"key": "value"}}
    assert recovery_client.create_recovery_service_subnet.call_args.kwargs == {
        "opc_retry_token": "stable-token"
    }
    assert result.id == RSS


@pytest.mark.parametrize(
    "call",
    [
        lambda: write_tools.create_protection_policy("bad", "name", 14, "token"),
        lambda: write_tools.create_protection_policy(COMPARTMENT, " ", 14, "token"),
        lambda: write_tools.create_protection_policy(COMPARTMENT, "name", 0, "token"),
        lambda: write_tools.create_protection_policy(COMPARTMENT, "name", 13, "token"),
        lambda: write_tools.create_protection_policy(COMPARTMENT, "name", 96, "token"),
        lambda: write_tools.create_protection_policy(COMPARTMENT, "name", 14, " "),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", "bad", [SUBNET], "token"),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, [], "token"),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, [SUBNET, SUBNET], "token"),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, ["bad"], "token"),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, [SUBNET], " "),
        lambda: write_tools.create_recovery_service_subnet(
            COMPARTMENT, "name", VCN, [SUBNET], "token", nsg_ids=[NSG] * 6
        ),
        lambda: write_tools.create_recovery_service_subnet(
            COMPARTMENT, "name", VCN, [SUBNET], "token", nsg_ids=["bad"]
        ),
    ],
)
def test_create_rejects_invalid_input_before_oci_call(call, recovery_client):
    with pytest.raises(ValueError):
        call()
    recovery_client.create_protection_policy.assert_not_called()
    recovery_client.create_recovery_service_subnet.assert_not_called()


def test_policy_retry_after_ambiguous_timeout_reuses_caller_token(recovery_client):
    resource = oci.recovery.models.ProtectionPolicy(
        id=POLICY,
        compartment_id=COMPARTMENT,
        display_name="policy",
        backup_retention_period_in_days=14,
    )
    recovery_client.create_protection_policy.side_effect = [
        TimeoutError("connection lost after send"),
        SimpleNamespace(data=resource),
    ]
    with pytest.raises(TimeoutError):
        write_tools.create_protection_policy(COMPARTMENT, "policy", 14, "same-token")
    result = write_tools.create_protection_policy(COMPARTMENT, "policy", 14, "same-token")
    assert result.id == POLICY
    assert recovery_client.create_protection_policy.call_count == 2
    for call in recovery_client.create_protection_policy.call_args_list:
        assert call.kwargs["opc_retry_token"] == "same-token"
        assert call.args[0].display_name == "policy"


def test_invalid_create_call_does_not_leave_telemetry_context(recovery_client):
    with pytest.raises(TypeError, match="unexpected keyword"):
        write_tools.create_protection_policy(
            COMPARTMENT, "policy", 14, "token", unknown_parameter="value"
        )
    recovery_client.create_protection_policy.assert_not_called()
    assert telemetry._MCP_REQUEST_ID_CONTEXT.get() is None


@pytest.mark.parametrize("compartment", [COMPARTMENT, TENANCY])
def test_create_accepts_root_compartment_for_both_resources(compartment, recovery_client):
    recovery_client.create_protection_policy.return_value = SimpleNamespace(
        data=oci.recovery.models.ProtectionPolicy(id=POLICY, compartment_id=compartment)
    )
    recovery_client.create_recovery_service_subnet.return_value = SimpleNamespace(
        data=oci.recovery.models.RecoveryServiceSubnet(id=RSS, compartment_id=compartment)
    )
    write_tools.create_protection_policy(compartment, "policy", 14, "policy-token")
    write_tools.create_recovery_service_subnet(compartment, "rss", VCN, [SUBNET], "rss-token")
    assert recovery_client.create_protection_policy.call_args.args[0].compartment_id == compartment
    assert recovery_client.create_recovery_service_subnet.call_args.args[0].compartment_id == compartment


@pytest.mark.parametrize(
    "resource_id,get_name,delete_name,call",
    [
        (
            POLICY,
            "get_protection_policy",
            "delete_protection_policy",
            lambda: write_tools.delete_protection_policy(POLICY, "expected", COMPARTMENT),
        ),
        (
            RSS,
            "get_recovery_service_subnet",
            "delete_recovery_service_subnet",
            lambda: write_tools.delete_recovery_service_subnet(RSS, "expected", COMPARTMENT),
        ),
    ],
)
def test_delete_checks_target_and_passes_etag(resource_id, get_name, delete_name, call, recovery_client):
    getattr(recovery_client, get_name).return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT),
        headers={"etag": "current-version"},
    )
    assert call() == {"id": resource_id, "status": "DELETE_REQUESTED"}
    delete_call = getattr(recovery_client, delete_name).call_args
    assert delete_call.kwargs[f"{get_name.removeprefix('get_')}_id"] == resource_id
    assert delete_call.kwargs["if_match"] == "current-version"
    assert isinstance(delete_call.kwargs["retry_strategy"], oci.retry.NoneRetryStrategy)
    getattr(recovery_client, delete_name).assert_called_once()


@pytest.mark.parametrize(
    "resource_id,get_name,delete_name,call",
    [
        (
            POLICY,
            "get_protection_policy",
            "delete_protection_policy",
            lambda compartment: write_tools.delete_protection_policy(POLICY, "expected", compartment),
        ),
        (
            RSS,
            "get_recovery_service_subnet",
            "delete_recovery_service_subnet",
            lambda compartment: write_tools.delete_recovery_service_subnet(RSS, "expected", compartment),
        ),
    ],
)
def test_delete_accepts_root_compartment_and_returns_work_request(
    resource_id, get_name, delete_name, call, recovery_client
):
    getattr(recovery_client, get_name).return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="expected", compartment_id=TENANCY),
        headers={"etag": "current-version"},
    )
    getattr(recovery_client, delete_name).return_value = SimpleNamespace(
        headers={"opc-work-request-id": "wr-synthetic"}
    )
    assert call(TENANCY) == {
        "id": resource_id,
        "status": "DELETE_REQUESTED",
        "work_request_id": "wr-synthetic",
    }
    getattr(recovery_client, delete_name).assert_called_once()
    with pytest.raises(ValueError, match="compartment"):
        call(COMPARTMENT)


def test_delete_accepts_alternate_recovery_policy_ocid(recovery_client):
    alternate_id = "ocid1.recoveryservicepolicy.region1..example"
    recovery_client.get_protection_policy.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT), headers={"etag": "v1"}
    )
    assert write_tools.delete_protection_policy(alternate_id, "expected", COMPARTMENT)["id"] == alternate_id
    delete_call = recovery_client.delete_protection_policy.call_args
    assert delete_call.kwargs["protection_policy_id"] == alternate_id
    assert delete_call.kwargs["if_match"] == "v1"
    assert isinstance(delete_call.kwargs["retry_strategy"], oci.retry.NoneRetryStrategy)


@pytest.mark.parametrize(
    "resource_id,get_name,delete_name,call",
    [
        (
            POLICY,
            "get_protection_policy",
            "delete_protection_policy",
            lambda: write_tools.delete_protection_policy(POLICY, "expected", COMPARTMENT),
        ),
        (
            RSS,
            "get_recovery_service_subnet",
            "delete_recovery_service_subnet",
            lambda: write_tools.delete_recovery_service_subnet(RSS, "expected", COMPARTMENT),
        ),
    ],
)
@pytest.mark.parametrize(
    "transport_error",
    [TimeoutError("response timed out"), oci.exceptions.RequestException("connection lost")],
)
def test_delete_timeout_reports_unknown_without_replay(
    resource_id, get_name, delete_name, call, transport_error, recovery_client
):
    getattr(recovery_client, get_name).return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT),
        headers={"etag": "current-version"},
    )
    getattr(recovery_client, delete_name).side_effect = [
        transport_error,
        oci.exceptions.ServiceError(404, "NotAuthorizedOrNotFound", {}, "not found"),
    ]
    result = call()
    assert result["id"] == resource_id
    assert result["status"] == "DELETE_OUTCOME_UNKNOWN"
    assert "Check the resource state" in result["message"]
    delete = getattr(recovery_client, delete_name)
    delete.assert_called_once()
    assert delete.call_args.kwargs["if_match"] == "current-version"
    assert isinstance(delete.call_args.kwargs["retry_strategy"], oci.retry.NoneRetryStrategy)


@pytest.mark.parametrize(
    "get_name,call",
    [
        (
            "get_protection_policy",
            lambda: write_tools.delete_protection_policy(POLICY, "expected", COMPARTMENT),
        ),
        (
            "get_recovery_service_subnet",
            lambda: write_tools.delete_recovery_service_subnet(RSS, "expected", COMPARTMENT),
        ),
    ],
)
def test_oci_sdk_delete_does_not_replay_after_timeout(get_name, call, monkeypatch):
    sdk_client = object.__new__(oci.recovery.DatabaseRecoveryClient)
    sdk_client.base_client = MagicMock()
    sdk_client.retry_strategy = None
    sdk_client.circuit_breaker_callback = None
    sdk_client.base_client.get_preferred_retry_strategy.side_effect = (
        lambda **kwargs: kwargs["operation_retry_strategy"]
    )
    sdk_client.base_client.call_api.side_effect = [
        oci.exceptions.RequestException("response timed out"),
        oci.exceptions.ServiceError(404, "NotAuthorizedOrNotFound", {}, "not found"),
    ]
    setattr(
        sdk_client,
        get_name,
        MagicMock(
            return_value=SimpleNamespace(
                data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT),
                headers={"etag": "current-version"},
            )
        ),
    )
    monkeypatch.setattr(clients, "get_recovery_client", lambda *a, **kw: sdk_client)
    assert call()["status"] == "DELETE_OUTCOME_UNKNOWN"
    sdk_client.base_client.call_api.assert_called_once()


@pytest.mark.parametrize(
    "data,headers",
    [
        (
            SimpleNamespace(display_name="other", compartment_id=COMPARTMENT),
            {"etag": "v1"},
        ),
        (
            SimpleNamespace(display_name="expected", compartment_id="ocid1.compartment.oc1..other"),
            {"etag": "v1"},
        ),
        (SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT), {}),
        (
            SimpleNamespace(
                display_name="expected",
                compartment_id=COMPARTMENT,
                is_predefined_policy=True,
            ),
            {"etag": "v1"},
        ),
    ],
)
def test_delete_refuses_changed_or_unconditional_target(data, headers, recovery_client):
    recovery_client.get_protection_policy.return_value = SimpleNamespace(data=data, headers=headers)
    with pytest.raises(ValueError):
        write_tools.delete_protection_policy(POLICY, "expected", COMPARTMENT)
    recovery_client.delete_protection_policy.assert_not_called()


@pytest.mark.parametrize(
    "call",
    [
        lambda: write_tools.delete_protection_policy("bad", "expected", COMPARTMENT),
        lambda: write_tools.delete_protection_policy(POLICY, "expected", "bad"),
        lambda: write_tools.delete_protection_policy(POLICY, " ", COMPARTMENT),
        lambda: write_tools.delete_recovery_service_subnet("bad", "expected", COMPARTMENT),
        lambda: write_tools.delete_recovery_service_subnet(RSS, "expected", "bad"),
    ],
)
def test_delete_rejects_invalid_input_before_oci_call(call, recovery_client):
    with pytest.raises(ValueError):
        call()
    recovery_client.get_protection_policy.assert_not_called()
    recovery_client.get_recovery_service_subnet.assert_not_called()


def test_sdk_failures_propagate(recovery_client):
    recovery_client.create_protection_policy.side_effect = RuntimeError("create failed")
    with pytest.raises(RuntimeError, match="create failed"):
        write_tools.create_protection_policy(COMPARTMENT, "name", 14, "token")
    recovery_client.get_recovery_service_subnet.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="name", compartment_id=COMPARTMENT),
        headers={"etag": "v1"},
    )
    recovery_client.delete_recovery_service_subnet.side_effect = RuntimeError("in use")
    with pytest.raises(RuntimeError, match="in use"):
        write_tools.delete_recovery_service_subnet(RSS, "name", COMPARTMENT)


@pytest.mark.parametrize("tool_name", ["create_protection_policy", "create_recovery_service_subnet"])
def test_create_audit_logs_omit_tags_and_raw_body(tool_name, recovery_client, monkeypatch, caplog):
    sentinel = "synthetic-sensitive-tag-value"
    if tool_name == "create_protection_policy":
        recovery_client.create_protection_policy.return_value = SimpleNamespace(
            data=oci.recovery.models.ProtectionPolicy(id=POLICY, compartment_id=COMPARTMENT)
        )
    else:
        recovery_client.create_recovery_service_subnet.return_value = SimpleNamespace(
            data=oci.recovery.models.RecoveryServiceSubnet(id=RSS, compartment_id=COMPARTMENT)
        )
    monkeypatch.setattr(
        clients,
        "get_recovery_client",
        lambda *a, **kw: telemetry._wrap_oci_client(
            recovery_client, request_id=kw["request_id"], client_name="recovery"
        ),
    )
    with caplog.at_level(logging.INFO, logger=logging_setup.logger.name):
        if tool_name == "create_protection_policy":
            write_tools.create_protection_policy(
                COMPARTMENT,
                "policy",
                14,
                "retry-token",
                freeform_tags={"purpose": sentinel},
                defined_tags={"namespace": {"purpose": sentinel}},
            )
        else:
            write_tools.create_recovery_service_subnet(
                COMPARTMENT,
                "rss",
                VCN,
                [SUBNET],
                "retry-token",
                freeform_tags={"purpose": sentinel},
                defined_tags={"namespace": {"purpose": sentinel}},
            )
    records = [json.loads(record.message) for record in caplog.records if record.message.startswith("{")]
    starts = [record for record in records if record["phase"] == "start"]
    assert {record["event"] for record in starts} == {"tool_call", "oci_call"}
    assert len({record["request_id"] for record in starts}) == 1
    assert all(record["payload"]["target"]["compartment_id"] == COMPARTMENT for record in starts)
    assert all("args" not in record["payload"] and "kwargs" not in record["payload"] for record in starts)
    assert sentinel not in "\n".join(record.message for record in caplog.records)
    assert "retry-token" not in "\n".join(record.message for record in caplog.records)


@pytest.mark.parametrize("tool_name", ["create_protection_policy", "create_recovery_service_subnet"])
@pytest.mark.parametrize("status,service_code", [(400, "InvalidParameter"), (409, "InvalidatedRetryToken")])
def test_create_error_audit_omits_echoed_tag(
    tool_name, status, service_code, recovery_client, monkeypatch, caplog
):
    sentinel = "synthetic-sensitive-tag-value"
    service_error = oci.exceptions.ServiceError(
        status=status,
        code=service_code,
        headers={"opc-request-id": "service-request-123"},
        message=f"Rejected tag {sentinel}",
    )
    getattr(recovery_client, tool_name).side_effect = service_error
    monkeypatch.setattr(
        clients,
        "get_recovery_client",
        lambda *a, **kw: telemetry._wrap_oci_client(
            recovery_client, request_id=kw["request_id"], client_name="recovery"
        ),
    )
    with caplog.at_level(logging.INFO, logger=logging_setup.logger.name):
        with pytest.raises(ToolError) as error:
            if tool_name == "create_protection_policy":
                write_tools.create_protection_policy(
                    COMPARTMENT, "policy", 14, "retry-token", freeform_tags={"purpose": sentinel}
                )
            else:
                write_tools.create_recovery_service_subnet(
                    COMPARTMENT, "rss", VCN, [SUBNET], "retry-token", freeform_tags={"purpose": sentinel}
                )
    assert sentinel not in str(error.value)
    if service_code == "InvalidatedRetryToken":
        assert "Check whether the original create took effect" in str(error.value)
        assert "fresh opc_retry_token only if another create is needed" in str(error.value)
        assert "Reuse the same opc_retry_token" not in str(error.value)
    else:
        assert "Reuse the same opc_retry_token if retrying" in str(error.value)
    records = [json.loads(record.message) for record in caplog.records if record.message.startswith("{")]
    errors = [record for record in records if record["phase"] == "error"]
    assert {record["event"] for record in errors} == {"tool_call", "oci_call"}
    assert len({record["request_id"] for record in errors}) == 1
    for record in errors:
        payload = record["payload"]
        assert payload["status"] == status
        assert payload["service_code"] == service_code
        assert payload["opc_request_id"] == "service-request-123"
        assert "error" not in payload and "traceback" not in payload
    assert sentinel not in "\n".join(record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_stdio_create_errors_omit_echoed_tags_from_response_and_stderr(tmp_path):
    """Exercise FastMCP's actual stdio error path with an offline OCI rejection."""
    sentinel = "synthetic-sensitive-tag-value"
    script = tmp_path / "rejected_create_server.py"
    script.write_text(
        "\n".join(
            [
                "import oci",
                "from unittest.mock import MagicMock",
                "from oracle.oci_recovery_mcp_server import auth, clients, server",
                "def get_client(*args, **kwargs):",
                "    client = MagicMock()",
                "    error = oci.exceptions.ServiceError(",
                "        400, 'InvalidParameter', {'opc-request-id': 'service-request-123'},",
                f"        'Rejected tag {sentinel}'",
                "    )",
                "    client.create_protection_policy.side_effect = error",
                "    client.create_recovery_service_subnet.side_effect = error",
                "    return client",
                "clients.get_recovery_client = get_client",
                "auth._resolved_auth_type_label = lambda: 'test'",
                "server.main()",
            ]
        ),
        encoding="utf-8",
    )
    stderr_file = tmp_path / "stderr.log"
    env = os.environ.copy()
    env.pop("ORACLE_MCP_HOST", None)
    env.pop("ORACLE_MCP_PORT", None)
    env.update(
        ORACLE_MCP_STATE_DIR=str(tmp_path / "state"),
        ORACLE_MCP_LOG_TO_STDOUT="1",
    )
    transport = StdioTransport(
        command=sys.executable,
        args=[str(script)],
        cwd=os.getcwd(),
        env=env,
        keep_alive=False,
        log_file=stderr_file,
    )
    async with Client(transport) as client:
        for tool_name, arguments in (
            (
                "create_protection_policy",
                {
                    "compartment_id": COMPARTMENT,
                    "display_name": "policy",
                    "backup_retention_period_in_days": 14,
                    "opc_retry_token": "retry-token",
                    "freeform_tags": {"purpose": sentinel},
                },
            ),
            (
                "create_recovery_service_subnet",
                {
                    "compartment_id": COMPARTMENT,
                    "display_name": "rss",
                    "vcn_id": VCN,
                    "subnets": [SUBNET],
                    "opc_retry_token": "retry-token",
                    "freeform_tags": {"purpose": sentinel},
                },
            ),
        ):
            result = await client.call_tool(tool_name, arguments, raise_on_error=False)
            assert result.is_error
            response = str(result)
            assert "InvalidParameter" in response
            assert "service-request-123" in response
            assert sentinel not in response
    stderr = stderr_file.read_text(encoding="utf-8")
    assert "Error calling tool" in stderr
    assert "service-request-123" in stderr
    assert sentinel not in stderr


@pytest.mark.asyncio
async def test_write_tools_are_registered_with_protocol_schemas(recovery_client):
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    assert {
        "create_protection_policy",
        "delete_protection_policy",
        "create_recovery_service_subnet",
        "delete_recovery_service_subnet",
    } <= tools.keys()
    assert {"compartment_id", "display_name", "backup_retention_period_in_days", "opc_retry_token"} <= set(
        tools["create_protection_policy"].input_schema["required"]
    )
    assert "opc_retry_token" in tools["create_recovery_service_subnet"].input_schema["required"]
    retention = tools["create_protection_policy"].input_schema["properties"]["backup_retention_period_in_days"]
    assert retention["minimum"] == 14
    assert retention["maximum"] == 95
    assert {"expected_display_name", "expected_compartment_id"} <= set(
        tools["delete_recovery_service_subnet"].input_schema["required"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("days,valid", [(13, False), (14, True), (95, True), (96, False)])
async def test_policy_retention_bounds_are_enforced_before_oci(days, valid, recovery_client):
    recovery_client.create_protection_policy.return_value = SimpleNamespace(
        data=oci.recovery.models.ProtectionPolicy(
            id=POLICY,
            compartment_id=COMPARTMENT,
            display_name="policy",
            backup_retention_period_in_days=days,
        )
    )
    async with Client(mcp) as client:
        result = await client.call_tool(
            "create_protection_policy",
            {
                "compartment_id": COMPARTMENT,
                "display_name": "policy",
                "backup_retention_period_in_days": days,
                "opc_retry_token": "stable-token",
            },
            raise_on_error=False,
        )
    assert result.is_error is not valid
    if valid:
        assert recovery_client.create_protection_policy.call_args.args[0].backup_retention_period_in_days == days
    else:
        recovery_client.create_protection_policy.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_delete_timeout_reports_unknown_for_both_resources(recovery_client):
    for get_name, delete_name in (
        ("get_protection_policy", "delete_protection_policy"),
        ("get_recovery_service_subnet", "delete_recovery_service_subnet"),
    ):
        getattr(recovery_client, get_name).return_value = SimpleNamespace(
            data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT),
            headers={"etag": "current-version"},
        )
        getattr(recovery_client, delete_name).side_effect = TimeoutError("response timed out")
    async with Client(mcp) as client:
        for tool_name, resource_id, id_parameter in (
            ("delete_protection_policy", POLICY, "protection_policy_id"),
            ("delete_recovery_service_subnet", RSS, "recovery_service_subnet_id"),
        ):
            result = await client.call_tool(
                tool_name,
                {
                    id_parameter: resource_id,
                    "expected_display_name": "expected",
                    "expected_compartment_id": COMPARTMENT,
                },
                raise_on_error=False,
            )
            assert not result.is_error
            assert result.structured_content["id"] == resource_id
            assert result.structured_content["status"] == "DELETE_OUTCOME_UNKNOWN"
    recovery_client.delete_protection_policy.assert_called_once()
    recovery_client.delete_recovery_service_subnet.assert_called_once()


@pytest.mark.asyncio
async def test_write_tools_serialize_create_and_delete_results_over_mcp(
    recovery_client,
):
    recovery_client.create_protection_policy.return_value = SimpleNamespace(
        data=oci.recovery.models.ProtectionPolicy(
            id=POLICY,
            compartment_id=COMPARTMENT,
            display_name="policy",
            backup_retention_period_in_days=14,
        )
    )
    recovery_client.create_recovery_service_subnet.return_value = SimpleNamespace(
        data=oci.recovery.models.RecoveryServiceSubnet(
            id=RSS,
            compartment_id=COMPARTMENT,
            display_name="rss",
            vcn_id=VCN,
            subnets=[SUBNET],
        )
    )
    recovery_client.get_protection_policy.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="policy", compartment_id=COMPARTMENT),
        headers={"etag": "v1"},
    )
    recovery_client.get_recovery_service_subnet.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="rss", compartment_id=COMPARTMENT),
        headers={"etag": "v2"},
    )
    recovery_client.delete_protection_policy.return_value = SimpleNamespace(
        headers={"opc-work-request-id": "policy-work-request"}
    )
    recovery_client.delete_recovery_service_subnet.return_value = SimpleNamespace(
        headers={"opc-work-request-id": "subnet-work-request"}
    )

    async with Client(mcp) as client:
        policy = await client.call_tool(
            "create_protection_policy",
            {
                "compartment_id": COMPARTMENT,
                "display_name": "policy",
                "backup_retention_period_in_days": 14,
                "opc_retry_token": "policy-token",
            },
        )
        rss = await client.call_tool(
            "create_recovery_service_subnet",
            {
                "compartment_id": COMPARTMENT,
                "display_name": "rss",
                "vcn_id": VCN,
                "subnets": [SUBNET],
                "opc_retry_token": "subnet-token",
            },
        )
        deleted_policy = await client.call_tool(
            "delete_protection_policy",
            {
                "protection_policy_id": POLICY,
                "expected_display_name": "policy",
                "expected_compartment_id": COMPARTMENT,
            },
        )
        deleted_rss = await client.call_tool(
            "delete_recovery_service_subnet",
            {
                "recovery_service_subnet_id": RSS,
                "expected_display_name": "rss",
                "expected_compartment_id": COMPARTMENT,
            },
        )

    assert policy.structured_content["id"] == POLICY
    assert rss.structured_content["id"] == RSS
    assert deleted_policy.structured_content == {
        "id": POLICY,
        "status": "DELETE_REQUESTED",
        "work_request_id": "policy-work-request",
    }
    assert deleted_rss.structured_content == {
        "id": RSS,
        "status": "DELETE_REQUESTED",
        "work_request_id": "subnet-work-request",
    }
