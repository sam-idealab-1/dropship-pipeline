"""Load config.toml and fill in defaults."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"

DEFAULTS: dict = {
    "pipeline": {
        "steps": ["scrape_alibaba", "select_products"],
        "data_dir": "data",
    },
    "alibaba": {
        "max_products": 200,
        "page_size": 50,
        "max_pages": 20,
        "delay_seconds": 1.0,
        "currency": "USD",
        "language": "en",
    },
    # Step 2's defaults live in dropship/steps/select_products.py (DEFAULTS).
    "select_products": {},
    # Store page defaults live in dropship/storefront/build.py (SITE_DEFAULTS).
    "site": {},
}


def _merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load_config(path: str | Path | None = None) -> dict:
    """Return the config, with defaults filled in and data_dir made absolute.

    A relative data_dir is resolved against the config file's folder, so the
    program writes to the same place whichever directory you run it from.
    """
    cfg = copy.deepcopy(DEFAULTS)
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if cfg_path.exists():
        with open(cfg_path, "rb") as f:
            _merge(cfg, tomllib.load(f))
    elif path:
        raise FileNotFoundError(f"Config file not found: {cfg_path}")
    data_dir = Path(cfg["pipeline"]["data_dir"])
    if not data_dir.is_absolute():
        data_dir = cfg_path.resolve().parent / data_dir
    cfg["pipeline"]["data_dir"] = str(data_dir)
    return cfg
