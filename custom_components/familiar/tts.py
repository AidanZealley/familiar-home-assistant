"""Speaks a Familiar's replies in the voice chosen for it in Familiar."""

from __future__ import annotations

from collections.abc import AsyncIterator
import logging
from typing import Any

from homeassistant.components.conversation.chat_log import current_chat_log
from homeassistant.components.tts import (
    TextToSpeechEntity,
    TtsAudioType,
    TTSAudioRequest,
    TTSAudioResponse,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import FamiliarClient, FamiliarError
from .const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN
from .speakers import speakers

_LOGGER = logging.getLogger(__name__)

# What xAI's voices speak; services the daemon uses may speak more.
LANGUAGES = [
    "ar", "bn", "de", "en", "es", "fr", "hi", "id", "it",
    "ja", "ko", "pt", "ru", "tr", "vi", "zh",
]  # fmt: skip


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the text-to-speech entity for this daemon."""
    async_add_entities([FamiliarTTSEntity(hass, entry)])


class FamiliarTTSEntity(TextToSpeechEntity):
    """Has the daemon speak each reply as the Familiar that wrote it.

    The Familiar is the one answering the conversation being spoken for, else
    this entry's own, such as for the tts.speak action.
    """

    _attr_has_entity_name = True
    # Text-to-speech needs a name of its own, not just its device's.
    _attr_name = "Voice"
    _attr_default_language = "en"
    _attr_supported_languages = LANGUAGES

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Set up the entity for one entry's daemon."""
        self._familiar_id: int = entry.data[CONF_FAMILIAR_ID]
        self._client = FamiliarClient(
            async_get_clientsession(hass), entry.data[CONF_BASE_URL]
        )
        self._attr_unique_id = f"{entry.entry_id}-tts"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    def _speaker(self) -> int:
        """The Familiar answering the conversation being spoken for, or this entry's."""
        chat_log = current_chat_log.get()
        found = chat_log and speakers(self.hass).get(chat_log.conversation_id)
        return found or self._familiar_id

    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        """Speak a whole message."""
        try:
            audio = b"".join(
                [chunk async for chunk in self._client.speak(message, self._speaker())]
            )
        except FamiliarError as err:
            _LOGGER.warning("Familiar couldn't speak: %s", err)
            return None, None
        return "mp3", audio

    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Speak a reply as it arrives, each piece as soon as it does."""
        familiar = self._speaker()

        async def audio() -> AsyncIterator[bytes]:
            async for text in request.message_gen:
                if text := text.strip():
                    async for chunk in self._client.speak(text, familiar):
                        yield chunk

        return TTSAudioResponse("mp3", audio())
