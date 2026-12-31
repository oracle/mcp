# Changelog

## Unreleased

### Fixed

- `update_load_balancer_backend_set` and `update_load_balancer_listener` keep the settings that the caller leaves out, such as SSL, cookie stickiness, connection limits, hostnames, rule sets and routing policy, instead of removing them.

## 1.1.0

### Changed

- Migrated the MCP runtime to FastMCP 4.2.2 for stdio and streaming HTTP. Tool listings include display titles.
- Updated the locked dnspython dependency to 2.9.2.

## 1.0.3

### Security

- Updated locked multidict to 6.9.1; updated locked AnyIO to 4.15.1; updated locked `PyJWT` to 2.15.1 and `urllib3` to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 1.0.2

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 1.0.1

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 1.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.load_balancer.invoke`; set `IDCS_REQUIRED_SCOPES` to override.

### Added

- Initial project setup.
