"""HTTP client for a Familiar daemon. All requests to the daemon go through here."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp

# The longest a spoken turn waits for its Familiar. Pipelines run from the API
# give up at 300 s; stopping just before still speaks an error. Satellites'
# pipelines have no limit of their own.
TURN_TIMEOUT = aiohttp.ClientTimeout(total=290)
LIST_TIMEOUT = aiohttp.ClientTimeout(total=10)
SPEECH_TIMEOUT = aiohttp.ClientTimeout(total=60)
# How often a held connection is checked, in seconds.
HEARTBEAT = 30

_LOGGER = logging.getLogger(__name__)


class FamiliarError(Exception):
    """The daemon could not be reached or answered with an error."""


class VoiceRooms:
    """An open connection about the rooms that can listen."""

    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        """Wrap an open WebSocket."""
        self._socket = socket

    async def send(self, message: dict[str, Any]) -> None:
        """Send one message, if it's still open."""
        try:
            await self._socket.send_json(message)
        except (aiohttp.ClientError, ConnectionError) as err:
            _LOGGER.debug("Voice rooms message not sent: %s", err)

    async def messages(self) -> AsyncIterator[dict[str, Any]]:
        """Yield each `listen`, with its `id` and `room`, until it closes."""
        async for frame in self._socket:
            if frame.type is not aiohttp.WSMsgType.TEXT:
                continue
            message = json.loads(frame.data)
            if (
                message.get("type") == "listen"
                and message.get("id")
                and message.get("room")
            ):
                yield message


class FamiliarClient:
    """Talk to one Familiar daemon at a base URL."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        """Store the session and base URL."""
        self._session = session
        self._base_url = base_url.rstrip("/")

    @asynccontextmanager
    async def _request(
        self, method: str, path: str, timeout: aiohttp.ClientTimeout, **kwargs: Any
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Send a request and raise FamiliarError on a non-2xx status.

        No auth yet: the daemon trusts callers by network. Add headers here later.
        """
        async with self._session.request(
            method, f"{self._base_url}{path}", timeout=timeout, **kwargs
        ) as resp:
            if not 200 <= resp.status < 300:
                try:
                    message = (await resp.json(content_type=None))["error"]
                except (ValueError, KeyError, TypeError, aiohttp.ClientError):
                    message = f"HTTP {resp.status}"
                raise FamiliarError(message)
            yield resp

    async def list_familiars(self) -> list[dict[str, Any]]:
        """Return the daemon's Familiars, each with at least `id` and `name`."""
        try:
            async with self._request("GET", "/api/familiars", LIST_TIMEOUT) as resp:
                familiars = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise FamiliarError(str(err) or type(err).__name__) from err
        if not isinstance(familiars, list):
            raise FamiliarError("Unexpected response from /api/familiars")
        return familiars

    @asynccontextmanager
    async def voice_rooms(self) -> AsyncIterator[VoiceRooms]:
        """Hold a connection that says which rooms can listen."""
        try:
            async with self._session.ws_connect(
                f"{self._base_url}/api/voice/rooms", heartbeat=HEARTBEAT
            ) as socket:
                yield VoiceRooms(socket)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise FamiliarError(str(err) or type(err).__name__) from err

    async def stream_turn(self, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """Post one voice turn and yield each `familiar`, `ack`, `say`, `tool` and `done` line.

        The `familiar` line comes first, with the `id` and `name` of the Familiar
        answering: the one the words name, or else the one in `body`. Its `ack`
        follows, the `text` of an acknowledgment to say while it thinks. A `say`
        line has the `text` to speak; a `tool` line the `id` and `name` of a tool
        the Familiar calls after what it has said so far. `done` comes last, with
        `chat` true if the person is in a chat, to listen for more after the reply.
        """
        try:
            async with self._request(
                "POST", "/api/voice/turns", TURN_TIMEOUT, json=body
            ) as resp:
                async for raw in resp.content:
                    if not (line := raw.strip()):
                        continue
                    event = json.loads(line)
                    kind = event.get("type")
                    if (
                        (kind in ("ack", "say") and event.get("text"))
                        or (kind == "tool" and event.get("id") and event.get("name"))
                        or (
                            kind == "familiar"
                            and isinstance(event.get("id"), int)
                            and event.get("name")
                        )
                    ):
                        yield event
                    elif kind == "done":
                        yield event
                        return
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise FamiliarError(str(err) or type(err).__name__) from err
        raise FamiliarError("Reply ended without a done line")

    async def speak(
        self, text: str, familiar: int, audio_format: str = "mp3"
    ) -> AsyncIterator[bytes]:
        """Yield audio of `familiar` saying `text`, in its voice, as it is made.

        `audio_format` is "mp3", or "pcm" for raw samples: 24 kHz, signed 16-bit
        little-endian, mono.
        """
        try:
            async with self._request(
                "POST",
                "/api/voice/speech",
                SPEECH_TIMEOUT,
                json={"text": text, "familiar": familiar, "format": audio_format},
            ) as resp:
                async for chunk in resp.content.iter_chunked(4096):
                    yield chunk
        except (aiohttp.ClientError, TimeoutError) as err:
            raise FamiliarError(str(err) or type(err).__name__) from err


WEBHOOK_TIMEOUT = aiohttp.ClientTimeout(total=10)


class FamiliarUnreachable(FamiliarError):
    """Delivery is uncertain, so catch up before sending more events."""


class WebhookGone(FamiliarError):
    """The user needs to replace the webhook URL."""


class WebhookClient:
    """Send CloudEvents without exposing the secret URL in errors."""

    def __init__(self, session: aiohttp.ClientSession, url: str) -> None:
        """Keep one destination for the lifetime of this client."""
        self._session = session
        self._url = url

    async def _status(self, method: str, message: dict[str, Any] | None) -> int:
        """Ignore response bodies and never follow a redirect with home data."""
        try:
            async with self._session.request(
                method,
                self._url,
                json=message,
                headers={"Content-Type": "application/cloudevents+json"},
                timeout=WEBHOOK_TIMEOUT,
                allow_redirects=False,
            ) as response:
                return response.status
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("Webhook request failed (%s)", type(err).__name__)
            raise FamiliarUnreachable("Could not reach Familiar") from None

    async def check_address(self) -> None:
        """An empty PUT fails parsing before Familiar can store a value."""
        if await self._status("PUT", None) != 400:
            raise FamiliarUnreachable("Unexpected response from Familiar")

    async def send(self, method: str, message: dict[str, Any]) -> None:
        """Drop refused messages and distinguish a missing webhook from downtime."""
        status = await self._status(method, message)
        if status == 204:
            return
        if status == 404:
            raise WebhookGone("Webhook no longer exists")
        if status in (400, 413, 422):
            _LOGGER.warning("Familiar refused an entity update (HTTP %s)", status)
            return
        raise FamiliarUnreachable("Unexpected response from Familiar")
