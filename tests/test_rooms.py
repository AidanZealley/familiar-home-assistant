"""Through a real connection to a stand-in for Familiar, with pretend satellites."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.familiar import rooms
from custom_components.familiar.const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN


class Familiar:
    """The daemon's end of each connection, as it's opened."""

    def __init__(self) -> None:
        self.connections: asyncio.Queue[web.WebSocketResponse] = asyncio.Queue()

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.connections.put_nowait(socket)
        await asyncio.Future()
        return socket


async def soon(awaitable):
    """Fail rather than hang."""
    return await asyncio.wait_for(awaitable, 5)


@pytest.fixture
async def daemon(hass: HomeAssistant, socket_enabled, monkeypatch):
    """Familiar, with the integration connecting to it once loaded by `load`."""
    monkeypatch.setattr(rooms, "FIRST_RETRY", 0.01)
    familiar = Familiar()
    app = web.Application()
    app.router.add_get("/api/voice/rooms", familiar.handle)
    server = TestServer(app)
    await server.start_server()
    familiar.entry = MockConfigEntry(
        domain=DOMAIN,
        title="Wren",
        data={CONF_BASE_URL: str(server.make_url("")), CONF_FAMILIAR_ID: 3},
    )
    familiar.entry.add_to_hass(hass)
    yield familiar
    await hass.config_entries.async_unload(familiar.entry.entry_id)
    await server.close()


def add_satellite(
    hass: HomeAssistant, entry: MockConfigEntry, name: str, area: str, features: int = 3
) -> str:
    """Add an idle satellite whose device is in `area`."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", name)}
    )
    dr.async_get(hass).async_update_device(
        device.id, area_id=ar.async_get(hass).async_get_or_create(area).id
    )
    entity_id = (
        er.async_get(hass)
        .async_get_or_create(
            "assist_satellite",
            "test",
            name,
            suggested_object_id=name,
            device_id=device.id,
        )
        .entity_id
    )
    hass.states.async_set(entity_id, "idle", {"supported_features": features})
    return entity_id


async def connect(hass: HomeAssistant, familiar: Familiar) -> web.WebSocketResponse:
    """Load the integration and take its connection."""
    assert await hass.config_entries.async_setup(familiar.entry.entry_id)
    return await soon(familiar.connections.get())


def on_start(hass: HomeAssistant, action) -> list[dict]:
    """Do `action` with the satellite's ID when one is started, noting each call."""
    calls: list[dict] = []

    async def start(call: ServiceCall) -> None:
        calls.append(dict(call.data))
        await action(call.data["entity_id"])

    hass.services.async_register("assist_satellite", "start_conversation", start)
    return calls


async def test_rooms_follow_the_satellites(hass: HomeAssistant, daemon) -> None:
    """Only areas with a satellite that can start are sent, again on each change
    and on each new connection."""
    echo = add_satellite(hass, daemon.entry, "echo", "Kitchen")
    add_satellite(hass, daemon.entry, "speaker", "Office", features=1)
    socket = await connect(hass, daemon)
    assert await soon(socket.receive_json()) == {"type": "rooms", "rooms": ["Kitchen"]}

    # Being used changes nothing.
    hass.states.async_set(echo, "listening", {"supported_features": 3})
    add_satellite(hass, daemon.entry, "dot", "Bedroom")
    assert await soon(socket.receive_json()) == {
        "type": "rooms",
        "rooms": ["Bedroom", "Kitchen"],
    }
    kitchen = ar.async_get(hass).async_get_area_by_name("Kitchen")
    ar.async_get(hass).async_update(kitchen.id, name="Galley")
    assert await soon(socket.receive_json()) == {
        "type": "rooms",
        "rooms": ["Bedroom", "Galley"],
    }
    hass.states.async_set(echo, "unavailable")
    assert await soon(socket.receive_json()) == {"type": "rooms", "rooms": ["Bedroom"]}

    await socket.close()
    again = await soon(daemon.connections.get())
    assert await soon(again.receive_json()) == {"type": "rooms", "rooms": ["Bedroom"]}


