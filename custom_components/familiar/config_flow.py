"""Configure voice or send selected entity changes to a webhook."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import CoreState, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from yarl import URL

from .api import (
    FamiliarClient,
    FamiliarError,
    FamiliarUnreachable,
    WebhookClient,
    WebhookGone,
)
from .const import (
    CONF_BASE_URL,
    CONF_ENTITIES,
    CONF_FAMILIAR_ID,
    CONF_WEBHOOK_URL,
    DOMAIN,
    is_voice,
)
from .updates import message


class FamiliarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Keep voice and webhook entries independent."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with no daemon chosen."""
        self._base_url = ""
        self._familiars: dict[str, str] = {}  # id (as text) -> name

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the two independent services."""
        return self.async_show_menu(step_id="user", menu_options=["voice", "updates"])

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Only updates entries have editable settings."""
        return not is_voice(config_entry)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> UpdatesOptionsFlow:
        """Reload after a change so newly chosen entities get current values."""
        return UpdatesOptionsFlow()

    async def async_step_updates(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a separate entry for this webhook."""
        return await updates_form(self, user_input)

    async def async_step_voice(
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
            step_id="voice",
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


class UpdatesOptionsFlow(OptionsFlowWithReload):
    """Edit the webhook and selection together."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use the saved address to avoid writing over the running worker."""
        return await updates_form(self, user_input)


UPDATES_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_WEBHOOK_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        vol.Required(CONF_ENTITIES): EntitySelector(
            EntitySelectorConfig(multiple=True)
        ),
    }
)


def token(url: str) -> str | None:
    """Identify a webhook across LAN and tailnet addresses."""
    try:
        parsed = URL(url)
        if (
            parsed.scheme in ("http", "https")
            and parsed.host
            and "/api/webhooks/" in parsed.path
        ):
            return parsed.name or None
    except ValueError:
        pass
    return None


async def updates_form(
    flow: FamiliarConfigFlow | UpdatesOptionsFlow,
    user_input: dict[str, Any] | None,
) -> ConfigFlowResult:
    """Validate both forms without sending values to an active webhook."""
    errors: dict[str, str] = {}
    entry = flow.config_entry if isinstance(flow, UpdatesOptionsFlow) else None
    saved = entry.options if entry else {}
    if user_input is not None:
        url = user_input[CONF_WEBHOOK_URL].strip()
        entities = user_input[CONF_ENTITIES]
        target = token(url)
        if not target:
            errors[CONF_WEBHOOK_URL] = "invalid_url"
        elif not 1 <= len(entities) <= 500:
            errors[CONF_ENTITIES] = "entity_count"
        elif any(
            other is not entry
            and token(other.options.get(CONF_WEBHOOK_URL, "")) == target
            for other in flow.hass.config_entries.async_entries(DOMAIN)
        ):
            return flow.async_abort(reason="already_configured")
        elif url != saved.get(CONF_WEBHOOK_URL):
            client = WebhookClient(async_get_clientsession(flow.hass), url)
            try:
                if flow.hass.state is not CoreState.running:
                    errors["base"] = "cannot_connect"
                elif target == token(saved.get(CONF_WEBHOOK_URL, "")):
                    await client.check_address()
                else:
                    first = entities[0]
                    await client.send(
                        "PUT", message(flow.hass, first, flow.hass.states.get(first))
                    )
            except WebhookGone:
                errors[CONF_WEBHOOK_URL] = "webhook_not_found"
            except FamiliarUnreachable:
                errors["base"] = "cannot_connect"

        if not errors:
            options = {CONF_WEBHOOK_URL: url, CONF_ENTITIES: entities}
            if isinstance(flow, UpdatesOptionsFlow):
                return flow.async_create_entry(title="", data=options)
            return flow.async_create_entry(
                title="Updates to Familiar", data={}, options=options
            )

    return flow.async_show_form(
        step_id="init" if entry else "updates",
        data_schema=flow.add_suggested_values_to_schema(
            UPDATES_SCHEMA, user_input or saved
        ),
        errors=errors,
    )
