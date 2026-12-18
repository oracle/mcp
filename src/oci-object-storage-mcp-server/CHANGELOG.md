# Changelog

## Unreleased

### Added

- `head_object` inspects current or versioned object metadata without downloading
  content or writing local files. Returns OCI HEAD content headers, full-object and
  multipart checksums, archive restore expiry, bucket-key status, request IDs, and
  custom metadata. `version_id` can be omitted, `null`, or empty to select the
  current object. ([#564](https://github.com/oracle/mcp/issues/564))

## 3.0.0

### Breaking Changes

- `get_object` returns `ObjectContent` instead of `ObjectSummary`, with object
  identity, metadata, content, and `utf-8` or `base64` encoding.

### Added

- `OCI_MCP_MAX_GET_OBJECT_BYTES` configures the `get_object` body limit at startup;
  default 1 MiB. Invalid values prevent startup.
- `get_object` preserves the service's archival state as optional `archival_state`.

### Changed

- Upgraded the MCP runtime to FastMCP 4.2.2. Tool listings now include display titles.
- Updated the locked dnspython dependency to 2.9.2.

### Fixed

- Fixed `get_object` failing with `'Response' object has no attribute 'name'` by
  reading the SDK stream. The byte limit is enforced while reading,
  oversized streams return an error without partial content,
  and the stream closes on success and failure.
  ([#563](https://github.com/oracle/mcp/issues/563))
- `get_object` verifies `Content-MD5` when provided and rejects mismatched bodies,
  including streams ended early by incorrect HTTP framing.
- When `Content-MD5` is absent, `get_object` verifies the full-object
  `opc-content-crc32c` checksum, including for multipart objects.

## 2.0.3

### Security

- Updated locked multidict to 6.9.1; updated locked AnyIO to 4.15.1; updated locked `PyJWT` to 2.15.1 and `urllib3` to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 2.0.2

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 2.0.1

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.
- Updated Object Storage response models and tests to use Pydantic v2 serialization and configuration APIs, removing deprecation warnings during unit tests. ([#304](https://github.com/oracle/mcp/issues/304))

## 2.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.object_storage.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
- `upload_object` now restricts `file_path` to a configured upload root. Set `OCI_MCP_UPLOAD_ROOT` to choose the directory (default: `<tmpdir>/oci-mcp-uploads`). Paths outside this root, and paths under `~/.oci`, `~/.ssh`, `/etc`, `/run/secrets`, or `/var/run/secrets`, are rejected.
