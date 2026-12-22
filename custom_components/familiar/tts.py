"""Speaks a Familiar's replies in the voice chosen for it in Familiar."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
import logging
import struct
from typing import Any

from homeassistant.components.conversation.chat_log import current_chat_log
from homeassistant.components.tts import (
    ATTR_PREFERRED_FORMAT,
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
from .speakers import Conversation, speakers

_LOGGER = logging.getLogger(__name__)

# The daemon's raw samples: 24 kHz, signed 16-bit, mono.
PCM_RATE = 24_000

# A WAV header for samples whose length isn't known yet, as Home Assistant
# streams them to voice satellites without buffering.
STREAMING_WAV_HEADER = struct.pack(
    "<4sI4s4sIHHIIHH4sI",
    b"RIFF",
    0xFFFFFFFF,
    b"WAVE",
    b"fmt ",
    16,
    1,  # PCM
    1,
    PCM_RATE,
    PCM_RATE * 2,
    2,
    16,
    b"data",
    0xFFFFFFFF,
)

# While a reply's next words are awaited, a satellite is sent silence to stay
# this far ahead of what it's playing, a tenth of a second at a time. Some
# players misbehave once they run dry mid-reply: hassmic's replays what it
# played, and holds back what follows until the reply ends.
FILL_AHEAD = 0.2
SILENCE = bytes(PCM_RATE * 2 // 10)

# How many sentences' audio may be made ahead of the one playing.
LOOKAHEAD = 2

# One sentence's audio as it's made: chunks, then None, or the error that ended it.
type Sentence = asyncio.Queue[bytes | Exception | None]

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
    # Voice satellites ask for WAV, which is made here rather than converted,
    # so their speech starts as soon as it's made.
    _attr_supported_options = [ATTR_PREFERRED_FORMAT]

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Set up the entity for one entry's daemon."""
        self._familiar_id: int = entry.data[CONF_FAMILIAR_ID]
        self._client = FamiliarClient(
            async_get_clientsession(hass), entry.data[CONF_BASE_URL]
        )
        self._attr_unique_id = f"{entry.entry_id}-tts"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    def _conversation(self) -> Conversation | None:
        """The conversation being spoken for, if a Familiar is answering it."""
        chat_log = current_chat_log.get()
        return chat_log and speakers(self.hass).conversation(chat_log.conversation_id)

    def _speaker(self, conversation: Conversation | None, text: str) -> int:
        """The Familiar that said `text` in `conversation`, or this entry's."""
        return conversation.speaker(text) if conversation else self._familiar_id

    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        """Speak a whole message."""
        familiar = self._speaker(self._conversation(), message.strip())
        try:
            audio = b"".join(
                [chunk async for chunk in self._client.speak(message, familiar)]
            )
        except FamiliarError as err:
            _LOGGER.warning("Familiar couldn't speak: %s", err)
            return None, None
        return "mp3", audio

    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Speak a reply as it arrives, making each piece's audio as soon as it does.

        Pieces play in the order they arrive, each as its audio is made, while up
        to LOOKAHEAD later ones are made ahead, so one starts as the last ends.
        WAV is kept playing between them.
        Each piece's audio has one writer, its own task. `waiting` holds the
        pieces not yet played, in order, then None once there are no more; only
        `read` writes it. Only `audio` plays them, and frees a slot for another
        piece as each ends. Nothing outlives the reply's audio. Each piece is in
        the voice of the Familiar that said it, as one may hand over to another.
        """
        # As it is now: a later turn has its own.
        conversation = self._conversation()
        # WAV is one header, then every piece as raw samples.
        wav = request.options.get(ATTR_PREFERRED_FORMAT) == "wav"
        waiting: asyncio.Queue[Sentence | None] = asyncio.Queue()
        slots = asyncio.Semaphore(1 + LOOKAHEAD)
        making: set[asyncio.Task[None]] = set()

        async def make(text: str, familiar: int, sentence: Sentence) -> None:
            try:
                async for chunk in self._client.speak(
                    text, familiar, "pcm" if wav else "mp3"
                ):
                    sentence.put_nowait(chunk)
            except Exception as err:  # noqa: BLE001 - played back as the reply's error
                sentence.put_nowait(err)
            else:
                sentence.put_nowait(None)

        async def read() -> None:
            try:
                async for text in request.message_gen:
                    if text := text.strip():
                        await slots.acquire()
                        sentence: Sentence = asyncio.Queue()
                        waiting.put_nowait(sentence)
                        familiar = self._speaker(conversation, text)
                        making.add(
                            self.hass.async_create_task(make(text, familiar, sentence))
                        )
            finally:
                waiting.put_nowait(None)

        async def piece(sentence: Sentence) -> AsyncIterator[bytes]:
            while (chunk := await sentence.get()) is not None:
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk
            slots.release()

        async def pieces() -> AsyncGenerator[AsyncIterator[bytes]]:
            reading = self.hass.async_create_task(read())
            try:
                while (sentence := await waiting.get()) is not None:
                    yield piece(sentence)
                await reading
            finally:
                for task in (reading, *making):
                    task.cancel()

        async def mp3_audio() -> AsyncIterator[bytes]:
            async for each in pieces():
                async for chunk in each:
                    yield chunk

        async def wav_audio() -> AsyncIterator[bytes]:
            yield STREAMING_WAV_HEADER
            async for chunk in kept_playing(pieces()):
                yield chunk

        if wav:
            return TTSAudioResponse("wav", wav_audio())
        return TTSAudioResponse("mp3", mp3_audio())


async def kept_playing(
    pieces: AsyncGenerator[AsyncIterator[bytes]],
) -> AsyncIterator[bytes]:
    """Each piece's raw samples in turn, with silence whenever the next piece
    is late, once one has played, so the player never runs dry between them.
    Nothing is added within a piece, where silence would break up its words.

    `ends` is when what's been sent will have played. Only `play` writes it.
    """
    loop = asyncio.get_running_loop()
    ends: float | None = None

    def play(chunk: bytes) -> bytes:
        nonlocal ends
        ends = max(ends or 0, loop.time()) + len(chunk) / (PCM_RATE * 2)
        return chunk

    async def next_start() -> tuple[AsyncIterator[bytes], bytes] | None:
        """The next piece with any samples, and its first, or None at the end."""
        while (each := await anext(pieces, None)) is not None:
            if (first := await anext(each, None)) is not None:
                return each, first
        return None

    try:
        while True:
            starting = asyncio.ensure_future(next_start())
            try:
                while ends is not None:
                    ahead = ends - loop.time() - FILL_AHEAD
                    await asyncio.wait({starting}, timeout=max(ahead, 0))
                    if starting.done():
                        break
                    yield play(SILENCE)
                started = await starting
            finally:
                if not starting.done():
                    starting.cancel()
                    await asyncio.wait({starting})
            if started is None:
                return
            each, first = started
            yield play(first)
            async for chunk in each:
                yield play(chunk)
    finally:
        await pieces.aclose()
