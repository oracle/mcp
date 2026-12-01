"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import json
import sys
from base64 import b64decode, b64encode
from contextlib import closing
from gzip import compress
from hashlib import md5
from http.client import HTTPResponse as FramedResponse
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
from unittest.mock import MagicMock

import httpx2
import oci
import pytest
from crc32c import crc32c
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from mcp import MCPError
from oci._vendor.requests import Response
from oracle.oci_object_storage_mcp_server import server
from urllib3.response import HTTPResponse


@pytest.fixture
def sdk_client():
    # Mock only credentials; no key file, OCI profile, or live service is used.
    signer = MagicMock(spec=oci.auth.signers.SecurityTokenSigner)
    return oci.object_storage.ObjectStorageClient(
        {"region": "us-phoenix-1"},
        signer=signer,
        retry_strategy=oci.retry.NoneRetryStrategy(),
    )


@pytest.fixture
def sdk_response(sdk_client, monkeypatch):
    """Fake HTTP transport, retaining real OCI stream handling and MCP serialization."""

    def configure(payload=b"hello", headers=None, target_server=server, http_framing=False):
        response = Response()
        response.status_code = 200
        response.headers.update(headers if headers is not None else {"content-type": "text/plain"})
        response.headers["opc-request-id"] = "example-request-id"
        # Unsized streams isolate byte-limit enforcement from HTTP body framing.
        body = BytesIO(payload)
        raw_headers = {"content-encoding": response.headers.get("content-encoding", "identity")}
        if http_framing:
            wire_headers = "".join(f"{key}: {value}\r\n" for key, value in response.headers.items())
            connection = MagicMock()
            connection.makefile.return_value = BytesIO(
                b"HTTP/1.1 200 OK\r\n" + wire_headers.encode("latin-1") + b"\r\n" + payload
            )
            body = FramedResponse(connection, method="GET")
            body.begin()
            raw_headers = dict(body.headers)
        response.raw = HTTPResponse(
            body=body,
            headers=raw_headers,
            preload_content=False,
            decode_content=False,
        )
        response.close = MagicMock(wraps=response.close)

        namespace_response = Response()
        namespace_response.status_code = 200
        namespace_response.headers["content-type"] = "application/json"
        namespace_response._content = b'"test_namespace"'
        transport = MagicMock(side_effect=[namespace_response, response])
        monkeypatch.setattr(sdk_client.base_client.session, "request", transport)
        monkeypatch.setattr(target_server, "get_object_storage_client", lambda: sdk_client)
        return response, transport

    return configure


def test_sdk_get_object_returns_stream_body(sdk_client, sdk_response, monkeypatch):
    object_response, _ = sdk_response(headers={"content-length": "5"})
    transport = MagicMock(return_value=object_response)
    monkeypatch.setattr(sdk_client.base_client.session, "request", transport)

    response = sdk_client.get_object("test_namespace", "test_bucket", "object.txt")

    with closing(response.data):
        assert transport.call_args.kwargs["stream"] is True
        assert response.data is object_response
        assert response.headers["content-length"] == "5"
        assert response.data.raw.read() == b"hello"


async def _get_object(mcp=server.mcp, **arguments):
    async with Client(mcp) as client:
        return await client.call_tool(
            "get_object",
            {
                "bucket_name": "test_bucket",
                "compartment_id": "test_compartment",
                "object_name": "object.txt",
                **arguments,
            },
        )


@pytest.fixture
def load_configured_server(monkeypatch):
    def load(value):
        if value is None:
            monkeypatch.delenv("OCI_MCP_MAX_GET_OBJECT_BYTES", raising=False)
        else:
            monkeypatch.setenv("OCI_MCP_MAX_GET_OBJECT_BYTES", value)
        spec = spec_from_file_location(f"{server.__package__}._configured_server", server.__file__)
        module = module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        return module

    return load


