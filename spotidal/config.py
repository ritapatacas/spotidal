"""Where the light version keeps its state. Separate from the full app's
~/.config/spotidal, so the two can live on the same machine."""
import os
from pathlib import Path

import yaml

CONFIG_DIR = Path(
    os.environ.get("SPOTIDAL_LIGHT_HOME", "~/.config/spotidal-light")
).expanduser()
CREDENTIALS = CONFIG_DIR / "credentials.yml"
SPOTIFY_TOKEN = CONFIG_DIR / "spotify_token.json"
DATABASE = CONFIG_DIR / "matches.db"


def ensure_config_dir():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)


def load_credentials() -> dict:
    try:
        stored = yaml.safe_load(CREDENTIALS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return stored if isinstance(stored, dict) else {}


def save_credentials(section: str, values: dict):
    """Update one section in place, leaving the others alone."""
    stored = load_credentials()
    stored[section] = values
    ensure_config_dir()
    temporary = CREDENTIALS.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        yaml.safe_dump(stored, file)
    os.replace(temporary, CREDENTIALS)


SETTINGS = CONFIG_DIR / "settings.yml"
DEFAULT_FOLDER = "~/Music/Spotidal"


def download_folder() -> str:
    try:
        saved = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = None
    return (saved or {}).get("folder") or DEFAULT_FOLDER


def save_download_folder(folder: str):
    ensure_config_dir()
    SETTINGS.write_text(yaml.safe_dump({"folder": folder}, allow_unicode=True), encoding="utf-8")
