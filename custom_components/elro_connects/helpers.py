"""Helper functions for Elro Connects."""

from collections.abc import Mapping

from elro.device import ATTR_DEVICE_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ELRO_CONNECTS_NEW_DEVICE
from .coordinator import DeviceData, ElroConnectsConfigEntry
from .entity import ElroConnectsEntity


@callback
def async_set_up_discovery_helper(
    hass: HomeAssistant,
    entity_class: type[ElroConnectsEntity],
    entry: ElroConnectsConfigEntry,
    descriptions: Mapping[str, tuple[EntityDescription, ...]],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Help to set up the entities of a platform for new devices.

    The descriptions are keyed by device type or by device attribute.
    If the device type matches, all descriptions for that type are added,
    otherwise the descriptions of each matching attribute are added.
    """
    current: set[tuple[int, str]] = set()

    @callback
    def _async_add_entities() -> None:
        coordinator = entry.runtime_data
        device_data: dict[int, DeviceData] = coordinator.connector_data
        if not device_data:
            return
        new_items: list[ElroConnectsEntity] = []
        for device_id, attributes in device_data.items():
            if ATTR_DEVICE_TYPE not in attributes:
                # Skip a data update if there is no device type attribute provided
                continue
            device_type = attributes[ATTR_DEVICE_TYPE]
            matching = descriptions.get(device_type) or tuple(
                description
                for attribute in attributes
                for description in descriptions.get(attribute, ())
            )
            for description in matching:
                # Ensure we only add entities once, attributes such as a
                # measurement can show up after the device
                if (device_id, description.key) in current:
                    continue
                current.add((device_id, description.key))
                new_items.append(entity_class(coordinator, device_id, description))

        async_add_entities(new_items)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            ELRO_CONNECTS_NEW_DEVICE.format(entry.entry_id),
            _async_add_entities,
        )
    )
    # Initial setup on first fetch
    _async_add_entities()