async def test_starts_an_idle_satellite(hass: HomeAssistant, daemon) -> None:
    """The room's idle satellite chimes, and is reported once it listens."""
    busy = add_satellite(hass, daemon.entry, "busy", "Kitchen")
    hass.states.async_set(busy, "responding", {"supported_features": 3})
    echo = add_satellite(hass, daemon.entry, "echo", "Kitchen")

    async def hear(entity_id: str) -> None:
        hass.states.async_set(entity_id, "listening", {"supported_features": 3})

    calls = on_start(hass, hear)
    socket = await connect(hass, daemon)
    await soon(socket.receive_json())
    await socket.send_json({"type": "listen", "id": "a", "room": "Kitchen"})
    assert await soon(socket.receive_json()) == {"type": "listening", "id": "a"}
    assert calls == [
        {"entity_id": echo, "start_media_id": rooms.CHIME, "preannounce": False}
    ]

    # Now both are in use.
    await socket.send_json({"type": "listen", "id": "b", "room": "Kitchen"})
    assert await soon(socket.receive_json()) == {
        "type": "failed",
        "id": "b",
        "reason": "busy",
    }
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("room", "error", "reason"),
    [
        ("Garage", None, "unavailable"),
        ("Kitchen", HomeAssistantError("No"), "unavailable"),
        ("Kitchen", KeyError("a bug in the satellite's own code"), "unavailable"),
        # Its microphone is off: it chimes and goes back to idle.
        ("Kitchen", None, "no-response"),
    ],
)
async def test_says_why_it_is_not_listening(
    hass: HomeAssistant, daemon, monkeypatch, room, error, reason
) -> None:
    """Every request is answered."""
    monkeypatch.setattr(rooms, "LISTEN_TIMEOUT", 0.05)
    add_satellite(hass, daemon.entry, "echo", "Kitchen")

    async def fail(entity_id: str) -> None:
        if error:
            raise error

    on_start(hass, fail)
    socket = await connect(hass, daemon)
    await soon(socket.receive_json())
    await socket.send_json({"type": "listen", "id": "a", "room": room})
    assert await soon(socket.receive_json()) == {
        "type": "failed",
        "id": "a",
        "reason": reason,
    }


async def test_a_satellite_that_changes_device_changes_room(
    hass: HomeAssistant, daemon
) -> None:
    """Its room is its device's, whichever that now is."""
    echo = add_satellite(hass, daemon.entry, "echo", "Kitchen")
    add_satellite(hass, daemon.entry, "speaker", "Office", features=1)
    socket = await connect(hass, daemon)
    await soon(socket.receive_json())
    office = dr.async_get(hass).async_get_device(identifiers={("test", "speaker")})
    er.async_get(hass).async_update_entity(echo, device_id=office.id)
    assert await soon(socket.receive_json()) == {"type": "rooms", "rooms": ["Office"]}


async def test_leaves_out_rooms_familiar_would_refuse(
    hass: HomeAssistant, daemon, monkeypatch, caplog
) -> None:
    """One bad name, or too many, doesn't cost the others."""
    monkeypatch.setattr(rooms, "MOST_ROOMS", 2)
    longest = "a" * 100
    for index, area in enumerate(["Zoo", "Kitchen", longest, "🍳" * 51]):
        add_satellite(hass, daemon.entry, f"echo{index}", area)
    socket = await connect(hass, daemon)
    assert await soon(socket.receive_json()) == {
        "type": "rooms",
        "rooms": ["Kitchen", "Zoo"],
    }
    assert longest in caplog.text
    assert "🍳" in caplog.text


async def test_connects_again_whatever_goes_wrong(
    hass: HomeAssistant, daemon, monkeypatch
) -> None:
    """Messages it doesn't know are passed over, and an unexpected error only
    costs that connection."""
    add_satellite(hass, daemon.entry, "echo", "Kitchen")
    socket = await connect(hass, daemon)
    await soon(socket.receive_json())
    for message in (None, [], {"type": "listen", "id": 1, "room": "Kitchen"}):
        await socket.send_json(message)
    await socket.send_json({"type": "listen", "id": "a", "room": "Garage"})
    assert (await soon(socket.receive_json()))["id"] == "a"

    real, broken = rooms.serve, [True]

    async def serve(*args) -> None:
        if broken:
            broken.pop()
            raise AttributeError("unexpected")
        await real(*args)

    monkeypatch.setattr(rooms, "serve", serve)
    await socket.close()
    dropped = await soon(daemon.connections.get())
    # Closing waits for this end to hear of it, as Familiar's does.
    await soon(dropped.receive())
    again = await soon(daemon.connections.get())
    assert (await soon(again.receive_json()))["rooms"] == ["Kitchen"]