@pytest.mark.asyncio
@pytest.mark.parametrize("configured,limit", [(None, 1048576), ("1", 1), ("2097152", 2097152)])
async def test_get_object_uses_configured_limit(load_configured_server, sdk_response, configured, limit):
    configured_server = load_configured_server(configured)
    async with Client(configured_server.mcp) as client:
        tool = next(tool for tool in await client.list_tools() if tool.name == "get_object")
    assert f"exceeding {limit} bytes" in tool.description

    object_response, _ = sdk_response(b"a" * limit, target_server=configured_server)
    result = (await _get_object(mcp=configured_server.mcp)).structured_content
    assert result["size"] == limit
    assert result["content"] == "a" * limit
    object_response.close.assert_called_once_with()

    object_response, _ = sdk_response(b"a" * (limit + 1), target_server=configured_server)
    reader = MagicMock(wraps=object_response.raw.read)
    object_response.raw.read = reader
    with pytest.raises(ToolError, match=f"exceeds the get_object limit of {limit} bytes"):
        await _get_object(mcp=configured_server.mcp)
    assert sum(call.args[0] for call in reader.call_args_list) == limit + 1
    object_response.close.assert_called_once_with()


@pytest.mark.parametrize("value", ["", "0", "-1", "1.5", "1MiB", "invalid"])
def test_get_object_rejects_invalid_limit_at_startup(load_configured_server, value):
    with pytest.raises(
        ValueError, match="OCI_MCP_MAX_GET_OBJECT_BYTES must be a positive integer number of bytes"
    ):
        load_configured_server(value)


@pytest.mark.asyncio
@pytest.mark.parametrize("version_id", [None, "example-version"])
@pytest.mark.parametrize("archival_state", [None, "Restored"])
async def test_get_object_accepts_sdk_stream_response(sdk_response, version_id, archival_state):
    object_response, transport = sdk_response(
        headers={
            "Content-Type": "text/plain; charset=UTF-8",
            "Content-Length": "5",
            "ETag": "example-etag",
            "Version-Id": "example-version",
            "Content-MD5": "XUFAKrxLKna5cZ2REBfFkg==",
            "Last-Modified": "Tue, 17 Nov 2026 14:09:37 GMT",
            "Storage-Tier": "Archive" if archival_state else "Standard",
            **({"Archival-State": archival_state} if archival_state else {}),
            "Opc-Meta-Project": "example-project",
        }
    )
    response = await _get_object(**({"version_id": version_id} if version_id is not None else {}))
    result = response.structured_content

    assert result == {
        "namespace": "test_namespace",
        "bucket_name": "test_bucket",
        "name": "object.txt",
        "size": 5,
        "content": "hello",
        "encoding": "utf-8",
        "etag": "example-etag",
        "md5": "XUFAKrxLKna5cZ2REBfFkg==",
        "time_modified": "2026-11-17T14:09:37Z",
        "storage_tier": "Archive" if archival_state else "Standard",
        "archival_state": archival_state,
        "version_id": "example-version",
        "content_type": "text/plain; charset=UTF-8",
        "content_encoding": None,
        "metadata": {"project": "example-project"},
    }
    assert json.loads(response.content[0].text) == result
    assert transport.call_args.kwargs["stream"] is True
    assert dict(transport.call_args.kwargs["params"])["versionId"] == (version_id or "")
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload,content_type,encoding",
    [
        ("café ☃".encode(), "text/plain; charset=UTF-8", "utf-8"),
        (b"name,value\nexample,1\n", "text/csv", "utf-8"),
        (b'{"ok":true}', "application/json", "utf-8"),
        (b'{"ok":true}', "application/problem+json", "utf-8"),
        (b"<example/>", "application/xml", "utf-8"),
        (b"<example/>", "application/example+xml", "utf-8"),
        (b"hello", "text/plain; charset=us-ascii", "utf-8"),
        (b"ASCII binary bytes", "application/octet-stream", "base64"),
        (bytes(range(256)), "application/octet-stream", "base64"),
        (b"%PDF-1.7", "application/pdf", "base64"),
        (b"hello", None, "base64"),
        (b"hello", "invalid-content-type", "base64"),
        (b"caf\xe9", "text/plain; charset=iso-8859-1", "base64"),
        (b"hello", "text/plain; charset=unknown-charset", "base64"),
        (b"\xff\xfe", "text/plain; charset=UTF-8", "base64"),
        ("café".encode(), "text/plain; charset=ascii", "base64"),
        (b"", "text/plain", "utf-8"),
        (b"", "application/octet-stream", "base64"),
    ],
)
async def test_get_object_content_is_lossless(sdk_response, payload, content_type, encoding):
    headers = {"content-type": content_type} if content_type is not None else {}
    object_response, _ = sdk_response(payload, headers)

    result = (await _get_object()).structured_content

    assert result["encoding"] == encoding
    assert result["size"] == len(payload)
    restored = (
        result["content"].encode("utf-8")
        if encoding == "utf-8"
        else b64decode(result["content"], validate=True)
    )
    assert restored == payload
    assert result["etag"] is None
    assert result["md5"] is None
    assert result["time_modified"] is None
    assert result["archival_state"] is None
    assert result["version_id"] is None
    assert result["metadata"] == {}
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("checksum_header", ["content-md5", "opc-content-crc32c"])
async def test_get_object_preserves_compressed_bytes(sdk_response, checksum_header):
    payload = compress(b"a" * 100_000, mtime=0)
    checksum = (
        md5(payload, usedforsecurity=False).digest()
        if checksum_header == "content-md5"
        else crc32c(payload).to_bytes(4, "big")
    )
    object_response, _ = sdk_response(
        payload,
        {
            "content-type": "text/plain",
            "content-encoding": "gzip",
            checksum_header: b64encode(checksum).decode("ascii"),
        },
    )
    reader = MagicMock(wraps=object_response.raw.read)
    object_response.raw.read = reader

    result = (await _get_object()).structured_content

    assert result["encoding"] == "base64"
    assert result["content_encoding"] == "gzip"
    assert result["size"] == len(payload)
    assert b64decode(result["content"], validate=True) == payload
    assert all(call.kwargs["decode_content"] is False for call in reader.call_args_list)
    object_response.close.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [server._MAX_GET_OBJECT_BYTES - 1, server._MAX_GET_OBJECT_BYTES])
