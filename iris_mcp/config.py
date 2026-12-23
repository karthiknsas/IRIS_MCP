"""
Configuration, constants, and shared input validators for the IRIS Atelier MCP server.

Runtime settings are loaded from environment variables with local development defaults
so the server works out of the box locally and can be pointed at any remote or
containerized InterSystems IRIS instance via MCP client `env` config.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Runtime Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IrisConfig:
    """Immutable connection settings for the InterSystems IRIS Atelier API."""

    base_url: str
    api_ver: str
    username: str
    password: str
    verify_ssl: bool

    @classmethod
    def from_env(cls) -> IrisConfig:
        return cls(
            base_url=os.environ.get(
                "IRIS_BASE_URL", "http://localhost:52773/api/atelier"
            ).rstrip("/"),
            api_ver=os.environ.get("IRIS_API_VER", "v8").strip("/"),
            username=os.environ.get("IRIS_USER", "karthikn"),
            password=os.environ.get("IRIS_PASSWORD", "karthikn"),
            verify_ssl=os.environ.get("IRIS_VERIFY_SSL", "true").lower()
            not in ("0", "false", "no"),
        )


CONFIG = IrisConfig.from_env()

# Backwards-compatible module constants
BASE_URL: str = CONFIG.base_url
API_VER: str = CONFIG.api_ver
USERNAME: str = CONFIG.username
PASSWORD: str = CONFIG.password
VERIFY_SSL: bool = CONFIG.verify_ssl

# ---------------------------------------------------------------------------
# Identifier Patterns & Atelier Document Constants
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

# Valid categories accepted by %Api.Atelier.v1:GetDocNames
DOC_CATEGORIES: frozenset[str] = frozenset({"CLS", "RTN", "CSP", "OTH", "*"})

# Valid source formats accepted by %Api.Atelier.v4:GetDoc
DOC_FORMATS: frozenset[str] = frozenset({"udl", "xml", "%RO", "udl-multiline"})


# ---------------------------------------------------------------------------
# Shared Validation Helpers
# ---------------------------------------------------------------------------


def validate_namespace(
    namespace: str,
    *,
    uppercase: bool = False,
) -> tuple[str | None, str | None]:
    """Validate and normalize an IRIS namespace name.

    Returns `(normalized_namespace, None)` on success or `(None, error_message)` on failure.
    """
    ns = (namespace or "").strip()
    if uppercase:
        ns = ns.upper()
    if not ns or not VALID_NS_RE.match(ns):
        return None, f"Invalid namespace name: {namespace!r}"
    return ns, None


def validate_positive_number(name: str, value: float) -> str | None:
    """Return an error string if `value` is not a finite positive number, else None."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        return f"Invalid {name}: must be a finite number > 0 (got {value!r})"
    return None
