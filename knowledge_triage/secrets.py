"""Loads .env from repo root and exposes secrets without ever logging them."""
from __future__ import annotations

import os
import pathlib

from dotenv import load_dotenv

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_ENV = _REPO_ROOT / ".env"

if _ENV.exists():
    load_dotenv(_ENV)


def get(name: str, *, required: bool = False) -> str | None:
    val = os.environ.get(name)
    if required and not val:
        raise RuntimeError(f"Missing required secret {name} (set it in {_ENV})")
    return val


def have(name: str) -> bool:
    return bool(os.environ.get(name))


def repo_root() -> pathlib.Path:
    return _REPO_ROOT
