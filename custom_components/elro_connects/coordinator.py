"""Elro Connects data update coordinator."""

import asyncio
from collections.abc import Awaitable, Callable
import copy
from datetime import timedelta
import logging
from typing import Any

from elro.device import ATTR_DEVICE_STATE, ATTR_NAME, STATE_OFFLINE, STATE_UNKNOWN
from elro.hub import ElroHub, HubError
from elro.k1.hub import K1Hub
from elro.k2.hub import K2Hub
from elro.utils import MAX_NAME_LENGTH
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CONNECTOR_ID,
    CONF_HUB_TYPE,
    DEFAULT_INTERVAL,
    DOMAIN,
    ELRO_CONNECTS_NEW_DEVICE,
    HUB_K1,
    HUB_K2,
)

_LOGGER = logging.getLogger(__name__)

MAX_RETRIES = 3

type ElroConnectsConfigEntry = ConfigEntry[ElroConnectsCoordinator]

# The attributes of a device as reported by the connector
type DeviceData = dict[str, Any]


class ElroConnectsCoordinator(DataUpdateCoordinator[dict[int, DeviceData]]):
    """Communicate with an Elro Connects hub and update the coordinator."""

    config_entry: ElroConnectsConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ElroConnectsConfigEntry) -> None:
        """Initialize the connector."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.data[CONF_CONNECTOR_ID],
            update_interval=timedelta(seconds=DEFAULT_INTERVAL),
        )
        self._connector_data: dict[int, DeviceData] = {}
        self._api_lock = asyncio.Lock()
        self._connector_id: str = entry.data[CONF_CONNECTOR_ID]
        self.hub_identifier = (DOMAIN, self._connector_id)
        # The device registry ID of the hub, set when the entry is set up
        self.hub_device_id: str = ""
        self.mac_address = format_mac(self._connector_id[3:])
        self._retry_count = 0
        self.hub_type: str = entry.data.get(CONF_HUB_TYPE, HUB_K1)
        self.hub: ElroHub
        if self.hub_type == HUB_K2:
            # The K2 protocol has a fixed port and no API key
            self.hub = K2Hub(entry.data[CONF_HOST], self._connector_id)
        else:
            self.hub = K1Hub(
                entry.data[CONF_HOST],
                self._connector_id,
                entry.data[CONF_PORT],
                entry.data.get(CONF_API_KEY),
            )
        self._connected = False
        self._stop_listening: Callable[[], None] | None = None
        # New K1 devices that had no name in the last poll
        self._unnamed_devices: set[int] = set()
        # The devices that reported a change since the last command was sent
        self.reported_devices: set[int] = set()

    async def _async_setup(self) -> None:
        """Connect to the hub, listen for changes and start polling."""
        try:
            await self.hub.connect()
        except HubError as err:
            raise self._update_failed(err) from err
        self._connected = True
        # Release the socket if the setup fails
        self.config_entry.async_on_unload(self.async_disconnect)
        self._stop_listening = self.hub.add_listener(self._async_handle_push)
        # Keep polling, also without entities, to find devices that are paired
        # later and to keep a session alive
        self.config_entry.async_on_unload(self.async_add_listener(lambda: None))

    def _update_failed(self, err: HubError) -> UpdateFailed:
        """Return the error for a failed update."""
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"error": str(err)},
        )

    def _add_default_name(self, device_id: int, data: DeviceData) -> None:
        """Name a K2 device that has no nickname in the app."""
        if self.hub_type == HUB_K2:
            data.setdefault(ATTR_NAME, f"Elro device {device_id}")

    def _hold_unnamed_devices(self, devices: dict[int, DeviceData]) -> None:
        """Leave out new K1 devices without a name, but only for one poll.

        A device that reports while the names are requested can miss its name. The
        next poll has the name, unless the device has none.
        """
        if self.hub_type != HUB_K1 or not self.data:
            return
        unnamed = {
            device_id
            for device_id, data in devices.items()
            if device_id not in self.data and ATTR_NAME not in data
        }
        for device_id in unnamed - self._unnamed_devices:
            del devices[device_id]
        self._unnamed_devices = unnamed

    def _keeps_state(self, known: DeviceData, data: DeviceData) -> bool:
        """Return if a report does not change the known state."""
        if data.get(ATTR_DEVICE_STATE) != STATE_UNKNOWN:
            return False
        # A K2 device that reports again is not offline anymore
        return not (
            self.hub_type == HUB_K2 and known.get(ATTR_DEVICE_STATE) == STATE_OFFLINE
        )

    @callback
    def _async_handle_push(self, device_id: int, data: DeviceData) -> None:
        """Process a change reported by the hub."""
        if self.data is None:
            # Not set until the first fetch, which the typing does not reflect
            return  # type: ignore[unreachable]
        new_device = device_id not in self.data
        if new_device and self.hub_type == HUB_K1 and ATTR_NAME not in data:
            # The K1 reports names only when polled, the next poll adds the device
            return
        self.reported_devices.add(device_id)
        known = self.data.get(device_id, {})
        if not new_device and self._keeps_state(known, data):
            # Keep the known state, but take the other values
            data = {k: v for k, v in data.items() if k != ATTR_DEVICE_STATE}
        device = {**known, **data}
        self._add_default_name(device_id, device)
        self._connector_data[device_id] = copy.deepcopy(device)
        # Do not use async_set_updated_data, it would postpone the polling
        # that keeps the session with the hub alive
        self.data = {**self.data, device_id: device}
        # The hub can be reached, also if the last poll failed
        self._retry_count = 0
        if not self.last_update_success:
            _LOGGER.info("Fetching %s data recovered", self.name)
            self.last_update_success = True
        self.last_exception = None
        self.async_update_listeners()
        if new_device or device.keys() - known.keys():
            self._async_signal_new_devices()

    @callback
    def _async_signal_new_devices(self) -> None:
        """Let the platforms add entities for new devices and attributes."""
        async_dispatcher_send(
            self.hass, ELRO_CONNECTS_NEW_DEVICE.format(self.config_entry.entry_id)
        )

    async def _async_update_data(self) -> dict[int, DeviceData]:
        """Update coordinator data via API."""
        new_entities = False
        known_devices = set(self.data or {})
        try:
            await self._async_fetch_connector_data()
        except HubError as err:
            raise self._update_failed(err) from err

        # get state from coordinator cash in case the current state is unknown,
        # copy it after the fetch to keep a device that joined in the meantime
        coordinator_update: dict[int, DeviceData] = copy.deepcopy(self.data or {})
        # A device that joined while polling is not in the poll result
        for device_id in coordinator_update.keys() - known_devices:
            self._connector_data.setdefault(
                device_id, copy.deepcopy(coordinator_update[device_id])
            )
        device_update = copy.deepcopy(self._connector_data)
        for device_id, device_data in device_update.items():
            if ATTR_DEVICE_STATE not in device_data:
                # No valid device state, do not update
                continue
            if device_id not in coordinator_update:
                # new device discovered
                new_entities = True
                coordinator_update[device_id] = device_data
                continue
            known = coordinator_update[device_id]
            if device_data.keys() - known.keys():
                new_entities = True
            state = device_data[ATTR_DEVICE_STATE]
            if self._keeps_state(known, device_data):
                # Keep the known state, but take the other values
                del device_data[ATTR_DEVICE_STATE]
            if state in (STATE_UNKNOWN, STATE_OFFLINE):
                # Such a report can have fewer values, keep the last ones
                coordinator_update[device_id] = {**known, **device_data}
            else:
                # full state update to coordinator device data
                coordinator_update[device_id] = device_data

        if new_entities:
            self._async_signal_new_devices()
        return coordinator_update

    async def async_device_updated(
        self, event: Event[dr.EventDeviceRegistryUpdatedData]
    ) -> None:
        """Propagate name changes though the connector."""
        if self.hub_type == HUB_K2:
            # Renaming was not tested on a K2 yet
            return
        if (
            event.data["action"] != "update"
            or "name_by_user" not in event.data["changes"]
        ):
            # Ignore "create" action and other changes
            return

        device_registry = dr.async_get(self.hass)
        if (device_entry := device_registry.async_get(event.data["device_id"])) is None:
            return
        device_unique_id: str = device_entry.identifiers.copy().pop()[1]
        if (
            self.hub_identifier in device_entry.identifiers
            or self.config_entry.entry_id not in device_entry.config_entries
        ):
            # Not a valid device name or not a related entry
            return
        device_id_str = device_unique_id[len(self.connector_id) + 1 :]
        device_id = int(device_id_str)
        if not self.connector_data or device_id not in self.connector_data:
            # the device is not in the connector data hence we cannot update it
            return

        if (name := device_entry.name_by_user) is None or name == device_entry.name:
            # The name was reset or not changed
            return
        # The connector stores the name in 15 bytes, an accented character takes 2
        while len(name.encode("gbk", "replace")) > MAX_NAME_LENGTH:
            name = name[:-1]
        await self.async_command(self.hub.set_name, device_id, name)

    async def _async_fetch_connector_data(self) -> None:
        """Fetch new update from the connector."""

        try:
            async with self._api_lock:
                new_data = await self.hub.get_devices()
                for device_id, data in new_data.items():
                    self._add_default_name(device_id, data)
                self._hold_unnamed_devices(new_data)
                self._retry_count = 0
                self._connector_data = new_data
        except HubError:
            self._retry_count += 1
            if not self._connector_data or self._retry_count >= MAX_RETRIES:
                raise

    async def async_command[*Ts](
        self, method: Callable[[*Ts], Awaitable[None]], *args: *Ts
    ) -> None:
        """Execute a synchronized command through the hub."""
        async with self._api_lock:
            self.reported_devices.clear()
            try:
                await method(*args)
            except HubError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_failed",
                    translation_placeholders={"error": str(err)},
                ) from err

    async def async_disconnect(self) -> None:
        """Disconnect from the connector, if that was not done yet."""
        async with self._api_lock:
            if not self._connected:
                return
            if self._stop_listening is not None:
                self._stop_listening()
                self._stop_listening = None
            await self.hub.disconnect()
            # Not before, to try again if the disconnect was cancelled
            self._connected = False

    @property
    def connector_data(self) -> dict[int, DeviceData]:
        """Return the synced state."""
        return self._connector_data

    @property
    def connector_id(self) -> str:
        """Return the connector ID."""
        return self._connector_id
