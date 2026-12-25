"""A stand-in for the paid half of the Imagera API, so a test spends nothing.

Models and settings are the live ones (public, no key). Keys, prices, runs and files are made up here. The key picks the account
("good" or "poor"; anything else is refused) and a word in the prompt picks how a run goes ("slow", "fails", "busy", "flaky",
"twice at once", "past the limit", "foreign", "see-through", "two sizes"). Every request is written to the log file.

    python tests/stand_in.py <port> <log file>
"""

import io
import json
import pathlib
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from typing import Any

import av
import numpy as np
from aiohttp import web
from PIL import Image

LIVE = "https://api.imagera.ai"
KEPT = pathlib.Path(tempfile.gettempdir()) / "imagera-comfyui-live"
PORT, LOG = int(sys.argv[1]), pathlib.Path(sys.argv[2])
HERE = f"http://127.0.0.1:{PORT}"
runs: dict[str, dict[str, Any]] = {}
answered: dict[str, dict[str, Any]] = {}
seen: Counter[str] = Counter()


#: A model the pack has never heard of: the first one under another name.
NEW = "made-this-morning"


def live(path: str) -> bytes:
    """A public answer of the real API, kept for an hour, with one new model in it."""
    kept = KEPT / path.strip("/").replace("/", "_")
    if not kept.exists() or time.time() - kept.stat().st_mtime > 3600:
        KEPT.mkdir(exist_ok=True)
        with urllib.request.urlopen(
            urllib.request.Request(LIVE + path, headers={"User-Agent": "comfyui-imagera-test"}), timeout=60
        ) as answer:
            kept.write_bytes(answer.read())
    said = json.loads(kept.read_bytes())
    if path == "/v1/models":
        said["data"].append({**next(one for one in said["data"] if one["id"] == "z-image"), "id": NEW})
    else:
        said["paths"][f"/v1/queue/{NEW}"] = said["paths"]["/v1/queue/z-image"]
    return json.dumps(said).encode()


def picture(size: tuple[int, int] = (64, 48), alpha: int | None = None) -> bytes:
    file = io.BytesIO()
    Image.new("RGB" if alpha is None else "RGBA", size, (200, 40, 90) if alpha is None else (200, 40, 90, alpha)).save(file, "PNG")
    return file.getvalue()


def clip() -> bytes:
    file = io.BytesIO()
    with av.open(file, "w", format="mp4") as box:
        track = box.add_stream("h264", rate=8)
        track.codec_context.width, track.codec_context.height, track.codec_context.pix_fmt = 64, 48, "yuv420p"
        for shade in range(8):
            box.mux(track.encode(av.VideoFrame.from_ndarray(np.full((48, 64, 3), shade * 30, np.uint8), format="rgb24")))
        box.mux(track.encode(None))
    return file.getvalue()


def song() -> bytes:
    file = io.BytesIO()
    with av.open(file, "w", format="wav") as box:
        track = box.add_stream("pcm_s16le", rate=8000, layout="mono")
        wave = (np.sin(np.arange(8000) / 5) * 20000).astype(np.int16)[None]
        frame = av.AudioFrame.from_ndarray(wave, format="s16", layout="mono")
        frame.sample_rate = 8000
        box.mux(track.encode(frame))
        box.mux(track.encode(None))
    return file.getvalue()


