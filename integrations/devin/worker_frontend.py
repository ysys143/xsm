"""Devin owned worker frontend: one turn over `devin acp`, bound before the model runs.

The whole frontend is clients/python/xsm_acp_worker.py; this file is the entry the
worker definition admits by path and digest.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "clients/python"))
from xsm_acp_worker import main

if __name__ == "__main__":
    raise SystemExit(main())
