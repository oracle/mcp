# OCI Registry MCP Server

## Overview

This server provides tools to interact with the OCI Registry resources.
It includes tools to help with managing container repositories.


## Running the server

### STDIO transport mode

```sh
uvx oracle.oci-registry-mcp-server
```

### HTTP streaming transport mode

```sh
ORACLE_MCP_HOST=<bind_host> \
ORACLE_MCP_PORT=<port> \
ORACLE_MCP_BASE_URL=<public_base_url> \
OCI_REGION=<region> \
IDCS_DOMAIN=<idcs_domain> \
IDCS_CLIENT_ID=<client_id> \
IDCS_CLIENT_SECRET=<client_secret> \
IDCS_AUDIENCE=<audience> \
uvx oracle.oci-registry-mcp-server
```

Register `${ORACLE_MCP_BASE_URL}/auth/callback` in the OCI IAM confidential application. If `IDCS_REQUIRED_SCOPES` is unset, the default is `openid profile email oci_mcp.registry.invoke`.

FastMCP 4.2.2 dynamically registers MCP OAuth clients as public clients. Clients that declare `application_type: web` must register a non-loopback HTTPS redirect URI. Native MCP clients can register a loopback HTTP redirect URI.

### Restricted writes

`delete_container_repository` requires explicit opt-in. Set `ORACLE_MCP_ENABLE_RESTRICTED_WRITES=true` in the server process environment before starting either transport. By default, the restricted tools are omitted from discovery and calls are rejected. Restart the server and refresh tool discovery after changing the setting. OCI IAM permissions still apply.

Tool listings include MCP annotations that describe read-only behavior and potential side effects.

## Tools

| Tool Name | Description |
| --- | --- |
| create_container_repository | Create a new container repository |
| list_container_repositories | List container repositories in a given compartment |
| get_container_repository | Get details for a specific container repository |
| delete_container_repository | Delete a container repository |

⚠️ **NOTE**: `stdio` uses the configured OCI CLI profile. HTTP uses the authenticated OCI IAM user and does not use the local OCI CLI profile for request authentication.

## Third-Party APIs

Developers choosing to distribute a binary implementation of this project are responsible for obtaining and providing all required licenses and copyright notices for the third-party code used in order to ensure compliance with their respective open source licenses.

## Disclaimer

Users are responsible for their local environment and credential safety. Different language model selections may yield different results and performance.

## License

Copyright (c) 2025 Oracle and/or its affiliates.
 
Released under the Universal Permissive License v1.0 as shown at  
<https://oss.oracle.com/licenses/upl/>.
