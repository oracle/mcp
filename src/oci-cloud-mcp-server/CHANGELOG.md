# Changelog

## Unreleased

### Added

- `invoke_oci_api` forwards explicit calls to deprecated and retired SDK methods and includes advisory warnings in `result_meta.lifecycle` on results and errors when the SDK notice is recognized.
- `invoke_oci_api` now returns available HTTP status, work request ID, Location and Retry-After values in `result_meta`, including status links for IoT raw commands.

### Changed

- Hide retired Operations Insights and AI Language methods from discovery by default, regardless of the host's time locale. Use `list_client_operations(include_retired=true)` or `describe_oci_operation` to inspect retirement dates and available batch replacements.

### Fixed

- Preserve the latest request ID and status metadata when shaping a response fails, including during pagination.
- Keep exact matches first and rank keyword matches by relevance regardless of deprecation. Typo suggestions exclude retired methods.
- Recognize hidden retired method names separated by spaces, underscores, hyphens, dots or slashes. Both discovery tools return retirement details and only verified replacements.

- Start the OCI Cloud container from its installed virtual-environment entry point without resolving workspace dependencies at runtime.

- Write the server log to `~/.oci-cloud-mcp-server/audit.log` instead of the shared `/tmp/audit.log`. Set `OCI_CLOUD_MCP_AUDIT_LOG_DIR` to use another directory. On Linux and macOS the log is used only when the directory and every directory above it are controlled by root or the server user, and the log and its backup are restricted to mode `0600` when opened, including existing files; on macOS, ACLs that grant access are refused. The server now keeps running when the log cannot be used, at startup or during a write or rotation, with one notice on stderr that does not include log records; before, it ended during import on Windows and for a second user of the same machine.

## 2.4.0

### Changed

- Require FastMCP 4.2.2 and `oracle-mcp-common>=0.3.0,<0.4.0` for the
  FastMCP 4 runtime and shared authentication integration.

- Update locked dnspython to 2.9.2.

- Resolve Common from the published package within the existing dependency bounds
  for development and CI. Local Common source testing now requires explicit opt-in.

## 2.3.1

### Security

- Resolve client and model names through the installed OCI SDK's service exports and model mappings. Validate operation and explicit model identities before constructors, and reuse validated objects for error hints instead of resolving rejected input again.

## 2.3.0

### Added

- Support `resource_principal_v212` authentication through the shared Common library.

### Fixed

- Report explicit boolean result truncation consistently in `invoke_oci_api` auto, summary, and full modes, including complete collection envelopes; keep summary-sample truncation separate from source completeness.
- Continue traversal across unset SDK record arrays, preserving Logging Search, DNS, and Object Storage collection shapes and metadata even on empty or prefix-only pages.
- Check SDK support before using SCIM offset keywords; preserve search pages requiring request-body continuation. Include locally capped non-paginated lists in completeness metadata.

- Select `invoke_oci_api` pagination from SDK continuation arguments instead of operation-name prefixes, and serialize scalar summaries and aggregate responses without iterable conversion.
- Support declared native collection envelopes, including Identity Domains `resources` with token or SCIM continuation, while retaining per-page metadata and reporting incomplete capped results in full and summary modes. Non-collection paged aggregates retain their native payload and expose continuation for manual traversal.

### Security

- Updated locked AnyIO to 4.15.1; updated locked multidict to 6.9.1; updated PyJWT to 2.15.1 and urllib3 to 2.8.0; updated `cryptography` to 50.0.2 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

### Changed

- Require `oracle-mcp-common>=0.2.0,<0.3.0` for the coordinated Common authentication release.

## 2.2.3

### Changed

- Excluded development artifacts, local configuration, and container build files from source-distribution packages.

## 2.2.2

### Changed

- Updated dependency locks for FastMCP 3.4.5, OCI SDK 2.182.1, and refreshed authentication-related transitive packages.

## 2.2.1

### Changed

- Updated dependency range for `oracle-mcp-common` to `>=0.1.2,<0.2.0`.

## 2.2.0

### Changed

- Updated dependency locks for FastMCP 3.4.2, OCI SDK 2.179.0, and refreshed authentication-related transitive packages.
- Moved stdio OCI SDK credential and signer resolution, plus HTTP OCI IAM/IDCS provider and request-token exchange setup, to `oracle-mcp-common`. Stdio supports explicit API-key, security-token, Identity Domains UPST, instance/resource principal, delegation, and OKE workload-identity modes.

### Fixed

- Prevented a named API-key profile from inheriting `security_token_file` from `[DEFAULT]` and signing as a different principal.
- Failed safely when a directly selected session token is unreadable or invalid instead of silently falling back to API-key authentication.
- Fixed `invoke_oci_api` pagination for OCI responses that expose records through `results`, including Logging Search `search_logs`.

## 2.1.0

### Security

- Restricted `invoke_oci_api` and `describe_oci_operation` to public OCI SDK client methods, preventing private and dunder method invocation.
- Restricted `__model_fqn` and `__class_fqn` request-model hints to OCI SDK model classes under `oci.*.models` with OCI model schema metadata.

### Fixes

- Fixed field projection for empty list responses so successful empty OCI list calls return `[]` instead of an error.
- Added `available_fields` metadata for unmatched field projections to make field-selection errors easier to repair.

### Documentation

- Updated invocation guidance to describe the current parameter repair hints and field-projection metadata.

## 2.0.0

### Breaking Changes

- HTTP transport now requires OCI IAM/IDCS authentication and no longer uses local OCI CLI profile credentials for request authentication.
- HTTP deployments must set `ORACLE_MCP_BASE_URL`, `OCI_REGION`, `IDCS_DOMAIN`, `IDCS_CLIENT_ID`, `IDCS_CLIENT_SECRET`, and `IDCS_AUDIENCE`, and register `${ORACLE_MCP_BASE_URL}/auth/callback`.
- The default required scopes are `openid profile email oci_mcp.cloud.invoke`; set `IDCS_REQUIRED_SCOPES` to override.
