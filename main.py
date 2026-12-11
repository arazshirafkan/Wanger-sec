"""Compatibility entry point for Render and local root-level deployments.

The active application lives in groupguard-v6/. Keeping this wrapper at the
repository root preserves Render's existing Start Command: python main.py.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent / "groupguard-v6"
sys.path.insert(0, str(PROJECT_DIR))

from main import amain  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
