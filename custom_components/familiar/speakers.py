"""Which Familiar answered each conversation, so its replies are spoken in its voice.

The conversation agent learns who is answering from the daemon's first line and
records it here, by conversation ID, before saying anything. The text-to-speech
entity reads it back from the conversation it is speaking for. Home Assistant
gives text-to-speech no other way to know which agent replied.
"""

from __future__ import annotations

from collections import OrderedDict

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

# Plenty for conversations still being spoken; older ones are forgotten.
LIMIT = 64

DATA_SPEAKERS: HassKey[Speakers] = HassKey(f"{DOMAIN}_speakers")


class Speakers:
    """The answering Familiar of recent conversations, by conversation ID."""

    def __init__(self) -> None:
        """Start knowing no one."""
        self._by_conversation: OrderedDict[str, int] = OrderedDict()

    def record(self, conversation_id: str, familiar: int) -> None:
        """Note that `familiar` is answering `conversation_id`."""
        self._by_conversation[conversation_id] = familiar
        self._by_conversation.move_to_end(conversation_id)
        while len(self._by_conversation) > LIMIT:
            self._by_conversation.popitem(last=False)

    def get(self, conversation_id: str) -> int | None:
        """The Familiar answering `conversation_id`, if known."""
        return self._by_conversation.get(conversation_id)


def speakers(hass: HomeAssistant) -> Speakers:
    """The integration's one record of who is answering."""
    if DATA_SPEAKERS not in hass.data:
        hass.data[DATA_SPEAKERS] = Speakers()
    return hass.data[DATA_SPEAKERS]
