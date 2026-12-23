"""Test the experimental K2 support."""

import asyncio
from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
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
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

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
# Status of a smoke alarm: signal, battery, device state and device value
NORMAL = "0464AA00"
ALARM = "04645500"
UNKNOWN = "0464FE00"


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
    callbacks: list[Any] = []
    with (
        patch(f"{GATEWAY}.connect", AsyncMock()) as connect,
        patch(f"{GATEWAY}.disconnect", AsyncMock()) as disconnect,
        patch(f"{GATEWAY}.activate", AsyncMock(return_value=True)) as activate,
        patch(f"{GATEWAY}.sync_devices", AsyncMock(return_value=devices)) as sync,
        patch(f"{GATEWAY}.add_update_callback", callbacks.append),
        patch(f"{GATEWAY}.remove_update_callback", callbacks.remove),
        patch(f"{GATEWAY}.send_device_action", MagicMock()) as action,
        patch(
            f"{GATEWAY}.activated", new_callable=PropertyMock, return_value=True
        ) as activated,
        patch(f"{GATEWAY}.devices", new_callable=PropertyMock, return_value=devices),
    ):
        yield {
            "connect": connect,
            "disconnect": disconnect,
            "activate": activate,
            "sync": sync,
            "callbacks": callbacks,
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


async def test_no_socket_switch(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test a K2 socket gets no switch, as it cannot be switched."""
    mock_k2["devices"][4] = replace(
        mock_k2["devices"][1], sub_id=4, device_type="214", nickname="Plug"
    )

    await _setup(hass)

    assert hass.states.get("sensor.plug_battery") is not None
    assert hass.states.async_entity_ids("switch") == []


async def test_push_and_rename(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test pushed changes, new devices and that renaming is ignored."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    callback = mock_k2["callbacks"][0]
    alarm = replace(mock_k2["devices"][1], raw_status="0457BB00")

    callback(1, alarm, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert coordinator.data[1]["device_state"] != "NORMAL"
    assert coordinator.data[1]["name"] == "Elro device 1"

    # An unknown state does not overwrite the known state
    state = coordinator.data[1]["device_state"]
    callback(1, replace(alarm, raw_status="0432FE00"), UpdateSource.PUSH)
    assert coordinator.data[1]["device_state"] == state
    assert coordinator.data[1]["battery"] == 50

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


async def test_form_cannot_connect(
    hass: HomeAssistant, mock_k2: dict[str, Any]
) -> None:
    """Test a K2 connector that cannot be reached."""
    mock_k2["connect"].side_effect = OSError("in use")
    result = await _start_flow(hass, DATA)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_form_missing_connector_id(
    hass: HomeAssistant, mock_k2: dict[str, Any]
) -> None:
    """Test the connector ID is required for a K2, also with an account."""
    user_input = {**DATA, CONF_USERNAME: "user", CONF_PASSWORD: "secret"}
    del user_input[CONF_CONNECTOR_ID]
    result = await _start_flow(hass, user_input)
    assert result["errors"] == {CONF_CONNECTOR_ID: "connector_id_required"}
    # The entered values are kept
    suggested = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested[CONF_HOST] == "1.1.1.1"
    mock_k2["connect"].assert_not_called()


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


async def test_reconfigure_during_setup_retry(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test a pending setup retry is cancelled before testing the connection."""
    mock_k2["activated"].return_value = False
    await _setup(hass)
    assert k2_entry.state is config_entries.ConfigEntryState.SETUP_RETRY

    states: list[config_entries.ConfigEntryState] = []
    mock_k2["activated"].return_value = True
    mock_k2["connect"].side_effect = lambda: states.append(k2_entry.state)
    result = await k2_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "1.1.1.2", CONF_PORT: 1025}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert states[0] is config_entries.ConfigEntryState.NOT_LOADED
    assert k2_entry.state is config_entries.ConfigEntryState.LOADED


async def test_reconfigure_cancelled(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test the connector is loaded again when the connection test is cancelled."""
    await _setup(hass)
    result = await k2_entry.start_reconfigure_flow(hass)
    calls: list[str] = []
    mock_k2["disconnect"].side_effect = lambda: calls.append("disconnect")

    def connect() -> None:
        calls.append("connect")
        if calls.count("connect") == 1:
            raise asyncio.CancelledError

    mock_k2["connect"].side_effect = connect

    with pytest.raises(asyncio.CancelledError):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2", CONF_PORT: 1025}
        )
    await hass.async_block_till_done()

    assert k2_entry.data[CONF_HOST] == "1.1.1.1"
    assert k2_entry.state is config_entries.ConfigEntryState.LOADED
    # The cancelled test releases the port before the entry is loaded again
    assert calls[calls.index("connect") :] == ["connect", "disconnect", "connect"]


async def test_reconfigure_unload_failed(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test no second connection is opened if the connector cannot be stopped."""
    await _setup(hass)
    mock_k2["connect"].reset_mock()
    user_input = {CONF_HOST: "1.1.1.2", CONF_PORT: 1025}

    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        # The second attempt finds an entry that cannot be unloaded anymore
        for _ in range(2):
            result = await k2_entry.start_reconfigure_flow(hass)
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], user_input
            )
            await hass.async_block_till_done()
            assert result["type"] == FlowResultType.ABORT
            assert result["reason"] == "unload_failed"

    assert k2_entry.state is config_entries.ConfigEntryState.FAILED_UNLOAD
    assert k2_entry.data[CONF_HOST] == "1.1.1.1"
    mock_k2["connect"].assert_not_called()


