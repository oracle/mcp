"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import json
from unittest.mock import MagicMock, patch

import httpx2
import oci
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from oci._vendor.requests import Response
from oracle.oci_object_storage_mcp_server import models, server

ARGUMENTS = {
    "bucket_name": "example-bucket",
    "compartment_id": "example-compartment",
    "object_name": "reports/example.csv",
}


@pytest.fixture
def sdk_head(monkeypatch):
    """Retain real OCI request construction, header handling, and error conversion."""
    signer = MagicMock(spec=oci.auth.signers.SecurityTokenSigner)
    client = oci.object_storage.ObjectStorageClient(
        {"region": "us-phoenix-1"}, signer=signer, retry_strategy=oci.retry.NoneRetryStrategy()
    )
    client.head_object = MagicMock(wraps=client.head_object)
    client.get_object = MagicMock(side_effect=AssertionError("Object content must not be downloaded"))
    monkeypatch.setattr(server, "get_object_storage_client", lambda: client)

    def configure(headers=None, status=200, namespace_status=200):
        namespace = Response()
        namespace.status_code = namespace_status
        namespace.headers["content-type"] = "application/json"
        namespace._content = (
            b'"example_namespace"'
            if namespace_status == 200
            else b'{"code":"NotAuthorized","message":"Namespace access denied"}'
        )
        response = Response()
        response.status_code = status
        response.headers.update(headers or {})
        response.headers["opc-request-id"] = "example-request-id"
        # HEAD has no body, even when Content-Length describes a large object.
        response._content = b""
        response._content_consumed = True
        response.raw = MagicMock()
        response.raw.read.side_effect = AssertionError("HEAD must not read an object body")
        response.raw.stream.side_effect = AssertionError("HEAD must not stream an object body")
        transport = MagicMock(side_effect=[namespace, response])
        monkeypatch.setattr(client.base_client.session, "request", transport)
        return client, response, transport

    return configure


