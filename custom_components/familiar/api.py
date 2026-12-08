"""HTTP client for a Familiar daemon. All requests to the daemon go through here."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from typing import Any

import aiohttp

# The longest a spoken turn waits for its Familiar. Pipelines run from the API
# give up at 300 s; stopping just before still speaks an error. Satellites'
# pipelines have no limit of their own.
TURN_TIMEOUT = aiohttp.ClientTimeout(total=290)
LIST_TIMEOUT = aiohttp.ClientTimeout(total=10)
SPEECH_TIMEOUT = aiohttp.ClientTimeout(total=60)


class FamiliarError(Exception):
    """The daemon could not be reached or answered with an error."""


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

    async def stream_turn(self, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """Post one voice turn and yield each `familiar`, `ack`, `say` and `tool` line.

        The `familiar` line comes first, with the `id` and `name` of the Familiar
        answering: the one the words name, or else the one in `body`. Its `ack`
        follows, the `text` of an acknowledgment to say while it thinks. A `say`
        line has the `text` to speak; a `tool` line the `id` and `name` of a tool
        the Familiar calls after what it has said so far.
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
