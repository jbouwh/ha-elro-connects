"""Config flow for Elro Connects integration."""

import logging
from typing import Any

from elro.auth import ElroConnectsConnector, ElroConnectsSession
from elro.hub import HubError
from elro.k1.api import K1
from elro.k2.hub import K2Hub
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .const import (
    CONF_CONNECTOR_ID,
    CONF_HUB_TYPE,
    DEFAULT_PORT,
    DOMAIN,
    HUB_K1,
    HUB_K2,
    HUB_MODELS,
)

_LOGGER = logging.getLogger(__name__)

# Hide the secrets in the forms
SECRET_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

HUB_OPTIONS = [
    SelectOptionDict(value=HUB_K1, label=HUB_MODELS[HUB_K1]),
    SelectOptionDict(value=HUB_K2, label=f"{HUB_MODELS[HUB_K2]}, experimental"),
]

ELRO_CONNECTS_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            CONF_HUB_TYPE, description={"suggested_value": HUB_K1}
        ): SelectSelector(SelectSelectorConfig(options=HUB_OPTIONS)),
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
        probatio.Optional(CONF_USERNAME): str,
        probatio.Optional(CONF_PASSWORD): SECRET_SELECTOR,
        probatio.Optional(CONF_CONNECTOR_ID): str,
        probatio.Optional(CONF_API_KEY): SECRET_SELECTOR,
    }
)

# The connector cannot be changed when reconfiguring
READ_ONLY_FIELDS = {
    CONF_HUB_TYPE: SelectSelector(
        SelectSelectorConfig(options=HUB_OPTIONS, read_only=True)
    ),
    CONF_CONNECTOR_ID: TextSelector(TextSelectorConfig(read_only=True)),
}
RECONFIGURE_SCHEMA = probatio.Schema(
    {
        key: READ_ONLY_FIELDS.get(str(key), validator)
        for key, validator in ELRO_CONNECTS_DATA_SCHEMA.schema.items()
    }
)

TITLES = {HUB_K1: "Elro Connects K1 Connector", HUB_K2: "Elro Connects K2 Connector"}


class K1ConnectionTest:
    """Elro Connects K1 connection test."""

    def __init__(self, host: str) -> None:
        """Initialize."""
        self.host = host

    async def async_try_connection(
        self, connector_id: str, port: int, api_key: str | None = None
    ) -> bool:
        """Test if we can authenticate with the host."""
        connector = K1(self.host, connector_id, port, api_key)
        try:
            await connector.async_connect()
        except K1.K1ConnectionError:
            return False
        finally:
            await connector.async_disconnect()
        return True


async def async_validate_k2_input(data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect to a K2 connector."""
    hub = K2Hub(data[CONF_HOST], data[CONF_CONNECTOR_ID])
    try:
        await hub.connect()
    except HubError as err:
        raise CannotConnect from err
    finally:
        # Also when the test is cancelled, or the port stays open
        await hub.disconnect()
    # The local K2 protocol does not use the account or an API key
    unused = (CONF_USERNAME, CONF_PASSWORD, CONF_API_KEY)
    return {key: value for key, value in data.items() if key not in unused}


async def async_validate_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> dict[str, Any]:
    """Validate the user input allows us to connect."""
    if data.get(CONF_HUB_TYPE) == HUB_K2:
        return await async_validate_k2_input(data)

    connectors: list[ElroConnectsConnector] = []
    info = {}
    info.update(data)

    # get cloud info if username and password are given
    if info.get(CONF_USERNAME) and info.get(CONF_PASSWORD):
        try:
            session = ElroConnectsSession(async_get_clientsession(hass))
            await session.async_login(info[CONF_USERNAME], info[CONF_PASSWORD])
            connectors = await session.async_get_connectors()
        except Exception as exp:  # pylint: disable=broad-except
            raise CannotConnect from exp

    # Add api key from cloud and perform connection test
    while connectors:
        connector = connectors.pop(0)
        if CONF_CONNECTOR_ID in info:
            # Match connector ID to find the key
            if info[CONF_CONNECTOR_ID] == connector["dev_id"]:
                info[CONF_API_KEY] = connector["ctrl_key"]
        else:
            # Use first connector found
            info[CONF_API_KEY] = connector["ctrl_key"]
            info[CONF_CONNECTOR_ID] = connector["dev_id"]
            continue

    hub = K1ConnectionTest(data["host"])
    if CONF_CONNECTOR_ID not in info or not await hub.async_try_connection(
        info[CONF_CONNECTOR_ID], data[CONF_PORT], info.get(CONF_API_KEY)
    ):
        raise CannotConnect

    return info


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Elro Connects."""

    VERSION = 1
    MINOR_VERSION = 2

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=ELRO_CONNECTS_DATA_SCHEMA
            )

        errors = {}

        if user_input.get(CONF_HUB_TYPE) == HUB_K2:
            if not user_input.get(CONF_CONNECTOR_ID):
                # Only the K1 can get the connector ID with the account
                return self._show_user_form(
                    user_input, {CONF_CONNECTOR_ID: "connector_id_required"}
                )
            # A connection test would take over the messages of a configured
            # connector with the same ID, so abort before testing
            await self.async_set_unique_id(user_input[CONF_CONNECTOR_ID])
            self._abort_if_unique_id_configured()

        try:
            info = await async_validate_input(self.hass, user_input)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        else:
            await self.async_set_unique_id(info[CONF_CONNECTOR_ID])
            self._abort_if_unique_id_configured()
            title = TITLES[info.get(CONF_HUB_TYPE, HUB_K1)]
            return self.async_create_entry(title=title, data=info)

        return self._show_user_form(user_input, errors)

    @callback
    def _show_user_form(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> ConfigFlowResult:
        """Show the form again, with the entered values."""
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                ELRO_CONNECTS_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the connector."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            user_input = {
                **user_input,
                CONF_CONNECTOR_ID: entry.data[CONF_CONNECTOR_ID],
            }
            hub_type = entry.data.get(CONF_HUB_TYPE, HUB_K1)
            if hub_type == HUB_K2:
                user_input[CONF_HUB_TYPE] = HUB_K2
                # A K2 connector accepts one listener, so stop it while testing.
                # This also cancels a pending setup retry. Let a running setup or
                # reload finish first, the entry cannot be unloaded while busy.
                async with entry.setup_lock:
                    pass
                if not entry.state.recoverable or not (
                    await self.hass.config_entries.async_unload(entry.entry_id)
                ):
                    return self.async_abort(reason="unload_failed")
            else:
                user_input.pop(CONF_HUB_TYPE, None)
            info = None
            try:
                info = await async_validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            finally:
                # Restore the connector that was stopped for the test, also when
                # the test is cancelled
                if info is None and hub_type == HUB_K2:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
            if info is not None:
                return self.async_update_reload_and_abort(entry, data=info)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA,
                {CONF_HUB_TYPE: HUB_K1, **(user_input or entry.data)},
            ),
            errors=errors,
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""
