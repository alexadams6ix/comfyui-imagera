"""Writes catalog.json, the copy of the model list that ships with the pack: python dev/snapshot.py"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from imagera_nodes import catalog  # noqa: E402  (the folder above must be on the path first)

fresh = asyncio.run(catalog.read())
catalog.SHIPPED.write_text(json.dumps(fresh, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
print(len(fresh["models"]), "models,", catalog.SHIPPED.stat().st_size // 1024, "KB")
