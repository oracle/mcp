"""
Copyright (c) 2025, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import os
import tempfile
from base64 import b64encode
from contextlib import closing
from hashlib import md5
from logging import Logger
from pathlib import Path
from typing import Annotated, List, Optional

import oci
from crc32c import crc32c
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.oci import OCIProvider
from fastmcp.server.dependencies import get_access_token
from fastmcp.utilities.auth import parse_scopes
from oracle.oci_object_storage_mcp_server.models import (
    Bucket,
    BucketSummary,
    ListObjects,
    ObjectContent,
    ObjectMetadata,
    ObjectVersionCollection,
    map_bucket,
    map_bucket_summary,
    map_object_content,
    map_object_metadata,
    map_object_summary,
    map_object_version_summary,
)
from pydantic import Field

from . import __project__, __version__

logger = Logger(__name__, level="INFO")

mcp = FastMCP(name=__project__)


def _get_max_get_object_bytes() -> int:
    """Read and validate the server's object-body byte limit at startup."""
    try:
        limit = int(os.getenv("OCI_MCP_MAX_GET_OBJECT_BYTES", str(1024 * 1024)))
        if limit > 0:
            return limit
    except ValueError:
        pass
    raise ValueError("OCI_MCP_MAX_GET_OBJECT_BYTES must be a positive integer number of bytes")


_MAX_GET_OBJECT_BYTES = _get_max_get_object_bytes()
_GET_OBJECT_CHUNK_BYTES = 64 * 1024

_SENSITIVE_UPLOAD_PREFIXES = (
    Path.home() / ".oci",
    Path.home() / ".ssh",
    Path("/etc"),
    Path("/run/secrets"),
    Path("/var/run/secrets"),
)


def _path_is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _get_upload_root() -> Path:
    root = os.getenv("OCI_MCP_UPLOAD_ROOT")
    if root:
        return Path(root).expanduser().resolve()
    return (Path(tempfile.gettempdir()) / "oci-mcp-uploads").resolve()


def _resolve_upload_path(file_path: str) -> Path:
    upload_root = _get_upload_root()
    resolved_path = Path(file_path).expanduser().resolve(strict=True)
    if not _path_is_relative_to(resolved_path, upload_root):
        raise ValueError(
            f"Rejected upload path '{file_path}': resolved path is outside configured upload root '{upload_root}'."
        )
    for prefix in _SENSITIVE_UPLOAD_PREFIXES:
        resolved_prefix = prefix.expanduser().resolve(strict=False)
        if resolved_path == resolved_prefix or _path_is_relative_to(resolved_path, resolved_prefix):
            raise ValueError(f"Rejected upload path '{file_path}': path is in a sensitive location.")
    if not resolved_path.is_file():
        raise ValueError(f"Rejected upload path '{file_path}': path is not a regular file.")
    return resolved_path


def _get_http_config_and_signer():
    if not (os.getenv("ORACLE_MCP_HOST") and os.getenv("ORACLE_MCP_PORT")):
        return None, None
    token = get_access_token()
    if token is None:
        raise RuntimeError("HTTP requests require an authenticated IDCS access token.")
    domain = os.getenv("IDCS_DOMAIN")
    client_id = os.getenv("IDCS_CLIENT_ID")
    client_secret = os.getenv("IDCS_CLIENT_SECRET")
    if not all((domain, client_id, client_secret)):
        raise RuntimeError(
            "HTTP requests require IDCS authentication. Set IDCS_DOMAIN, IDCS_CLIENT_ID, and IDCS_CLIENT_SECRET."
        )
    region = os.getenv("OCI_REGION")
    if not region:
        raise RuntimeError("HTTP requests require OCI_REGION.")
    config = {"region": region}
    user_agent_name = __project__.split("oracle.", 1)[1].split("-server", 1)[0]
    config["additional_user_agent"] = f"{user_agent_name}/{__version__}"
    return config, oci.auth.signers.TokenExchangeSigner(
        token.token,
        f"https://{domain}",
        client_id,
        client_secret,
        region=config.get("region"),
    )

