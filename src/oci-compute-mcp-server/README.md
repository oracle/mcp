# OCI Compute MCP Server

## Overview

This server provides tools to interact with the OCI Compute resources.
It includes tools to help with managing compute instances.

## Running the server

### STDIO transport mode

```sh
uvx oracle.oci-compute-mcp-server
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
uvx oracle.oci-compute-mcp-server
```

Register `${ORACLE_MCP_BASE_URL}/auth/callback` in the OCI IAM confidential application. If `IDCS_REQUIRED_SCOPES` is unset, the default is `openid profile email oci_mcp.compute.invoke`.

FastMCP 4.2.2 dynamically registers MCP OAuth clients as public clients. Clients that declare `application_type: web` must register a non-loopback HTTPS redirect URI. Native MCP clients can register a loopback HTTP redirect URI.

For current credential paths, their relationship to Common's shared requirements, and source/test evidence limits, see [Compute authentication](docs/authentication.md). This explains the existing implementation without changing the startup procedure above.

### Restricted writes

`terminate_instance` and `update_instance` require explicit opt-in. Set `ORACLE_MCP_ENABLE_RESTRICTED_WRITES=true` in the server process environment before starting either transport. By default, the restricted tools are omitted from discovery and calls are rejected. Restart the server and refresh tool discovery after changing the setting. OCI IAM permissions still apply.

Tool listings include MCP annotations that describe read-only behavior and potential side effects.

## Tools

| Tool Name | Description |
| --- | --- |
| list_instances | List Instances in a given compartment |
| get_instance | Get Instance with a given instance OCID |
| launch_instance | Create a new instance |
| terminate_instance | Terminate an instance |
| update_instance | Update instance configuration |
| list_images | List images in a given compartment |
| get_image | Get Image with a given image OCID |
| instance_action | Perform actions on a given instance |

⚠️ **NOTE**: `stdio` uses the configured OCI CLI profile. HTTP uses the authenticated OCI IAM user and does not use the local OCI CLI profile for request authentication.

## Third-Party APIs

Developers choosing to distribute a binary implementation of this project are responsible for obtaining and providing all required licenses and copyright notices for the third-party code used in order to ensure compliance with their respective open source licenses.

## Disclaimer

Users are responsible for their local environment and credential safety. Different language model selections may yield different results and performance.

## License

Copyright (c) 2025 Oracle and/or its affiliates.
 
Released under the Universal Permissive License v1.0 as shown at  
<https://oss.oracle.com/licenses/upl/>.
