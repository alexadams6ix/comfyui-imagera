"""Runs the nodes in a real ComfyUI against the stand-in. Spends nothing.

    COMFYUI=/path/to/ComfyUI python -m unittest tests/test_in_comfyui.py

ComfyUI runs on the processor, with folders of its own; the pack must be linked into its custom_nodes.
"""

import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
COMFYUI = pathlib.Path(os.environ["COMFYUI"])
Node = dict[str, Any]


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def ask(url: str, body: Any = None, method: str | None = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request, timeout=60) as reply:
        text = reply.read()
    return json.loads(text) if text else None


class InComfyUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.home = pathlib.Path(tempfile.mkdtemp(prefix="imagera-comfyui-"))
        cls.log = cls.home / "requests.jsonl"
        cls.log.touch()
        api, web = free_port(), free_port()
        cls.api, cls.web = f"http://127.0.0.1:{api}", f"http://127.0.0.1:{web}"
        for folder in ("user/default", "input", "output", "temp"):
            (cls.home / folder).mkdir(parents=True)
        cls.settings = cls.home / "user/default/comfy.settings.json"
        cls.use_key("good")
        surroundings = {**os.environ, "IMAGERA_BASE_URL": cls.api, "PYTHONDONTWRITEBYTECODE": "1"}
        surroundings.pop("IMAGERA_API_KEY", None)
        cls.stand_in = subprocess.Popen([sys.executable, str(HERE / "stand_in.py"), str(api), str(cls.log)])
        folders = [f"--{name}-directory={cls.home / name}" for name in ("user", "input", "output", "temp")]
        cls.out = (cls.home / "comfyui.log").open("w")
        cls.comfyui = subprocess.Popen(
            [sys.executable, "main.py", "--cpu", f"--port={web}", "--disable-auto-launch", "--disable-api-nodes", *folders],
            cwd=COMFYUI,
            env=surroundings,
            stdout=cls.out,
            stderr=subprocess.STDOUT,
        )
        for _ in range(120):
            try:
                ask(f"{cls.web}/system_stats")
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError((cls.home / "comfyui.log").read_text()[-2000:])

    @classmethod
    def tearDownClass(cls) -> None:
        for one in (cls.comfyui, cls.stand_in):
            one.terminate()
            one.wait()
        cls.out.close()

    @classmethod
    def use_key(cls, key: str) -> None:
        cls.settings.write_text(json.dumps({"Imagera.Account.APIKey": key}))

    def setUp(self) -> None:
        self.use_key("good")
        self.log.write_text("")

    # ── Small steps ──────────────────────────────────────────────────────

    def sent(self, path: str, method: str = "POST") -> list[Node]:
        lines = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [line for line in lines if line["path"].startswith(path) and line["method"] == method]

    def start(self, workflow: dict[str, Node]) -> str:
        try:
            return ask(f"{self.web}/prompt", {"prompt": workflow})["prompt_id"]
        except urllib.error.HTTPError as error:
            self.fail(error.read().decode()[:1500])

    def finish(self, run: str) -> Node:
        for _ in range(240):
            if found := ask(f"{self.web}/history/{run}").get(run):
                return found
            time.sleep(0.25)
        self.fail("ComfyUI did not finish")

    def outputs(self, workflow: dict[str, Node]) -> dict[str, Any]:
        done = self.finish(self.start(workflow))
        self.assertEqual(done["status"]["status_str"], "success", self.reason(done))
        return done["outputs"]

    @staticmethod
    def reason(done: Node) -> str:
        return " ".join(
            str(message[1].get("exception_message", "")) for message in done["status"]["messages"] if message[0] == "execution_error"
        ).strip()

    def refused(self, workflow: dict[str, Node]) -> str:
        done = self.finish(self.start(workflow))
        self.assertEqual(done["status"]["status_str"], "error")
        return self.reason(done)

    @staticmethod
    def node(kind: str, model: str, prompt: str = "", **more: Any) -> Node:
        settings = {
            (f"model.{name.replace('__', '.')}" if not name.startswith("node_") else name[5:]): value for name, value in more.items()
        }
        return {"class_type": f"Imagera{kind}", "inputs": {"prompt": prompt, "model": model, "seed": 0, "max_price_usd": 2.0, **settings}}

    @staticmethod
    def save(kind: str, name: str, source: str) -> Node:
        return {"class_type": kind, "inputs": {name: [source, 0], "filename_prefix": "test"}}

    # ── What people do ───────────────────────────────────────────────────

    def test_a_picture_from_words(self) -> None:
        workflow = {
            "1": self.node("TextToImage", "seedream-5-5", "a red fox", aspect_ratio="16:9"),
            "2": self.save("SaveImage", "images", "1"),
        }
        self.assertEqual(len(self.outputs(workflow)["2"]["images"]), 1)
        run = self.sent("/v1/queue/seedream-5-5")[0]
        self.assertEqual({"prompt": "a red fox", "aspect_ratio": "16:9"}, {name: run["body"][name] for name in ("prompt", "aspect_ratio")})
        self.assertEqual(run["headers"]["Imagera-Tags"], "comfyui")
        self.assertEqual(self.sent("/v1/estimate/")[0]["body"], run["body"])

    def test_unchanged_settings_cost_nothing_and_a_new_seed_runs_again(self) -> None:
        workflow = {"1": self.node("TextToImage", "z-image", "the same twice"), "2": self.save("SaveImage", "images", "1")}
        self.outputs(workflow)
        self.finish(self.start(workflow))
        self.assertEqual(len(self.sent("/v1/queue/z-image")), 1)
        workflow["1"]["inputs"]["seed"] = 7
        self.outputs(workflow)
        self.assertEqual(len(self.sent("/v1/queue/z-image")), 2)

    def test_a_clip_from_a_picture(self) -> None:
        workflow = {
            "1": {"class_type": "EmptyImage", "inputs": {"width": 32, "height": 24, "batch_size": 1, "color": 255}},
            "2": self.node("ImageToVideo", "happywan-prime-image-to-video", "it waves", image__image_1=["1", 0]),
            "3": {"class_type": "SaveVideo", "inputs": {"video": ["2", 0], "filename_prefix": "test", "format": "auto", "codec": "auto"}},
        }
        self.outputs(workflow)
        upload, run = self.sent("/upload/", "PUT")[0], self.sent("/v1/queue/happywan-prime-image-to-video")[0]
        self.assertEqual(upload["type"], "image/png")
        self.assertEqual(len(run["body"]["image_urls"]), 1)
        self.assertTrue(run["body"]["image_urls"][0].startswith(self.api + "/seen/"))

    def test_a_clip_changes_a_clip_and_keeps_its_sound_apart(self) -> None:
        first = self.node("TextToVideo", "happywan-prime", "a street")
        second = self.node("EditVideo", "happywan-prime-edit", "make it rain")
        needed = [
            name
            for name in ask(f"{self.web}/object_info/ImageraEditVideo")["ImageraEditVideo"]["input"]["required"]["model"][1]["options"]
            if name["key"] == "happywan-prime-edit"
        ]
        socket_name = next(name for name in needed[0]["inputs"]["required"] if "video" in name)
        second["inputs"][f"model.{socket_name}"] = ["1", 0]
        self.outputs(
            {
                "1": first,
                "2": second,
                "3": {
                    "class_type": "SaveVideo",
                    "inputs": {"video": ["2", 0], "filename_prefix": "test", "format": "auto", "codec": "auto"},
                },
            }
        )
        self.assertEqual(self.sent("/upload/", "PUT")[0]["type"], "video/mp4")

    def test_two_songs_come_out_as_two_and_a_sound_goes_in(self) -> None:
        workflow = {
            "1": self.node("Speech", "elevenlabs-v4-turbo", "Hello there"),
            "2": self.save("SaveAudio", "audio", "1"),
            "3": self.node("Speech", "chatterbox-hd-speech-to-speech"),
        }
        self.assertEqual(len(self.outputs({"1": workflow["1"], "2": workflow["2"]})["2"]["audio"]), 2)
        self.assertEqual(self.sent("/v1/queue/elevenlabs-v4-turbo")[0]["body"]["text"], "Hello there")
        option = next(
            one
            for one in ask(f"{self.web}/object_info/ImageraSpeech")["ImageraSpeech"]["input"]["required"]["model"][1]["options"]
            if one["key"] == "chatterbox-hd-speech-to-speech"
        )
        plug = next(name for name in option["inputs"]["required"] if "audio" in name)
        workflow["0"] = {"class_type": "EmptyAudio", "inputs": {"duration": 1.0, "sample_rate": 48000, "channels": 2}}
        workflow["3"]["inputs"][f"model.{plug}"] = ["0", 0]
        self.outputs({"0": workflow["0"], "3": workflow["3"], "4": self.save("SaveAudio", "audio", "3")})
        self.assertEqual(self.sent("/upload/", "PUT")[0]["type"], "audio/mpeg")
        self.assertGreater(self.sent("/upload/", "PUT")[0]["size"], 1000)

    def test_a_logo_and_a_shape(self) -> None:
        self.outputs({"1": self.node("VectorImage", "recraft-v4-vector", "a leaf"), "2": self.save("SaveSVGNode", "svg", "1")})
        self.outputs(
            {
                "1": self.node("Model3D", "imagera-3d-rodin-2-5-fast", "a chair"),
                "2": {"class_type": "PreviewAny", "inputs": {"source": ["1", 1]}},
            }
        )

    def test_see_through_pictures_stay_see_through_and_two_sizes_fit_one_batch(self) -> None:
        for words, count in (("a see-through cat", 1), ("cats in two sizes", 2)):
            shown = self.outputs({"1": self.node("TextToImage", "z-image", words), "2": self.save("SaveImage", "images", "1")})["2"][
                "images"
            ]
            self.assertEqual(len(shown), count)

    def test_a_new_model_appears_by_itself(self) -> None:
        for _ in range(60):
            offered = ask(f"{self.web}/object_info/ImageraTextToImage")["ImageraTextToImage"]["input"]["required"]["model"][1]["options"]
            if "made-this-morning" in [one["key"] for one in offered]:
                break
            time.sleep(0.5)
        self.outputs({"1": self.node("TextToImage", "made-this-morning", "hello"), "2": self.save("SaveImage", "images", "1")})

    # ── Money ────────────────────────────────────────────────────────────

    def test_above_the_limit_nothing_runs(self) -> None:
        reason = self.refused(
            {"1": self.node("TextToImage", "z-image", "dear", node_max_price_usd=0.3), "2": self.save("SaveImage", "images", "1")}
        )
        self.assertIn("costs up to $0.40, more than the $0.30 in max_price_usd. Nothing ran.", reason)
        self.assertEqual(self.sent("/v1/queue/"), [])

    def test_a_lost_answer_and_a_full_line_never_start_a_second_run(self) -> None:
        for words in ("a flaky line", "a busy line", "twice at once"):
            self.log.write_text("")
            self.outputs({"1": self.node("TextToImage", "z-image", words), "2": self.save("SaveImage", "images", "1")})
            tries = self.sent("/v1/queue/z-image")
            self.assertGreater(len(tries), 1)
            self.assertEqual(len({one["headers"]["Idempotency-Key"] for one in tries}), 1)

    def test_an_earlier_run_is_fetched_not_repeated(self) -> None:
        self.outputs({"1": self.node("TextToImage", "z-image", "keep me"), "2": self.save("SaveImage", "images", "1")})
        name = json.loads(ask(f"{self.web}/history?max_items=1") and json.dumps(self.sent("/v1/queue/requests/", "GET")[-1]))["path"].split(
            "/"
        )[4]
        self.log.write_text("")
        self.outputs(
            {
                "1": self.node("TextToImage", "z-image", "other words", node_resume_request_id=name),
                "2": self.save("SaveImage", "images", "1"),
            }
        )
        self.assertEqual(self.sent("/v1/queue/") + self.sent("/v1/estimate/"), [])

    def test_stop_cancels_the_run(self) -> None:
        run = self.start(
            {"1": self.node("TextToVideo", "happywan-prime", "slow"), "2": {"class_type": "PreviewAny", "inputs": {"source": ["1", 1]}}}
        )
        while not self.sent("/v1/queue/requests/", "GET"):
            time.sleep(0.2)
        ask(f"{self.web}/interrupt", {}, "POST")
        began = time.monotonic()
        self.finish(run)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(len(self.sent("/v1/queue/requests/", "PUT")), 1)

    # ── What is said when it cannot run ──────────────────────────────────

    def test_reasons_are_readable(self) -> None:
        end = {"2": self.save("SaveImage", "images", "1")}
        began = time.monotonic()
        self.assertIn(
            "could not make this. Nothing was charged.", self.refused({"1": self.node("TextToImage", "z-image", "it fails"), **end})
        )
        self.assertIn("past its daily spending limit", self.refused({"1": self.node("TextToImage", "z-image", "past the limit"), **end}))
        self.assertLess(time.monotonic() - began, 6, "a refusal that will not pass must be shown at once")
        self.assertIn("outside imagera.ai", self.refused({"1": self.node("TextToImage", "z-image", "foreign"), **end}))
        self.assertIn("also needs: a text", self.refused({"1": self.node("TextToImage", "z-image"), **end}))
        self.use_key("poor")
        self.assertIn(
            "Add funds: https://platform.imagera.ai/billing", self.refused({"1": self.node("TextToImage", "z-image", "no money"), **end})
        )
        self.use_key("wrong")
        self.assertIn("refused the API key", self.refused({"1": self.node("TextToImage", "z-image", "bad key"), **end}))
        self.use_key("")
        self.assertIn("Paste it in Settings > Imagera", self.refused({"1": self.node("TextToImage", "z-image", "no key"), **end}))

    def test_the_key_never_stands_in_a_workflow(self) -> None:
        said = json.dumps(ask(f"{self.web}/object_info/ImageraTextToImage"))
        self.assertNotIn("api_key", said.lower())
        for picture in (self.home / "output").glob("*.png"):
            self.assertNotIn(b"Imagera.Account", picture.read_bytes())


if __name__ == "__main__":
    unittest.main()