FILES = {
    "one.png": (picture(), "image/png"),
    "clear.png": (picture(alpha=90), "image/png"),
    "wide.png": (picture((80, 48)), "image/png"),
    "clip.mp4": (clip(), "video/mp4"),
    "song.wav": (song(), "audio/wav"),
    "shape.glb": (b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little"), "model/gltf-binary"),
    "logo.svg": (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><circle cx="4" cy="4" r="4"/></svg>', "image/svg+xml"),
}
MAKES = {
    "image": ("images", ["one.png"]),
    "video": ("videos", ["clip.mp4"]),
    "audio": ("audio", ["song.wav", "song.wav"]),
    "model3d": ("files", ["shape.glb"]),
}


def problem(status: int, code: str, detail: str, headers: dict[str, str] | None = None, **more: Any) -> web.Response:
    text = json.dumps({"type": "about:blank", "title": code, "status": status, "code": code, "detail": detail, **more})
    return web.Response(status=status, text=text, content_type="application/problem+json", headers=headers)


def refusal(model: str, body: dict[str, Any]) -> web.Response | None:
    """What the API would refuse: a field the model does not have, a value it does not take, a field that is missing."""
    post = json.loads(live("/openapi.json"))["paths"][f"/v1/queue/{model}"]["post"]
    schema = post["requestBody"]["content"]["application/json"]["schema"]
    rules, errors = schema["properties"], []
    for field, value in body.items():
        rule = rules.get(field)
        if rule is None:
            errors.append({"path": f"/{field}", "message": "is not a field of this model"})
        elif "enum" in rule and value not in rule["enum"]:
            errors.append({"path": f"/{field}", "message": "is not one of the allowed values"})
        elif rule.get("type") == "array" and not isinstance(value, list):
            errors.append({"path": f"/{field}", "message": "must be a list"})
    errors += [{"path": f"/{field}", "message": "is required"} for field in schema.get("required", []) if field not in body]
    return problem(422, "invalid_request", "One or more fields were rejected.", errors=errors) if errors else None


async def answer(request: web.Request) -> web.Response:
    path, method = request.path, request.method
    raw = await request.read()
    sent = json.loads(raw) if raw and "json" in request.content_type else None
    entry = {"method": method, "path": path, "body": sent, "size": len(raw), "type": request.content_type, "headers": dict(request.headers)}
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")
    if path.startswith("/files/"):
        data, kind = FILES[path.split("/")[-1]]
        return web.Response(body=data, content_type=kind)
    if path.startswith("/upload/"):
        return web.Response()
    if path in ("/v1/models", "/openapi.json"):
        return web.Response(body=live(path), content_type="application/json")
    key = request.headers.get("Authorization", "").removeprefix("Key ")
    if key not in ("good", "poor"):
        return problem(401, "unauthorized", "A valid Imagera API key is required.")
    text = str((sent or {}).get("prompt") or (sent or {}).get("text") or "")
    if path == "/v1/files":
        name = f"{len(seen)}-{time.time_ns()}"
        place = {
            "url": f"{HERE}/seen/{name}",
            "upload_url": f"{HERE}/upload/{name}",
            "headers": {"Content-Type": sent["content_type"]},
            "max_bytes": 50_000_000,
        }
        return web.json_response(place, status=201)
    if path.startswith("/v1/estimate/"):
        return refusal(path.split("/")[-1], sent) or web.json_response({"usd": 0.25, "held_usd": 0.4, "currency": "usd"})
    if path.startswith("/v1/queue/requests/"):
        name = path.split("/")[4]
        run = runs.get(name)
        if run is None:
            return problem(404, "request_not_found", f"No run {name} on this account.")
        if path.endswith("/cancel"):
            run["state"] = "CANCELLED"
            return web.json_response({"request_id": name, "status": "CANCELLED"})
        if path.endswith("/status"):
            run["looks"] += 1
            done = run["looks"] > (200 if "slow" in run["text"] else 1)
            state = "FAILED" if done and "fails" in run["text"] else "COMPLETED" if done else "IN_PROGRESS"
            return web.json_response(
                {"request_id": name, "status": state, "cost": {"usd": 0.25, "currency": "usd", "status": "settled" if done else "held"}}
            )
        if "fails" in run["text"]:
            return problem(
                502, "provider_error", "The model could not make this. Nothing was charged.", retryable=True, request_status="FAILED"
            )
        where, names = MAKES[run["makes"]]
        names = (
            ["logo.svg"]
            if run["draws"]
            else ["clear.png"]
            if "see-through" in run["text"]
            else ["one.png", "wide.png"]
            if "two sizes" in run["text"]
            else names
        )
        host = "https://cdn.example.com" if "foreign" in run["text"] else HERE
        made = [{"url": f"{host}/files/{one}", "file_name": one, "content_type": FILES[one][1]} for one in names]
        return web.json_response(
            {
                "request_id": name,
                "status": "COMPLETED",
                "model": run["model"],
                where: made,
                "extras": {"last_frame": {"url": f"{HERE}/files/one.png"}},
            }
        )
    if path.startswith("/v1/queue/"):
        model = path.split("/")[-1]
        if key == "poor":
            return problem(
                402,
                "insufficient_balance",
                "This run costs $0.25 and the balance is $0.00.",
                top_up_url="https://platform.imagera.ai/billing",
            )
        if refused := refusal(model, sent):
            return refused
        once = request.headers["Idempotency-Key"]
        if once in answered:
            return web.json_response(answered[once], status=202)
        seen[once] += 1
        if "past the limit" in text:
            return problem(
                429,
                "spend_limit_exceeded",
                "This run would take this key past its daily spending limit.",
                {"Retry-After": "40000"},
                retryable=False,
            )
        if "twice at once" in text and seen[once] == 1:
            return problem(409, "idempotency_conflict", "The first try is still being booked.", retryable=True)
        if "busy" in text and seen[once] <= 2:
            return problem(429, "concurrency_limit_reached", "Too many runs at once.", {"Retry-After": "1"}, retryable=True)
        listed = next(one for one in json.loads(live("/v1/models"))["data"] if one["id"] == model)
        name = f"run-{len(runs) + 1}"
        runs[name] = {
            "text": text,
            "model": model,
            "makes": listed["output_type"],
            "draws": "vector-output" in listed["capabilities"],
            "looks": 0,
            "state": "",
        }
        answered[once] = {"request_id": name, "status": "IN_QUEUE"}
        if "flaky" in text:  # accepted, but the answer gets lost
            return problem(503, "internal_error", "Try again.", retryable=True)
        return web.json_response(answered[once], status=202)
    return problem(404, "not_found", path)


if __name__ == "__main__":
    app = web.Application(client_max_size=100_000_000)
    app.router.add_route("*", "/{path:.*}", answer)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)