@pytest.mark.asyncio
async def test_head_object_advertises_metadata_contract():
    async with Client(server.mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    assert "head_object" in tools
    tool = tools["head_object"]
    inputs = tool.input_schema
    assert set(inputs["required"]) == {"bucket_name", "compartment_id", "object_name"}
    assert {name: inputs["properties"][name]["type"] for name in ARGUMENTS} == {
        name: "string" for name in ARGUMENTS
    }
    version = inputs["properties"]["version_id"]
    assert version["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert version["default"] is None
    output = tool.output_schema
    assert output["additionalProperties"] is False
    assert set(output["required"]) == {"namespace", "bucket_name", "name"}
    assert {"content", "encoding", "local_path"}.isdisjoint(output["properties"])
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.idempotent_hint is True
    assert tool.annotations.open_world_hint is True


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", list(ARGUMENTS))
async def test_head_object_requires_inputs_before_service_calls(monkeypatch, missing):
    factory = MagicMock()
    monkeypatch.setattr(server, "get_object_storage_client", factory)
    async with Client(server.mcp) as client:
        result = await client.call_tool(
            "head_object",
            {key: value for key, value in ARGUMENTS.items() if key != missing},
            raise_on_error=False,
        )

    assert result.is_error
    assert missing in result.content[0].text
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version_arguments",
    [
        {},
        {"version_id": None},
        {"version_id": ""},
        {"version_id": "example-version"},
        {"version_id": "null"},
    ],
    ids=["omitted", "null", "empty", "specific-version", "literal-null-string"],
)
async def test_head_object_maps_sdk_headers_without_body_or_files(sdk_head, version_arguments):
    sdk, response, transport = sdk_head(
        {
            "Content-Length": "1099511627776",
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Encoding": "gzip",
            "Content-Language": "en-US",
            "Content-Disposition": 'attachment; filename="example.csv"',
            "Cache-Control": "private, max-age=60",
            "ETag": '"opaque-etag"',
            "Version-Id": "returned-version",
            "Last-Modified": "Tue, 17 Nov 2026 14:09:37 GMT",
            "Content-MD5": "XUFAKrxLKna5cZ2REBfFkg==",
            "opc-content-crc32c": "mnG7TA==",
            "opc-content-sha256": "service-sha256-base64",
            "opc-content-sha384": "service-sha384-base64",
            "opc-client-request-id": "example-client-request-id",
            "opc-bucket-key-enabled": "false",
            "Storage-Tier": "Archive",
            "Archival-State": "Restored",
            "Time-Of-Archival": "Wed, 18 Nov 2026 14:09:37 GMT",
            "Opc-Meta-Project": "Example Project",
        }
    )
    arguments = {**ARGUMENTS, **version_arguments}
    async with Client(server.mcp) as client:
        with patch("builtins.open", side_effect=AssertionError("No local file access is needed")):
            result = await client.call_tool("head_object", arguments)

    assert result.structured_content == {
        "namespace": "example_namespace",
        "bucket_name": "example-bucket",
        "name": "reports/example.csv",
        "size": 1099511627776,
        "content_type": "text/csv; charset=utf-8",
        "content_encoding": "gzip",
        "content_language": "en-US",
        "content_disposition": 'attachment; filename="example.csv"',
        "cache_control": "private, max-age=60",
        "etag": '"opaque-etag"',
        "version_id": "returned-version",
        "time_modified": "2026-11-17T14:09:37Z",
        "md5": "XUFAKrxLKna5cZ2REBfFkg==",
        "crc32c": "mnG7TA==",
        "sha256": "service-sha256-base64",
        "sha384": "service-sha384-base64",
        "multipart_md5": None,
        "multipart_sha256": None,
        "multipart_sha384": None,
        "storage_tier": "Archive",
        "archival_state": "Restored",
        "time_of_archival": "2026-11-18T14:09:37Z",
        "request_id": "example-request-id",
        "client_request_id": "example-client-request-id",
        "bucket_key_enabled": False,
        "metadata": {"project": "Example Project"},
    }
    assert json.loads(result.content[0].text) == result.structured_content
    version_id = version_arguments.get("version_id")
    version = {"version_id": version_id} if version_id else {}
    sdk.head_object.assert_called_once_with(
        "example_namespace", "example-bucket", "reports/example.csv", **version
    )
    assert [call.args[0].lower() for call in transport.call_args_list] == ["get", "head"]
    assert dict(transport.call_args_list[0].kwargs["params"])["compartmentId"] == "example-compartment"
    params = dict(transport.call_args.kwargs["params"])
    assert params.get("versionId") == (version_id or None)
    sdk.get_object.assert_not_called()
    response.raw.read.assert_not_called()
    response.raw.stream.assert_not_called()


@pytest.mark.parametrize("headers,size", [({}, None), ({"Content-Length": "0"}, 0)])
def test_head_object_handles_absent_metadata(headers, size):
    result = models.map_object_metadata("namespace", "bucket", "name", headers)

    assert result.size == size
    assert result.metadata == {}
    assert all(
        value is None
        for key, value in result.model_dump().items()
        if key not in {"namespace", "bucket_name", "name", "size", "metadata"}
    )


def test_head_object_maps_plain_headers_case_insensitively():
    result = models.map_object_metadata(
        "namespace", "bucket", "name", {"cOnTeNt-LeNgTh": "5", "OPC-META-Owner": "Example"}
    )

    assert result.size == 5
    assert result.metadata == {"owner": "Example"}


@pytest.mark.asyncio
async def test_head_object_keeps_multipart_hashes_separate(sdk_head):
    sdk_head(
        {
            "opc-multipart-md5": "multipart-md5-base64",
            "opc-multipart-sha256": "multipart-sha256-base64",
            "opc-multipart-sha384": "multipart-sha384-base64",
            "opc-content-crc32c": "mnG7TA==",
        }
    )
    async with Client(server.mcp) as client:
        result = (await client.call_tool("head_object", ARGUMENTS)).structured_content

    assert result["multipart_md5"] == "multipart-md5-base64"
    assert result["multipart_sha256"] == "multipart-sha256-base64"
    assert result["multipart_sha384"] == "multipart-sha384-base64"
    assert result["md5"] is None
    assert result["sha256"] is None
    assert result["sha384"] is None
    assert result["crc32c"] == "mnG7TA=="


@pytest.mark.parametrize("value,expected", [("true", True), ("false", False), ("TRUE", True)])
def test_head_object_parses_bucket_key_boolean(value, expected):
    result = models.map_object_metadata(
        "namespace", "bucket", "name", {"OPC-Bucket-Key-Enabled": value}
    )

    assert result.bucket_key_enabled is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers,error",
    [({"content-length": value}, "invalid literal for int") for value in ["", "invalid", "1.5"]]
    + [({"content-length": "-1"}, "greater than or equal to 0")]
    + [({key: "invalid-date"}, "Invalid date value") for key in ["last-modified", "time-of-archival"]]
    + [({"opc-bucket-key-enabled": value}, "expected true or false") for value in ["", "invalid", "1"]],
)
async def test_head_object_rejects_invalid_metadata(sdk_head, headers, error):
    sdk, response, _ = sdk_head(headers)
    async with Client(server.mcp) as client:
        result = await client.call_tool("head_object", ARGUMENTS, raise_on_error=False)

    assert result.is_error
    assert error in result.content[0].text
    assert result.structured_content is None
    sdk.get_object.assert_not_called()
    response.raw.read.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404, 500])
