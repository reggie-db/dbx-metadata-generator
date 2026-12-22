"""Resolve editable notebook settings or explicit Databricks widget overrides."""

from __future__ import annotations

import json
from typing import Any, Mapping


CONFIGURATION_SOURCE = "configuration_source"


def notebook_settings(config: Mapping[str, Any], widgets: Any) -> dict[str, str]:
    """Use the settings cell unless widget mode is explicitly selected."""
    try:
        source = widgets.get(CONFIGURATION_SOURCE).strip().casefold()
    except Exception:
        widgets.dropdown(CONFIGURATION_SOURCE, "cell", ["cell", "widgets"], "Settings source")
        source = "cell"
    if source not in {"cell", "widgets"}:
        raise ValueError("configuration_source must be 'cell' or 'widgets'")

    settings = {
        name: value if isinstance(value, str) else json.dumps(value)
        for name, value in config.items()
    }
    if source == "cell":
        return settings

    for name, default in settings.items():
        try:
            value = widgets.get(name)
        except Exception:
            widgets.text(name, default, name.replace("_", " ").capitalize())
            value = widgets.get(name)
        settings[name] = value.strip()
    return settings
