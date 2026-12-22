"""Tests for the conversation agent."""

import json

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    chat_session,
    device_registry as dr,
    entity_registry as er,
)

from custom_components.familiar.conversation import ERROR_SPEECH
from custom_components.familiar.speakers import speakers

from .conftest import BASE_URL

TURNS_URL = f"{BASE_URL}/api/voice/turns"
ENTITY_ID = "conversation.wren"


def ndjson(*events: dict) -> str:
    """Encode events as NDJSON."""
    return "".join(json.dumps(event) + "\n" for event in events)


@pytest.fixture
async def setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock):
    """Set up the integration (after aioclient_mock, so it gets the mocked session)."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def converse(hass: HomeAssistant, **kwargs) -> str:
    """Send one turn to the Familiar and return the spoken reply."""
    result = await conversation.async_converse(
        hass,
        "what temperature is the kids' room?",
        None,
        Context(),
        agent_id=ENTITY_ID,
        **kwargs,
    )
    return result.response.speech["plain"]["speech"]


def sent_body(aioclient_mock) -> dict:
    """The JSON body of the last request."""
    return aioclient_mock.mock_calls[-1][2]


async def test_streamed_reply(hass: HomeAssistant, setup_entry, aioclient_mock) -> None:
    """Several say lines then done become one spoken reply."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson(
            {"type": "say", "text": "It's 19 degrees in the kids' room."},
            {"type": "say", "text": "The heating is off."},
            {"type": "done", "outcome": "answered"},
        ),
        headers={"content-type": "application/x-ndjson"},
    )

    speech = await converse(hass)

    assert speech == "It's 19 degrees in the kids' room. The heating is off."
    body = sent_body(aioclient_mock)
    assert body["familiar"] == 3
    assert body["text"] == "what temperature is the kids' room?"
    assert len(body["requestId"]) == 36
    assert "location" not in body
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["supported_features"] == 0


