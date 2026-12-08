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
3. Pick a Familiar. It answers when you don't name one, so you only need to add the integration once.

## Use it in a voice assistant

Go to **Settings → Voice assistants**, open (or add) an assistant, and set **Conversation agent** to your
Familiar and **Text-to-speech** to its **Voice**. Keep your existing speech-to-text engine.

Name a Familiar to talk to it, as in "ask Printy how my print is going". Your Familiar daemon decides who
you mean, and that Familiar replies in the voice chosen in its profile in Familiar. Without a name, the
Familiar you picked answers.

A Familiar acknowledges you straight away, with something like "On it" or "Let me check", and then
answers. A fast text-to-speech service, such as xAI's voices, makes the acknowledgment worth having.

Set the area of each voice satellite's device so the Familiar knows where you're speaking from.

## Development

```sh
uv venv --python 3.13 && uv pip install --group dev
.venv/bin/pytest
```
