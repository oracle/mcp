# Changelog

## Unreleased

## 3.2.0

### Fixed

- Structured searches reject malformed compartment and root-tenancy OCIDs before sending a query to OCI.

### Security

- Read responses with OCI Resource Search data now append a provenance notice to MCP content and expose `oracle.com/oci-data-provenance` in result `_meta`. Tool descriptions also identify returned text as untrusted data. Clients can keep using the existing structured output.

## 3.1.0

### Changed

- Upgraded the server runtime to FastMCP 4.2.2. Tool listings now include display titles.
- Updated the locked dnspython version to 2.9.2.

## 3.0.4

### Fixed

- Fixed pagination limits in list tools to ensure results respect the requested maximum across API pages.

### Security

- Updated locked multidict to 6.9.1; updated locked AnyIO to 4.15.1; updated locked PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 3.0.3

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 3.0.2

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 3.0.1

### Fixed

- `search_resources_by_type` now validates resource types across all `ListResourceTypes` pages.
- Returned OCI fields are no longer wrapped in untrusted-data sentinel envelopes, restoring the stable response shapes from before 3.0.0.

## 3.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.resource_search.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
- `list_all_resources`, `search_resources`, and `list_resources_by_type` now validate `compartment_id` (OCID format), reject `'` in `display_name`, and validate `resource_type` against `ListResourceTypes`.

### Changed

- Returned `display_name`, freeform/defined tags, and additional details are wrapped in an `--- BEGIN/END UNTRUSTED OCI DATA ---` envelope.
