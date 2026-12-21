"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import re

_TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_INTEGRATION = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def build_additional_user_agent(
    project: str,
    version: str,
    *,
    tool_name: str | None = None,
    integration: str | None = None,
) -> str:
    """Build the OCI SDK additional_user_agent from trusted server package metadata.

    Supply the registered MCP tool name and a stable, lowercase integration ID.
    Invalid optional labels are omitted independently.
    """
    name = project.removeprefix("oracle.").removesuffix("-server")
    parts = [f"{name}/{version}"]
    # Concatenation preserves the validated text even for str-backed enum members.
    if tool_name is not None and _TOOL_NAME.fullmatch(tool_name):
        parts.append("mcp-tool/" + tool_name)
    if integration is not None and _INTEGRATION.fullmatch(integration):
        parts.append("mcp-integration/" + integration)
    return " ".join(parts)
