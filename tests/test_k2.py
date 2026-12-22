"""Test the experimental K2 support."""

from collections.abc import Generator
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from elro.k2.models import SubDevice, UpdateSource
from elro.k2.parser import parse_sync_response
from homeassistant import config_entries
from homeassistant.components import siren
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.elro_connects.const import (
    CONF_CONNECTOR_ID,
    CONF_HUB_TYPE,
    DOMAIN,
)

CONNECTOR_ID = "ST_deadbeef0000"
DATA = {
    CONF_HUB_TYPE: "k2",
    CONF_HOST: "1.1.1.1",
    CONF_CONNECTOR_ID: CONNECTOR_ID,
    CONF_PORT: 1025,
}
GATEWAY = "elro.k2.gateway.K2Gateway"


def _devices() -> dict[int, SubDevice]:
    """Return two smoke alarms and a CO2 detector."""
    devices = parse_sync_response(
        {
            "action": "NODE_SEND",
            "devID": CONNECTOR_ID,
            "msg": {
                "CMD_CODE": 55,
                "data_str1": "0100134057AA55020013305FAA34",
                "data_str2": "",
            },
        }
    )
    devices[2] = replace(devices[2], nickname="Kitchen")
    devices[3] = replace(
        devices[1],
        sub_id=3,
        device_type="018",
        co2_ppm=500,
        temperature_c=20,
        humidity_pct=50,
    )
    return devices


@pytest.fixture
def mock_k2() -> Generator[dict[str, Any]]:
    """Mock the communication of the K2 gateway."""
    devices = _devices()
    with (
        patch(f"{GATEWAY}.connect", AsyncMock()) as connect,
        patch(f"{GATEWAY}.disconnect", AsyncMock()) as disconnect,
        patch(f"{GATEWAY}.activate", AsyncMock(return_value=True)),
        patch(f"{GATEWAY}.sync_devices", AsyncMock(return_value=devices)),
        patch(f"{GATEWAY}.send_device_action", MagicMock()) as action,
        patch(
            f"{GATEWAY}.activated", new_callable=PropertyMock, return_value=True
        ) as activated,
        patch(f"{GATEWAY}.devices", new_callable=PropertyMock, return_value=devices),
    ):
        yield {
            "connect": connect,
            "disconnect": disconnect,
            "action": action,
            "activated": activated,
            "devices": devices,
        }


@pytest.fixture
def k2_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Mock a K2 config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=CONNECTOR_ID, minor_version=2, data=DATA
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()


async def test_setup_and_siren(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test the entities of a K2 connector and the test alarm."""
    await _setup(hass)

    assert hass.states.get("binary_sensor.elro_device_1").state == STATE_OFF
    assert hass.states.get("binary_sensor.kitchen").state == STATE_OFF
    assert hass.states.get("sensor.elro_device_3_carbon_dioxide").state == "500"
    assert hass.states.get("switch.elro_device_1_socket") is None
    hub = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, CONNECTOR_ID), k2_entry.entry_id
    )
    assert hub.model == "K2 (SF50GA)"

    entity_id = "siren.elro_device_1_test_alarm"
    await hass.services.async_call(
        siren.DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert mock_k2["action"].call_args[0] == (1, "17000000")
    await hass.services.async_call(
        siren.DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert mock_k2["action"].call_args[0] == (1, "50000000")

    assert await hass.config_entries.async_unload(k2_entry.entry_id)
    mock_k2["disconnect"].assert_called()


async def test_push_and_rename(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test pushed changes, new devices and that renaming is ignored."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    callback = coordinator.hub.gateway._callbacks[0]
    alarm = replace(mock_k2["devices"][1], raw_status="0457BB00")

    callback(1, alarm, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert coordinator.data[1]["device_state"] != "NORMAL"
    assert coordinator.data[1]["name"] == "Elro device 1"

    # An unknown state does not overwrite the known state
    state = coordinator.data[1]["device_state"]
    callback(1, replace(alarm, raw_status="NULL"), UpdateSource.PUSH)
    assert coordinator.data[1]["device_state"] == state

    callback(4, replace(mock_k2["devices"][1], sub_id=4), UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.elro_device_4") is not None

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{CONNECTOR_ID}_1"), k2_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user="New name")
    await hass.async_block_till_done()
    mock_k2["action"].assert_not_called()


async def test_push_before_first_data(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test a push before the first data is ignored."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    coordinator.data = None
    coordinator._async_handle_push(1, {"device_state": "NORMAL"})
    assert coordinator.data is None


async def test_setup_no_response(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_k2: dict[str, Any],
    k2_entry: MockConfigEntry,
) -> None:
    """Test the setup is retried if the connector does not respond."""
    mock_k2["activated"].return_value = False
    await _setup(hass)
    assert "does not respond" in caplog.text
    assert k2_entry.state is config_entries.ConfigEntryState.SETUP_RETRY


async def _start_flow(hass: HomeAssistant, user_input: dict[str, Any]) -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch("custom_components.elro_connects.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()
    return result


async def test_form(hass: HomeAssistant, mock_k2: dict[str, Any]) -> None:
    """Test adding a K2 connector, the account is not used or stored."""
    result = await _start_flow(
        hass, {**DATA, CONF_USERNAME: "user", CONF_PASSWORD: "secret"}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Elro Connects K2 Connector"
    assert result["data"] == DATA

    mock_k2["connect"].reset_mock()
    result = await _start_flow(hass, DATA)
    assert result["type"] == FlowResultType.ABORT
    mock_k2["connect"].assert_not_called()


@pytest.mark.parametrize("missing_id", [True, False])
async def test_form_cannot_connect(
    hass: HomeAssistant, mock_k2: dict[str, Any], missing_id: bool
) -> None:
    """Test a K2 connector that cannot be reached."""
    user_input = dict(DATA)
    if missing_id:
        del user_input[CONF_CONNECTOR_ID]
    else:
        mock_k2["connect"].side_effect = OSError("in use")
    result = await _start_flow(hass, user_input)
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize("reachable", [True, False])
async def test_reconfigure(
    hass: HomeAssistant,
    mock_k2: dict[str, Any],
    k2_entry: MockConfigEntry,
    reachable: bool,
) -> None:
    """Test the running connector is stopped while testing a new address."""
    await _setup(hass)
    result = await k2_entry.start_reconfigure_flow(hass)
    mock_k2["activated"].side_effect = [reachable, True, True]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "1.1.1.2", CONF_PORT: 1025, CONF_CONNECTOR_ID: CONNECTOR_ID},
    )
    await hass.async_block_till_done()

    if reachable:
        assert result["type"] == FlowResultType.ABORT
        assert k2_entry.data[CONF_HOST] == "1.1.1.2"
        assert k2_entry.data[CONF_HUB_TYPE] == "k2"
    else:
        assert result["type"] == FlowResultType.FORM
        assert k2_entry.data[CONF_HOST] == "1.1.1.1"
    assert k2_entry.state is config_entries.ConfigEntryState.LOADED
