# Changelog

## Unreleased

## 3.0.0

### Breaking Changes

- `terminate_instance` and `update_instance` require explicit opt-in. Set `ORACLE_MCP_ENABLE_RESTRICTED_WRITES=true` before starting the server to enable these tools.

### Added

- MCP tool annotations describe read-only behavior and potential side effects.

## 2.2.0

### Changed

- Upgraded the Compute server to FastMCP 4.2.2 for stdio and streaming HTTP.

## 2.1.0

### Fixed

- Fixed pagination limits in list tools to ensure results respect the requested maximum across API pages.

### Added

- `launch_instance` can now use an existing boot volume as its source by accepting `boot_volume_id`.

### Fixed

- `launch_instance` rejects empty `boot_volume_id` values instead of launching from the default image.
- Enforce the total result limit across paginated Compute MCP tool responses.

### Security

- Updated locked AnyIO to 4.15.1; updated locked multidict to 6.9.1; updated PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 2.0.2

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 2.0.1

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 2.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.compute.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
