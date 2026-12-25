"""The nodes. Each is one kind of job: which models do it, and what comes out."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from comfy_api.latest import ComfyExtension, io

from . import catalog, fields, media
from .api import Answer, Api, key
from .catalog import Model
from .fields import InputError, Media

log = logging.getLogger("imagera")

#: Highest price of one run, unless the person sets another.
PRICE_LIMIT = 2.0
WORDS = ("prompt", "text", "instruction")


class Result(NamedTuple):
    """What a node gives: its socket, the files that belong there, and how they are read."""

    socket: io.Output
    of_type: str
    read: Callable[[list[media.File]], Any]


PICTURES = Result(io.Image.Output("images", display_name="images"), "image/", media.pictures)
DRAWINGS = Result(io.SVG.Output("svg", display_name="svg"), "image/svg", media.drawings)
VIDEO = Result(io.Video.Output("video", display_name="video", is_output_list=True), "video/", media.videos)
SOUND = Result(io.Audio.Output("audio", display_name="audio", is_output_list=True), "audio/", media.sounds)
MODEL = Result(io.File3DAny.Output("model_file", display_name="model_file", is_output_list=True), "", media.models)

_schemas: dict[str, tuple[float, io.Schema]] = {}


class ImageraNode(io.ComfyNode):
    """Runs one hosted model: settings in, price checked, files out."""

    title: str
    about: str
    gives: Result
    #: What the text box asks for, and the setting it feeds: the first of these the model has.
    asks = "What should it show?"
    words = WORDS
    #: The model a new node starts with, as long as the API has it.
    first = ""

    @classmethod
    def does(cls, model: Model) -> bool:
        """Whether this node offers the model."""
        raise NotImplementedError

    @classmethod
    def offered(cls) -> dict[str, Model]:
        found = {name: model for name, model in catalog.models().items() if cls.does(model)}
        return {name: found[name] for name in sorted(found, key=lambda name: (name != cls.first, name))}

    @classmethod
    def define_schema(cls) -> io.Schema:
        read_at, schema = _schemas.get(cls.__name__, (0.0, None))
        if schema is None or read_at != catalog.made():
            read_at, schema = _schemas[cls.__name__] = catalog.made(), cls._schema()
        return schema

    @classmethod
    def _schema(cls) -> io.Schema:
        offered = cls.offered()
        return io.Schema(
            node_id=f"Imagera{cls.__name__}",
            display_name=f"Imagera {cls.title}",
            category="Imagera",
            description=cls.about,
            search_aliases=[model["name"] for model in offered.values()],
            inputs=[
                io.String.Input(
                    "prompt", multiline=True, default="", placeholder=cls.asks, tooltip="Models that take no text leave it out."
                ),
                io.DynamicCombo.Input(
                    "model",
                    [io.DynamicCombo.Option(name, fields.inputs(model, cls.words)) for name, model in offered.items()],
                    tooltip="Its id at Imagera. Every model shows its own settings; prices: https://platform.imagera.ai",
                ),
                io.Int.Input(
                    "seed",
                    default=0,
                    min=0,
                    max=2**31 - 1,
                    control_after_generate=io.ControlAfterGenerate.fixed,
                    tooltip="Change it to run the same settings again. Unchanged settings give the last result back and cost nothing.",
                ),
                io.Float.Input(
                    "max_price_usd",
                    default=PRICE_LIMIT,
                    min=0,
                    max=1000,
                    step=0.01,
                    tooltip="Above this price nothing runs. Set it to 0 to only see the price.",
                ),
                io.String.Input(
                    "resume_request_id",
                    default="",
                    optional=True,
                    advanced=True,
                    tooltip="The id of an earlier run, to fetch its files. Nothing new runs.",
                ),
            ],
            outputs=[cls.gives.socket, io.String.Output("info", display_name="info", tooltip="Request id, price and links, as JSON")],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    async def execute(
        cls, prompt: str, model: dict[str, Any], seed: int, max_price_usd: float, resume_request_id: str = ""
    ) -> io.NodeOutput:
        async with Api(key(), _pause) as api:
            request_id = resume_request_id.strip() or await cls._start(api, model, prompt, seed, max_price_usd)
            result, status = await cls._finish(api, request_id)
            made = [file for name in ("images", "videos", "audio", "files") for file in result.get(name) or []]
            mine = [file for file in made if str(file["content_type"]).startswith(cls.gives.of_type)]
            if not mine:
                raise RuntimeError(
                    f"Run {request_id} made no file for this node: {', '.join(str(file['content_type']) for file in made) or 'nothing'}."
                )
            data = await asyncio.gather(*(api.download(file["url"]) for file in mine))
        out = await asyncio.to_thread(cls.gives.read, [(str(file["file_name"]), one) for file, one in zip(mine, data, strict=True)])
        info = {
            "request_id": request_id,
            "model": result.get("model"),
            "price_usd": (status.get("cost") or {}).get("usd"),
            "files": [file["url"] for file in made],
            "extras": {
                name: extra["url"] for name, extra in (result.get("extras") or {}).items() if isinstance(extra, dict) and "url" in extra
            },
        }
        return io.NodeOutput(out, json.dumps({name: value for name, value in info.items() if value}, indent=2))

    # ── Steps ────────────────────────────────────────────────────────────

    @classmethod
    async def _start(cls, api: Api, picked: dict[str, Any], prompt: str, seed: int, limit: float) -> str:
        """Checks the settings, uploads the connected media, compares the price with the limit, and only then starts the run."""
        name = str(picked["model"])
        model = catalog.models().get(name)
        if model is None:
            raise InputError(f"Imagera has no model called {name} any more. Pick another one.")
        body = fields.body(model, cls.words, prompt, seed, picked)
        cls._say("Sending your files" if any(_media_in(value) for value in body.values()) else "Asking for the price")
        body = {field: await _sent(api, value) for field, value in body.items()}
        price = await api.price(name, body)
        if price > limit:
            raise InputError(f"This run costs up to {_dollars(price)}, more than the {_dollars(limit)} in max_price_usd. Nothing ran.")
        request_id = await api.submit(name, body)
        log.info("[Imagera] %s started, up to %s, request %s", name, _dollars(price), request_id)
        return request_id

    @classmethod
    async def _finish(cls, api: Api, request_id: str) -> tuple[Answer, Answer]:
        from comfy.model_management import InterruptProcessingException

        def look(status: Answer, waited: float) -> None:
            state = "Waiting in line" if status["status"] == "IN_QUEUE" else "Working"
            cost = (status.get("cost") or {}).get("usd")
            cls._say(" · ".join([state, f"{waited:.0f} s", *([_dollars(cost)] if cost is not None else []), request_id]))

        began = time.monotonic()
        try:
            result, status = await api.wait(request_id, look)
        except InterruptProcessingException:
            async with Api(key()) as calm:  # this one no longer listens for the stop
                stopped = await calm.cancel(request_id)
            log.info(
                "[Imagera] %s %s", request_id, "cancelled" if stopped else "had started and goes on; resume_request_id fetches its files"
            )
            raise
        cls._say(f"Done in {time.monotonic() - began:.0f} s")
        return result, status

    @classmethod
    def _say(cls, text: str) -> None:
        """A line on the node while it runs."""
        from server import PromptServer

        PromptServer.instance.send_progress_text(text, cls.hidden.unique_id)


# ── The jobs ─────────────────────────────────────────────────────────


def _draws(model: Model) -> bool:
    return "vector-output" in model["jobs"]


class TextToImage(ImageraNode):
    title = "Text to Image"
    about = "Makes pictures from a description."
    gives = PICTURES
    first = "seedream-5-5"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "image" and not _draws(model) and not fields.needs_file(model)


class EditImage(ImageraNode):
    title = "Edit Image"
    about = "Changes, combines, enlarges or repairs pictures. Connect one or more."
    gives = PICTURES
    first = "seedream-5-5-edit"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "image" and not _draws(model) and fields.takes(model, "image")


class VectorImage(ImageraNode):
    title = "Vector Image (SVG)"
    about = "Draws logos and illustrations as SVG, sharp at every size."
    gives = DRAWINGS

    @classmethod
    def does(cls, model: Model) -> bool:
        return _draws(model)


class TextToVideo(ImageraNode):
    title = "Text to Video"
    about = "Makes a clip from a description. Many models add sound."
    gives = VIDEO
    first = "happywan-prime"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "video" and not fields.needs_file(model)


class ImageToVideo(ImageraNode):
    title = "Image to Video"
    about = "Makes a clip from pictures: a first frame, a first and a last one, references, or a face and a voice."
    gives = VIDEO
    first = "happywan-prime-image-to-video"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "video" and fields.takes(model, "image")


class EditVideo(ImageraNode):
    title = "Edit Video"
    about = "Changes, extends, enlarges, dubs or cuts out a clip you connect."
    gives = VIDEO
    first = "happywan-prime-edit"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "video" and fields.takes(model, "video")


class Speech(ImageraNode):
    title = "Speech"
    about = "Reads a text aloud, or gives a recording another voice."
    gives = SOUND
    asks = "What should be said?"
    words = ("text", "prompt")
    first = "elevenlabs-v4-turbo"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "audio" and any("speech" in job or "voice" in job or "dialogue" in job for job in model["jobs"])


class MusicAndSound(ImageraNode):
    title = "Music and Sound"
    about = "Makes songs, background music and sound effects, from words, a clip or another song."
    gives = SOUND
    asks = "What should it sound like?"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "audio" and not Speech.does(model)


class Model3D(ImageraNode):
    title = "3D Model"
    about = "Makes a 3D model from a description or pictures. Most give a GLB file."
    gives = MODEL
    first = "imagera-3d-rodin-2-5-fast-from-image"

    @classmethod
    def does(cls, model: Model) -> bool:
        return model["makes"] == "model3d"


NODES: tuple[type[ImageraNode], ...] = (
    TextToImage,
    EditImage,
    VectorImage,
    TextToVideo,
    ImageToVideo,
    EditVideo,
    Speech,
    MusicAndSound,
    Model3D,
)


class Imagera(ComfyExtension):
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return list(NODES)


def comfy_entrypoint() -> Imagera:
    return Imagera()


# ── Small things ─────────────────────────────────────────────────────────


async def _pause(seconds: float) -> None:
    """Waits, but ends at once when the person stops the run."""
    from comfy.model_management import InterruptProcessingException

    until = time.monotonic() + seconds
    while True:
        if _stopped():
            raise InterruptProcessingException()
        left = until - time.monotonic()
        if left <= 0:
            return
        await asyncio.sleep(min(left, 0.25))


def _stopped() -> bool:
    """Whether the person stopped this run.

    Since 0.48 ComfyUI works on several workflows at once and keeps the stop with each of them; the flag for all is only set for the
    one whose turn it is, never for one that waits for a hosted model.
    """
    from comfy.model_management import processing_interrupted
    from comfy_execution.utils import get_executing_context
    from server import PromptServer

    mine = get_executing_context()
    executor = getattr(getattr(PromptServer.instance.prompt_queue, "interrupt_prompt", None), "__self__", None)
    for run in getattr(executor, "runs", ()) if mine else ():
        if run.prompt_id == mine.prompt_id:
            return bool(run.interrupted)
    return processing_interrupted()


def _media_in(value: Any) -> list[Media]:
    return [one for one in (value if isinstance(value, list) else [value]) if isinstance(one, Media)]


async def _sent(api: Api, value: Any) -> Any:
    """The same value, with a link in the place of every connected file."""
    if not _media_in(value):
        return value

    async def link(one: Media) -> str:
        return await api.upload(*await asyncio.to_thread(media.to_file, one.kind, one.value))

    return list(await asyncio.gather(*map(link, value))) if isinstance(value, list) else await link(value)


def _dollars(usd: float) -> str:
    """$1.20, $0.27, $0.008: two decimals, more only where the price has them."""
    whole, _, cents = f"{usd:.4f}".partition(".")
    return f"${whole}.{cents.rstrip('0').ljust(2, '0')}"
