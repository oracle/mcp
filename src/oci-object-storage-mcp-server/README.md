# OCI Object Storage MCP Server

## Overview

This server provides tools to interact with the OCI Object Storage resources.
It includes tools to help with managing object storage configurations.

## Running the server

### STDIO transport mode

```sh
uvx oracle.oci-object-storage-mcp-server
```

### HTTP streaming transport mode

```sh
ORACLE_MCP_HOST=<bind_host> \
ORACLE_MCP_PORT=<port> \
ORACLE_MCP_BASE_URL=<public_base_url> \
OCI_REGION=<region> \
IDCS_DOMAIN=<idcs_domain> \
IDCS_CLIENT_ID=<client_id> \
IDCS_CLIENT_SECRET=<client_secret> \
IDCS_AUDIENCE=<audience> \
uvx oracle.oci-object-storage-mcp-server
```

Register `${ORACLE_MCP_BASE_URL}/auth/callback` in the OCI IAM confidential application. If `IDCS_REQUIRED_SCOPES` is unset, the default is `openid profile email oci_mcp.object_storage.invoke`.

FastMCP 4.2.2 dynamically registers MCP OAuth clients as public clients. Clients that declare `application_type: web` must register a non-loopback HTTPS redirect URI. Native MCP clients can register a loopback HTTP redirect URI.

## Tools

| Tool Name | Description |
| --- | --- |
| get_namespace | Get the object storage namespace for the tenancy |
| list_buckets | List object storage buckets in a given compartment |
| get_bucket_details | Get details for a specific object storage bucket |
| list_objects | List objects in a given object storage bucket |
| list_object_versions | List object versions in a given object storage bucket |
| head_object | Inspect object metadata without downloading its content |
| get_object | Return bounded object content and metadata directly to the client |
| upload_object | Upload an object to an object storage bucket |

⚠️ **NOTE**: `stdio` uses the configured OCI CLI profile. HTTP uses the authenticated OCI IAM user and does not use the local OCI CLI profile for request authentication.

### `head_object` metadata inspection

`head_object` calls the OCI SDK's `head_object()` operation and returns typed
`ObjectMetadata`. It uses the configured region and authentication and resolves
the namespace from `compartment_id`, like the other Object Storage tools.
It downloads no object content and writes no local file.

Pass `bucket_name`, `compartment_id`, and the exact `object_name`, including any
prefix. Optional `version_id` selects a specific version; omit it, use `null`, or
use an empty string for the current object. Nonempty version IDs are forwarded to
OCI unchanged.

Example tool arguments:

```json
{
  "bucket_name": "example-bucket",
  "compartment_id": "<compartment-or-tenancy-OCID>",
  "object_name": "reports/example.csv"
}
```

| Field | Meaning |
| --- | --- |
| `namespace`, `bucket_name`, `name` | Object identity; always present. |
| `size` | Service-reported `Content-Length`, as an integer number of bytes. |
| `content_type`, `content_encoding`, `content_language`, `content_disposition`, `cache_control` | Original HTTP content and cache headers. |
| `etag`, `version_id` | Opaque ETag and returned object version ID. |
| `time_modified` | `Last-Modified` timestamp as an ISO 8601 datetime. |
| `md5`, `crc32c`, `sha256`, `sha384` | Base64 full-object checksums from `Content-MD5` and `opc-content-*`, when available. |
| `multipart_md5`, `multipart_sha256`, `multipart_sha384` | Base64 `opc-multipart-*` hashes, computed from the individual part hashes. |
| `storage_tier`, `archival_state` | Storage tier and Archive-tier state, when available. |
| `time_of_archival` | Time a restored object returns to the archived state, as an ISO 8601 datetime. |
| `bucket_key_enabled` | Whether a bucket key was used to encrypt the object during upload or reencrypt. |
| `request_id`, `client_request_id` | `opc-request-id` and echoed `opc-client-request-id` for tracing. |
| `metadata` | `opc-meta-*` headers, with lowercase keys and the prefix removed. |

Missing optional headers return `null`, including an unavailable `size`.
Missing custom metadata returns `{}`. `bucket_key_enabled` is a JSON boolean;
an absent header returns `null`. Invalid size, timestamp, or boolean headers produce
a tool error. Checksums are reported without verification because no object body
is read. Multipart hashes are kept separate from full-object checksums; ETag is not
treated as an MD5 checksum. Metadata lookup is independent of the `get_object` body limit.

