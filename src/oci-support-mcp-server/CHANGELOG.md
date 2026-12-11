# Changelog

## Unreleased

## 2.2.0

### Security

- Read responses with OCI Support data now append a provenance notice to MCP content and expose `oracle.com/oci-data-provenance` in result `_meta`. Tool descriptions also identify returned text as untrusted data. Clients can keep using the existing structured output.

## 2.1.0

### Changed

- Upgraded the MCP runtime to FastMCP 4.2.2 for stdio and Streamable HTTP.
## 2.0.4

### Security

- Updated locked AnyIO to 4.15.1; updated locked PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 2.0.3

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 2.0.2

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

### Fixed

- OCI Support clients now use canonical user-agent telemetry for HTTP token-exchange and API-key authentication paths.

## 2.0.1

### Fixed

- Returned OCI fields are no longer wrapped in untrusted-data sentinel envelopes, restoring the stable response shapes from before 2.0.0.

## 2.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.support.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
