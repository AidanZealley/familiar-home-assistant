"""Tests for the text-to-speech entity."""

import asyncio
from collections.abc import AsyncIterator
import io
import wave

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components import conversation, tts
from homeassistant.components.tts.const import DATA_TTS_MANAGER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import chat_session

from custom_components.familiar.api import FamiliarClient
from custom_components.familiar.speakers import speakers
from custom_components.familiar.tts import SILENCE, STREAMING_WAV_HEADER, kept_playing

from .conftest import BASE_URL

SPEECH_URL = f"{BASE_URL}/api/voice/speech"
ENTITY_ID = "tts.wren_voice"


@pytest.fixture
async def setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock):
    """Set up the integration (after aioclient_mock, so it gets the mocked session)."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def words(*parts: str) -> AsyncIterator[str]:
    """A reply arriving in parts, as the voice pipeline streams it."""
    for part in parts:
        yield part


async def spoken(stream: tts.ResultStream) -> bytes:
    """All of a stream's audio."""
    return b"".join([chunk async for chunk in stream.async_stream_result()])


async def test_speaks_as_the_familiar_answering_the_conversation(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """Within a conversation, each part is spoken as the Familiar answering it."""
    aioclient_mock.post(SPEECH_URL, content=b"mp3")
    with (
        chat_session.async_get_chat_session(hass) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        speakers(hass).record(chat_log.conversation_id, 7)
        stream = tts.async_create_stream(hass, ENTITY_ID)
        stream.async_set_message_stream(words("Two hours left.", " It's on layer 40."))

    assert await spoken(stream) == b"mp3mp3"
    assert [call[2] for call in aioclient_mock.mock_calls] == [
        {"text": "Two hours left.", "familiar": 7, "format": "mp3"},
        {"text": "It's on layer 40.", "familiar": 7, "format": "mp3"},
    ]


async def test_speaks_as_its_own_familiar_outside_a_conversation(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """Without a conversation, such as for tts.speak, the entry's Familiar speaks."""
    aioclient_mock.post(SPEECH_URL, content=b"mp3")
    # Not from the file cache an earlier run left.
    stream = hass.data[DATA_TTS_MANAGER].async_create_result_stream(
        engine=ENTITY_ID, use_file_cache=False
    )
    stream.async_set_message("Hello.")

    assert await spoken(stream) == b"mp3"
    assert aioclient_mock.mock_calls[-1][2] == {
        "text": "Hello.",
        "familiar": 3,
        "format": "mp3",
    }


async def test_later_parts_are_made_while_one_plays(
    hass: HomeAssistant, setup_entry, monkeypatch
) -> None:
    """Each part's audio is asked for as it arrives, and plays in order."""
    asked: list[str] = []
    first_done = asyncio.Event()

    async def speak(self, text: str, *_) -> AsyncIterator[bytes]:
        asked.append(text)
        if text == "One.":
            # The first part is slow: the others are asked for meanwhile.
            await first_done.wait()
        yield text.encode()

    monkeypatch.setattr(FamiliarClient, "speak", speak)
    stream = hass.data[DATA_TTS_MANAGER].async_create_result_stream(
        engine=ENTITY_ID, use_file_cache=False
    )
    stream.async_set_message_stream(words("One.", "Two.", "Three.", "Four."))
    playing = asyncio.create_task(spoken(stream))
    await asyncio.sleep(0.05)

    # Two made ahead of the first, no more.
    assert asked == ["One.", "Two.", "Three."]
    first_done.set()
    assert await playing == b"One.Two.Three.Four."
    assert asked == ["One.", "Two.", "Three.", "Four."]


async def test_wav_is_raw_samples_behind_one_streaming_header(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """Asked for WAV, as voice satellites are, every part comes as raw samples
    after one header of unknown length, so nothing needs converting."""
    # Half a second each, so the second is made long before the first has played.
    samples = b"\x01\x00" * 12_000
    aioclient_mock.post(SPEECH_URL, content=samples)
    stream = hass.data[DATA_TTS_MANAGER].async_create_result_stream(
        engine=ENTITY_ID, options={"preferred_format": "wav"}, use_file_cache=False
    )
    stream.async_set_message_stream(words("On it.", " Done."))

    assert stream.extension == "wav"
    audio = await spoken(stream)
    assert audio == STREAMING_WAV_HEADER + samples * 2
    with wave.open(io.BytesIO(STREAMING_WAV_HEADER)) as header:
        assert (header.getframerate(), header.getsampwidth(), header.getnchannels()) == (
            24_000,
            2,
            1,
        )
    assert [call[2]["format"] for call in aioclient_mock.mock_calls] == ["pcm", "pcm"]


async def test_silence_keeps_playing_between_late_pieces_only() -> None:
    """Once playing, a late piece is preceded by just enough silence to keep
    the player going till it comes. A piece's own late samples get none, as
    it would break up its words."""
    tenth = b"\x01\x00" * 2_400

    async def first() -> AsyncIterator[bytes]:
        yield tenth
        await asyncio.sleep(0.4)
        yield tenth

    async def second() -> AsyncIterator[bytes]:
        yield tenth

    async def pieces() -> AsyncIterator[AsyncIterator[bytes]]:
        await asyncio.sleep(0.3)  # Nothing's playing yet, so nothing's filled.
        yield first()
        await asyncio.sleep(0.5)
        yield second()

    loop = asyncio.get_running_loop()
    started = loop.time()
    played = [chunk async for chunk in kept_playing(pieces())]
    took = loop.time() - started

    assert played[:2] == [tenth, tenth]
    assert played[-1] == tenth
    filled = played[2:-1]
    assert filled and all(chunk == SILENCE for chunk in filled)
    # The first piece's late samples came at 0.7s and played till 0.8s; the
    # second piece came at 1.2s, when what had been sent still had a little to play, and no more
    # than FILL_AHEAD and a tenth.
    ahead = 0.8 + len(filled) / 10 - took
    assert 0 < ahead <= 0.3 + 0.05, (len(filled), took)
