"""Where coldhunt keeps things.

Everything personal lives in one home folder: ``COLDHUNT_HOME`` if set, else
the current directory. Inside it: ``coldhunt.yaml`` (your settings),
``.env`` (keys), ``prompts/`` (your writing rules and example emails) and
``data/`` (the database, tokens, logs). The repo's ``.gitignore`` keeps all
of them out of git.
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def home() -> Path:
    return Path(os.environ.get("COLDHUNT_HOME") or os.getcwd()).expanduser().resolve()


def data_dir() -> Path:
    d = home() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return data_dir() / "coldhunt.db"


def config_file() -> Path:
    return home() / "coldhunt.yaml"


def prompt_file(name: str) -> Path:
    """A prompt from the home's prompts/ folder, else the packaged default."""
    mine = home() / "prompts" / name
    return mine if mine.is_file() else PACKAGE_DIR / "defaults" / name