async def test_each_turn_gets_a_new_request_id(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """Every turn has its own requestId."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson({"type": "say", "text": "Hi."}, {"type": "done", "outcome": "answered"}),
    )
    await converse(hass)
    await converse(hass)
    first, second = (call[2]["requestId"] for call in aioclient_mock.mock_calls)
    assert first != second


async def test_location_from_device_area(
    hass: HomeAssistant,
    setup_entry,
    aioclient_mock,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """The device's area name is sent as location."""
    area = area_registry.async_create("Kids' room")
    device = device_registry.async_get_or_create(
        config_entry_id=setup_entry.entry_id, identifiers={("test", "satellite")}
    )
    device_registry.async_update_device(device.id, area_id=area.id)
    aioclient_mock.post(TURNS_URL, text=ndjson({"type": "done", "outcome": "answered"}))

    await converse(hass, device_id=device.id)

    assert sent_body(aioclient_mock)["location"] == "Kids' room"


async def test_location_from_satellite_entity(
    hass: HomeAssistant,
    setup_entry,
    aioclient_mock,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Without a device_id, the satellite entity's device gives the area."""
    area = area_registry.async_create("Kitchen")
    device = device_registry.async_get_or_create(
        config_entry_id=setup_entry.entry_id, identifiers={("test", "satellite")}
    )
    device_registry.async_update_device(device.id, area_id=area.id)
    satellite = entity_registry.async_get_or_create(
        "assist_satellite", "test", "sat-1", device_id=device.id
    )
    aioclient_mock.post(TURNS_URL, text=ndjson({"type": "done", "outcome": "answered"}))

    await converse(hass, satellite_id=satellite.entity_id)

    assert sent_body(aioclient_mock)["location"] == "Kitchen"


async def test_no_location_without_area(
    hass: HomeAssistant, setup_entry, aioclient_mock, device_registry: dr.DeviceRegistry
) -> None:
    """A device with no area sends no location."""
    device = device_registry.async_get_or_create(
        config_entry_id=setup_entry.entry_id, identifiers={("test", "satellite")}
    )
    aioclient_mock.post(TURNS_URL, text=ndjson({"type": "done", "outcome": "answered"}))

    await converse(hass, device_id=device.id)

    assert "location" not in sent_body(aioclient_mock)


@pytest.mark.parametrize(
    "mock_kwargs",
    [
        {"exc": TimeoutError()},
        {"exc": aiohttp.ClientConnectionError()},
        {"status": 500, "json": {"error": "Familiar is asleep"}},
        {"text": "not json\n"},
    ],
    ids=["timeout", "unreachable", "error_status", "malformed"],
)
async def test_errors_are_spoken(
    hass: HomeAssistant, setup_entry, aioclient_mock, mock_kwargs
) -> None:
    """A failed request speaks a short error sentence."""
    aioclient_mock.post(TURNS_URL, **mock_kwargs)

    assert await converse(hass) == ERROR_SPEECH


async def test_stream_cut_off_after_saying_something(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """A reply that ends without done keeps what was said and adds the error."""
    aioclient_mock.post(TURNS_URL, text=ndjson({"type": "say", "text": "Let me check."}))

    assert await converse(hass) == f"Let me check. {ERROR_SPEECH}"


async def test_tool_calls_split_the_reply_into_messages(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """A tool line ends the message as an external tool call; the reply follows it."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson(
            {"type": "say", "text": "Turning off the kitchen light."},
            {"type": "tool", "id": "call-1", "name": "HassTurnOff"},
            {"type": "say", "text": "It's off."},
            {"type": "say", "text": "Anything else?"},
            {"type": "done", "outcome": "answered"},
        ),
    )

    result = await conversation.async_converse(
        hass, "kitchen light off", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.speech["plain"]["speech"] == "It's off. Anything else?"
    with (
        chat_session.async_get_chat_session(hass, result.conversation_id) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        first, second = chat_log.content[-2:]
    assert first.content == "Turning off the kitchen light."
    assert [(call.id, call.tool_name, call.external) for call in first.tool_calls] == [
        ("call-1", "HassTurnOff", True)
    ]
    assert second.content == "It's off. Anything else?"


async def test_reply_ending_in_a_tool_call(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """With nothing said after a tool call, its message is the reply."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson(
            {"type": "say", "text": "Turning it off."},
            {"type": "tool", "id": "call-1", "name": "HassTurnOff"},
            {"type": "done", "outcome": "answered"},
        ),
    )

    assert await converse(hass) == "Turning it off."


async def test_acknowledged_then_answered_by_the_familiar_chosen(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """The Familiar chosen is kept for its voice; its acknowledgment, then a call naming
    it, open the reply, and what follows is the reply's text."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson(
            {"type": "familiar", "id": 7, "name": "Printy"},
            {"type": "ack", "text": "Let me check."},
            {"type": "say", "text": "Two hours left."},
            {"type": "say", "text": "It's on layer 40."},
            {"type": "done", "outcome": "answered"},
        ),
    )

    result = await conversation.async_converse(
        hass, "ask Printy about my print", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.speech["plain"]["speech"] == (
        "Two hours left. It's on layer 40."
    )
    assert speakers(hass).get(result.conversation_id) == 7
    with (
        chat_session.async_get_chat_session(hass, result.conversation_id) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        acknowledged = chat_log.content[-2]
    assert acknowledged.content == "Let me check."
    assert [(c.tool_name, c.tool_args, c.external) for c in acknowledged.tool_calls] == [
        ("talk_to_familiar", {"familiar": "Printy"}, True)
    ]


async def test_an_answer_goes_to_the_familiar_that_asked(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """An answer to a Familiar's question, which Home Assistant listens for in
    the same conversation, reaches that Familiar. Anything said after a reply
    that asks nothing goes to the entry's own."""

    def printy_says(text: str) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(
            TURNS_URL,
            text=ndjson(
                {"type": "familiar", "id": 7, "name": "Printy"},
                {"type": "ack", "text": "Sure."},
                {"type": "say", "text": text},
                {"type": "done", "outcome": "answered"},
            ),
        )

    async def converse(text: str, conversation_id: str | None) -> str | None:
        result = await conversation.async_converse(
            hass, text, conversation_id, Context(), agent_id=ENTITY_ID
        )
        return result.conversation_id

    printy_says("Shall I start it?")
    asked = await converse("ask Printy about my print", None)
    assert sent_body(aioclient_mock)["familiar"] == 3

    printy_says("Okay, I won't.")
    await converse("not right now, thanks", asked)
    assert sent_body(aioclient_mock)["familiar"] == 7
    assert sent_body(aioclient_mock)["answering"] is True

    await converse("turn the hall light off", asked)
    assert sent_body(aioclient_mock)["familiar"] == 3
    assert "answering" not in sent_body(aioclient_mock)


async def test_words_passed_on_are_answered_and_continued_by_the_other_familiar(
    hass: HomeAssistant, setup_entry, aioclient_mock
) -> None:
    """The reply's text is the Familiar's that took over, and an answer to its
    question goes to it."""
    aioclient_mock.post(
        TURNS_URL,
        text=ndjson(
            {"type": "familiar", "id": 7, "name": "Printy"},
            {"type": "ack", "text": "On it."},
            {"type": "tool", "id": "c1", "name": "forward_message"},
            {"type": "say", "text": "Passing you to Fern."},
            {"type": "familiar", "id": 9, "name": "Fern"},
            {"type": "say", "text": "They need water."},
            {"type": "say", "text": "Shall I turn the hose on?"},
            {"type": "done", "outcome": "answered"},
        ),
    )
    result = await conversation.async_converse(
        hass, "yes, ask Fern", None, Context(), agent_id=ENTITY_ID
    )
    assert result.response.speech["plain"]["speech"] == (
        "They need water. Shall I turn the hose on?"
    )
    assert result.continue_conversation

    await conversation.async_converse(
        hass, "yes please", result.conversation_id, Context(), agent_id=ENTITY_ID
    )
    assert sent_body(aioclient_mock)["familiar"] == 9


@pytest.fixture
def printy(aioclient_mock):
    """Has Printy answer the next turns with some text, in a chat or not."""

    def says(text: str, **done) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(
            TURNS_URL,
            text=ndjson(
                {"type": "familiar", "id": 7, "name": "Printy"},
                {"type": "ack", "text": "Hmm."},
                {"type": "say", "text": text},
                {"type": "done", "outcome": "answered", **done},
            ),
        )

    return says


async def say(
    hass: HomeAssistant, text: str, conversation_id: str | None = None
) -> conversation.ConversationResult:
    """Say `text` to the kitchen's satellite."""
    return await conversation.async_converse(
        hass,
        text,
        conversation_id,
        Context(),
        agent_id=ENTITY_ID,
        satellite_id="assist_satellite.kitchen",
    )


async def test_a_chat_listens_after_every_reply_until_it_ends(
    hass: HomeAssistant, setup_entry, aioclient_mock, printy
) -> None:
    """In a chat Home Assistant listens after replies that ask nothing, and what it
    hears goes to the same Familiar, until the daemon says the chat is over."""
    printy("Go on, then.", chat=True)
    opened = await say(hass, "ask Printy if we can chat")
    assert opened.continue_conversation
    assert "chat" not in sent_body(aioclient_mock)

    printy("PETG is tougher.", chat=True)
    assert (await say(hass, "which filament?", opened.conversation_id)).continue_conversation
    assert sent_body(aioclient_mock)["familiar"] == 7
    assert sent_body(aioclient_mock)["chat"] is True

    # Over, even if the last reply asks something.
    printy("Bye. Same time tomorrow?")
    ended = await say(hass, "thanks, I'm done", opened.conversation_id)
    assert not ended.continue_conversation
    assert sent_body(aioclient_mock)["chat"] is True

    await say(hass, "hall light off", opened.conversation_id)
    assert sent_body(aioclient_mock)["familiar"] == 3
    assert "chat" not in sent_body(aioclient_mock)


async def test_a_failed_turn_ends_the_chat(
    hass: HomeAssistant, setup_entry, aioclient_mock, printy
) -> None:
    """An unreachable daemon isn't listened to again, nor the chat resumed later."""
    printy("Go on, then.", chat=True)
    opened = await say(hass, "ask Printy if we can chat")
    aioclient_mock.clear_requests()
    aioclient_mock.post(TURNS_URL, exc=TimeoutError())
    failed = await say(hass, "which filament?", opened.conversation_id)
    assert not failed.continue_conversation

    printy("Off.")
    await say(hass, "hall light off", opened.conversation_id)
    assert sent_body(aioclient_mock)["familiar"] == 3
    assert "chat" not in sent_body(aioclient_mock)


@pytest.mark.parametrize(
    ("states", "familiar"),
    [
        (["responding", "idle", "listening", "processing"], 7),
        (["responding", "listening", "processing"], 7),
        (["responding", "idle", "listening", "idle", "listening", "processing"], 3),
        (["responding", "idle", "listening", "unavailable", "idle"], 3),
    ],
    ids=["answered", "interrupted", "silence", "lost"],
)
@pytest.mark.parametrize(
    ("reply", "done"), [("Go on.", {"chat": True}), ("Shall I?", {})], ids=["chat", "question"]
)
async def test_silence_ends_what_is_awaited(
    hass: HomeAssistant, setup_entry, aioclient_mock, printy, states, familiar, reply, done
) -> None:
    """Once the satellite has listened and heard nothing, the next words, after its
    wake word but in the same conversation, go to the entry's own Familiar."""
    hass.states.async_set("assist_satellite.kitchen", "processing")
    printy(reply, **done)
    opened = await say(hass, "ask Printy")
    assert opened.continue_conversation
    for state in states:
        hass.states.async_set("assist_satellite.kitchen", state)
        await hass.async_block_till_done()

    await say(hass, "hall light off", opened.conversation_id)
    assert sent_body(aioclient_mock)["familiar"] == familiar
    assert ("chat" in sent_body(aioclient_mock)) == (familiar == 7 and bool(done))
