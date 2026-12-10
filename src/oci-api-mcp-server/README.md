# OCI API MCP Server

## Overview

This server provides tools to run OCI CLI commands to interact with the OCI services.
It includes tools to help with OCI command execution and provide helpful information.

## Running the server

The server supports Linux and macOS.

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
Set the region in the configured OCI profile or through `OCI_CLI_REGION` in the server
environment. `run_oci_command` rejects caller-supplied `--region`, `--debug`, and `-d`,
including `-d` in grouped short flags.

The server also uses an empty OCI CLI RC file, so command and parameter aliases, canned queries,
defaults, and settings from a user CLI RC file are not applied.
Use least-privilege IAM and protect secrets.

### Command argument examples

For `generative-ai imported-model create-from-objectstorage`, set the source bucket's
region in the `region` field of `--from-json`. The Generative AI API client uses the
server-configured region.

```text
generative-ai imported-model create-from-objectstorage --from-json '{
  "compartmentId": "<compartment-ocid>",
  "namespace": "<object-storage-namespace>",
  "bucketName": "<bucket-name>",
  "prefixName": "<model-prefix>",
  "region": "us-phoenix-1"
}'
```

Use `--option=value` when a subcommand option value begins with a dash. For example,
pass `--display-name=-daily` to filter by the display name `-daily`.
For `compute instance list`, place `--` before the subcommand options to pass the
display name separately, as in `-- --display-name -daily`.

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
starting the OCI CLI. For local-to-bucket sync, supply `--src-dir` and the other
options directly. The tool rejects `--delete` and `--from-json` for sync.

## Audit log

The audit log records tool and resource names, outcomes, and OCI CLI failure
codes. Command tools also record the recognized CLI command path, such as
`compute instance list`. If only a command group is recognized, the log records
that group. If no path can be resolved, it records `unknown`. Audit events omit
options, argument values, profile names, and CLI output.

By default, the server writes to `~/.oci-api-mcp-server/audit.log`. Set
`OCI_API_MCP_AUDIT_LOG_DIR` to an absolute directory path in the MCP server's
`env` configuration or in the environment that launches the server. The parent
path must already exist, be controlled by the server account or root, and
prevent other users from replacing the destination. The server can create the
final directory if its parent permits it. The log rotates at 5 MiB and keeps one
backup, `audit.log.1`, in the same directory.

The audit directory must be owned by the server account and have mode `0700`.
Active and rotated files use mode `0600`, including existing regular log files
owned by the server account. On macOS, the server rejects access-granting ACLs
on the audit path, including inherited entries. Deny-only entries are allowed.
An invalid or unsafe override causes startup to fail. The server starts the
OCI CLI only after it writes the acceptance event. If the CLI fails to launch,
the audit log records `launch_error`.

Older releases used `/tmp/audit.log`. Review and secure or remove any previous
log and its backup according to your retention policy.

## Third-Party APIs

Developers choosing to distribute a binary implementation of this project are responsible for obtaining and providing all required licenses and copyright notices for the third-party code used in order to ensure compliance with their respective open source licenses.

## Disclaimer

Users are responsible for their local environment and credential safety. Different language model selections may yield different results and performance.

## License

Copyright (c) 2025 Oracle and/or its affiliates.
 
Released under the Universal Permissive License v1.0 as shown at  
<https://oss.oracle.com/licenses/upl/>.
