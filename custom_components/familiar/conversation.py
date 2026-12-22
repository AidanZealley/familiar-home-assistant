"""The Familiar conversation agent."""

from __future__ import annotations

from collections.abc import AsyncIterator
import logging
from typing import Literal
from uuid import uuid4

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    llm,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import FamiliarClient, FamiliarError
from .const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN
from .speakers import speakers

_LOGGER = logging.getLogger(__name__)

ERROR_SPEECH = "Sorry, I couldn't get an answer."


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the conversation entity for this Familiar."""
    async_add_entities([FamiliarConversationEntity(hass, entry)])


def speaker_location(
    hass: HomeAssistant, user_input: conversation.ConversationInput
) -> str | None:
    """Return the name of the area the person is speaking from, if known."""
    device_id = user_input.device_id
    if device_id is None and user_input.satellite_id is not None:
        satellite = er.async_get(hass).async_get(user_input.satellite_id)
        device_id = satellite.device_id if satellite else None
    if device_id is None:
        return None
    device = dr.async_get(hass).async_get(device_id)
    if device is None or device.area_id is None:
        return None
    area = ar.async_get(hass).async_get_area(device.area_id)
    return area.name if area else None


class FamiliarConversationEntity(conversation.ConversationEntity):
    """Hands each spoken request to a Familiar and streams back what it says."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Set up the entity for one Familiar."""
        self._familiar_id: int = entry.data[CONF_FAMILIAR_ID]
        self._client = FamiliarClient(
            async_get_clientsession(hass), entry.data[CONF_BASE_URL]
        )
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Familiar",
        )

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        """The Familiar handles any language."""
        return MATCH_ALL

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Send the turn to the Familiar and stream its reply into the chat log."""
        # user_input.extra_system_prompt is ignored for now; it could be forwarded later.
        awaited = speakers(self.hass).heard(chat_log.conversation_id)
        chatting = awaited is not None and awaited.chat
        body = {
            # The Familiar this answers, as Home Assistant listens for more in
            # a chat or after a reply that asks, else this entry's own. Naming
            # another Familiar still reaches it.
            "familiar": awaited.familiar if awaited else self._familiar_id,
            "text": user_input.text,
            "requestId": str(uuid4()),
        }
        if location := speaker_location(self.hass, user_input):
            body["location"] = location
        if awaited:
            # So a Familiar named in the answer isn't taken for who it's for.
            body["answering"] = True
        if chatting:
            body["chat"] = True

        # The daemon's last line, unless the turn failed.
        done: dict = {}
        async for _ in chat_log.async_add_delta_content_stream(
            self.entity_id, self._reply_deltas(body, chat_log.conversation_id, done)
        ):
            pass

        result = conversation.async_get_result_from_chat_log(user_input, chat_log)
        # Home Assistant listens again after a reply that asks something. In a
        # chat it does after every reply, and not after the one that ends it.
        chat = done.get("chat") is True
        if chat or chatting:
            result.continue_conversation = chat
        if result.continue_conversation:
            speakers(self.hass).listen(
                chat_log.conversation_id, user_input.satellite_id, chat
            )
        return result

    async def _reply_deltas(
        self, body: dict, conversation_id: str, done: dict
    ) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
        """Turn the Familiar's lines into assistant messages, one per tool round.

        Its tool calls are reported as external, so Home Assistant only logs them.
        Text followed by a tool call starts streaming speech straight away, so
        what the Familiar says before acting is heard while it acts.

        The Familiar answering is recorded for the text-to-speech entity. Its
        acknowledgment, the daemon's first words, is followed by a
        `talk_to_familiar` call naming it, and later ones (tools it uses, that
        it's still working) by nothing, so speech streams from the start of
        every reply: the acknowledgment is heard while the Familiar thinks, and
        all of it is spoken while this conversation can still say who is
        speaking, never from a clip Home Assistant cached for another Familiar.
        The reply's text is what follows the acknowledgment.

        A Familiar that passes the words on is followed by another `familiar`
        line, then that one's reply. A call naming it ends the first one's words,
        so the reply's text is the second's, and what's said next goes to it.
        Each piece said is noted with who said it, for its voice. The daemon's last
        line, which says whether to keep listening, is copied to `done`.
        """
        # The current message: none yet (or a tool call ended it), or one with text.
        message: Literal["none", "spoken"] = "none"
        said_something = False
        # The Familiar answering, once the daemon says.
        answering: dict | None = None

        def say(text: str) -> list[conversation.AssistantContentDeltaDict]:
            nonlocal message, said_something
            deltas: list[conversation.AssistantContentDeltaDict] = []
            if message == "none":
                deltas.append({"role": "assistant"})
            deltas.append({"content": f" {text}" if message == "spoken" else text})
            message, said_something = "spoken", True
            speakers(self.hass).said(conversation_id, text)
            return deltas

        def call(
            id: str, name: str, args: dict | None = None
        ) -> list[conversation.AssistantContentDeltaDict]:
            nonlocal message
            deltas: list[conversation.AssistantContentDeltaDict] = []
            if message == "none":
                deltas.append({"role": "assistant"})
            deltas.append(
                {
                    "tool_calls": [
                        llm.ToolInput(
                            id=id, tool_name=name, tool_args=args or {}, external=True
                        )
                    ]
                }
            )
            message = "none"
            return deltas

        try:
            async for line in self._client.stream_turn(body):
                if line["type"] == "familiar":
                    if answering is None:
                        speakers(self.hass).record(conversation_id, line["id"])
                    else:
                        for delta in call(
                            f"familiar-{body['requestId']}-{line['id']}",
                            "talk_to_familiar",
                            {"familiar": line["name"]},
                        ):
                            yield delta
                        speakers(self.hass).hand_over(conversation_id, line["id"])
                    answering = line
                    continue
                if line["type"] == "ack":
                    first = not said_something
                    for delta in say(line["text"]):
                        yield delta
                    if answering and first:
                        for delta in call(
                            f"familiar-{body['requestId']}",
                            "talk_to_familiar",
                            {"familiar": answering["name"]},
                        ):
                            yield delta
                    continue
                if line["type"] == "say":
                    for delta in say(line["text"]):
                        yield delta
                    continue
                if line["type"] == "done":
                    done.update(line)
                    continue
                for delta in call(line["id"], line["name"]):
                    yield delta
        except FamiliarError as err:
            _LOGGER.warning("Familiar turn failed: %s", err)
            for delta in say(ERROR_SPEECH):
                yield delta
            return
        if not said_something:
            # Home Assistant needs some reply text to finish the turn.
            for delta in say(ERROR_SPEECH):
                yield delta
