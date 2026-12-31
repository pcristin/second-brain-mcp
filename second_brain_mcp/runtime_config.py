"""Local installation settings shared by the HTTP service and command-line tools."""

import os
from pathlib import Path
import re
from urllib.parse import urlsplit


def enabled(environ, name):
    """Read an HTTP service opt-in without exposing the raw setting."""
    return environ.get(name, "0").strip().lower() in {"1", "true", "yes", "on"}


def vault_root(environ=None):
    env = os.environ if environ is None else environ
    value = env.get("SECOND_BRAIN_ROOT")
    if value is None:
        return Path.home() / ".local" / "share" / "second-brain"
    if not value.strip():
        raise ValueError("SECOND_BRAIN_ROOT cannot be empty")
    return Path(value.strip()).expanduser()


def env_file():
    return Path(os.environ.get("SECOND_BRAIN_ENV_FILE", vault_root() / ".env.local")).expanduser()


def https_origin(value):
    """Accept one exact HTTPS origin, with an optional explicit port."""
    parsed = urlsplit(value)
    labels = (parsed.hostname or "").split(".")
    if (parsed.scheme != "https" or parsed.path not in ("", "/")
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", parsed.netloc)
            or parsed.port == 0 or len(parsed.hostname or "") > 253
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
            or value.rstrip("/") != "https://" + parsed.netloc):
        raise ValueError("expected one HTTPS origin without credentials, path, query or fragment")
    return "https://" + parsed.netloc.lower()
