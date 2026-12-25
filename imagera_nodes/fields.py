"""A model's settings as ComfyUI inputs, and what was entered as the body of a request.

The API's own rules decide which settings there are and what they take. What is not checked here the API checks before a run
starts, and it charges nothing for a request it refuses.
"""

import json
import re
from collections.abc import Iterable
from typing import Any

from comfy_api.latest import io

from .catalog import Model

Rule = dict[str, Any]

NOT_SET = "not set"
SOCKETS = {"image": io.Image, "video": io.Video, "audio": io.Audio}
#: Always in sight. Everything else that has a value to start from stands under "advanced".
IN_SIGHT = frozenset(
    {"aspect_ratio", "resolution", "duration", "image_size", "size", "quality", "voice", "language", "style", "lyrics", "generate_audio"}
)


class InputError(ValueError):
    """Something the person can put right. Nothing ran and nothing was charged."""


def media_kind(name: str, rule: Rule) -> str | None:
    """Which socket a setting is: "image", "video" or "audio"; None for a value."""
    target = rule.get("items", {}) if rule.get("type") == "array" else rule
    return next((kind for kind in SOCKETS if kind in name), None) if target.get("format") == "uri" else None


def takes(model: Model, kind: str) -> bool:
    return any(media_kind(name, rule) == kind for name, rule in model["fields"].items())


def needs_file(model: Model) -> bool:
    """Whether the model cannot run from words alone."""

    def files(names: Iterable[str]) -> bool:
        return any(name in model["fields"] and media_kind(name, model["fields"][name]) for name in names)

    return files(model["required"]) or bool(model["one_of"]) and all(files(names) for names in model["one_of"])


def text_field(model: Model, words: tuple[str, ...]) -> str | None:
    """The setting the node's own text box feeds."""
    return next((word for word in words if word in model["fields"]), None)


# ── Settings as inputs ───────────────────────────────────────────────────


def inputs(model: Model, words: tuple[str, ...]) -> list[io.Input]:
    """The model's own inputs, without the two that stand on the node itself: the text and the seed."""
    apart = {text_field(model, words), "seed"}
    names = sorted((name for name in model["fields"] if name not in apart), key=lambda name: _place(name, model))
    return [_input(name, model) for name in names]


def _place(name: str, model: Model) -> tuple[bool, bool, str]:
    return media_kind(name, model["fields"][name]) is None, _advanced(name, model), name


def _advanced(name: str, model: Model) -> bool:
    return name not in IN_SIGHT and name not in model["required"] and name not in model["price_by"]


def _input(name: str, model: Model) -> io.Input:
    rule, needed = model["fields"][name], name in model["required"]
    tip = rule.get("description")
    if kind := media_kind(name, rule):
        least, most = _how_many(rule, needed)
        socket = SOCKETS[kind]
        if most == 1:
            return socket.Input(_socket(name, model), optional=not needed, tooltip=tip)
        names = [f"{kind}_{number}" for number in range(1, most + 1)]
        return io.Autogrow.Input(_socket(name, model), io.Autogrow.TemplateNames(socket.Input(kind, tooltip=tip), names, min=least))
    known = rule.get("default")
    more = {"tooltip": tip, "optional": not needed, "advanced": _advanced(name, model) or None}
    if choices := _choices(rule):
        if known is None and not needed:
            choices = [NOT_SET, *choices]
        return io.Combo.Input(name, choices, default=_plain(known) if known is not None else choices[0], **more)
    if rule.get("type") == "boolean":
        return io.Boolean.Input(name, default=known, **more)
    if known is not None and rule.get("type") == "integer":
        return io.Int.Input(name, default=known, min=rule.get("minimum", -(2**31)), max=rule.get("maximum", 2**31 - 1), **more)
    if known is not None and rule.get("type") == "number":
        low, high = rule.get("minimum", -1e6), rule.get("maximum", 1e6)
        return io.Float.Input(name, default=known, min=low, max=high, step=0.01 if high - low <= 10 else 0.1, **more)
    long = rule.get("type") in ("array", "object") or name == "lyrics"
    return io.String.Input(name, default=str(known or ""), multiline=long, placeholder=None if needed else NOT_SET, **more)