async def test_get_object_accepts_up_to_byte_limit(sdk_response, length):
    sdk_response(b"a" * length)

    result = (await _get_object()).structured_content

    assert result["size"] == length
    assert result["content"] == "a" * length


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", [None, "0", "1", "1048576", "999999999", "invalid"])
async def test_get_object_rejects_oversize_unframed_stream(sdk_response, content_length):
    headers = {"content-type": "text/plain"}
    if content_length is not None:
        headers["content-length"] = content_length
    object_response, _ = sdk_response(b"a" * (server._MAX_GET_OBJECT_BYTES + 100), headers)
    reader = MagicMock(wraps=object_response.raw.read)
    object_response.raw.read = reader

    with pytest.raises(
        ToolError, match="exceeds the get_object limit of 1048576 bytes; no content was returned"
    ):
        await _get_object()

    assert sum(call.args[0] for call in reader.call_args_list) == server._MAX_GET_OBJECT_BYTES + 1
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", [None, "0", "1", "5", "999999999", "invalid"])
async def test_get_object_reports_unframed_bytes_read_instead_of_header(sdk_response, content_length):
    headers = {"content-type": "text/plain"}
    if content_length is not None:
        headers["content-length"] = content_length
    object_response, _ = sdk_response(headers=headers)

    result = (await _get_object()).structured_content

    assert result["size"] == 5
    assert result["content"] == "hello"
    object_response.close.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [b"hello", bytes(range(256)), b""])
