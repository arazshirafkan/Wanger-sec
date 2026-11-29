"""Compatibility entry point for Render and local root-level deployments.

The application itself lives in groupguard/. Keeping this wrapper lets the
existing Render Start Command (python main.py) continue to work.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent / "groupguard"
sys.path.insert(0, str(PROJECT_DIR))

from main import amain  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