async def test_device_joins_during_poll(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_k2: dict[str, Any],
    k2_entry: MockConfigEntry,
) -> None:
    """Test a device that is pushed while polling is kept."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    devices = mock_k2["devices"]

    async def _sync() -> dict[int, SubDevice]:
        # The device is not part of the poll result
        snapshot = dict(devices)
        mock_k2["callbacks"][0](4, replace(devices[1], sub_id=4), UpdateSource.PUSH)
        return snapshot

    mock_k2["sync"].side_effect = _sync
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert 4 in coordinator.data
    assert hass.states.get("binary_sensor.elro_device_4").state == STATE_OFF
    assert "Unexpected error updating listener" not in caplog.text


async def test_first_device_joins_during_poll(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test the first device of an empty connector survives a failed poll."""
    device = mock_k2["devices"][1]
    mock_k2["devices"].clear()
    await _setup(hass)
    coordinator = k2_entry.runtime_data

    async def _sync() -> dict[int, SubDevice]:
        mock_k2["callbacks"][0](1, device, UpdateSource.PUSH)
        return {}

    mock_k2["sync"].side_effect = _sync
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert 1 in coordinator.connector_data

    mock_k2["activate"].return_value = False
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.elro_device_1").state == STATE_OFF


@pytest.mark.parametrize("push", [True, False])
async def test_unknown_state_after_offline(
    hass: HomeAssistant,
    mock_k2: dict[str, Any],
    k2_entry: MockConfigEntry,
    push: bool,
) -> None:
    """Test a device that reports again is not offline anymore."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    devices = mock_k2["devices"]
    entity_id = "binary_sensor.elro_device_1"

    for raw_status, available in (("NULL", False), (UNKNOWN, True)):
        devices[1] = replace(devices[1], raw_status=raw_status)
        if push:
            mock_k2["callbacks"][0](1, devices[1], UpdateSource.PUSH)
        else:
            await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert (hass.states.get(entity_id).state != STATE_UNAVAILABLE) is available


async def test_offline(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test an offline device is unavailable and keeps its other values."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    callback = mock_k2["callbacks"][0]
    devices = mock_k2["devices"]
    entity_id = "binary_sensor.elro_device_1"
    battery = coordinator.data[1]["battery"]
    offline = replace(devices[1], raw_status="NULL")

    callback(1, offline, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert coordinator.data[1]["battery"] == battery

    callback(1, devices[1], UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF

    # Also when the poll result has no status
    devices[1] = offline
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert coordinator.data[1]["battery"] == battery


async def test_push_after_failed_polls(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test a pushed alarm is shown when polling failed."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    entity_id = "binary_sensor.elro_device_1"

    mock_k2["activate"].return_value = False
    for _ in range(3):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    alarm = replace(mock_k2["devices"][1], raw_status=ALARM)
    mock_k2["callbacks"][0](1, alarm, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON

    # The count of failed polls starts again
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON


async def test_readings_with_unknown_state(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test the readings of a report without a known state are used."""
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    devices = mock_k2["devices"]
    state = coordinator.data[3]["device_state"]
    entity_id = "sensor.elro_device_3_carbon_dioxide"

    mock_k2["callbacks"][0](
        3, replace(devices[3], raw_status=UNKNOWN, co2_ppm=600), UpdateSource.PUSH
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "600"

    devices[3] = replace(devices[3], raw_status=UNKNOWN, co2_ppm=700)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "700"
    assert coordinator.data[3]["device_state"] == state


async def test_reconfigure_waits_for_a_busy_entry(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test reconfiguring waits for a running setup or reload."""
    await _setup(hass)
    result = await k2_entry.start_reconfigure_flow(hass)

    await k2_entry.setup_lock.acquire()
    k2_entry.mock_state(hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS)
    flow = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2", CONF_PORT: 1025}
        )
    )
    for _ in range(5):
        await asyncio.sleep(0)
    assert not flow.done()

    k2_entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    k2_entry.setup_lock.release()
    result = await flow
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"


async def test_empty_connector(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test the first device that is paired to an empty connector."""
    device = mock_k2["devices"][1]
    mock_k2["devices"].clear()
    await _setup(hass)
    mock_k2["sync"].reset_mock()

    # The session is kept alive without entities
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_k2["sync"].assert_called()

    mock_k2["callbacks"][0](1, device, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.elro_device_1").state == STATE_OFF


async def test_late_measurements(
    hass: HomeAssistant, mock_k2: dict[str, Any], k2_entry: MockConfigEntry
) -> None:
    """Test measurement entities are added when the readings arrive."""
    devices = mock_k2["devices"]
    devices[3] = replace(
        devices[3], co2_ppm=None, temperature_c=None, humidity_pct=None
    )
    await _setup(hass)
    coordinator = k2_entry.runtime_data
    co2 = "sensor.elro_device_3_carbon_dioxide"
    temperature = "sensor.elro_device_3_temperature"
    assert hass.states.get(co2) is None
    assert hass.states.get(temperature) is None

    # Pushed reading
    pushed = replace(devices[3], co2_ppm=600)
    mock_k2["callbacks"][0](3, pushed, UpdateSource.PUSH)
    await hass.async_block_till_done()
    assert hass.states.get(co2).state == "600"

    # Polled reading
    devices[3] = replace(pushed, temperature_c=21)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "21"
