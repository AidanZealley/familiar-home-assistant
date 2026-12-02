"""Config flow: point at a Familiar daemon, then pick one Familiar."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from .api import FamiliarClient, FamiliarError
from .const import CONF_BASE_URL, CONF_FAMILIAR_ID, DOMAIN


class FamiliarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create one config entry per Familiar."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with no daemon chosen."""
        self._base_url = ""
        self._familiars: dict[str, str] = {}  # id (as text) -> name

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the daemon's base URL and check it answers."""
        errors: dict[str, str] = {}
        if user_input is not None:
            base_url = user_input[CONF_BASE_URL].strip().rstrip("/")
            client = FamiliarClient(async_get_clientsession(self.hass), base_url)
            try:
                familiars = await client.list_familiars()
            except FamiliarError:
                errors["base"] = "cannot_connect"
            else:
                if not familiars:
                    return self.async_abort(reason="no_familiars")
                self._base_url = base_url
                self._familiars = {str(f["id"]): f["name"] for f in familiars}
                return await self.async_step_familiar()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_BASE_URL): str}),
            errors=errors,
        )

    async def async_step_familiar(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a Familiar by name."""
        if user_input is not None:
            familiar_id = user_input[CONF_FAMILIAR_ID]
            await self.async_set_unique_id(f"{self._base_url}#{familiar_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=self._familiars[familiar_id],
                data={
                    CONF_BASE_URL: self._base_url,
                    CONF_FAMILIAR_ID: int(familiar_id),
                },
            )

        options = [
            SelectOptionDict(value=familiar_id, label=name)
            for familiar_id, name in self._familiars.items()
        ]
        return self.async_show_form(
            step_id="familiar",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_FAMILIAR_ID): SelectSelector(
                        SelectSelectorConfig(options=options)
                    )
                }
            ),
        )
