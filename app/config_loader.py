"""Load application settings from config/settings.json."""

import json


def load_config():
    """Read and return the application configuration."""
    with open("config/settings.json", "r", encoding="utf-8") as f:
        return json.load(f)