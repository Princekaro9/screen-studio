"""Configuration locale et chemins de SCREEN STUDIO."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

APP_NAME = "KaroScreenStudio"


def app_data_dir() -> Path:
    """Retourne le dossier local de l'application, créé au besoin."""
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


CONFIG_PATH = app_data_dir() / "settings.json"
LOG_PATH = app_data_dir() / "screen-studio.log"


def default_recordings_dir() -> Path:
    legacy = Path.home() / "Videos" / "Karo Screen Studio"
    return legacy if legacy.exists() else Path.home() / "Videos" / "Screen Studio"


DEFAULTS: dict[str, Any] = {
    "language": "fr",
    "recordings_dir": str(default_recordings_dir()),
    "theme": "dark",
}


def load_config() -> dict[str, Any]:
    """Charge les préférences en conservant les valeurs par défaut manquantes."""
    try:
        saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError("Le fichier de préférences doit contenir un objet JSON.")
        return {**DEFAULTS, **saved}
    except FileNotFoundError:
        return DEFAULTS.copy()
    except (json.JSONDecodeError, OSError, ValueError):
        return DEFAULTS.copy()


def save_config(config: dict[str, Any]) -> None:
    """Écrit les préférences de manière atomique."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(CONFIG_PATH)
