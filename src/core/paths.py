"""Repository and package data roots."""

from __future__ import annotations

from pathlib import Path
from typing import Final

SRC_ROOT: Final = Path(__file__).resolve().parents[1]
REPO_ROOT: Final = SRC_ROOT.parent
