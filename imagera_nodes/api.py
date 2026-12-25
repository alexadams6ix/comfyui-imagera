"""The calls to the Imagera API: price, run, wait, files. Only addresses of Imagera are ever called."""

import asyncio
import json
import os
import ssl
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import certifi

VERSION = "0.1.1"
HOME = os.environ.get("IMAGERA_BASE_URL", "https://api.imagera.ai").rstrip("/")
KEYS_PAGE = "https://platform.imagera.ai/keys"
SETTING = "Imagera.Account.APIKey"

#: A run that takes longer is left running; its request id fetches the files later.
LONGEST_WAIT = 60 * 60
#: Seconds between two looks at a run.
LOOK_EVERY = 2.0
ENDED = ("COMPLETED", "FAILED", "CANCELLED")
#: How often a call is sent again when the network or the server fails, and how long a full queue is waited for.
TRIES = 5
LONGEST_LINE = 10 * 60

Answer = dict[str, Any]
Pause = Callable[[float], Awaitable[None]]


class ApiError(RuntimeError):
    """The API said no. The text is written for the person at the screen."""

    def __init__(self, status: int, problem: Answer) -> None:
        self.status = status
        self.code = str(problem.get("code") or "")
        fields = [f"{e.get('path', '').strip('/')}: {e.get('message', '')}".strip(": ") for e in problem.get("errors") or []]
        text = " ".join([str(problem.get("detail") or problem.get("title") or f"HTTP {status}"), *fields])
        if self.code == "unauthorized":
            text = f"Imagera refused the API key. Check it in Settings > Imagera, or make a new one at {KEYS_PAGE}."
        page = problem.get("top_up_url")
        super().__init__(f"{text} Add funds: {page}" if page and page not in text else text)


def key() -> str:
    """The API key: from the environment, else from ComfyUI's settings. It never stands in a node, so no workflow carries it."""
    if found := os.environ.get("IMAGERA_API_KEY", "").strip():
        return found
    import folder_paths

    settings = Path(folder_paths.get_user_directory()) / "default" / "comfy.settings.json"
    try:
        found = str(json.loads(settings.read_text(encoding="utf-8")).get(SETTING) or "").strip()
    except (OSError, ValueError):
        found = ""
    if not found:
        raise RuntimeError(f"Imagera needs an API key. Paste it in Settings > Imagera, or set IMAGERA_API_KEY. Keys: {KEYS_PAGE}")
    return found


class Api:
    """One node's connection. Use it as `async with Api(key) as api`."""

    def __init__(self, api_key: str = "", pause: Pause = asyncio.sleep) -> None:
        self._key = api_key
        self._pause = pause

    async def __aenter__(self) -> "Api":
        trusted = ssl.create_default_context()
        trusted.load_verify_locations(certifi.where())
        self._web = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=trusted),
            headers={"User-Agent": f"comfyui-imagera/{VERSION}"},
            timeout=aiohttp.ClientTimeout(total=None, connect=30, sock_read=120),
            trust_env=True,
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._web.close()

    # ── Calls ────────────────────────────────────────────────────────────

    async def call(self, method: str, path: str, body: Answer | None = None, headers: dict[str, str] | None = None) -> Answer:
        """One call. Every call here may be sent twice without harm: a run carries a key that lets it start and cost only once."""
        sent = {**({"Authorization": f"Key {self._key}"} if self._key else {}), **(headers or {})}
        failures, stood = 0, 0.0
        while True:
            try:
                async with self._web.request(method, HOME + path, json=body, headers=sent, allow_redirects=False) as reply:
                    answer, status, after = _json(await reply.text()), reply.status, reply.headers.get("Retry-After", "")
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                if failures >= TRIES:
                    raise RuntimeError(f"Imagera could not be reached: {error or type(error).__name__}") from None
                answer, status, after = {}, 503, ""
            if status < 300 and answer.get("code") != "request_not_ready":
                return answer
            full = status == 429
            passes = answer.get("retryable", full or status >= 500) and answer.get("request_status") not in ENDED
            if not passes or (stood >= LONGEST_LINE if full else failures >= TRIES):
                raise ApiError(status, answer)
            await self._pause(wait := min(float(after) if after.isdigit() else 2**failures, 60))
            stood += wait
            failures += not full

    async def price(self, model: str, body: Answer) -> float:
        """The most this request can cost, in dollars. Nothing runs."""
        answer = await self.call("POST", f"/v1/estimate/{model}", body)
        return float(answer.get("held_usd") or answer["usd"])

    async def submit(self, model: str, body: Answer) -> str:
        job = await self.call("POST", f"/v1/queue/{model}", body, {"Idempotency-Key": str(uuid.uuid4()), "Imagera-Tags": "comfyui"})
        return str(job["request_id"])

    async def wait(self, request_id: str, on_look: Callable[[Answer, float], None]) -> tuple[Answer, Answer]:
        """Waits for a run. Answers with its result and its last status."""
        waited = 0.0
        while waited < LONGEST_WAIT:
            status = await self.call("GET", f"/v1/queue/requests/{request_id}/status")
            on_look(status, waited)
            if status["status"] in ENDED:
                return await self.call("GET", f"/v1/queue/requests/{request_id}"), status
            await self._pause(LOOK_EVERY)
            waited += LOOK_EVERY
        raise RuntimeError(f"Still running after an hour. Fetch it later: put {request_id} into resume_request_id.")

    async def cancel(self, request_id: str) -> bool:
        """Stops a run that has not started. One that has started goes on and is charged."""
        try:
            await self.call("PUT", f"/v1/queue/requests/{request_id}/cancel")
        except (ApiError, RuntimeError):
            return False
        return True

    # ── Files ────────────────────────────────────────────────────────────

    async def upload(self, data: bytes, content_type: str) -> str:
        """Puts a file into the account's storage and answers with the link a model can read."""
        place = await self.call("POST", "/v1/files", {"content_type": content_type})
        if len(data) > (most := int(place["max_bytes"])):
            raise RuntimeError(f"This file has {len(data) / 1e6:.0f} MB; at most {most / 1e6:.0f} MB can be sent.")
        async with self._web.put(_ours(place["upload_url"]), data=data, headers=place["headers"]) as reply:
            reply.raise_for_status()
        return str(place["url"])

    async def download(self, url: str) -> bytes:
        for failures in range(TRIES + 1):
            try:
                async with self._web.get(_ours(url)) as reply:
                    reply.raise_for_status()
                    return await reply.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if failures == TRIES:
                    raise
                await self._pause(2**failures)
        raise AssertionError("unreachable")


def _json(text: str) -> Answer:
    """The answer; empty when something on the way answered with a page of its own."""
    try:
        answer = json.loads(text)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def _ours(url: str) -> str:
    parts, home = urlsplit(url), urlsplit(HOME)
    if (parts.scheme, parts.netloc) == (home.scheme, home.netloc):
        return url
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".imagera.ai"):
        raise RuntimeError("The API answered with an address outside imagera.ai; it was not opened.")
    return url