def _socket(field: str, model: Model) -> str:
    """`video_urls` is `video` on the node, unless the model has another setting of that name."""
    short = re.sub(r"_urls?$", "", field)
    return field if short in model["fields"] else short


def _how_many(rule: Rule, needed: bool) -> tuple[int, int]:
    if rule.get("type") != "array":
        return int(needed), 1
    return (max(rule.get("minItems", 1), 1) if needed else 0), min(rule.get("maxItems", 10), 100)


def _choices(rule: Rule) -> list[str]:
    """The allowed values as text, each once: some rules allow both 4 and "4"."""
    if rule.get("type") == "boolean" and "default" not in rule:
        return ["yes", "no"]
    return list(dict.fromkeys(_plain(value) for value in rule.get("enum", ())))


def _plain(value: Any) -> str:
    return str(value)


# ── What was entered as a body ───────────────────────────────────────────


def body(model: Model, words: tuple[str, ...], text: str, seed: int, chosen: dict[str, Any]) -> dict[str, Any]:
    """The request, with the connected media still in the place of their links."""
    name = model["name"]
    filled: dict[str, Any] = {}
    for field, rule in model["fields"].items():
        if field == text_field(model, words):
            value: Any = text.strip() or None
        elif field == "seed":
            low, high = rule.get("minimum", 0), rule.get("maximum", 2**31 - 1)
            value = low + seed % (high - low + 1)
        elif kind := media_kind(field, rule):
            value = _media(name, kind, rule, chosen.get(_socket(field, model)))
        else:
            value = _value(field, rule, chosen.get(field))
        if value is not None:
            filled[field] = value
    if missing := [field for field in model["required"] if field not in filled]:
        raise InputError(f"{name} also needs: {', '.join(_called(field, model, words) for field in missing)}.")
    if model["one_of"] and not any(all(field in filled for field in option) for option in model["one_of"]):
        options = " or ".join(" and ".join(_called(field, model, words) for field in option) for option in model["one_of"])
        raise InputError(f"{name} needs {options}.")
    return filled


def _called(field: str, model: Model, words: tuple[str, ...]) -> str:
    """A setting by the name it has on the node."""
    if field == text_field(model, words):
        return "a text"
    kind = media_kind(field, model["fields"].get(field, {}))
    return f"{'an' if kind != 'video' else 'a'} {kind}" if kind else field


class Media:
    """One connected picture, video or sound, waiting for its upload."""

    def __init__(self, kind: str, value: Any) -> None:
        self.kind = kind
        self.value = value


def _media(name: str, kind: str, rule: Rule, given: Any) -> Any:
    plugged = given.values() if _is_row(given) else [given]
    found = [Media(kind, one) for value in plugged if value is not None for one in (value if kind == "image" else [value])]
    if not found:
        return None
    _, most = _how_many(rule, True)
    if len(found) > most:
        raise InputError(f"{name} takes at most {most} {kind}{'' if most == 1 else 's'} here, not {len(found)}.")
    return found if rule.get("type") == "array" else found[0]


def _is_row(given: Any) -> bool:
    """Whether this is a row of sockets. A sound is a dictionary too, but one with a waveform."""
    return isinstance(given, dict) and "waveform" not in given


def _value(field: str, rule: Rule, given: Any) -> Any:
    if given is None or given == NOT_SET or given == "":
        return None
    if choices := rule.get("enum"):
        return next((choice for choice in choices if _plain(choice) == str(given)), None)
    kind = rule.get("type")
    try:
        if kind == "boolean":
            return given if isinstance(given, bool) else given == "yes"
        if kind == "integer":
            return int(given)
        if kind == "number":
            return float(given)
        if kind in ("array", "object"):
            return json.loads(given)
    except ValueError:
        wanted = {"integer": "a whole number", "number": "a number"}.get(str(kind), "JSON")
        raise InputError(f"{field} must be {wanted}, not {str(given)[:40]!r}.") from None
    return str(given).strip() or None
