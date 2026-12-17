# Changelog

All notable changes to `oracle-mcp-common` are documented in this file.

## Unreleased

## 0.3.1

### Added

- Added `build_additional_user_agent` to format a server's OCI SDK user agent
  with optional MCP tool and integration labels. Launchers can choose a stable
  integration ID without registering it with Common.

## 0.3.0

### Breaking Changes

- Require FastMCP `>=4.0.0,<5.0.0`. Consumers restricted to FastMCP 3.x must
  coordinate their Common and FastMCP dependency updates before adopting this release.

### Changed

- Configure CIMD registration through FastMCP's public `enable_cimd` parameter.
  The authentication builder interfaces and caller-specific signer behavior are unchanged.

## 0.2.0

### Added

- Added RPv2.1.2 authentication with refreshed time-bound security contexts and realm-aware bootstrap endpoints.

### Security

- Updated locked AnyIO to 4.15.1, multidict to 6.9.1, PyJWT to 2.15.1, and urllib3 to 2.8.0.

## 0.1.4

### Added

- `IDCSHttpAuthOptions.enable_cimd` (default `True`). Set it to `False` to turn off
  CIMD client registration on hosts without direct internet egress; clients then
  register with DCR against `/register`, which never leaves the host.

### Changed

- Runtime package metadata now reads the installed distribution version, with
  `pyproject.toml` as the single source of truth.

### Fixed

- `build_idcs_http_auth()` now sends resource scopes to IDCS qualified with
  `IDCS_AUDIENCE`, as `/authorize` requires, on the advertised defaults, the
  authorize request, and the refresh request. Before, bare scopes such as
  `oci_mcp.<server>.invoke` were rejected with `invalid_scope` and sign-in could not
  complete. `required_scopes` stays bare, because it is checked against the issued
  token's bare `scope` claim. A scope that already starts with the audience is not
  qualified again, so non-URL primary audiences work too.

### Security

- Updated `cryptography` to 50.0.1 to prevent PKCS#7 EnvelopedData decryption from exposing a Bleichenbacher oracle through distinguishable errors and timing (CVE-2026-69247).

## 0.1.3

### Changed

- Excluded development artifacts and local configuration from the shared library’s source distribution.

## 0.1.2

### Fixed

- Session-token authentication now requires only `key_file` and
  `security_token_file`, allowing profiles created by `oci session authenticate`
  to work without API-key-only fields such as `user`, `fingerprint`, or
  `tenancy`. ([#400](https://github.com/oracle/mcp/issues/400))

## 0.1.1

### Added

- Exported authentication type, config file, and profile resolution helpers for
  consumers that need the same credential-selection behavior without
  constructing an OCI SDK signer.

## 0.1.0

### Added

- Introduced shared OCI SDK authentication contexts for API keys, session
  tokens, Identity Domains UPST exchange, instance and resource principals,
  delegation tokens, and OKE workload identity.
- Added HTTP OCI IAM/IDCS provider setup and caller-specific request-token
  exchange for authenticated MCP servers.
- Added inheritance-safe OCI profile classification for session-token
  authentication.
