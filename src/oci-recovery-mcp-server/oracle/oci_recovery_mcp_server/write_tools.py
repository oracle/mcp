"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.

Create and delete the two Recovery Service setup resources.
"""

from typing import Annotated, Any

import oci
from pydantic import Field

from . import clients, telemetry
from .app import mcp
from .logging_setup import logger
from .models import (
    ProtectionPolicy,
    RecoveryServiceSubnet,
    map_protection_policy,
    map_recovery_service_subnet,
)

_CREATE_TOOL = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}
_DELETE_TOOL = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}


def _ocid(value: str, *resources: str) -> str:
    """Reject empty, wrong-type and noncanonical targets before an OCI call."""
    if (
        not any(value.startswith(f"ocid1.{resource}.") for resource in resources)
        or value.count(".") < 4
        or value.endswith(".")
        or any(char.isspace() for char in value)
    ):
        raise ValueError(f"Expected a {' or '.join(resources)} OCID")
    return value


def _name(value: str) -> str:
    if not value or not value.strip() or value != value.strip():
        raise ValueError("display_name must be nonempty and have no surrounding whitespace")
    return value


def _delete_checked(
    client: Any,
    *,
    resource_id: str,
    expected_display_name: str,
    expected_compartment_id: str,
    get_method: str,
    delete_method: str,
    id_parameter: str,
) -> dict[str, str]:
    """Use an exact target check and the current ETag for one conditional delete."""
    response = getattr(client, get_method)(**{id_parameter: resource_id})
    resource = response.data
    if resource.display_name != expected_display_name or resource.compartment_id != expected_compartment_id:
        raise ValueError("Resource name or compartment does not match the expected target")
    if getattr(resource, "is_predefined_policy", False):
        raise ValueError("Oracle predefined protection policies cannot be deleted")
    etag = (response.headers or {}).get("etag")
    if not etag:
        raise ValueError("OCI did not return an ETag; refusing an unconditional delete")
    try:
        delete_response = getattr(client, delete_method)(
            **{
                id_parameter: resource_id,
                "if_match": etag,
                "retry_strategy": oci.retry.NoneRetryStrategy(),
            }
        )
    except (TimeoutError, oci.exceptions.RequestException, oci.exceptions.ConnectTimeout):
        logger.warning("Delete outcome unknown for %s in %s", resource_id, expected_compartment_id)
        return {
            "id": resource_id,
            "status": "DELETE_OUTCOME_UNKNOWN",
            "message": "OCI did not confirm the delete. Check the resource state before another delete.",
        }
    logger.info(
        "Requested %s deletion for %s in %s",
        delete_method,
        resource_id,
        expected_compartment_id,
    )
    result = {"id": resource_id, "status": "DELETE_REQUESTED"}
    work_request_id = (delete_response.headers or {}).get("opc-work-request-id")
    if work_request_id:
        result["work_request_id"] = work_request_id
    return result


@mcp.tool(
    annotations=_CREATE_TOOL,
    description="Create a custom Recovery Service protection policy.",
)
@telemetry._tool_logger("create_protection_policy")
def create_protection_policy(
    compartment_id: Annotated[str, "Compartment or root tenancy OCID"],
    display_name: Annotated[str, "Name for the new custom policy"],
    backup_retention_period_in_days: Annotated[
        int, Field(ge=14, le=95, description="Days to retain backups (14–95)")
    ],
    opc_retry_token: Annotated[str, "Caller-generated token; reuse for uncertain retries unless invalidated"],
    must_enforce_cloud_locality: Annotated[
        bool | None, "Require backup storage in the database's cloud locality"
    ] = None,
    freeform_tags: Annotated[dict[str, str] | None, "Freeform resource tags"] = None,
    defined_tags: Annotated[dict[str, dict[str, Any]] | None, "Defined resource tags"] = None,
    region: Annotated[str | None, "OCI region for the request"] = None,
) -> ProtectionPolicy:
    _ocid(compartment_id, "compartment", "tenancy")
    _name(display_name)
    if not opc_retry_token or not opc_retry_token.strip():
        raise ValueError("opc_retry_token must be a nonempty caller-generated token")
    if not 14 <= backup_retention_period_in_days <= 95:
        raise ValueError("backup_retention_period_in_days must be between 14 and 95")
    details = oci.recovery.models.CreateProtectionPolicyDetails(
        compartment_id=compartment_id,
        display_name=display_name,
        backup_retention_period_in_days=backup_retention_period_in_days,
        must_enforce_cloud_locality=must_enforce_cloud_locality,
        freeform_tags=freeform_tags,
        defined_tags=defined_tags,
    )
    client = clients.get_recovery_client(region, request_id=telemetry._current_request_id())
    response = client.create_protection_policy(details, opc_retry_token=opc_retry_token)
    logger.info("Created protection policy %s in %s", response.data.id, compartment_id)
    return map_protection_policy(response.data)


@mcp.tool(
    annotations=_DELETE_TOOL,
    description="Delete one custom protection policy by OCID after checking its name, compartment and ETag. OCI refuses policies in use.",
)
@telemetry._tool_logger("delete_protection_policy")
def delete_protection_policy(
    protection_policy_id: Annotated[str, "Protection Policy OCID"],
    expected_display_name: Annotated[str, "Current display name of the policy to delete"],
    expected_compartment_id: Annotated[str, "Compartment OCID that must own the policy"],
    region: Annotated[str | None, "OCI region for the request"] = None,
) -> dict[str, str]:
    _ocid(protection_policy_id, "protectionpolicy", "recoveryservicepolicy")
    _ocid(expected_compartment_id, "compartment", "tenancy")
    _name(expected_display_name)
    client = clients.get_recovery_client(region, request_id=telemetry._current_request_id())
    return _delete_checked(
        client,
        resource_id=protection_policy_id,
        expected_display_name=expected_display_name,
        expected_compartment_id=expected_compartment_id,
        get_method="get_protection_policy",
        delete_method="delete_protection_policy",
        id_parameter="protection_policy_id",
    )


@mcp.tool(
    annotations=_CREATE_TOOL,
    description="Register a Recovery Service subnet for private endpoints in one VCN.",
)
@telemetry._tool_logger("create_recovery_service_subnet")
def create_recovery_service_subnet(
    compartment_id: Annotated[str, "Compartment or root tenancy OCID"],
    display_name: Annotated[str, "Name for the Recovery Service subnet"],
    vcn_id: Annotated[str, "VCN OCID; OCI allows one Recovery Service subnet per VCN"],
    subnets: Annotated[list[str], "One or more subnet OCIDs in the VCN"],
    opc_retry_token: Annotated[str, "Caller-generated token; reuse for uncertain retries unless invalidated"],
    nsg_ids: Annotated[list[str] | None, "Up to five network security group OCIDs"] = None,
    freeform_tags: Annotated[dict[str, str] | None, "Freeform resource tags"] = None,
    defined_tags: Annotated[dict[str, dict[str, Any]] | None, "Defined resource tags"] = None,
    region: Annotated[str | None, "OCI region for the request"] = None,
) -> RecoveryServiceSubnet:
    _ocid(compartment_id, "compartment", "tenancy")
    _name(display_name)
    if not opc_retry_token or not opc_retry_token.strip():
        raise ValueError("opc_retry_token must be a nonempty caller-generated token")
    _ocid(vcn_id, "vcn")
    if not subnets or len(subnets) != len(set(subnets)):
        raise ValueError("subnets must contain unique subnet OCIDs")
    for subnet_id in subnets:
        _ocid(subnet_id, "subnet")
    if nsg_ids is not None:
        if len(nsg_ids) > 5 or len(nsg_ids) != len(set(nsg_ids)):
            raise ValueError("nsg_ids must contain at most five unique OCIDs")
        for nsg_id in nsg_ids:
            _ocid(nsg_id, "networksecuritygroup")
    details = oci.recovery.models.CreateRecoveryServiceSubnetDetails(
        compartment_id=compartment_id,
        display_name=display_name,
        vcn_id=vcn_id,
        subnets=subnets,
        nsg_ids=nsg_ids,
        freeform_tags=freeform_tags,
        defined_tags=defined_tags,
    )
    client = clients.get_recovery_client(region, request_id=telemetry._current_request_id())
    response = client.create_recovery_service_subnet(details, opc_retry_token=opc_retry_token)
    logger.info("Created Recovery Service subnet %s in %s", response.data.id, compartment_id)
    return map_recovery_service_subnet(response.data)


@mcp.tool(
    annotations=_DELETE_TOOL,
    description="Delete one Recovery Service subnet by OCID after checking its name, compartment and ETag. OCI refuses subnets in use.",
)
@telemetry._tool_logger("delete_recovery_service_subnet")
def delete_recovery_service_subnet(
    recovery_service_subnet_id: Annotated[str, "Recovery Service Subnet OCID"],
    expected_display_name: Annotated[str, "Current display name of the subnet to delete"],
    expected_compartment_id: Annotated[str, "Compartment OCID that must own the subnet"],
    region: Annotated[str | None, "OCI region for the request"] = None,
) -> dict[str, str]:
    _ocid(recovery_service_subnet_id, "recoveryservicesubnet")
    _ocid(expected_compartment_id, "compartment", "tenancy")
    _name(expected_display_name)
    client = clients.get_recovery_client(region, request_id=telemetry._current_request_id())
    return _delete_checked(
        client,
        resource_id=recovery_service_subnet_id,
        expected_display_name=expected_display_name,
        expected_compartment_id=expected_compartment_id,
        get_method="get_recovery_service_subnet",
        delete_method="delete_recovery_service_subnet",
        id_parameter="recovery_service_subnet_id",
    )
