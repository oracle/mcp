"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

"""Build a synthetic documentation index in the isolated MCP home and serve it."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    server = Path(__file__).resolve().parents[3] / "src/oracle-db-doc-mcp-server/oracle-db-doc-mcp-server.py"
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "example.html").write_text(
            "<html><head><title>Smoke test</title></head><body><h1>Smoke test</h1>"
            "<p>Synthetic Oracle Database documentation.</p></body></html>",
            encoding="utf-8",
        )
        subprocess.run([sys.executable, str(server), "idx", "-path", directory], stdout=sys.stderr, check=True)
    os.execv(sys.executable, [sys.executable, str(server), "mcp"])


if __name__ == "__main__":
    main()