The response covers the headers documented for OCI's
[`HeadObject` response](https://docs.oracle.com/en-us/iaas/tools/java/latest/com/oracle/bmc/objectstorage/responses/HeadObjectResponse.html).
Conditional requests and customer-provided encryption keys (SSE-C) are not supported
by this tool yet.

Service failures remain tool errors with the SDK's status and any code/message
provided. OCI's combined `NotAuthorizedOrNotFound` response remains ambiguous;
it does not establish that the object is missing.

### `get_object` response and limits

`get_object` accepts `bucket_name`, `compartment_id`, `object_name`, and the optional
`version_id`. It resolves the namespace automatically and returns content and
metadata directly to STDIO and HTTP clients as `ObjectContent`. This replaces the
`ObjectSummary` return type. `list_objects` continues to return summaries.

#### Response schema

| Field | Meaning |
| --- | --- |
| `namespace`, `bucket_name`, `name` | Namespace, bucket, and object name. |
| `size` | Actual object bytes read, before text or base64 conversion. |
| `content` | Object bytes read, represented according to `encoding`. |
| `encoding` | `"utf-8"` or `"base64"`. |
| `etag` | Entity tag. |
| `md5` | Verified base64 `Content-MD5` header. |
| `time_modified` | `Last-Modified` timestamp as an ISO 8601 datetime. |
| `storage_tier`, `version_id` | Service-provided storage tier and version ID. |
| `archival_state` | `archival-state` header for Archive-tier objects, such as `Restored`. |
| `content_type`, `content_encoding` | Original HTTP `Content-Type` and `Content-Encoding` headers. |
| `metadata` | `opc-meta-*` headers, with lowercase keys and the prefix removed; `{}` if absent. |

The first six fields are required. Unavailable service metadata is `null`.

For example, a five-byte text object produces:

```json
{
  "namespace": "example_namespace",
  "bucket_name": "example-bucket",
  "name": "hello.txt",
  "size": 5,
  "content": "hello",
  "encoding": "utf-8",
  "etag": "example-etag",
  "md5": null,
  "time_modified": "2026-11-17T14:09:37Z",
  "storage_tier": null,
  "archival_state": null,
  "version_id": "example-version",
  "content_type": "text/plain; charset=utf-8",
  "content_encoding": null,
  "metadata": {}
}
```

#### Content encoding

- Text media types (`text/*`, `application/json`, `application/xml`, and types ending
  in `+json` or `+xml`) are decoded strictly when the charset is UTF-8 or ASCII.
  An omitted charset defaults to UTF-8. The result uses `encoding: "utf-8"`.
- Binary or unknown media types, missing `Content-Type`, unsupported charsets, and
  invalid text use lossless `encoding: "base64"`.
- A non-identity HTTP `Content-Encoding`, such as `gzip`, also produces base64 of
  the original bytes, without decompression.
- Empty objects return `size: 0` and `content: ""`, with `encoding` selected by the
  same rules.

#### Content integrity

`get_object` verifies `Content-MD5` when provided. If MD5 is absent, it verifies
the base64 `opc-content-crc32c` checksum, which covers the complete object,
including multipart objects. Verification uses raw bytes before decoding or
base64 conversion. A checksum mismatch returns an error without content.

When neither supported full-object checksum is available, completeness relies on
the SDK's HTTP framing. An incorrectly short `Content-Length` can appear to be a
complete stream; the tool cannot independently detect this. `size` reports bytes
actually read. `ETag` and `opc-multipart-md5` are not used as full-object checksums.

#### Object-body limit

`OCI_MCP_MAX_GET_OBJECT_BYTES` sets the object-body limit in bytes. It defaults to
1 MiB (1,048,576 bytes) and must be a positive integer. For a 5 MiB limit:

```sh
OCI_MCP_MAX_GET_OBJECT_BYTES=5242880 uvx oracle.oci-object-storage-mcp-server
```

Set this in the MCP client's server `env` configuration or the service environment,
then restart the server. It applies to STDIO and HTTP. Empty, non-integer, zero,
or negative values prevent startup.

The limit counts bytes read from the SDK stream, including compressed bytes,
rather than using `Content-Length` as a size check. Oversized streams return an
error without partial content. The stream closes on success and failure.
Base64, JSON escaping, and metadata increase the response size; the object-body
limit is not a message-size or model-token limit.

#### HTTP client response limits

HTTP clients can impose a separate response limit. FastMCP 4.2.2's
`StreamableHttpTransport` defaults to 1 MiB per Server-Sent Event (SSE). With this
server's default HTTP configuration, protocol `2025-11-25` uses SSE responses.
The result includes content in both `content` and `structuredContent`, so a
600 KiB text object or 400 KiB binary object exceeds that default client limit.

Configure the client's event limit separately. For a Python FastMCP client:

```python
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

transport = StreamableHttpTransport(
    "https://mcp.example.com/mcp",
    auth="oauth",
    max_sse_event_size=3 * 1024 * 1024,
)
client = Client(transport)
```

The 3 MiB value fits the examples above; choose a value that accounts for your
objects' encoding, JSON escaping, and metadata. Other clients have their own
settings. Increasing the server's body limit does not raise the client's limit.
STDIO and JSON responses do not use SSE; client response and context limits still
apply.

## Third-Party APIs

Developers choosing to distribute a binary implementation of this project are responsible for obtaining and providing all required licenses and copyright notices for the third-party code used in order to ensure compliance with their respective open source licenses.

## Disclaimer

Users are responsible for their local environment and credential safety. Different language model selections may yield different results and performance.

## Upload root

`upload_object` only reads files under `OCI_MCP_UPLOAD_ROOT` (default: `<tmpdir>/oci-mcp-uploads`). Set this to the directory you intend to upload from. Paths outside the root, and paths under `~/.oci`, `~/.ssh`, `/etc`, `/run/secrets`, or `/var/run/secrets`, are rejected.

## License

Copyright (c) 2025 Oracle and/or its affiliates.
 
Released under the Universal Permissive License v1.0 as shown at  
<https://oss.oracle.com/licenses/upl/>.
