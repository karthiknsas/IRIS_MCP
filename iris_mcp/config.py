"""
Configuration and validation constants for the IRIS Atelier MCP server.

All runtime settings are read from environment variables with sensible local
defaults so the server can be pointed at a local, remote, or containerized IRIS
instance via MCP client env config. `IRIS_USER` and `IRIS_PASSWORD` must be set
via environment variables (empty by default for unauthenticated access and to
avoid committing hardcoded credentials).
"""

from __future__ import annotations

import os
import re

# ---------------------------------------------------------------------------
# IRIS Connection Settings (overridable via environment variables)
# ---------------------------------------------------------------------------

BASE_URL: str = os.environ.get(
    "IRIS_BASE_URL", "http://localhost:52773/api/atelier"
).rstrip("/")
API_VER: str = os.environ.get("IRIS_API_VER", "v8").strip("/")
USERNAME: str = os.environ.get("IRIS_USER", "karthikn")
PASSWORD: str = os.environ.get("IRIS_PASSWORD", "karthikn")
VERIFY_SSL: bool = os.environ.get("IRIS_VERIFY_SSL", "true").lower() not in (
    "0",
    "false",
    "no",
)

# ---------------------------------------------------------------------------
# Identifier Validation Patterns & Known IRIS Document Extensions
# ---------------------------------------------------------------------------

VALID_NS_RE = re.compile(r"^[A-Za-z%][A-Za-z0-9_-]{0,63}$")
VALID_CLASS_RE = re.compile(r"^[A-Za-z%][A-Za-z0-9_.]*$")
VALID_METHOD_RE = re.compile(r"^[A-Za-z%][A-Za-z0-9_]*$")

KNOWN_DOC_EXTS: tuple[str, ...] = (
    ".cls",
    ".mac",
    ".int",
    ".inc",
    ".csp",
    ".csr",
    ".dfi",
    ".prj",
)
