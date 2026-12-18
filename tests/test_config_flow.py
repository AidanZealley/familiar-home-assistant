"""Tests for the config flow."""

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.familiar.config_flow import FamiliarConfigFlow
from custom_components.familiar.const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN

from .conftest import BASE_URL, WEBHOOK


async def choose(hass: HomeAssistant, service: str) -> config_entries.ConfigFlowResult:
    """Start each service through the user menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["voice", "updates"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": service}
    )


async def test_pick_a_familiar(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A reachable daemon lists Familiars and the chosen one becomes an entry."""
    aioclient_mock.get(
        f"{BASE_URL}/api/familiars",
        json=[{"id": 1, "name": "Pip"}, {"id": 3, "name": "Wren"}],
    )

    result = await choose(hass, "voice")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "voice"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: f"{BASE_URL}/"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "familiar"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FAMILIAR_ID: "3"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not FamiliarConfigFlow.async_supports_options_flow(result["result"])
    assert result["title"] == "Wren"
    assert result["data"] == {CONF_BASE_URL: BASE_URL, CONF_FAMILIAR_ID: 3}


async def test_unreachable_url(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An unreachable daemon shows an error and lets the user try again."""
    aioclient_mock.get(f"{BASE_URL}/api/familiars", exc=aiohttp.ClientError())

    result = await choose(hass, "voice")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE_URL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "voice"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_error_status(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A non-2xx answer counts as unreachable."""
    aioclient_mock.get(f"{BASE_URL}/api/familiars", status=500, json={"error": "boom"})

    result = await choose(hass, "voice")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE_URL}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_updates(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Validate once, catch up on changes, and leave unchanged saves alone."""
    aioclient_mock.put(WEBHOOK, status=204)
    result = await choose(hass, "updates")
    assert result["step_id"] == "updates"
    options = {"webhook_url": WEBHOOK, "entities": ["light.office"]}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**options, "webhook_url": f" {WEBHOOK} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert not entry.data and entry.options == options
    assert FamiliarConfigFlow.async_supports_options_flow(entry)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 2

    manager = hass.config_entries.options
    aioclient_mock.mock_calls.clear()
    result = await manager.async_init(entry.entry_id)
    result = await manager.async_configure(result["flow_id"], options)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert not aioclient_mock.mock_calls

    result = await manager.async_init(entry.entry_id)
    await manager.async_configure(
        result["flow_id"], {**options, "entities": ["sensor.new"]}
    )
    await hass.async_block_till_done()
    assert [body["subject"] for _, _, body, _ in aioclient_mock.mock_calls] == [
        "sensor.new"
    ]
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("url", "count", "status", "error"),
    [
        ("ftp://example.com/api/webhooks/key", 1, 204, "invalid_url"),
        (BASE_URL, 1, 204, "invalid_url"),
        (WEBHOOK, 0, 204, "entity_count"),
        (WEBHOOK, 501, 204, "entity_count"),
        (WEBHOOK, 1, 404, "webhook_not_found"),
        (WEBHOOK, 1, 503, "cannot_connect"),
    ],
)
async def test_updates_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    url: str,
    count: int,
    status: int,
    error: str,
) -> None:
    """Invalid settings stay on the form."""
    aioclient_mock.put(WEBHOOK, status=status)
    result = await choose(hass, "updates")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"webhook_url": url, "entities": [f"sensor.s{i}" for i in range(count)]},
    )
    assert error in result["errors"].values()


@pytest.mark.parametrize("editing", [False, True])
async def test_duplicate(
    hass: HomeAssistant, updates_entry: MockConfigEntry, editing: bool
) -> None:
    """Another address for a saved token cannot start a second worker."""
    updates_entry.add_to_hass(hass)
    manager = hass.config_entries.flow
    if editing:
        other = MockConfigEntry(
            domain=DOMAIN,
            options={**updates_entry.options, "webhook_url": WEBHOOK + "2"},
        )
        other.add_to_hass(hass)
        manager = hass.config_entries.options
        result = await manager.async_init(other.entry_id)
    else:
        result = await choose(hass, "updates")
    result = await manager.async_configure(
        result["flow_id"],
        {
            **updates_entry.options,
            "webhook_url": WEBHOOK.replace(BASE_URL, "https://other.local"),
        },
    )
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("same_token", "status", "success"),
    [(True, 400, True), (True, 204, False), (True, 404, False), (False, 204, True)],
)
async def test_change_address(
    hass: HomeAssistant,
    updates_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    same_token: bool,
    status: int,
    success: bool,
) -> None:
    """Only a new token gets an entity in the validation PUT."""
    updates_entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(updates_entry.entry_id)
    url = (
        WEBHOOK.replace(BASE_URL, "https://other.local")
        if same_token
        else WEBHOOK + "2"
    )
    aioclient_mock.put(url, status=status)
    result = await manager.async_configure(
        result["flow_id"], {**updates_entry.options, "webhook_url": url}
    )
    _, _, body, headers = aioclient_mock.mock_calls[0]
    assert headers["Content-Type"] == "application/cloudevents+json"
    if same_token:
        assert body is None
    else:
        assert body["subject"] == "sensor.freezer"
    if success:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        await hass.config_entries.async_unload(updates_entry.entry_id)
    else:
        assert result["errors"] == {"base": "cannot_connect"}
