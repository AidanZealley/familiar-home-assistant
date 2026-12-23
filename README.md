# Familiar for Home Assistant

Use [Familiar](https://github.com/AidanZealley/familiar), a self-hosted AI assistant, for voice
requests, updates about your home, or both. Set up each service separately.

For voice, Home Assistant transcribes what you say, hands the text to your Familiar and speaks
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
2. Choose **Talk to a Familiar** for voice. For monitors, follow [Send updates to Familiar](#send-updates-to-familiar) below.
3. Enter your Familiar daemon's base URL, for example `http://100.64.0.1:3000`. It must be reachable
   from Home Assistant by IP, `localhost` or a `*.ts.net` name.
4. Pick a Familiar. It answers when you don't name one, so you only need to add the integration once.

## Use it in a voice assistant

Go to **Settings → Voice assistants**, open (or add) an assistant, and set **Conversation agent** to your
Familiar and **Text-to-speech** to its **Voice**. Keep your existing speech-to-text engine.

Name a Familiar to talk to it, as in "ask Printy how my print is going". Your Familiar daemon decides who
you mean, and that Familiar replies in the voice chosen in its profile in Familiar. Without a name, the
Familiar you picked answers.

To talk something over, say so: "I want to discuss the garden", or "ask Printy if we can chat about
filament". The satellite then listens again after each reply, without its wake word, and what you say
goes to the same Familiar. Say something like "ok thanks, I'm done" to finish, or just stop talking:
after about 15 seconds of silence it goes back to waiting for the wake word. This needs a satellite that
supports follow-up questions, and a decision model in Familiar's settings.

If you reach the wrong Familiar, it can offer to pass your words on. Say yes, and the right one answers
in its own voice, and hears what you say next if you're chatting or it asked you something.

A Familiar acknowledges you straight away, with something like "On it" or "Let me check", and then
answers. A fast text-to-speech service, such as xAI's voices, makes the acknowledgment worth having.

Set the area of each voice satellite's device so the Familiar knows where you're speaking from.

## Talk from a display

A screen showing Familiar's displays page can have a **Talk** button, which makes the satellite in that
room chime and listen without its wake word. What you say goes to the Familiar on the screen.

There's nothing to turn on. This integration tells Familiar which areas have a satellite that can start a
conversation, for as long as Home Assistant is running, and Familiar shows the button on displays
whose location is one of them. Use a satellite whose assistant has your Familiar as its **Conversation
agent**. If an area has several, the first that isn't busy listens.

If the chime plays but nothing listens, check that the satellite's microphone isn't muted.

## Send updates to Familiar

1. Open Familiar at an address Home Assistant can reach. Under **Settings → Webhooks**, add a
   webhook called Home Assistant, copy its URL and enable it in your Familiar's **Tools**.
2. In Home Assistant, go to **Settings → Devices & services → Add integration → Familiar**.
   Choose **Send updates to Familiar**, paste the URL and select up to 500 entities.
3. Check the values on the webhook's page, then ask your Familiar, "Tell me if the freezer
   goes above -10 for 10 minutes."

Home Assistant sends each chosen entity's ID, name and state, plus its unit, area and event
type when available. Unknown or unavailable entities have no state in the message. After a
restart or lost connection, Home Assistant sends current values without replaying events.

Use **Configure** to change the selection. Removing an entity leaves its last value in
Familiar and stops further updates for it.

## Development

```sh
uv venv --python 3.13 && uv pip install --group dev
.venv/bin/pytest
```
