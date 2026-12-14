"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.

Contracts and safeguards for the four Recovery Service write tools.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import oci
import pytest
from fastmcp import Client

from oracle.oci_recovery_mcp_server import clients, write_tools
from oracle.oci_recovery_mcp_server.app import mcp

COMPARTMENT = "ocid1.compartment.oc1..example"
POLICY = "ocid1.protectionpolicy.oc1..example"
RSS = "ocid1.recoveryservicesubnet.oc1..example"
VCN = "ocid1.vcn.oc1..example"
SUBNET = "ocid1.subnet.oc1..example"
NSG = "ocid1.networksecuritygroup.oc1..example"


@pytest.fixture
def recovery_client(monkeypatch):
    client = MagicMock()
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
        lambda: write_tools.create_protection_policy("bad", "name", 14),
        lambda: write_tools.create_protection_policy(COMPARTMENT, " ", 14),
        lambda: write_tools.create_protection_policy(COMPARTMENT, "name", 0),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", "bad", [SUBNET]),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, []),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, [SUBNET, SUBNET]),
        lambda: write_tools.create_recovery_service_subnet(COMPARTMENT, "name", VCN, ["bad"]),
        lambda: write_tools.create_recovery_service_subnet(
            COMPARTMENT, "name", VCN, [SUBNET], nsg_ids=[NSG] * 6
        ),
        lambda: write_tools.create_recovery_service_subnet(
            COMPARTMENT, "name", VCN, [SUBNET], nsg_ids=["bad"]
        ),
    ],
)
def test_create_rejects_invalid_input_before_oci_call(call, recovery_client):
    with pytest.raises(ValueError):
        call()
    recovery_client.create_protection_policy.assert_not_called()
    recovery_client.create_recovery_service_subnet.assert_not_called()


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
    getattr(recovery_client, delete_name).assert_called_once_with(
        **{
            f"{get_name.removeprefix('get_')}_id": resource_id,
            "if_match": "current-version",
        }
    )


def test_delete_accepts_alternate_recovery_policy_ocid(recovery_client):
    alternate_id = "ocid1.recoveryservicepolicy.region1..example"
    recovery_client.get_protection_policy.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="expected", compartment_id=COMPARTMENT), headers={"etag": "v1"}
    )
    assert write_tools.delete_protection_policy(alternate_id, "expected", COMPARTMENT)["id"] == alternate_id
    recovery_client.delete_protection_policy.assert_called_once_with(
        protection_policy_id=alternate_id, if_match="v1"
    )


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
        write_tools.create_protection_policy(COMPARTMENT, "name", 14)
    recovery_client.get_recovery_service_subnet.return_value = SimpleNamespace(
        data=SimpleNamespace(display_name="name", compartment_id=COMPARTMENT),
        headers={"etag": "v1"},
    )
    recovery_client.delete_recovery_service_subnet.side_effect = RuntimeError("in use")
    with pytest.raises(RuntimeError, match="in use"):
        write_tools.delete_recovery_service_subnet(RSS, "name", COMPARTMENT)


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
    assert {"compartment_id", "display_name", "backup_retention_period_in_days"} <= set(
        tools["create_protection_policy"].input_schema["required"]
    )
    assert {"expected_display_name", "expected_compartment_id"} <= set(
        tools["delete_recovery_service_subnet"].input_schema["required"]
    )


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

    async with Client(mcp) as client:
        policy = await client.call_tool(
            "create_protection_policy",
            {
                "compartment_id": COMPARTMENT,
                "display_name": "policy",
                "backup_retention_period_in_days": 14,
            },
        )
        rss = await client.call_tool(
            "create_recovery_service_subnet",
            {
                "compartment_id": COMPARTMENT,
                "display_name": "rss",
                "vcn_id": VCN,
                "subnets": [SUBNET],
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
    }
    assert deleted_rss.structured_content == {"id": RSS, "status": "DELETE_REQUESTED"}
