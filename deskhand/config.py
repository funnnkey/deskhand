"""Configuration: one JSON file on your machine, plus environment overrides.

The config file lives at ~/.deskhand/config.json (override with DESKHAND_CONFIG).
It holds no secrets. The model API key is read from the environment only, so it
never ends up in a file this tool writes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

APP_DIR = Path(os.environ.get("DESKHAND_HOME", str(Path.home() / ".deskhand")))


def default_config() -> Dict[str, Any]:
    return {
        "allowed_roots": [],
        "model": {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "timeout": 60,
        },
        "log_path": str(APP_DIR / "operations.log"),
        "profile_path": str(APP_DIR / "profile.json"),
        "applications_dir": str(APP_DIR / "applications"),
        "browser_profile": str(APP_DIR / "browser-profile"),
    }


def config_path() -> Path:
    override = os.environ.get("DESKHAND_CONFIG")
    if override:
        return Path(override).expanduser()
    return APP_DIR / "config.json"


class Config:
    """Read-only view over the config file with env overrides applied."""

    def __init__(self, data: Dict[str, Any], path: Path):
        merged = default_config()
        merged.update({k: v for k, v in data.items() if k != "model"})
        model = dict(default_config()["model"])
        model.update(data.get("model") or {})
        merged["model"] = model
        self.data = merged
        self.path = path
        # The file as it was read, so callers can tell a value the user set
        # from one that is only the built-in default.
        self.raw = dict(data or {})

    # --- folders -----------------------------------------------------
    @property
    def allowed_roots(self) -> List[Path]:
        roots = []
        for raw in self.data.get("allowed_roots") or []:
            p = Path(os.path.expanduser(str(raw)))
            try:
                roots.append(p.resolve())
            except OSError:
                roots.append(p.absolute())
        return roots

    # --- model -------------------------------------------------------
    @property
    def api_key(self):
        return os.environ.get("DESKHAND_API_KEY") or None

    @property
    def base_url(self) -> str:
        return os.environ.get("DESKHAND_BASE_URL") or self.data["model"]["base_url"]

    @property
    def model(self) -> str:
        return os.environ.get("DESKHAND_MODEL") or self.data["model"]["model"]

    @property
    def explicit_base_url(self):
        """The base_url written in the config file, or None when it is only the default."""
        value = (self.raw.get("model") or {}).get("base_url")
        return str(value) if value else None

    @property
    def explicit_model(self):
        """The model written in the config file, or None when it is only the default."""
        value = (self.raw.get("model") or {}).get("model")
        return str(value) if value else None

    @property
    def timeout(self) -> float:
        return float(self.data["model"].get("timeout", 60))

    # --- paths -------------------------------------------------------
    @property
    def log_path(self) -> Path:
        return Path(os.path.expanduser(self.data["log_path"]))

    @property
    def profile_path(self) -> Path:
        return Path(os.path.expanduser(self.data["profile_path"]))

    @property
    def applications_dir(self) -> Path:
        return Path(os.path.expanduser(self.data["applications_dir"]))

    @property
    def browser_profile(self) -> Path:
        """Where the browser keeps its own cookies and logins, like a Chrome profile."""
        return Path(os.path.expanduser(self.data["browser_profile"]))

    def to_json(self) -> Dict[str, Any]:
        return dict(self.data)


def load(path: Path = None) -> Config:
    path = Path(path) if path else config_path()
    if not path.exists():
        return Config({}, path)
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("%s does not contain a JSON object" % path)
    return Config(data, path)


def save(cfg: Config) -> Path:
    cfg.path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg.path, "w", encoding="utf-8") as fh:
        json.dump(cfg.to_json(), fh, indent=2)
        fh.write("\n")
    return cfg.path


def init(force: bool = False) -> Config:
    path = config_path()
    if path.exists() and not force:
        return load(path)
    cfg = Config(default_config(), path)
    save(cfg)
    return cfg


def allow_root(cfg: Config, folder: str) -> Config:
    """Add a folder to allowed_roots. The folder must already exist."""
    resolved = Path(os.path.expanduser(folder)).resolve()
    if not resolved.exists():
        raise FileNotFoundError("folder does not exist: %s" % resolved)
    if not resolved.is_dir():
        raise NotADirectoryError("not a folder: %s" % resolved)
    roots = [str(p) for p in cfg.allowed_roots]
    if str(resolved) not in roots:
        roots.append(str(resolved))
    cfg.data["allowed_roots"] = roots
    save(cfg)
    return cfg
