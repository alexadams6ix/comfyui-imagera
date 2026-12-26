# Imagera nodes for ComfyUI

Nine nodes that run hosted picture, video, sound and 3D models inside your workflow. The models run on servers, so you need no graphics card and download no weights. You pay per run, in dollars, from a prepaid balance at [Imagera](https://imagera.ai). We make Imagera and these nodes.

![A Load Image node, the Imagera Image to Video node with its settings, and the finished clip in Save Video](docs/image-to-video.jpg)

*The first frame, the prompt, the settings and the clip are from one real run of HappyWan at 1080p.*

## The nodes

| Node | What it does | Models |
| --- | --- | --- |
| Imagera Text to Image | Makes pictures from a description | 45 |
| Imagera Edit Image | Changes, combines, enlarges or repairs pictures | 76 |
| Imagera Vector Image (SVG) | Draws logos and illustrations as SVG | 4 |
| Imagera Text to Video | Makes a clip from a description, many with sound | 45 |
| Imagera Image to Video | Makes a clip from a first frame, a first and a last one, references, or a face and a voice | 127 |
| Imagera Edit Video | Changes, extends, enlarges, dubs or cuts out a clip | 84 |
| Imagera Speech | Reads a text aloud, or gives a recording another voice | 23 |
| Imagera Music and Sound | Makes songs, background music and sound effects | 43 |
| Imagera 3D Model | Makes a 3D model from a description or pictures | 21 |

The counts are from December 2026: 404 models, some of them in two nodes. Pick a model and the node shows that model's own settings: Seedream 5.5 has a transparent background, HappyWan has clips of up to 45 seconds. The list comes from the [Imagera API](https://platform.imagera.ai/models) and renews itself every six hours, so new models appear without an update of this pack.

Pictures, video and sound go in and out as ComfyUI's own types. You can feed them to any other node.

## Install

In [ComfyUI-Manager](https://github.com/Comfy-Org/ComfyUI-Manager), open Custom Nodes Manager, search for Imagera and press Install.

Or by hand:

```
cd ComfyUI/custom_nodes
git clone https://github.com/alexadams6ix/comfyui-imagera
```

Restart ComfyUI. There is nothing else to install: the pack uses two Python packages that ComfyUI already brings. It needs ComfyUI 0.14 (February 2026) or newer.

## Your key

1. Make a key at [platform.imagera.ai/keys](https://platform.imagera.ai/keys).
2. Paste it in ComfyUI under Settings > Imagera > API key.

The key is kept in your ComfyUI user folder. It never stands in a node, so a workflow or picture you share does not carry it. On a server, or with several ComfyUI users, set the environment variable `IMAGERA_API_KEY` instead.

To look around first, choose the type "Test" when you make the key. Every run then answers with a sample file, costs nothing and needs no balance. A test key cannot upload, so use it with nodes that start from text.

## What a run costs

- The price depends on the model and its settings. In December 2026 a 2K picture with Seedream 5.5 costs $0.056, and a 5-second 720p clip with HappyWan costs $1.00. All prices: [platform.imagera.ai/pricing](https://platform.imagera.ai/pricing).
- Every node has `max_price_usd`. The node asks for the price before it starts, and above your limit nothing runs. Set it to 0 to only see the price.
- A run that fails or is filtered costs nothing.
- If nothing changed, ComfyUI gives back the last result and you pay nothing. Change `seed` to run the same settings again.

## Stop and resume

The stop button cancels a run that is still waiting in line, free of charge. A run that has started goes on and is charged. You can still have its files: copy the request id from the node or the log into `resume_request_id`, and the node fetches them without a new run. The same works after a crash or a closed laptop.

## Examples

Open Templates in ComfyUI and choose comfyui-imagera:

- **Text to image:** a rainy street at night, Seedream 5.5, about $0.06.
- **Text to video:** a woman at Victoria Falls, HappyWan at 720p, $1.00.
- **Picture, then video:** the street picture becomes the first frame of a clip, about $1.06.

## What leaves your computer

The prompt, the settings and the files you connect go to `api.imagera.ai`, and results come from `*.imagera.ai`. The pack opens no other address and collects no usage data. A connected file is uploaded to your own Imagera account, and the link to it works for 7 days.

## If something goes wrong

The node shows the reason: a missing key, an empty balance, a setting the model does not take. If it does not help, open an [issue](https://github.com/alexadams6ix/comfyui-imagera/issues) with the request id. Please never post your key.

## For developers

`python dev/snapshot.py` renews `catalog.json`, the copy of the model list that ships with the pack. The tests run the nodes in a real ComfyUI, with this folder linked into its `custom_nodes`, against a stand-in for the paid API, so they cost nothing:

```
COMFYUI=/path/to/ComfyUI python -m unittest tests/test_in_comfyui.py
```

## More

- [Step-by-step guide for ComfyUI](https://platform.imagera.ai/docs/integrations#comfyui)
- [API documentation](https://platform.imagera.ai/docs)
- [What one second of AI video costs, 40 models compared](https://imagera.ai/ai-video-price-index)
- [The same models in Claude, ChatGPT and Cursor, over MCP](https://imagera.ai/mcp)
- [The same models in Dify](https://github.com/alexadams6ix/imagera-dify-plugin)

MIT licence.
