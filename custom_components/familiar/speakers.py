"""Which Familiar answered each conversation, and whether it asked something.

The conversation agent learns who is answering from the daemon's first line and
records it here, by conversation ID, before saying anything. The text-to-speech
entity reads it back from the conversation it is speaking for, as Home
Assistant gives it no other way to know which agent replied. Once the reply
ends, the agent notes whether Home Assistant is listening for an answer to it,
which goes to the Familiar that asked.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

# Plenty for conversations still being spoken; older ones are forgotten.
LIMIT = 64

DATA_SPEAKERS: HassKey[Speakers] = HassKey(f"{DOMAIN}_speakers")


@dataclass
class Answering:
    """The Familiar answering a conversation, and whether it asked something."""

    familiar: int
    asked: bool = False


class Speakers:
    """The answering Familiar of recent conversations, by conversation ID."""

    def __init__(self) -> None:
        """Start knowing no one."""
        self._by_conversation: OrderedDict[str, Answering] = OrderedDict()

    def record(self, conversation_id: str, familiar: int) -> None:
        """Note that `familiar` is answering `conversation_id`."""
        self._by_conversation[conversation_id] = Answering(familiar)
        self._by_conversation.move_to_end(conversation_id)
        while len(self._by_conversation) > LIMIT:
            self._by_conversation.popitem(last=False)

    def asked(self, conversation_id: str) -> None:
        """Note that the reply to `conversation_id` asks something."""
        if answering := self._by_conversation.get(conversation_id):
            answering.asked = True

    def get(self, conversation_id: str) -> int | None:
        """The Familiar answering `conversation_id`, if known."""
        answering = self._by_conversation.get(conversation_id)
        return answering and answering.familiar

    def asking(self, conversation_id: str) -> int | None:
        """The Familiar whose question `conversation_id` awaits an answer to."""
        answering = self._by_conversation.get(conversation_id)
        return answering.familiar if answering and answering.asked else None


def speakers(hass: HomeAssistant) -> Speakers:
    """The integration's one record of who is answering."""
    if DATA_SPEAKERS not in hass.data:
        hass.data[DATA_SPEAKERS] = Speakers()
    return hass.data[DATA_SPEAKERS]
