"""Constants for the Familiar integration."""

from homeassistant.config_entries import ConfigEntry

DOMAIN = "familiar"

CONF_BASE_URL = "base_url"
CONF_FAMILIAR_ID = "familiar_id"
CONF_WEBHOOK_URL = "webhook_url"
CONF_ENTITIES = "entities"


def is_voice(entry: ConfigEntry) -> bool:
    """Recognise existing voice entries without a migration."""
    return CONF_FAMILIAR_ID in entry.data
