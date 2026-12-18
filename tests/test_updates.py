"""Exercise delivery through Home Assistant's real entry lifecycle."""

import asyncio
from uuid import UUID

import aiohttp
import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.familiar import updates
from custom_components.familiar.const import DOMAIN

from .conftest import WEBHOOK


@pytest.mark.parametrize(
    ("old", "new", "method"),
    [
        ("on", None, "PUT"),
        ("on", "unknown", "PUT"),
        ("on", "unavailable", "PUT"),
        (None, "on", "PUT"),
        ("unavailable", "on", "PUT"),
        ("unknown", "on", "PUT"),
        ("on", "on", None),
        ("on", "off", "POST"),
    ],
)
def test_changes(old: str | None, new: str | None, method: str | None) -> None:
    """An absent value on either side cannot represent a switch flipping."""
    assert (
        updates.change_method(
            State("light.desk", old) if old else None,
            State("light.desk", new) if new else None,
        )
        == method
    )


@pytest.mark.parametrize("domain", ["event", "scene", "button", "input_button"])
def test_first_use(domain: str) -> None:
    """The first press is a real event, even on a new installation."""
    entity = f"{domain}.bell"
    assert (
        updates.change_method(State(entity, "unknown"), State(entity, "2026-12-18"))
        == "POST"
    )


async def load(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Load through the config entry manager so unload owns cancellation."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_delivery(
    hass: HomeAssistant,
    updates_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Startup sends only current values. Later changes retain their own data."""
    aioclient_mock.put(WEBHOOK, status=204)
    aioclient_mock.post(WEBHOOK, status=204)
    area = ar.async_get(hass).async_create("Utility")
    registry = er.async_get(hass)
    sensor = registry.async_get_or_create(
        "sensor", "demo", "freezer", suggested_object_id="freezer"
    )
    registry.async_update_entity(sensor.entity_id, area_id=area.id)
    hass.state = CoreState.starting
    await load(hass, updates_entry)
    hass.states.async_set("sensor.freezer", "-20")
    hass.states.async_set("event.bell", "unknown")
    await hass.async_block_till_done()
    assert not aioclient_mock.mock_calls
    hass.state = CoreState.running
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    calls = aioclient_mock.mock_calls
    assert [(method, body["subject"]) for method, _, body, _ in calls] == [
        ("PUT", "sensor.freezer"),
        ("PUT", "event.bell"),
    ]
    assert "state" not in calls[1][2]["data"]

    hass.states.async_set("light.other", "on")
    hass.states.async_set(
        "sensor.freezer",
        "-19",
        {"friendly_name": "Freezer", "unit_of_measurement": "°C"},
    )
    hass.states.async_set("event.bell", "2026-12-18", {"event_type": "ring"})
    hass.states.async_remove("sensor.freezer")
    await wait_for_calls(aioclient_mock, 5)
    assert len(calls) == 5
    method, url, body, headers = calls[2]
    assert method == "POST" and str(url) == WEBHOOK
    assert headers["Content-Type"] == "application/cloudevents+json"
    assert UUID(body["id"]).version == 4
    assert body == {
        "id": body["id"],
        "specversion": "1.0",
        "source": "home-assistant",
        "type": "state",
        "subject": "sensor.freezer",
        "data": {"name": "Freezer", "state": "-19", "unit": "°C", "area": "Utility"},
    }
    assert calls[3][0] == "POST" and calls[3][2]["data"]["event_type"] == "ring"
    assert calls[4][0] == "PUT" and "state" not in calls[4][2]["data"]
    assert await hass.config_entries.async_unload(updates_entry.entry_id)
    hass.states.async_set("event.bell", "later")
    await hass.async_block_till_done()
    assert len(calls) == 5


async def test_recovery(
    hass: HomeAssistant,
    updates_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Discard offline events, then deliver changes made during catch-up in order."""
    monkeypatch.setattr(updates, "FIRST_RETRY", 0)
    hass.states.async_set("sensor.freezer", "0")
    aioclient_mock.put(WEBHOOK, status=204)
    await load(hass, updates_entry)
    aioclient_mock.clear_requests()
    started = asyncio.Event()
    resume = asyncio.Event()

    async def pause(method: str, url: URL, data: dict) -> AiohttpClientMockResponse:
        """Hold the first catch-up request open while another change arrives."""
        started.set()
        await resume.wait()
        return response

    response = aioclient_mock.request("put", WEBHOOK, status=204, side_effect=pause)
    aioclient_mock.post(WEBHOOK, exc=aiohttp.ClientError(WEBHOOK))
    hass.states.async_set("sensor.freezer", "1")
    hass.states.async_set("sensor.freezer", "2")
    await asyncio.wait_for(started.wait(), 2)
    calls = aioclient_mock.mock_calls
    assert [call[0] for call in calls] == ["POST", "PUT"]
    assert calls[1][2]["data"]["state"] == "2"
    aioclient_mock.clear_requests()
    aioclient_mock.put(WEBHOOK, status=204)
    aioclient_mock.post(WEBHOOK, status=204)
    hass.states.async_set("sensor.freezer", "3")
    await hass.async_block_till_done()
    assert not calls
    resume.set()
    await wait_for_calls(aioclient_mock, 2)
    assert [(method, body["subject"]) for method, _, body, _ in calls] == [
        ("PUT", "event.bell"),
        ("POST", "sensor.freezer"),
    ]
    assert calls[-1][2]["data"]["state"] == "3"
    assert "test-secret" not in caplog.text
    await hass.config_entries.async_unload(updates_entry.entry_id)


async def test_refusal_and_removal(
    hass: HomeAssistant,
    updates_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A full webhook drops a message. A missing one stops until reconfigured."""
    aioclient_mock.put(WEBHOOK, status=422)
    aioclient_mock.post(WEBHOOK, status=404)
    hass.states.async_set("sensor.freezer", "0")
    await load(hass, updates_entry)
    hass.states.async_set("sensor.freezer", "1")
    await hass.async_block_till_done(wait_background_tasks=True)
    registry = ir.async_get(hass)
    issue_id = f"webhook_gone_{updates_entry.entry_id}"
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue and issue.severity == ir.IssueSeverity.ERROR and not issue.is_fixable
    assert "test-secret" not in caplog.text + str(issue)
    hass.states.async_set("sensor.freezer", "2")
    await hass.async_block_till_done()
    assert [call[0] for call in aioclient_mock.mock_calls] == ["PUT", "PUT", "POST"]
    await hass.config_entries.async_remove(updates_entry.entry_id)
    assert not registry.async_get_issue(DOMAIN, issue_id)


async def wait_for_calls(mock: AiohttpClientMocker, count: int) -> None:
    """Home Assistant excludes long-lived workers from async_block_till_done."""
    async with asyncio.timeout(2):
        while mock.call_count < count:
            await asyncio.sleep(0)
