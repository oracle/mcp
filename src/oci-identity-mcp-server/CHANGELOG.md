# Changelog

## Unreleased

## 3.1.0

### Changed

- Upgraded the server runtime to FastMCP 4.2.2. Tool listings now include display titles.
- Updated the locked dnspython version to 2.9.2.

## 3.0.4

### Fixed

- Fixed pagination limits in list tools to ensure results respect the requested maximum across API pages. For list_compartments, when include_root=True, the root compartment counts toward the total limit; with limit=1, only the root is returned and no child-compartment list request is made. (#476)

### Security

- Updated locked multidict to 6.9.1; updated locked AnyIO to 4.15.1; updated locked `PyJWT` to 2.15.1 and `urllib3` to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 3.0.3

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 3.0.2

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 3.0.1

### Removed

- `create_auth_token` tool. OCI returns the auth-token secret only in the create response, and an MCP tool result passes through the LLM context, so there is no safe way for this server to deliver the secret. Create auth tokens via the OCI Console or `oci iam auth-token create` instead. (3.0.0 had redacted the secret, which left an unusable token; this removes the tool to make the limitation explicit.)

## 3.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.identity.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