async def test_head_object_preserves_status_for_empty_sdk_error_response(sdk_head, status):
    sdk, _, transport = sdk_head(status=status)
    async with Client(server.mcp) as client:
        result = await client.call_tool("head_object", ARGUMENTS, raise_on_error=False)

    assert result.is_error
    assert f"'status': {status}" in result.content[0].text
    assert transport.call_count == 2
    sdk.get_object.assert_not_called()


@pytest.mark.asyncio
async def test_head_object_preserves_sdk_error_code(sdk_head):
    sdk, _, _ = sdk_head()
    sdk.head_object.side_effect = oci.exceptions.ServiceError(
        status=404, code="NotAuthorizedOrNotFound", headers={}, message="Object unavailable"
    )
    async with Client(server.mcp) as client:
        result = await client.call_tool("head_object", ARGUMENTS, raise_on_error=False)

    assert result.is_error
    assert "NotAuthorizedOrNotFound" in result.content[0].text
    assert "Object unavailable" in result.content[0].text
    sdk.get_object.assert_not_called()


@pytest.mark.asyncio
async def test_head_object_stops_after_namespace_failure(sdk_head):
    sdk, _, transport = sdk_head(namespace_status=403)
    async with Client(server.mcp) as client:
        result = await client.call_tool("head_object", ARGUMENTS, raise_on_error=False)

    assert result.is_error
    assert "NotAuthorized" in result.content[0].text
    assert transport.call_count == 1
    sdk.head_object.assert_not_called()
    sdk.get_object.assert_not_called()


@pytest.mark.asyncio
async def test_head_object_over_http(sdk_head):
    sdk, response, _ = sdk_head({"Content-Length": "0", "Content-Type": "application/octet-stream"})
    app = server.mcp.http_app(stateless_http=True)

    def http_client_factory(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    transport = StreamableHttpTransport("http://127.0.0.1/mcp", httpx_client_factory=http_client_factory)
    async with app.router.lifespan_context(app), Client(transport, timeout=5) as client:
        result = (await client.call_tool("head_object", ARGUMENTS)).structured_content

    assert result["size"] == 0
    assert result["name"] == "reports/example.csv"
    assert result["request_id"] == "example-request-id"
    assert result["metadata"] == {}
    assert {"content", "encoding", "local_path"}.isdisjoint(result)
    sdk.get_object.assert_not_called()
    response.raw.read.assert_not_called()
