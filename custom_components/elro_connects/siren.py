"""The Elro Connects siren platform."""

import logging
from typing import Any

from elro.device import (
    ALARM_CO,
    ALARM_FIRE,
    ALARM_HEAT,
    ALARM_SMOKE,
    ALARM_WATER,
    ATTR_DEVICE_STATE,
    STATE_SILENCE,
    STATE_TEST_ALARM,
    STATES_ON,
)
from homeassistant.components.siren import SirenEntity, SirenEntityDescription
from homeassistant.components.siren.const import SirenEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import ElroConnectsConfigEntry
from .entity import ElroConnectsEntity
from .helpers import async_set_up_discovery_helper

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

SIREN_DEVICE_TYPES = {
    ALARM_CO: (
        SirenEntityDescription(
            key=ALARM_CO,
            translation_key="alarm_co",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    ALARM_FIRE: (
        SirenEntityDescription(
            key=ALARM_FIRE,
            translation_key="alarm_fire",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    ALARM_HEAT: (
        SirenEntityDescription(
            key=ALARM_HEAT,
            translation_key="alarm_heat",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    ALARM_SMOKE: (
        SirenEntityDescription(
            key=ALARM_SMOKE,
            translation_key="alarm_smoke",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    ALARM_WATER: (
        SirenEntityDescription(
            key=ALARM_WATER,
            translation_key="alarm_water",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ElroConnectsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    async_set_up_discovery_helper(
        hass,
        ElroConnectsSiren,
        config_entry,
        SIREN_DEVICE_TYPES,
        async_add_entities,
    )


class ElroConnectsSiren(ElroConnectsEntity, SirenEntity):
    """Elro Connects Fire Alarm Entity."""

    _attr_supported_features = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF

    @property
    def is_on(self) -> bool:
        """Return true if the alarm is active."""
        return self.data[ATTR_DEVICE_STATE] in STATES_ON

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send a test alarm request."""
        _LOGGER.debug("Sending test alarm request for entity %s", self.entity_id)
        await self.coordinator.async_command(
            self.coordinator.hub.test_alarm, self._device_id
        )

        self.data[ATTR_DEVICE_STATE] = STATE_TEST_ALARM
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send a silence alarm request."""
        _LOGGER.debug("Sending silence alarm request for entity %s", self.entity_id)
        await self.coordinator.async_command(
            self.coordinator.hub.silence_alarm, self._device_id
        )

        self.data[ATTR_DEVICE_STATE] = STATE_SILENCE
        self.async_write_ha_state()
