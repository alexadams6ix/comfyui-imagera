"""Imagera nodes for ComfyUI: hosted picture, video, voice, music and 3D models."""

from .imagera_nodes.nodes import comfy_entrypoint

WEB_DIRECTORY = "./js"

__all__ = ["WEB_DIRECTORY", "comfy_entrypoint"]
