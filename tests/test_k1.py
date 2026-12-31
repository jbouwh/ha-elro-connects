"""Test the changes that a K1 reports by itself."""

from collections.abc import Generator
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from elro.k1.api import K1
from elro.k1.command import GET_ALL_EQUIPMENT_STATUS, GET_DEVICE_NAMES
from elro.utils import get_device_states
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry

# The last 4 characters are a CRC, which the library does not check
TEST_ALARM = "000BAD00010013042317B10000"
# A K1 sent a water alarm without a device value
WATER_ALARM = "000AAD00070012042F55475C"


def _status(device_id: int, device_type: str, status: str) -> dict[str, Any]:
    """Return the data of a status frame."""
    return {
        "cmdId": 19,
        "device_ID": device_id,
        "device_name": device_type,
        "device_status": status,
    }


class FakeConnector:
    """Answer the requests for the devices, and send frames without a request."""

    def __init__(self) -> None:
        """Start with a fire alarm and a water alarm."""
        self.api: K1
        self.statuses = [_status(1, "0013", "0423AAFF"), _status(7, "0012", "0438AAFF")]
        self.names = {1: "Attic", 7: "Cellar"}
        # A frame to send before the answer to a command
        self.report: dict[str, Any] = {}

    async def process(
        self, api: K1, command: dict[str, Any], **_: Any
    ) -> dict[int, dict[str, Any]]:
        """Handle a command of the library."""
        self.api = api
        if command == GET_DEVICE_NAMES:
            return {key: {"name": name} for key, name in self.names.items()}
        if command != GET_ALL_EQUIPMENT_STATUS:
            if self.report:
                self.send(**self.report)
            return {}
        assert api.status_request_callback
        api.status_request_callback()
        return get_device_states(self.statuses)

    def send(self, **data: Any) -> None:
        """Send a frame that was not requested."""
        frame = {"msgId": 1, "action": "devSend", "params": {"data": data}}
        self.api._handle_datagram(json.dumps(frame).encode(), MagicMock())


@pytest.fixture
def connector(mock_k1_connector: dict[str, AsyncMock]) -> Generator[FakeConnector]:
    """Simulate a K1 connector."""
    fake = FakeConnector()

    async def process(api: K1, *args: Any, **kwargs: Any) -> dict[int, dict[str, Any]]:
        return await fake.process(api, *args, **kwargs)

    with patch.object(K1, "async_process_command", process):
        yield fake


@pytest.fixture
async def entry(
    hass: HomeAssistant, connector: FakeConnector, mock_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the K1 connector."""
    assert await async_setup_component(hass, "elro_connects", {})
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.attic").state == STATE_OFF
    assert hass.states.get("binary_sensor.cellar").state == STATE_OFF
    return mock_entry


async def test_test_button(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test the frame a K1 sends when the test button of a device is pressed."""
    connector.send(cmdId=25, answer_content=TEST_ALARM)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.attic_device_state").state == "test_alarm"
    assert hass.states.get("siren.attic_test_alarm").state == STATE_ON
    # It is only a test
    assert hass.states.get("binary_sensor.attic").state == STATE_OFF


async def test_water_alarm(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test the frames of a real water alarm, its start and its end."""
    connector.send(cmdId=25, answer_content=WATER_ALARM)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.cellar").state == STATE_ON

    connector.send(**_status(7, "0012", "043AAAFF"))
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.cellar").state == STATE_OFF


async def test_new_device_waits_for_its_name(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry
) -> None:
    """Test a new device is added by the poll, which also has its name."""
    entities = set(hass.states.async_entity_ids())
    connector.send(cmdId=25, answer_content=WATER_ALARM.replace("0007", "0008"))
    await hass.async_block_till_done()
    assert 8 not in entry.runtime_data.data
    assert set(hass.states.async_entity_ids()) == entities

    connector.statuses.append(_status(8, "0012", "042F55FF"))
    connector.names[8] = "Garage"
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.garage").state == STATE_ON


@pytest.mark.parametrize("name", ["Garage", None])
async def test_new_device_without_a_name_in_the_poll(
    hass: HomeAssistant,
    connector: FakeConnector,
    entry: MockConfigEntry,
    name: str | None,
) -> None:
    """Test a new device without a name is held for one poll, but not longer."""
    connector.statuses.append(_status(8, "0012", "042F55FF"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert 8 not in entry.runtime_data.data

    if name:
        connector.names[8] = name
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert entry.runtime_data.data[8].get("name") == name
    assert len(hass.states.async_entity_ids("binary_sensor")) == 3


@pytest.mark.parametrize("service", [SERVICE_TURN_ON, SERVICE_TURN_OFF])
async def test_alarm_during_a_siren_command(
    hass: HomeAssistant, connector: FakeConnector, entry: MockConfigEntry, service: str
) -> None:
    """Test the expected state after a command does not hide a real alarm."""
    connector.report = {"cmdId": 25, "answer_content": WATER_ALARM}
    await hass.services.async_call(
        "siren", service, {ATTR_ENTITY_ID: "siren.cellar_test_alarm"}, blocking=True
    )
    # A report of another device updates all entities
    connector.send(**_status(1, "0013", "0422AAFF"))
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.cellar").state == STATE_ON
    assert hass.states.get("sensor.cellar_device_state").state == "alarm"


@pytest.mark.parametrize("reported", [True, False])
async def test_socket_reports_during_a_command(
    hass: HomeAssistant,
    connector: FakeConnector,
    entry: MockConfigEntry,
    reported: bool,
) -> None:
    """Test the value that a socket reports is newer than the expected value."""
    off = _status(3, "1200", "04FF0100")
    connector.statuses.append(off)
    connector.names[3] = "Lamp"
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    connector.report = off if reported else {}
    await hass.services.async_call(
        "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: "switch.lamp_socket"}, blocking=True
    )
    expected = STATE_OFF if reported else STATE_ON
    assert hass.states.get("switch.lamp_socket").state == expected
