"""Tell Familiar which rooms have a satellite that can listen, and start one it asks for.

One connection is held for as long as the entry is loaded. Familiar knows the
rooms only while it lasts, so each new connection starts by sending them all.
What the person then says is an ordinary voice turn, sent by the conversation
agent.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    TrackStates,
    async_track_state_change_event,
    async_track_state_change_filtered,
)
from homeassistant.helpers.start import async_at_started

from .api import FamiliarClient, FamiliarError, VoiceRooms
from .const import CONF_BASE_URL

_LOGGER = logging.getLogger(__name__)

FIRST_RETRY = 5
LONGEST_RETRY = 60

# The longest a satellite may take to chime and start listening. Familiar gives
# up on this connection a little later, so an answer must come before that.
LISTEN_TIMEOUT = 10

# What Familiar takes. It refuses a whole list that breaks either.
LONGEST_ROOM = 100
MOST_ROOMS = 200

# Named here rather than imported, as Assist satellites may not be set up.
SATELLITE = "assist_satellite"
START_CONVERSATION = 2
IDLE = "idle"
LISTENING = "listening"
# The sound a satellite plays before an announcement.
CHIME = "/api/assist_satellite/static/preannounce.mp3"


def device_area(hass: HomeAssistant, device_id: str | None) -> str | None:
    """Return the name of a device's area, which is where its speaker is."""
    if device_id is None:
        return None
    device = dr.async_get(hass).async_get(device_id)
    if device is None or device.area_id is None:
        return None
    area = ar.async_get(hass).async_get_area(device.area_id)
    return area.name if area else None


def satellite_area(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the name of a satellite's area, as its turns give it."""
    satellite = er.async_get(hass).async_get(entity_id)
    return device_area(hass, satellite.device_id) if satellite else None


def satellites(hass: HomeAssistant) -> dict[str, list[State]]:
    """Return the satellites that can be started, by the name of their area."""
    by_area: dict[str, list[State]] = {}
    for state in hass.states.async_all(SATELLITE):
        if (
            state.state != STATE_UNAVAILABLE
            and state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) & START_CONVERSATION
            and (area := satellite_area(hass, state.entity_id))
        ):
            by_area.setdefault(area, []).append(state)
    return by_area


def rooms_to_offer(hass: HomeAssistant) -> tuple[list[str], list[str]]:
    """Return the rooms with a satellite that Familiar takes, and the others."""
    offered, refused = [], []
    for room in sorted(satellites(hass)):
        # Familiar trims it, and counts UTF-16 units, so an emoji is two.
        length = len(room.strip().encode("utf-16-le")) // 2
        fits = 0 < length <= LONGEST_ROOM and len(offered) < MOST_ROOMS
        (offered if fits else refused).append(room)
    return offered, refused


async def listen(hass: HomeAssistant, room: str) -> str:
    """Start an idle satellite in `room`: "listening", or why it isn't.

    A satellite with its microphone off chimes and then never listens, without
    an error, so only its own state says that it does.
    """
    if not (there := satellites(hass).get(room)):
        return "unavailable"
    entity_id = next((state.entity_id for state in there if state.state == IDLE), None)
    if entity_id is None:
        return "busy"
    listening = asyncio.Event()

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if new and new.state == LISTENING:
            listening.set()

    unsubscribe = async_track_state_change_event(hass, entity_id, changed)
    try:
        async with asyncio.timeout(LISTEN_TIMEOUT):
            await hass.services.async_call(
                SATELLITE,
                "start_conversation",
                {
                    "entity_id": entity_id,
                    # Not words, as they'd be spoken in the assistant's own
                    # voice rather than that of the Familiar on the display.
                    "start_media_id": CHIME,
                    "preannounce": False,
                },
                blocking=True,
            )
            await listening.wait()
    except TimeoutError:
        return "no-response"
    except HomeAssistantError as err:
        _LOGGER.warning("Could not start listening on %s: %s", entity_id, err)
        return "unavailable"
    except Exception:  # noqa: BLE001
        # A satellite's own code, which can raise anything. Familiar is waiting.
        _LOGGER.exception("Could not start listening on %s", entity_id)
        return "unavailable"
    finally:
        unsubscribe()
    return "listening"


def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Hold the connection from when satellites have loaded until unload."""

    @callback
    def start(hass: HomeAssistant) -> None:
        entry.async_create_background_task(hass, run(hass, entry), "Familiar rooms")

    entry.async_on_unload(async_at_started(hass, start))


async def run(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Connect, and connect again whenever that ends."""
    client = FamiliarClient(async_get_clientsession(hass), entry.data[CONF_BASE_URL])
    delay = FIRST_RETRY
    while True:
        try:
            async with client.voice_rooms() as connection:
                delay = FIRST_RETRY
                await serve(hass, connection)
        except FamiliarError as err:
            # Also a Familiar from before it had displays.
            _LOGGER.debug("Not connected for displays: %s", err)
        except Exception:  # noqa: BLE001
            # Nothing else would connect again until the entry is reloaded.
            _LOGGER.exception("Lost the connection for displays")
        await asyncio.sleep(delay)
        delay = min(delay * 2, LONGEST_RETRY)


async def serve(hass: HomeAssistant, connection: VoiceRooms) -> None:
    """Send the rooms as they change and start satellites, until it closes.

    Everything sent goes through one queue, so it's sent in order.
    """
    sending: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    offered: list[str] | None = None
    refused: list[str] = []

    @callback
    def offer(_: Event | None = None) -> None:
        nonlocal offered, refused
        rooms, others = rooms_to_offer(hass)
        if others != refused:
            refused = others
            if others:
                _LOGGER.warning(
                    "Displays can't talk in these areas, as Familiar takes %s of up to"
                    " %s characters: %s",
                    MOST_ROOMS,
                    LONGEST_ROOM,
                    ", ".join(others),
                )
        if rooms != offered:
            offered = rooms
            sending.put_nowait({"type": "rooms", "rooms": rooms})

    async def send() -> None:
        while True:
            await connection.send(await sending.get())

    async def answer(message: dict[str, Any]) -> None:
        how = await listen(hass, message["room"])
        sending.put_nowait(
            {"type": "listening", "id": message["id"]}
            if how == "listening"
            else {"type": "failed", "id": message["id"], "reason": how}
        )

    tracking = async_track_state_change_filtered(
        hass, TrackStates(False, set(), {SATELLITE}), offer
    )
    unsubscribe = [
        tracking.async_remove,
        hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, offer),
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, offer),
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, offer),
    ]
    tasks = {asyncio.create_task(send())}
    try:
        offer()
        async for message in connection.messages():
            task = asyncio.create_task(answer(message))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        for stop in unsubscribe:
            stop()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
