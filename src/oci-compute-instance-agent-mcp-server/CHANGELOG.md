# Changelog

## Unreleased

## 4.0.0

### Breaking Changes

- `run_instance_agent_command` requires explicit opt-in. Set `ORACLE_MCP_ENABLE_RESTRICTED_WRITES=true` before starting the server to enable this tool.

### Added

- MCP tool annotations describe read-only behavior and potential side effects.

## 3.1.0

### Changed

- Migrated the MCP runtime to FastMCP 4.2.2 for stdio and streaming HTTP. Tool listings include display titles.
- Updated the locked dnspython dependency to 2.9.2.

## 3.0.3

### Fixed

- Fixed pagination limits in list tools to ensure results respect the requested maximum across API pages.

### Security

- Updated locked AnyIO to 4.15.1; updated locked multidict to 6.9.1; updated PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 3.0.2

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 3.0.1

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 3.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.compute_instance_agent.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
