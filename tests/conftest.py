"""Shared fixtures."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.familiar import rooms
from custom_components.familiar.const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN

BASE_URL = "http://100.64.0.1:3000"
WEBHOOK = f"{BASE_URL}/api/webhooks/test-secret"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/familiar."""
    return


@pytest.fixture(autouse=True)
async def setup_homeassistant(hass: HomeAssistant) -> None:
    """Set up the core integration that conversation relies on."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture(autouse=True)
def no_rooms_connection(request: pytest.FixtureRequest, monkeypatch) -> None:
    """Hold no connection to Familiar, except in tests that have one to connect to."""
    if "daemon" not in request.fixturenames:
        monkeypatch.setattr(rooms, "setup", lambda hass, entry: None)


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry for Familiar 3, called Wren."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Wren",
        unique_id=f"{BASE_URL}#3",
        data={CONF_BASE_URL: BASE_URL, CONF_FAMILIAR_ID: 3},
    )


@pytest.fixture
def updates_entry() -> MockConfigEntry:
    """Two chosen entities make catch-up order observable."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Updates to Familiar",
        data={},
        options={"webhook_url": WEBHOOK, "entities": ["sensor.freezer", "event.bell"]},
    )
