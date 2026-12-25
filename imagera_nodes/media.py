"""ComfyUI's pictures, videos and sounds as files, and finished files as ComfyUI's own types."""

from io import BytesIO
from pathlib import PurePosixPath
from typing import Any

import av
import numpy as np
import torch
from comfy_api.latest import InputImpl, Types, io
from PIL import Image, ImageOps

SOUND_RATE = 44_100


# ── To files ─────────────────────────────────────────────────────────────


def to_file(kind: str, value: Any) -> tuple[bytes, str]:
    """The bytes of one connected input and their type."""
    return {"image": _png, "video": _mp4, "audio": _mp3}[kind](value)


def _png(picture: torch.Tensor) -> tuple[bytes, str]:
    pixels = (picture.detach().cpu().float().clamp(0, 1) * 255).round().to(torch.uint8).numpy()
    file = BytesIO()
    Image.fromarray(pixels.squeeze(-1) if pixels.shape[-1] == 1 else pixels).save(file, "PNG", compress_level=4)
    return file.getvalue(), "image/png"


def _mp4(video: Any) -> tuple[bytes, str]:
    file = BytesIO()
    video.save_to(file, format=Types.VideoContainer.MP4, codec=Types.VideoCodec.H264)
    return file.getvalue(), "video/mp4"


def _mp3(sound: dict[str, Any]) -> tuple[bytes, str]:
    wave, rate = sound["waveform"][0][:2].detach().cpu().float().numpy(), int(sound["sample_rate"])
    layout = "mono" if wave.shape[0] == 1 else "stereo"
    file = BytesIO()
    with av.open(file, "w", format="mp3") as box:
        track = box.add_stream("libmp3lame", rate=SOUND_RATE)
        track.bit_rate = 320_000
        for start in range(0, wave.shape[1], rate):
            second = av.AudioFrame.from_ndarray(np.ascontiguousarray(wave[:, start : start + rate]), format="fltp", layout=layout)
            second.sample_rate, second.pts = rate, start
            box.mux(track.encode(second))
        box.mux(track.encode(None))
    return file.getvalue(), "audio/mpeg"


# ── From files ───────────────────────────────────────────────────────────

File = tuple[str, bytes]


def pictures(files: list[File]) -> torch.Tensor:
    """One batch. A picture of another size is fitted to the first."""
    import comfy.utils

    shown = [_picture(data) for _, data in files]
    height, width = shown[0].shape[1:3]
    bands = max(one.shape[-1] for one in shown)
    for place, one in enumerate(shown):
        if one.shape[1:3] != (height, width):
            one = comfy.utils.common_upscale(one.movedim(-1, 1), width, height, "lanczos", "center").movedim(1, -1)
        if one.shape[-1] < bands:
            one = torch.cat([one, torch.ones_like(one[..., :1])], dim=-1)
        shown[place] = one
    return torch.cat(shown)


def _picture(data: bytes) -> torch.Tensor:
    picture = ImageOps.exif_transpose(Image.open(BytesIO(data)))
    if "A" in picture.getbands() or "transparency" in picture.info:
        picture = picture.convert("RGBA")
        if picture.getchannel("A").getextrema()[0] == 255:  # nothing is see-through
            picture = picture.convert("RGB")
    else:
        picture = picture.convert("RGB")
    return torch.from_numpy(np.asarray(picture, dtype=np.float32) / 255)[None]


def videos(files: list[File]) -> list[Any]:
    return [InputImpl.VideoFromFile(BytesIO(data)) for _, data in files]


def sounds(files: list[File]) -> list[dict[str, Any]]:
    return [_sound(data) for _, data in files]


def _sound(data: bytes) -> dict[str, Any]:
    with av.open(BytesIO(data)) as box:
        track = box.streams.audio[0]
        even = av.AudioResampler(format="fltp")
        parts = [part.to_ndarray() for frame in [*box.decode(track), None] for part in even.resample(frame)]
        rate = track.rate
    return {"waveform": torch.from_numpy(np.concatenate(parts, axis=1))[None], "sample_rate": rate}


def models(files: list[File]) -> list[Any]:
    return [Types.File3D(BytesIO(data), PurePosixPath(name).suffix.lstrip(".").lower()) for name, data in files]


def drawings(files: list[File]) -> Any:
    return io.SVG.Type([BytesIO(data) for _, data in files])
