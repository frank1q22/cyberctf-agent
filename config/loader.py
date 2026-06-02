"""
Load and resolve settings.yaml with environment variable substitution.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

_ENV_VAR_PATTERN = re.compile(r"\$\{([^}]+)\}")
_settings: dict[str, Any] | None = None


def _resolve_env_vars(obj: Any) -> Any:
    """Recursively replace ${VAR} and ${VAR:-default} placeholders with environment values."""
    if isinstance(obj, str):
        def _replacer(match: re.Match) -> str:
            expr = match.group(1)
            if ":-" in expr:
                var_name, default_val = expr.split(":-", 1)
                return os.environ.get(var_name.strip(), default_val)
            return os.environ.get(expr.strip(), "")
        return _ENV_VAR_PATTERN.sub(_replacer, obj)
    elif isinstance(obj, dict):
        return {k: _resolve_env_vars(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_resolve_env_vars(item) for item in obj]
    return obj


def load_settings(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load settings from YAML file with env var resolution."""
    global _settings

    load_dotenv()

    if config_path is None:
        config_path = Path(__file__).parent / "settings.yaml"
    else:
        config_path = Path(config_path)

    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    _settings = _resolve_env_vars(raw)
    return _settings


def get_settings() -> dict[str, Any]:
    """Return cached settings, loading if necessary."""
    global _settings
    if _settings is None:
        return load_settings()
    return _settings