def _get_oci_client_kwargs(signer=None):
    kwargs = {
        "circuit_breaker_strategy": oci.circuit_breaker.CircuitBreakerStrategy(
            failure_threshold=int(os.getenv("OCI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "10")),
            recovery_timeout=int(os.getenv("OCI_CIRCUIT_BREAKER_RECOVERY_TIMEOUT", "30")),
        ),
        "circuit_breaker_callback": lambda exc: logger.warning(
            "Circuit breaker triggered: %s", exc
        ),
    }
    if signer is not None:
        kwargs["signer"] = signer
    return kwargs


def get_object_storage_client():
    config, signer = _get_http_config_and_signer()
    if signer is not None:
        return oci.object_storage.ObjectStorageClient(config, **_get_oci_client_kwargs(signer))
    config = oci.config.from_file(
        file_location=os.getenv("OCI_CONFIG_FILE", oci.config.DEFAULT_LOCATION),
        profile_name=os.getenv("OCI_CONFIG_PROFILE", oci.config.DEFAULT_PROFILE),
    )
    user_agent_name = __project__.split("oracle.", 1)[1].split("-server", 1)[0]
    config["additional_user_agent"] = f"{user_agent_name}/{__version__}"

    private_key = oci.signer.load_private_key_from_file(config["key_file"])
    token_file = os.path.expanduser(config["security_token_file"])
    token = None
    with open(token_file, "r") as f:
        token = f.read()
    signer = oci.auth.signers.SecurityTokenSigner(token, private_key)
    return oci.object_storage.ObjectStorageClient(config, **_get_oci_client_kwargs(signer))


# Object storage namespace
def get_object_storage_namespace(compartment_id: str):
    object_storage_client = get_object_storage_client()
    namespace = object_storage_client.get_namespace(compartment_id=compartment_id)
    return namespace.data


@mcp.tool(description="Get the object storage namespace for the tenancy")
def get_namespace(
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
):
    return get_object_storage_namespace(compartment_id)


# Buckets
@mcp.tool(description="List object storage buckets")
def list_buckets(
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
) -> List[BucketSummary]:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    buckets = object_storage_client.list_buckets(namespace_name, compartment_id).data
    return [map_bucket_summary(bucket) for bucket in buckets]


@mcp.tool(description="Get details for a specific object storage bucket")
def get_bucket_details(
    bucket_name: Annotated[str, "The name of the bucket"],
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
) -> Bucket:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    bucket_details = object_storage_client.get_bucket(
        namespace_name,
        bucket_name,
        fields=[
            "approximateSize",
            "approximateCount",
            "autoTiering",
        ],
    ).data

    return map_bucket(bucket_details)


# Objects
@mcp.tool(description="List objects in a given object storage bucket")
def list_objects(
    bucket_name: Annotated[str, "The name of the bucket"],
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
    prefix: Annotated[str, "Optional prefix to filter objects"] = "",
) -> ListObjects:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    list_objects = object_storage_client.list_objects(
        namespace_name,
        bucket_name,
        prefix=prefix,
        fields="name,size,timeModified,archivalState,storageTier",
    ).data

    objects = [map_object_summary(obj) for obj in list_objects.objects]
    prefixes = list_objects.prefixes if list_objects.prefixes else []
    return ListObjects(objects=objects, prefixes=prefixes)


@mcp.tool(description="List object versions in a given object storage bucket")
def list_object_versions(
    bucket_name: Annotated[str, "The name of the bucket"],
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
    prefix: Annotated[str, "Optional prefix to filter object versions"] = "",
) -> ObjectVersionCollection:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    list_object_versions = object_storage_client.list_object_versions(
        namespace_name,
        bucket_name,
        prefix=prefix,
        limit=25,
        fields="timeModified",
    ).data

    versioned_objects = [map_object_version_summary(obj) for obj in list_object_versions.items]
    prefixes = list_object_versions.prefixes if list_object_versions.prefixes else []
    return ObjectVersionCollection(items=versioned_objects, prefixes=prefixes)


@mcp.tool(
    description="Inspect object metadata without downloading its content or writing a local file.",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
def head_object(
    bucket_name: str = Field(..., description="The name of the bucket"),
    compartment_id: str = Field(
        ...,
        description="The compartment OCID. Use the root compartment or tenancy OCID for the tenancy root.",
    ),
    object_name: str = Field(..., description="The name of the object"),
    version_id: Optional[str] = Field(
        None, description="Optional version ID; omit, use null, or use an empty string for the current object"
    ),
) -> ObjectMetadata:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    kwargs = {"version_id": version_id} if version_id else {}
    response = object_storage_client.head_object(namespace_name, bucket_name, object_name, **kwargs)
    return map_object_metadata(namespace_name, bucket_name, object_name, response.headers)


@mcp.tool(
    description=(
        "Get object content and metadata directly. Returns UTF-8 text or lossless base64; "
        f"streams exceeding {_MAX_GET_OBJECT_BYTES} bytes are rejected without returning partial content. "
        "Verifies Content-MD5 or, when absent, opc-content-crc32c. "
        "Without either checksum, completeness relies on HTTP framing."
    )
)
def get_object(
    bucket_name: str = Field(..., description="The name of the bucket"),
    compartment_id: str = Field(
        ...,
        description="The compartment OCID. Use the root compartment or tenancy OCID for the tenancy root.",
    ),
    object_name: str = Field(..., description="The name of the object"),
    version_id: str = Field("", description="Optional version ID of the object"),
) -> ObjectContent:
    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    response = object_storage_client.get_object(
        namespace_name,
        bucket_name,
        object_name,
        version_id=version_id,
    )

    with closing(response.data) as body:
        data = bytearray()
        while True:
            # Bound bytes exposed by the SDK without transparent decompression.
            # One extra byte distinguishes an exact-limit body from an oversized stream.
            remaining = _MAX_GET_OBJECT_BYTES + 1 - len(data)
            chunk = body.raw.read(min(_GET_OBJECT_CHUNK_BYTES, remaining), decode_content=False)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > _MAX_GET_OBJECT_BYTES:
                raise ToolError(
                    f"Object exceeds the get_object limit of {_MAX_GET_OBJECT_BYTES} bytes; "
                    "no content was returned."
                )

        headers = {key.lower(): value for key, value in response.headers.items()}
        expected_md5 = headers.get("content-md5")
        expected_crc32c = headers.get("opc-content-crc32c")
        if expected_md5 is not None:
            actual_md5 = b64encode(md5(data, usedforsecurity=False).digest()).decode("ascii")
            if actual_md5 != expected_md5:
                raise ToolError("Object Content-MD5 checksum mismatch; no content was returned.")
        elif expected_crc32c is not None:
            actual_crc32c = b64encode(crc32c(data).to_bytes(4, "big")).decode("ascii")
            if actual_crc32c != expected_crc32c:
                raise ToolError("Object opc-content-crc32c checksum mismatch; no content was returned.")

        return map_object_content(namespace_name, bucket_name, object_name, bytes(data), headers)


@mcp.tool(description="Upload an object to an object storage bucket")
def upload_object(
    bucket_name: Annotated[str, "The name of the bucket"],
    compartment_id: Annotated[
        str,
        "The OCID of the compartment."
        "If compartment id is not provided, use the root compartment id or the tenancy id",
    ],
    file_path: Annotated[str, "The path to the file to upload"],
    object_name: Annotated[
        str,
        "Optional name of the object to upload"
        "If the object name is not provided, use the file name as the object name",
    ] = "",
):
    try:
        resolved_file_path = _resolve_upload_path(file_path)
    except Exception as e:
        logger.warning("Rejected upload path %s: %s", file_path, e)
        return {"error": str(e)}

    object_storage_client = get_object_storage_client()
    namespace_name = get_object_storage_namespace(compartment_id)
    logger.info("Got Namespace: %s", namespace_name)
    logger.info("Checking file at path: %s", resolved_file_path)
    object_name = object_name or resolved_file_path.name
    try:
        with open(resolved_file_path, "rb") as file:
            object_storage_client.put_object(namespace_name, bucket_name, object_name, file)
        return {"message": "Object uploaded successfully"}
    except Exception as e:
        return {"error": str(e)}


def main():

    host = os.getenv("ORACLE_MCP_HOST")
    port = os.getenv("ORACLE_MCP_PORT")

    if not (host and port):
        mcp.run()
        return
    domain = os.getenv("IDCS_DOMAIN")
    client_id = os.getenv("IDCS_CLIENT_ID")
    client_secret = os.getenv("IDCS_CLIENT_SECRET")
    base_url = os.getenv("ORACLE_MCP_BASE_URL", "")
    audience = os.getenv("IDCS_AUDIENCE")
    if not all((domain, client_id, client_secret, audience, base_url)):
        raise RuntimeError(
            "HTTP transport requires IDCS authentication. "
            "Set IDCS_DOMAIN, IDCS_CLIENT_ID, IDCS_CLIENT_SECRET, IDCS_AUDIENCE, "
            "ORACLE_MCP_BASE_URL, ORACLE_MCP_HOST, and ORACLE_MCP_PORT."
        )
    mcp.auth = OCIProvider(
        config_url=f"https://{domain}/.well-known/openid-configuration",
        client_id=client_id,
        client_secret=client_secret,
        audience=audience,
        required_scopes=parse_scopes(os.getenv("IDCS_REQUIRED_SCOPES")) or f"openid profile email oci_mcp.{__project__.removeprefix('oracle.oci-').removesuffix('-mcp-server').replace('-', '_')}.invoke".split(),
        base_url=base_url,
    )
    mcp.run(transport="http", host=host, port=int(port))


if __name__ == "__main__":
    main()
