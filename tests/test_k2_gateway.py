"""Test the K2 support through the library, with a simulated connector."""

import asyncio
from collections.abc import Generator
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from elro.k2.gateway import K2Gateway
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.elro_connects.const import (
    CONF_CONNECTOR_ID,
    CONF_HUB_TYPE,
    DOMAIN,
)

CONNECTOR_ID = "ST_deadbeef0000"
ENTITY_ID = "binary_sensor.elro_device_1"
SYNC_REQUEST = 54
NAME_REQUEST = 24
# Status of a smoke alarm: signal, battery, device state and device value
NORMAL = "0464AA00"
ALARM = "04645500"


class FakeConnector:
    """Answer the gateway with the frames a K2 sends."""

    def __init__(self) -> None:
        """Start with one smoke alarm."""
        self.gateway: K2Gateway
        # The records of a sync response: sub device 1, type 0013, all normal
        self.records = "0100134064AA00"
        # Frames to push before the answer to a command
        self.pushes: dict[int, list[dict[str, Any]]] = {}

    def push(self, sub_id: int, status: str) -> dict[str, Any]:
        """Return a status push of a smoke alarm."""
        return self._frame(19, data_str1=f"{sub_id:04X}0013", data_str2=status)

    def send(self, gateway: K2Gateway, message: str) -> None:
        """Handle a message of the gateway."""
        self.gateway = gateway
        request = json.loads(message)
        if request["action"] == "IOT_KEY?":
            self._receive(
                {"action": "NODE_ACK", "devID": CONNECTOR_ID, "msg": {"CMD_CODE": 0}}
            )
        if request["action"] != "APP_SEND":
            return
        command = request["msg"]["CMD_CODE"]
        for frame in self.pushes.pop(command, []):
            self._receive(frame)
        if command == SYNC_REQUEST:
            self._receive(self._frame(55, data_str1=self.records, data_str2=""))
        elif command == NAME_REQUEST:
            self._receive(self._frame(17, data_str2="NAME_OVER"))

    def receive(self, frame: dict[str, Any]) -> None:
        """Deliver a frame that the connector sends on its own."""
        self.gateway._on_message(frame, "1.1.1.1")

    def _receive(self, frame: dict[str, Any]) -> None:
        asyncio.get_running_loop().call_soon(self.receive, frame)

    def _frame(self, command: int, **data: str) -> dict[str, Any]:
        return {
            "action": "NODE_SEND",
            "devID": CONNECTOR_ID,
            "msg": {"CMD_CODE": command, **data},
        }


@pytest.fixture
def connector() -> Generator[FakeConnector]:
    """Simulate a K2 connector on the network."""
    fake = FakeConnector()
    with (
        patch("elro.k2.gateway.open_transport", AsyncMock(return_value=MagicMock())),
        patch.object(K2Gateway, "_send", autospec=True, side_effect=fake.send),
        # Do not wait for more records than the simulation sends
        patch("elro.k2.gateway._SYNC_RETRY_AFTER", 0.01),
        patch("elro.k2.gateway._SYNC_COLLECT_SECONDS", 0.02),
    ):
        yield fake


@pytest.fixture
async def entry(hass: HomeAssistant, connector: FakeConnector) -> MockConfigEntry:
    """Set up a K2 connector."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONNECTOR_ID,
        minor_version=2,
        data={
            CONF_HUB_TYPE: "k2",
            "host": "1.1.1.1",
            CONF_CONNECTOR_ID: CONNECTOR_ID,
            "port": 1025,
        },
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    return entry


@pytest.mark.parametrize(
    "command",
    [SYNC_REQUEST, NAME_REQUEST],
    ids=["before_the_sync_record", "after_the_sync_record"],
)
async def test_alarm_pushed_while_polling(
    hass: HomeAssistant,
    connector: FakeConnector,
    entry: MockConfigEntry,
    command: int,
) -> None:
    """Test an older poll result does not overwrite a pushed alarm."""
    connector.pushes[command] = [connector.push(1, ALARM)]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert not connector.pushes
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert entry.runtime_data.connector_data[1]["device_state"] == "ALARM"


async def test_device_joins_while_polling(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test a device that is pushed while polling is kept."""
    connector.pushes[NAME_REQUEST] = [connector.push(2, NORMAL)]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.elro_device_2").state == STATE_OFF
    assert 2 in entry.runtime_data.data


async def test_offline_push(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test a device the connector reports offline, until the next poll."""
    connector.receive(connector.push(1, "NULL"))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_test_button(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test the frame a K2 sends when the test button of a device is pressed."""
    connector.receive(
        {
            "action": "NODE_SEND",
            "devID": CONNECTOR_ID,
            "msg": {"deviceID": 1, "alarmMessage": "000CA100010013045317DF00C63A"},
        }
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.elro_device_1_device_state").state == "test_alarm"
    assert hass.states.get("siren.elro_device_1_test_alarm").state == STATE_ON
    # It is only a test
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.elro_device_1_device_state").state == "normal"
    assert hass.states.get("siren.elro_device_1_test_alarm").state == STATE_OFF
