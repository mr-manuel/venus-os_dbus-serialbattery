"""Regression tests for registration and publication of cell data on D-Bus."""

from time import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import utils
from dbushelper import DbusHelper


class FakeDbusService(dict):
    """Reject writes to paths that were not registered by setup_vedbus."""

    def add_path(self, path, value, **kwargs):
        assert path not in self
        super().__setitem__(path, value)

    def __setitem__(self, path, value):
        assert path in self
        super().__setitem__(path, value)

    def register(self):
        pass


@pytest.fixture
def helper(monkeypatch):
    # Disable unrelated optional features and external settings access.
    for name in ("SOC_CALCULATION", "TIME_TO_GO_ENABLE", "PUBLISH_CONFIG_VALUES", "HISTORY_ENABLE", "PUBLISH_BATTERY_DATA_AS_JSON"):
        monkeypatch.setattr(utils, name, False)
    monkeypatch.setattr(utils, "EXTERNAL_SENSOR_DBUS_PATH_SOC", None)
    monkeypatch.setattr(utils, "TIME_TO_SOC_POINTS", [])
    monkeypatch.setattr(utils, "MAX_CELL_VOLTAGE", 3.45)

    battery = MagicMock()
    battery.cells = [SimpleNamespace(voltage=3.1), SimpleNamespace(voltage=3.3)]
    battery.cell_count = len(battery.cells)
    battery.max_battery_voltage = 6.9
    battery.capacity = None
    battery.has_settings = False
    battery.state = 9
    battery.soc = battery.soc_calc = battery.soh = None
    battery.voltage = battery.current_calc = battery.power_calc = None
    battery.control_voltage = None
    battery.history.timestamp_last_full_charge = None
    battery.get_midvoltage.return_value = (None, None)
    battery.get_min_cell_voltage.side_effect = lambda: min(cell.voltage for cell in battery.cells)
    battery.get_max_cell_voltage.side_effect = lambda: max(cell.voltage for cell in battery.cells)
    battery.get_cell_balancing.side_effect = lambda i: int(i == 1)

    # Bypass the constructor's real D-Bus connection and device discovery.
    helper = DbusHelper.__new__(DbusHelper)
    helper.battery = battery
    helper._dbusservice = FakeDbusService()
    helper.setup_instance = MagicMock(return_value=True)
    helper._dbusname = "com.victronenergy.battery.test"
    helper.instance = 0
    helper.settings = {"CustomName": "test"}
    helper.bms_id = "test"
    helper.bms_cable_alarm = 0
    helper.settings_saved_last_time = helper.last_seen_saved_last_time = int(time())
    return helper


@pytest.mark.parametrize(
    "data_format, voltage_prefixes, balances",
    [
        (0, (), False),
        (1, ("Voltages",), True),
        (2, ("Cell",), False),
        (3, ("Voltages", "Cell"), True),
    ],
)
def test_cell_data_format(helper, monkeypatch, data_format, voltage_prefixes, balances):
    monkeypatch.setattr(utils, "BATTERY_CELL_DATA_FORMAT", data_format)
    service = helper._dbusservice

    cell_paths = {"Voltages": ("/Voltages/Cell1", "/Voltages/Cell2"), "Cell": ("/Cell/1/Volts", "/Cell/2/Volts")}
    expected = {}
    for prefix in voltage_prefixes:
        expected.update(zip(cell_paths[prefix], (3.1, 3.3)))
        expected[f"/{prefix}/Sum"] = 6.4
        expected[f"/{prefix}/Diff"] = 0.2
    if balances:
        expected.update({"/Balances/Cell1": 0, "/Balances/Cell2": 1})

    def cell_data():
        return {path: value for path, value in service.items() if path.startswith(("/Voltages/", "/Cell/", "/Balances/"))}

    assert helper.setup_vedbus()
    assert cell_data() == dict.fromkeys(expected)

    helper.publish_dbus()
    assert cell_data() == expected
    helper.battery.manage_error_code.assert_not_called()

    # Publish changed values to verify both namespaces are updated each poll.
    helper.battery.cells[0].voltage = 3.2
    helper.battery.get_cell_balancing.side_effect = lambda i: int(i == 0)
    for prefix in voltage_prefixes:
        expected[cell_paths[prefix][0]] = 3.2
        expected[f"/{prefix}/Sum"] = 6.5
        expected[f"/{prefix}/Diff"] = 0.1
    if balances:
        expected.update({"/Balances/Cell1": 1, "/Balances/Cell2": 0})

    helper.publish_dbus()
    assert cell_data() == expected
    helper.battery.manage_error_code.assert_not_called()
