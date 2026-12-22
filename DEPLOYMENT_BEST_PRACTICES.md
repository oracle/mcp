# MCP Server Deployment Best Practices

Before enabling a tool, identify **who can invoke it, whose credentials it uses, and which resources those credentials can reach**. Start with the smallest set of tools and permissions that lets the intended callers complete their task.

The servers in this repository are [reference implementations for exploration and prototyping](README.md#project-scope). They are not intended for production use. Check the README for your [chosen server](src/) to see which transports and authentication modes it supports. If you cannot enforce the controls needed for shared access, keep the server local.

## Trace a tool call

```mermaid
flowchart LR
    User --> Client["AI agent / MCP client"]
    Client --> Server["MCP server"]
    Server --> Tool["MCP tool"]
    Tool --> Service["Cloud API / database / service"]
```

Check authorization at two points. The MCP server should verify that the caller may use the tool on the requested target. The downstream service checks the credentials the tool presents, which may belong to the server itself.

For example, a server that lists compute instances might call Oracle Cloud Infrastructure (OCI) using an [instance principal](https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/callingservicesfrominstances.htm). OCI sees the instance as the caller. If two teams share the server, the server must still check which compartments each team may query. Otherwise, either team could list instances in every compartment the instance principal can access.

## Choose a deployment model

Keep the server private by default. Choose the narrowest access that works for your clients. Container restrictions apply alongside the controls for your transport.

| Deployment | What to check |
| --- | --- |
| Local standard input/output (`stdio`) | Verify the executable and launch arguments. Limit the files and environment variables the child process inherits. No MCP listening port is needed. |
| Local HTTP | Bind to loopback, validate HTTP origins, and authenticate clients. Other processes on the host may be able to reach the port. |
| Local container | Publish only required ports on loopback. Run as a non-root user and mount only the files the server needs. |
| Shared private service | Restrict network access, use TLS, authenticate each caller, isolate sessions, and audit tool calls. |
| Internet-facing service | Review the need for public access and complete a security review first. Apply the shared service controls, rate limits, and abuse monitoring. |

## Restrict network access

For local HTTP, bind the host listener to `127.0.0.1` or `::1`. For [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports), validate the `Origin` header on every incoming connection. If the header is present and invalid, return HTTP 403. An allowed origin alone cannot establish caller identity.

For local development with Podman, check both the container listener and the host port. This example assumes the server already listens on port 8888 on the container's network interface. Set `MCP_SERVER_IMAGE` to the image you reviewed before running the command.

```sh
podman run --rm -p 127.0.0.1:8888:8888 "${MCP_SERVER_IMAGE}"
```

This [Podman port mapping](https://docs.podman.io/en/latest/markdown/podman-run.1.html) publishes the port only on the host's IPv4 loopback address. Omitting the host address (`-p 8888:8888`) can publish the port on all host interfaces. Check which other containers can reach the server directly over the container network.

For remote clients, use HTTPS and restrict access with private networks and firewall rules. If a reverse proxy authenticates callers, block direct access to the backend and strip client-supplied identity headers before adding trusted ones.

## Authenticate and authorize callers

- Authenticate every protected HTTP request. A session ID alone is insufficient. For OAuth, follow the [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization). Verify the token issuer, intended audience, expiration, and required scopes.
- Use credentials intended for the downstream service. Never forward the client's MCP bearer token as an API credential. See [MCP security best practices](https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices) for token and session handling.
- Authorize the caller for the requested operation and target before making a service call. Enforce this even when a client hides the tool from its menu.
- Keep each caller's sessions, credentials, authenticated clients, and cached results separate. If authentication or token exchange fails, reject the request without falling back to the server's own credentials.

## Limit downstream permissions

Give each workload a dedicated identity. Scope OCI resource or instance principal policies to the operations and compartments the workload needs. For the inventory example, grant only the permissions needed to list instances in the selected compartments. Leave out permissions to launch or terminate instances.

Apply the same limits to service accounts and database users. For a reporting tool, grant read access to the required views and keep administrative credentials out of the process. Use separate identities for different environments.

## Restrict tools and validate inputs

- Enable only required tools. For general API or SQL tools, restrict the underlying operations too. Prefer predefined queries with bound parameters when the task only needs a fixed report.
- Validate resource identifiers, file paths, URLs, and bulk selection limits against the caller's allowed scope. Prevent callers from choosing arbitrary executables, packages, or code to run.
- Treat retrieved content as untrusted input. For example, if a document tells the agent to upload a file, require independent authorization for the upload. This limits the impact of prompt injection.
- For destructive, bulk, or access-changing operations, show the exact targets and consequences. Bind any required approval to the caller, operation, and targets. See [tool safety](docs/tool-safety.md) for safeguards and handling uncertain outcomes.

## Protect credentials and dependencies

Prefer short-lived credentials. Use a secret manager or a protected credential file and plan how to rotate and revoke access. Keep secrets out of source control, container layers, command arguments, and chat transcripts.

Verify package publishers and image sources. Pin reviewed versions or image digests for repeatable deployments. Require human review of AI-generated code and configuration before use, including install commands, dependencies, and permissions.

## Harden the runtime

Run the server without administrative privileges. Use read-only mounts where possible and restrict writes to dedicated directories. Avoid mounting an entire home directory or the container runtime socket. Limit outbound traffic to required services and set timeouts, memory limits, and bounds on request size and concurrency.

## Monitor and respond

Assign an owner to review access, patch dependencies, and investigate alerts. Record the caller, tool, sanitized target, request ID, and outcome so the owner can correlate calls with downstream audit events. Exclude tokens, credentials, raw prompts, and sensitive request or result data. Restrict access to logs and alert on repeated denials or unexpected spikes in activity.

If you suspect misuse, isolate the endpoint, stop the server, revoke affected access, and preserve audit records. Review downstream actions before restoring access. Follow [SECURITY.md](SECURITY.md) to report suspected vulnerabilities privately.

## Pre-deployment checklist

Test the controls that apply to your deployment with non-sensitive data in an isolated environment. For a shared service, give two test callers access to different resources. Repeat the review when network exposure, identities, permissions, enabled tools, or software versions change.

- [ ] An intended client can connect. A client outside the allowed network cannot reach the listener.
- [ ] Remote connections use TLS. Clients cannot bypass the authenticating proxy to reach the backend directly.
- [ ] A Streamable HTTP request with a disallowed `Origin` returns HTTP 403.
- [ ] The server denies requests for protected resources when the access token is missing, expired, or issued for a different audience.
- [ ] An authorized read succeeds. The same caller's request for an out-of-scope target fails before the downstream call.
- [ ] A second caller cannot reuse the first caller's session or retrieve the first caller's cached results.
- [ ] The workload's effective permissions match the task. For example, the inventory server can list instances in the approved compartment but cannot terminate them.
- [ ] The server rejects disabled tools, invalid inputs, and requests missing required approval before executing the operation.
- [ ] The running package or image matches the reviewed version. The process has only the expected mounts, secrets, and outbound access.
- [ ] Audit records distinguish allowed and denied calls without exposing sensitive data.
- [ ] The owner can stop the server and revoke access. A test request with revoked credentials fails.
