"""The Elro Connects switch platform."""

import logging
from typing import Any

from elro.device import ATTR_DEVICE_VALUE, DEVICE_VALUE_OFF, DEVICE_VALUE_ON, SOCKET
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.components.switch.const import SwitchDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import HUB_K2
from .coordinator import ElroConnectsConfigEntry
from .entity import ElroConnectsEntity
from .helpers import async_set_up_discovery_helper

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

SWITCH_DEVICE_TYPES = {
    SOCKET: (
        SwitchEntityDescription(
            key=SOCKET,
            translation_key="socket",
            device_class=SwitchDeviceClass.OUTLET,
        ),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ElroConnectsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switch platform."""
    # Switching a socket was not tested on a K2 yet
    if config_entry.runtime_data.hub_type == HUB_K2:
        return
    async_set_up_discovery_helper(
        hass,
        ElroConnectsSwitch,
        config_entry,
        SWITCH_DEVICE_TYPES,
        async_add_entities,
    )


class ElroConnectsSwitch(ElroConnectsEntity, SwitchEntity):
    """Elro Connects socket entity."""

    @property
    def is_on(self) -> bool | None:
        """Return true if the socket is on or none if the value is unknown."""
        if self.data[ATTR_DEVICE_VALUE] not in (DEVICE_VALUE_OFF, DEVICE_VALUE_ON):
            return None
        return bool(self.data[ATTR_DEVICE_VALUE] == DEVICE_VALUE_ON)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn switch on."""
        _LOGGER.debug("Sending turn_on request for entity %s", self.entity_id)
        await self.coordinator.async_command(
            self.coordinator.hub.set_socket, self._device_id, True
        )

        self.data[ATTR_DEVICE_VALUE] = DEVICE_VALUE_ON
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn switch off."""
        _LOGGER.debug("Sending turn_off request for entity %s", self.entity_id)
        await self.coordinator.async_command(
            self.coordinator.hub.set_socket, self._device_id, False
        )

        self.data[ATTR_DEVICE_VALUE] = DEVICE_VALUE_OFF
        self.async_write_ha_state()
