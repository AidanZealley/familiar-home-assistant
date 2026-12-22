"""Which Familiar answered each conversation, and whether it awaits an answer.

The conversation agent learns who is answering from the daemon's first line and
records it here, by conversation ID, before saying anything. The text-to-speech
entity reads it back from the conversation it is speaking for, as Home
Assistant gives it no other way to know which agent replied. Once the reply
ends, the agent notes whether Home Assistant is listening for an answer to it,
which goes to the same Familiar, and whether the two are in a chat.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

# Plenty for conversations still being spoken; older ones are forgotten.
LIMIT = 64

# Assist satellites' states: listening, and what follows if one hears something.
LISTENING = "listening"
HEARING = (LISTENING, "processing")

DATA_SPEAKERS: HassKey[Speakers] = HassKey(f"{DOMAIN}_speakers")


@dataclass
class Listening:
    """Whose reply Home Assistant listens for an answer to, and if they're chatting."""

    familiar: int
    chat: bool


@dataclass
class Conversation:
    """The Familiar answering a conversation, and what is awaited of the person."""

    familiar: int
    listening: Listening | None = None
    # Stops watching the satellite that is listening.
    unwatch: CALLBACK_TYPE | None = None

    @callback
    def stop_listening(self) -> None:
        """Await nothing more."""
        self.listening = None
        if self.unwatch:
            self.unwatch()
            self.unwatch = None


class Speakers:
    """The answering Familiar of recent conversations, by conversation ID."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start knowing no one."""
        self._hass = hass
        self._by_conversation: OrderedDict[str, Conversation] = OrderedDict()

    def record(self, conversation_id: str, familiar: int) -> None:
        """Note that `familiar` is answering `conversation_id`."""
        if earlier := self._by_conversation.pop(conversation_id, None):
            earlier.stop_listening()
        self._by_conversation[conversation_id] = Conversation(familiar)
        while len(self._by_conversation) > LIMIT:
            _, oldest = self._by_conversation.popitem(last=False)
            oldest.stop_listening()

    def get(self, conversation_id: str) -> int | None:
        """The Familiar answering `conversation_id`, if known."""
        conversation = self._by_conversation.get(conversation_id)
        return conversation and conversation.familiar

    def listen(
        self, conversation_id: str, satellite_id: str | None, chat: bool
    ) -> None:
        """Note that Home Assistant listens for an answer once the reply is spoken.

        A satellite keeps its conversation for minutes, and what it hears after a
        wake word looks the same as an answer. So once it has listened and heard
        nothing, nothing more is awaited, and its next words start afresh.
        """
        if not (conversation := self._by_conversation.get(conversation_id)):
            return
        conversation.stop_listening()
        conversation.listening = Listening(conversation.familiar, chat)
        if satellite_id is None:
            return

        @callback
        def changed(event: Event[EventStateChangedData]) -> None:
            old, new = event.data["old_state"], event.data["new_state"]
            if (
                old
                and old.state == LISTENING
                and (not new or new.state not in HEARING)
            ):
                conversation.stop_listening()

        conversation.unwatch = async_track_state_change_event(
            self._hass, satellite_id, changed
        )

    def heard(self, conversation_id: str) -> Listening | None:
        """What was awaited of `conversation_id`, now that something is said in it."""
        if not (conversation := self._by_conversation.get(conversation_id)):
            return None
        listening = conversation.listening
        conversation.stop_listening()
        return listening


def speakers(hass: HomeAssistant) -> Speakers:
    """The integration's one record of who is answering."""
    if DATA_SPEAKERS not in hass.data:
        hass.data[DATA_SPEAKERS] = Speakers(hass)
    return hass.data[DATA_SPEAKERS]
