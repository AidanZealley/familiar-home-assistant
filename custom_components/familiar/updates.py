"""Forward chosen state changes in order, catching up with values after downtime."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.start import async_at_started

from .api import FamiliarUnreachable, WebhookClient, WebhookGone
from .const import CONF_ENTITIES, CONF_WEBHOOK_URL, DOMAIN

FIRST_RETRY = 5
LONGEST_RETRY = 60
NO_VALUE = {STATE_UNKNOWN, STATE_UNAVAILABLE}
FIRST_USE = {"event", "button", "input_button", "scene"}


def change_method(old: State | None, new: State | None) -> str | None:
    """Only a genuine change or first press can trigger an event monitor."""
    if new is None or new.state in NO_VALUE:
        return "PUT"
    if old is None or old.state == STATE_UNAVAILABLE:
        return "PUT"
    if old.state == STATE_UNKNOWN:
        return "POST" if new.domain in FIRST_USE else "PUT"
    return "POST" if old.state != new.state else None


def area_name(hass: HomeAssistant, entity_id: str) -> str | None:
    """Prefer the entity's own area over its device's area."""
    if not (entity := er.async_get(hass).async_get(entity_id)):
        return None
    area_id = entity.area_id
    if (
        not area_id
        and entity.device_id
        and (device := dr.async_get(hass).async_get(entity.device_id))
    ):
        area_id = device.area_id
    if area_id and (area := ar.async_get(hass).async_get_area(area_id)):
        return area.name
    return None


def message(hass: HomeAssistant, entity_id: str, state: State | None) -> dict[str, Any]:
    """Snapshot the event now. An omitted state leaves monitors undecided."""
    data = {"name": state.name if state else entity_id}
    if state:
        if state.state not in NO_VALUE:
            data["state"] = state.state
        if unit := state.attributes.get(ATTR_UNIT_OF_MEASUREMENT):
            data["unit"] = unit
        if state.domain == "event" and (kind := state.attributes.get("event_type")):
            data["event_type"] = kind
    if area := area_name(hass, entity_id):
        data["area"] = area
    return {
        "specversion": "1.0",
        "id": str(uuid4()),
        "source": "home-assistant",
        "type": "state",
        "subject": entity_id,
        "data": data,
    }


def clear_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clear only this entry's repair on removal or a fresh attempt."""
    ir.async_delete_issue(hass, DOMAIN, f"webhook_gone_{entry.entry_id}")


def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Wait for initial states to settle before subscribing."""
    clear_issue(hass, entry)

    @callback
    def start(hass: HomeAssistant) -> None:
        """Tie delivery to the entry so unload cancels even an in-flight request."""
        entry.async_create_background_task(hass, run(hass, entry), "Familiar updates")

    entry.async_on_unload(async_at_started(hass, start))


async def run(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Subscribe before the first PUT and stop collecting if the webhook disappears."""
    entities = entry.options[CONF_ENTITIES]
    client = WebhookClient(
        async_get_clientsession(hass), entry.options[CONF_WEBHOOK_URL]
    )
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        """Capture the actual transition even if another request is in flight."""
        new = event.data["new_state"]
        if method := change_method(event.data["old_state"], new):
            queue.put_nowait((method, message(hass, event.data["entity_id"], new)))

    unsubscribe = async_track_state_change_event(hass, entities, changed)
    try:
        delay = FIRST_RETRY
        while True:
            try:
                # Current values supersede events queued while offline.
                while not queue.empty():
                    queue.get_nowait()
                for entity_id in entities:
                    await client.send(
                        "PUT", message(hass, entity_id, hass.states.get(entity_id))
                    )
                delay = FIRST_RETRY
                while True:
                    await client.send(*await queue.get())
            except FamiliarUnreachable:
                await asyncio.sleep(delay)
                delay = min(delay * 2, LONGEST_RETRY)
    except WebhookGone:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"webhook_gone_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="webhook_gone",
        )
    finally:
        unsubscribe()