async def test_get_object_verifies_checksum_with_http_framing(sdk_response, payload):
    checksum = b64encode(md5(payload, usedforsecurity=False).digest()).decode("ascii")
    object_response, _ = sdk_response(
        payload,
        {
            "Content-Type": "text/plain",
            "Content-Length": str(len(payload)),
            "Content-MD5": checksum,
        },
        http_framing=True,
    )

    result = (await _get_object()).structured_content

    restored = (
        result["content"].encode("utf-8")
        if result["encoding"] == "utf-8"
        else b64decode(result["content"], validate=True)
    )
    assert restored == payload
    assert result["size"] == len(payload)
    assert result["md5"] == checksum
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("has_content_length", [False, True])
@pytest.mark.parametrize("checksum_header", ["Content-MD5", "opc-content-crc32c"])
async def test_get_object_rejects_oversize_with_http_framing(
    sdk_response, has_content_length, checksum_header
):
    payload = b"a" * (server._MAX_GET_OBJECT_BYTES + 1)
    checksum = (
        md5(payload, usedforsecurity=False).digest()
        if checksum_header == "Content-MD5"
        else crc32c(payload).to_bytes(4, "big")
    )
    headers = {checksum_header: b64encode(checksum).decode("ascii")}
    if has_content_length:
        headers["Content-Length"] = str(len(payload))
    object_response, _ = sdk_response(payload, headers, http_framing=True)

    with pytest.raises(ToolError, match="exceeds the get_object limit of 1048576 bytes"):
        await _get_object()

    assert object_response.raw.tell() == server._MAX_GET_OBJECT_BYTES + 1
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", ["0", "5"])
async def test_get_object_rejects_underreported_http_body_with_checksum(sdk_response, content_length):
    payload = b"a" * (server._MAX_GET_OBJECT_BYTES + 1)
    object_response, _ = sdk_response(
        payload,
        {
            "Content-Type": "text/plain",
            "Content-Length": content_length,
            "Content-MD5": b64encode(md5(payload, usedforsecurity=False).digest()).decode("ascii"),
        },
        http_framing=True,
    )

    with pytest.raises(ToolError, match="Content-MD5 checksum mismatch; no content was returned"):
        await _get_object()

    assert object_response.raw.tell() == int(content_length)
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("checksum", ["", "invalid", "1B2M2Y8AsgTpgAmY7PhCfg=="])
async def test_get_object_rejects_invalid_checksum_with_http_framing(sdk_response, checksum):
    object_response, _ = sdk_response(
        headers={
            "Content-Length": "5",
            "Content-MD5": checksum,
            "opc-content-crc32c": "mnG7TA==",
        },
        http_framing=True,
    )

    with pytest.raises(ToolError, match="Content-MD5 checksum mismatch; no content was returned"):
        await _get_object()

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload,checksum,content_type",
    [
        (b"123456789", "4waSgw==", "text/plain"),
        (b"", "AAAAAA==", "text/plain"),
        (bytes(32), "ipE2qg==", "application/octet-stream"),
        (bytes(range(32)), "Rt15Tg==", "application/octet-stream"),
    ],
)
async def test_get_object_verifies_crc32c_without_md5(
    sdk_response, monkeypatch, payload, checksum, content_type
):
    # Known CRC32C vectors catch incorrect polynomial or byte-order conversions.
    monkeypatch.setattr(server, "_GET_OBJECT_CHUNK_BYTES", 2)
    object_response, _ = sdk_response(
        payload,
        {
            "Content-Type": content_type,
            "Content-Length": str(len(payload)),
            "OpC-CoNtEnT-CrC32c": checksum,
        },
        http_framing=True,
    )

    result = (await _get_object()).structured_content

    restored = (
        result["content"].encode("utf-8")
        if result["encoding"] == "utf-8"
        else b64decode(result["content"], validate=True)
    )
    assert restored == payload
    assert result["size"] == len(payload)
    assert result["md5"] is None
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", ["0", "5"])
async def test_get_object_rejects_underreported_http_body_with_crc32c(sdk_response, content_length):
    object_response, _ = sdk_response(
        b"123456789",
        {"Content-Length": content_length, "opc-content-crc32c": "4waSgw=="},
        http_framing=True,
    )

    with pytest.raises(ToolError, match="opc-content-crc32c checksum mismatch; no content was returned"):
        await _get_object()

    assert object_response.raw.tell() == int(content_length)
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("checksum", ["", "invalid", "AAAAAA=="])
async def test_get_object_rejects_invalid_crc32c_without_md5(sdk_response, checksum):
    object_response, _ = sdk_response(
        headers={"Content-Length": "5", "opc-content-crc32c": checksum}, http_framing=True
    )

    with pytest.raises(ToolError, match="opc-content-crc32c checksum mismatch; no content was returned"):
        await _get_object()

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_prefers_md5_when_both_checksums_are_present(sdk_response):
    object_response, _ = sdk_response(
        headers={
            "Content-Type": "text/plain",
            "Content-Length": "5",
            "Content-MD5": "XUFAKrxLKna5cZ2REBfFkg==",
            "opc-content-crc32c": "AAAAAA==",
        },
        http_framing=True,
    )

    result = (await _get_object()).structured_content

    assert result["content"] == "hello"
    assert result["md5"] == "XUFAKrxLKna5cZ2REBfFkg=="
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_cannot_detect_underreported_http_body_without_checksum(sdk_response):
    object_response, _ = sdk_response(
        b"hello trailing bytes",
        {"Content-Type": "text/plain", "Content-Length": "5"},
        http_framing=True,
    )

    result = (await _get_object()).structured_content

    assert result["content"] == "hello"
    assert result["size"] == 5
    assert result["md5"] is None
    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_closes_stream_after_http_framing_error(sdk_response):
    object_response, _ = sdk_response(headers={"Content-Length": "10"}, http_framing=True)

    with pytest.raises(ToolError, match="IncompleteRead"):
        await _get_object()

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_decodes_text_after_joining_chunks(sdk_response, monkeypatch):
    monkeypatch.setattr(server, "_GET_OBJECT_CHUNK_BYTES", 2)
    payload = "a€☃".encode()
    sdk_response(payload)

    result = (await _get_object()).structured_content

    assert result["encoding"] == "utf-8"
    assert result["content"].encode("utf-8") == payload


