"""Through Home Assistant's own voice pipeline: a routed reply in its Familiar's voice."""

import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.assist_pipeline.pipeline import (
    Pipeline,
    PipelineInput,
    PipelineRun,
    PipelineStage,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session
from homeassistant.setup import async_setup_component

from .conftest import BASE_URL


@pytest.fixture
async def setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock):
    """Set up the integration and the voice pipeline."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert await async_setup_component(hass, "assist_pipeline", {})
    await hass.async_block_till_done()
    return config_entry


@pytest.mark.parametrize(
    "said",
    [
        ["Two hours left."],
        ["Two hours left.", "It's on layer 40 of 212, and the bed is holding at 60."],
    ],
)
async def test_routed_reply_is_spoken_by_its_familiar(
    hass: HomeAssistant, setup_entry, aioclient_mock, said
) -> None:
    """Short or long, a reply from the Familiar the daemon chose, and its
    acknowledgment, are spoken as it."""
    speech = await speak(
        hass,
        aioclient_mock,
        {"type": "familiar", "id": 7, "name": "Printy"},
        {"type": "ack", "text": "Let me check."},
        *({"type": "say", "text": text} for text in said),
        {"type": "done", "outcome": "answered"},
    )
    assert speech
    assert {familiar for familiar, _ in speech} == {7}
    assert " ".join(text for _, text in speech) == " ".join(["Let me check.", *said])


async def test_each_familiar_speaks_its_own_part_of_a_handed_off_reply(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """Words passed on are answered in the other Familiar's voice, from its first
    piece, though speech is made after both have finished writing."""
    assert await speak(
        hass,
        aioclient_mock,
        {"type": "familiar", "id": 7, "name": "Printy"},
        {"type": "ack", "text": "On it."},
        {"type": "tool", "id": "c1", "name": "forward_message"},
        {"type": "say", "text": "Passing you to Fern."},
        {"type": "familiar", "id": 9, "name": "Fern"},
        {"type": "say", "text": "On it."},
        {"type": "say", "text": "The tomatoes need water."},
        {"type": "say", "text": "Shall I turn the hose on?"},
        {"type": "done", "outcome": "answered"},
    ) == [
        (7, "On it."),
        (7, "Passing you to Fern."),
        (9, "On it."),
        (9, "The tomatoes need water."),
        (9, "Shall I turn the hose on?"),
    ]


async def speak(hass: HomeAssistant, aioclient_mock, *lines: dict) -> list[tuple[int, str]]:
    """Run a spoken turn the daemon answers with `lines`: what's spoken, and as whom."""
    aioclient_mock.post(
        f"{BASE_URL}/api/voice/turns",
        text="".join(json.dumps(line) + "\n" for line in lines),
    )
    aioclient_mock.post(f"{BASE_URL}/api/voice/speech", content=b"mp3")
    pipeline = Pipeline(
        conversation_engine="conversation.wren",
        conversation_language="en",
        language="en",
        name="Familiar",
        stt_engine=None,
        stt_language=None,
        tts_engine="tts.wren_voice",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )
    with chat_session.async_get_chat_session(hass) as session:
        pipeline_input = PipelineInput(
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=PipelineStage.INTENT,
                end_stage=PipelineStage.TTS,
                event_callback=lambda event: None,
            ),
            session=session,
            intent_input="ask Printy how my print is going",
        )
        await pipeline_input.validate()
        await pipeline_input.execute()
    await hass.async_block_till_done()

    return [
        (call[2]["familiar"], call[2]["text"])
        for call in aioclient_mock.mock_calls
        if call[1].path.endswith("/speech")
    ]
