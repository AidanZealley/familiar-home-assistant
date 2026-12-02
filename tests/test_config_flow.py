"""Tests for the config flow."""

import aiohttp

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.familiar.const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN

from .conftest import BASE_URL


async def test_pick_a_familiar(hass: HomeAssistant, aioclient_mock) -> None:
    """A reachable daemon lists Familiars and the chosen one becomes an entry."""
    aioclient_mock.get(
        f"{BASE_URL}/api/familiars",
        json=[{"id": 1, "name": "Pip"}, {"id": 3, "name": "Wren"}],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: f"{BASE_URL}/"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "familiar"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FAMILIAR_ID: "3"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Wren"
    assert result["data"] == {CONF_BASE_URL: BASE_URL, CONF_FAMILIAR_ID: 3}


async def test_unreachable_url(hass: HomeAssistant, aioclient_mock) -> None:
    """An unreachable daemon shows an error and lets the user try again."""
    aioclient_mock.get(f"{BASE_URL}/api/familiars", exc=aiohttp.ClientError())

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE_URL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_error_status(hass: HomeAssistant, aioclient_mock) -> None:
    """A non-2xx answer counts as unreachable."""
    aioclient_mock.get(
        f"{BASE_URL}/api/familiars", status=500, json={"error": "boom"}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE_URL}
    )
    assert result["errors"] == {"base": "cannot_connect"}