@pytest.mark.asyncio
@pytest.mark.parametrize("successful_reads", [0, 1])
async def test_get_object_closes_stream_after_read_error(sdk_response, monkeypatch, successful_reads):
    monkeypatch.setattr(server, "_GET_OBJECT_CHUNK_BYTES", 2)
    object_response, _ = sdk_response()
    object_response.raw.read = MagicMock(
        side_effect=[b"he"] * successful_reads + [OSError("simulated stream failure")]
    )

    with pytest.raises(ToolError, match="simulated stream failure"):
        await _get_object()

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_closes_stream_after_metadata_error(sdk_response):
    object_response, _ = sdk_response(headers={"last-modified": "invalid-timestamp"})

    with pytest.raises(ToolError, match="Invalid date value or format"):
        await _get_object()

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed


@pytest.mark.asyncio
async def test_get_object_advertises_content_response_schema():
    async with Client(server.mcp) as client:
        tool = next(tool for tool in await client.list_tools() if tool.name == "get_object")

    input_schema = tool.input_schema
    assert set(input_schema["required"]) == {"bucket_name", "compartment_id", "object_name"}
    assert {name: field["type"] for name, field in input_schema["properties"].items()} == {
        name: "string" for name in ("bucket_name", "compartment_id", "object_name", "version_id")
    }
    assert input_schema["properties"]["version_id"]["default"] == ""

    schema = tool.output_schema
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"namespace", "bucket_name", "name", "size", "content", "encoding"}
    assert schema["properties"]["encoding"]["enum"] == ["utf-8", "base64"]
    assert schema["properties"]["size"]["minimum"] == 0
    assert "1048576" in tool.description


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "size,content_type,mode,event_budget,rejected",
    [
        (5, "text/plain", "legacy", None, False),
        (600 * 1024, "text/plain", "legacy", None, True),
        (400 * 1024, "application/octet-stream", "legacy", None, True),
        (600 * 1024, "text/plain", "legacy", 3 * 1024 * 1024, False),
        (400 * 1024, "application/octet-stream", "legacy", 3 * 1024 * 1024, False),
        (1024 * 1024, "text/plain", "legacy", 3 * 1024 * 1024, False),
        (600 * 1024, "text/plain", "auto", None, False),
    ],
)
async def test_get_object_http_client_event_budget(
    sdk_response, size, content_type, mode, event_budget, rejected
):
    """Exercise real HTTP serialization and client limits without sockets or live OCI."""
    payload = (b"a" if content_type == "text/plain" else b"\xff") * size
    object_response, _ = sdk_response(payload, {"content-type": content_type})
    app = server.mcp.http_app(stateless_http=True)

    def http_client_factory(**kwargs):
        kwargs.setdefault("timeout", 5)
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    options = {"max_sse_event_size": event_budget} if event_budget is not None else {}
    transport = StreamableHttpTransport(
        "http://127.0.0.1/mcp", httpx_client_factory=http_client_factory, **options
    )
    arguments = {
        "bucket_name": "test_bucket",
        "compartment_id": "test_compartment",
        "object_name": "object.txt",
    }
    async with app.router.lifespan_context(app), Client(transport, mode=mode, timeout=5) as client:
        if rejected:
            with pytest.raises(MCPError, match="Server-sent event exceeded the 1048576 byte limit"):
                await client.call_tool("get_object", arguments)
        else:
            result = (await client.call_tool("get_object", arguments)).structured_content
            assert result["size"] == len(payload)
            restored = (
                result["content"].encode("utf-8")
                if result["encoding"] == "utf-8"
                else b64decode(result["content"], validate=True)
            )
            assert restored == payload

    object_response.close.assert_called_once_with()
    assert object_response.raw.closed
