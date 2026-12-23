"""Voice and entity updates for Familiar."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from . import rooms, updates
from .const import is_voice

PLATFORMS = [Platform.CONVERSATION, Platform.TTS]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start only the service chosen for this entry."""
    if not is_voice(entry):
        updates.setup(hass, entry)
        return True
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    rooms.setup(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if not is_voice(entry):
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Discard a webhook repair when its entry is removed."""
    if not is_voice(entry):
        updates.clear_issue(hass, entry)
