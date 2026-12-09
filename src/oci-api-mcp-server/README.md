# OCI API MCP Server

## Overview

This server provides tools to run OCI CLI commands to interact with the OCI services.
It includes tools to help with OCI command execution and provide helpful information.

## Running the server

### STDIO transport mode

```sh
uvx oracle.oci-api-mcp-server
```

### HTTP streaming transport mode

`oracle.oci-api-mcp-server` supports `stdio` only.

## Tools

| Tool Name | Description |
| --- | --- |
| get_oci_command_help | Returns helpful instructions for running an OCI CLI command. Only provide the command after 'oci', do not include the string 'oci' in your command. |
| run_oci_command | Runs an OCI CLI command. This tool allows you to run OCI CLI commands on the user's behalf. Only provide the command after 'oci', do not include the string 'oci' in your command. |
| get_oci_commands (Resource) | Returns helpful information on various OCI services and related commands. |

⚠️ **NOTE**: All actions use the configured OCI CLI profile. `OCI_CLI_AUTH` is authoritative:
when it is set, `run_oci_command` adds no authentication override and lets the OCI CLI select
authentication. Otherwise, `run_oci_command` resolves `OCI_MCP_AUTH_TYPE` using
`oracle-mcp-common`. Supported values are `api_key`, `security_token`, `instance_principal`,
`resource_principal`, and `oke_workload_identity`. `auto` selects API-key or session-token
authentication from the selected profile's direct configuration. The server rejects unclassifiable
`auto` profiles and auth modes without OCI CLI equivalents (`identity_domain_upst`,
`instance_principal_delegation`, and `resource_principal_delegation`).

The server owns OCI CLI authentication and connection configuration. Commands cannot supply
global overrides such as `--auth`, `--profile`, `--config-file`, `--endpoint`, or `--proxy`.
The server also uses an empty OCI CLI RC file, so command and parameter aliases, canned queries,
defaults, and settings from a user CLI RC file are not applied.
Use least-privilege IAM and protect secrets.

### Downloading Object Storage objects

To read a single text object, pass this command to `run_oci_command`:

```text
os object get --namespace example --bucket-name reports --name report.txt --file -
```

Specify `--file -` once and supply the other options directly. The tool downloads
up to 1 MiB (1,048,576 bytes) of UTF-8 text in a single stream. It stops the download
and returns an error if the byte limit is exceeded. Use `--range` to request a
smaller byte range that starts and ends on UTF-8 character boundaries.

A successful download requires valid UTF-8. The tool returns the content in
`output` as parsed JSON when possible or as text otherwise. When the CLI exits
with an error, the tool returns its exit code and diagnostics. Invalid bytes in
partial output appear as replacement characters. Host file destinations and
`--from-json` are unsupported for `os object get`.

The tool rejects `os object bulk-download` and `os object sync --dest-dir` before
starting the OCI CLI. For upload-only sync, supply `--src-dir` and the other
options directly without `--from-json`.

## Third-Party APIs

Developers choosing to distribute a binary implementation of this project are responsible for obtaining and providing all required licenses and copyright notices for the third-party code used in order to ensure compliance with their respective open source licenses.

## Disclaimer

Users are responsible for their local environment and credential safety. Different language model selections may yield different results and performance.

## License

Copyright (c) 2025 Oracle and/or its affiliates.
 
Released under the Universal Permissive License v1.0 as shown at  
<https://oss.oracle.com/licenses/upl/>.
