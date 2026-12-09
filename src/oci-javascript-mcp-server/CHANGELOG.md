# Changelog

## Unreleased

### Fixed

- Validate Object Storage namespace names before invoking SDK operations so
  requests use the intended OCI HTTPS endpoint. Operations such as
  `getNamespace` continue to work without a namespace name.

- Use one elapsed-time budget for Podman cleanup. After a command times out,
  wait for it to close within the remaining grace period, even if signalling
  fails. A CLI still running at the six-second guard can outlive the tool reply.

- Remove the execution network with `podman network rm` so cleanup works on
  versions that do not support `--ignore`. Exit code 1 means the network is
  already absent. Other removal errors are reported. Cleanup waits for a pending
  network create to close before removal and reports failure if the budget expires.

## 0.2.0

### Breaking Changes

- Mark failed `run_javascript` executions with MCP `isError: true` while retaining
  all six structured result fields. Clients must handle the outer error flag.
- Reject empty, malformed, or wrong-type `discover_oci` identifiers and child
  identifiers without their required parents instead of silently falling back
  to a shallower discovery level.

### Added

- Include the installed OCI SDK for TypeScript/JavaScript version in both tool
  descriptions, derived from package metadata at startup rather than a fixed
  version or dependency range.
- Advertise output schemas, tool titles, risk annotations, and complete input
  guidance for execution and progressive SDK discovery. Validate discovery
  result variants and preserve existing extraction data.
- Document executable constructed-client and bounded-pagination examples,
  response limits, and resource reconciliation before retrying failed mutations.

## 0.1.2

### Fixed

- Preserve OCI status codes, service codes, operation details, and request IDs in
  uncaught `run_javascript` errors so callers can assess failures and retry decisions.

### Security

- Updated @grpc/grpc-js to 1.14.6, proxy-addr to 2.0.8, brace-expansion to 5.0.12, and fast-uri to 3.1.8.

## 0.1.1 - 2026-09-30

### Breaking Changes

- Replace the internal raw-JSON gRPC v1 session with the protobuf-defined v4
  session. Update the host and rebuild its runner image together; older runners
  are not supported. Public MCP tools and response fields are unchanged.

### Added

- Build-generated TypeScript codecs and gRPC bindings, tested before release and
  included in the npm package and runner image rather than source control. No
  runtime schema loading or generation is required. Wire-format compatibility
  tests preserve the contract; OCI data retains bounded JSON validation.

### Changed

- Return stdout/stderr with the final result and use native gRPC readiness,
  deadlines, cancellation, and failure status; remove the obsolete custom framing
  layer and duplicate transport timer/timeout field. The overall execution
  watchdog and isolate execution limit remain in place.
- Bootstrap each runner's execution-scoped TLS identity only over stdin; remove
  the unused file-based certificate path.

### Fixed

- Disable SDK circuit breakers and retries on per-call OCI clients while retaining
  cancellation, so successful responses and service errors are returned promptly
  instead of failing with an OCI cleanup timeout.
- Truncate oversized stdout/stderr at UTF-8 character boundaries so output-limit
  errors remain structured results rather than gRPC protocol failures.
- Preserve the remaining gRPC deadline inside the isolate, including subsecond
  execution budgets.
- Generate bindings and compile through Moon dependencies before tests, type
  checks, and packaging, without relying on npm lifecycle hooks.
- Require a final successful gRPC status before accepting runner results, propagate
  MCP request cancellation to execution and OCI work, and consistently enforce
  the configured result-size limit across the host and runner.
- Ship a compiled JavaScript npm entry point and bindings so installed packages
  run without Node's unsupported TypeScript stripping under `node_modules`.
- Preserve JavaScript source and log strings across gRPC, including unpaired
  UTF-16 surrogates, using bounded UTF-16LE payloads.
- Start execution after gRPC readiness, ignore messages after completion,
  and terminate executions when runner replies encounter backpressure.
- Bound cleanup when an OCI call ignores cancellation, and return a structured
  output-limit error when a script catches the console exception.
- Let final gRPC status determine the outcome once the runner responds, even if
  the Podman CLI exits first.

### Security

- Bound all runner RPC frames, including rejected requests, and attempt Podman
  resource removal even if its run command does not close.
