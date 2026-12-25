"""The models and their settings, as the API lists them.

Nothing about a model is typed in by hand. A copy of the list ships with the pack, so the nodes are there at once and without a
network. In the background it is read again from the API, at the start and then every six hours; press R in ComfyUI to see it.
"""

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from .api import Api

Model = dict[str, Any]

SHIPPED = Path(__file__).resolve().parent.parent / "catalog.json"
READ_AGAIN = 6 * 3600

#: Left as the API sets them: the content filter stays on, and the account decides about backup servers.
NOT_OURS = frozenset({"nsfw_checker", "enable_safety_checker", "safety_tolerance", "backup_servers"})
#: What a rule of the API is kept for.
KEPT = ("type", "enum", "default", "minimum", "maximum", "minItems", "maxItems", "maxLength", "format", "items", "description")

log = logging.getLogger("imagera")
_lock = threading.Lock()
_now: dict[str, Any] = {}
_asked_at = 0.0


def compact(listed: list[Model], paths: dict[str, Any], made: float) -> dict[str, Any]:
    """The two public answers of the API, cut down to what the nodes need."""
    models = {}
    for one in listed:
        path = paths.get(f"/v1/queue/{one['id']}", {}).get("post")
        if path is None:
            continue
        schema = path["requestBody"]["content"]["application/json"]["schema"]
        models[one["id"]] = {
            "name": one["name"],
            "makes": one["output_type"],
            "jobs": one["capabilities"],
            "price_by": one["pricing"].get("dimensions") or [],
            "from_usd": (one["pricing"].get("usd") or {}).get("min"),
            "fields": {
                name: {word: rule[word] for word in KEPT if word in rule}
                for name, rule in schema["properties"].items()
                if name not in NOT_OURS and not rule.get("x-legacy")
            },
            "required": schema.get("required", []),
            "one_of": [option["required"] for option in schema.get("anyOf", [])],
        }
    return {"made": made, "models": models}


async def read() -> dict[str, Any]:
    """The list as it is now. Both addresses are public; no key is sent."""
    async with Api() as api:
        listed, described = await asyncio.gather(api.call("GET", "/v1/models"), api.call("GET", "/openapi.json"))
    return compact(listed["data"], described["paths"], time.time())


def models() -> dict[str, Model]:
    """Every model by its id."""
    _start()
    return _now["models"]


def made() -> float:
    """When the list in use was read. It changes with the list."""
    _start()
    return _now["made"]


def _start() -> None:
    global _asked_at
    with _lock:
        if not _now:
            _now.update(max(filter(None, map(_load, (SHIPPED, _saved()))), key=lambda one: one["made"]))
        if time.monotonic() - _asked_at < READ_AGAIN and _asked_at:
            return
        _asked_at = time.monotonic()
    threading.Thread(target=_refresh, name="imagera-models", daemon=True).start()


def _refresh() -> None:
    try:
        fresh = asyncio.run(read())
        if not fresh["models"]:
            return
        with _lock:
            _now.update(fresh)
        saved = _saved()
        saved.parent.mkdir(parents=True, exist_ok=True)
        draft = saved.with_suffix(".new")
        draft.write_text(json.dumps(fresh), encoding="utf-8")
        draft.replace(saved)
    except Exception as error:  # the copy at hand goes on working
        log.info("[Imagera] The model list was not refreshed: %s", error)


def _saved() -> Path:
    import folder_paths

    return Path(folder_paths.get_user_directory()) / "imagera" / "catalog.json"


def _load(file: Path) -> dict[str, Any] | None:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
