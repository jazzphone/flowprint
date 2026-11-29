"""The engine imports as flowprint_engine, without Home Assistant (the integration's own package needs it)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import engine_path  # noqa: F401  (loads flowprint_engine)
