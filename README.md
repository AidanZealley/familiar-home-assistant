# Familiar for Home Assistant

Makes a [Familiar](https://github.com/AidanZealley/familiar), a self-hosted AI assistant, Home Assistant's
conversation agent. Home Assistant transcribes what you say, hands the text to your Familiar and speaks
its reply as it streams in. It also tells the Familiar which area the voice satellite is in, so "turn
the light off" can mean the room you are standing in.

The Familiar controls the house itself through Home Assistant's MCP server, so this integration doesn't
expose Home Assistant's LLM API or tools.

## Install with HACS

1. In HACS, open the menu ⋮ → **Custom repositories**.
2. Add this repository's URL with the type **Integration**.
3. Find **Familiar** in HACS, download it, then restart Home Assistant.

## Set up

1. Go to **Settings → Devices & services → Add integration** and choose **Familiar**.
2. Enter your Familiar daemon's base URL, for example `http://100.64.0.1:3000`. It must be reachable
   from Home Assistant by IP, `localhost` or a `*.ts.net` name.
3. Pick a Familiar. Add the integration again for each extra Familiar you want.

## Use it in a voice assistant

Go to **Settings → Voice assistants**, open (or add) an assistant, and set **Conversation agent** to your
Familiar. Keep your existing speech-to-text and text-to-speech engines.

Set the area of each voice satellite's device so the Familiar knows where you're speaking from.

## Development

```sh
uv venv --python 3.13 && uv pip install --group dev
.venv/bin/pytest
```
