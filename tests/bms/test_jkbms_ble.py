# -*- coding: utf-8 -*-
"""Tests for the JKBMS BLE driver (bms/jkbms_ble.py)."""

import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext", "velib_python"))

import pytest  # noqa: E402

import bms.jkbms_ble as jkbms_ble  # noqa: E402
from bms.jkbms_ble import Jkbms_Ble  # noqa: E402

CELL_COUNT = 4
MAC = "C8:47:80:00:00:01"


def _status(last_update):
    """Minimal but complete status dict as produced by Jkbms_Brn for a JK02 BMS."""
    return {
        "last_update": last_update,
        "settings": {
            "cell_count": CELL_COUNT,
            "charging_switch": True,
            "discharging_switch": True,
            "balancing_switch": True,
            "cell_ovp": 3.65,
        },
        "cell_info": {
            "voltages": [3.3] * CELL_COUNT,
            "temperature_mos": 25.0,
            "temperature_sensor_1": 20.0,
            "temperature_sensor_2": 21.0,
            "current": 1.0,
            "total_voltage": 13.2,
            "battery_soc": 50,
            "cycle_count": 1,
            "balancing_action": 0.0,
            "balancing_current": 0.0,
            "min_voltage_cell": 0,
            "max_voltage_cell": 1,
            "delta_cell_voltage": 0.0,
        },
        "warnings": {
            "cell_overvoltage": False,
            "cell_undervoltage": False,
            "charge_overcurrent": False,
            "discharge_overcurrent": False,
            "charge_overtemp": False,
            "charge_undertemp": False,
            "discharge_overtemp": False,
        },
    }


class FakeJk:
    def __init__(self, status):
        self.status = status

    def get_status(self):
        return self.status


class FakeClock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = FakeClock(1_000_000.0)
    monkeypatch.setattr(jkbms_ble, "time", clock)
    return clock


@pytest.fixture
def no_hold(monkeypatch):
    """Minimum hold time: data older than 15 s is stale."""
    monkeypatch.setattr(jkbms_ble, "BLUETOOTH_HOLD_LAST_VALUES_SECONDS", 15, raising=False)


@pytest.fixture
def hold_60(monkeypatch):
    monkeypatch.setattr(jkbms_ble, "BLUETOOTH_HOLD_LAST_VALUES_SECONDS", 60, raising=False)


@pytest.fixture
def popen_calls(monkeypatch):
    calls = []

    class _Result:
        def read(self):
            return ""

        def close(self):
            pass

    def fake_popen(cmd):
        calls.append(cmd)
        return _Result()

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return types.SimpleNamespace(stdout="", returncode=0)

    # bluetoothctl is called via os.popen() or, with a timeout, via subprocess.run()
    if hasattr(jkbms_ble, "os"):
        monkeypatch.setattr(jkbms_ble.os, "popen", fake_popen)
    if hasattr(jkbms_ble, "subprocess"):
        monkeypatch.setattr(jkbms_ble.subprocess, "run", fake_run)
    return calls


def _make_bms(status):
    bms = Jkbms_Ble(port="Jkbms_Ble", baud=None, address=MAC)
    bms.jk = FakeJk(status)
    bms.cell_count = CELL_COUNT
    bms.cells = [jkbms_ble.Cell(False) for _ in range(CELL_COUNT)]
    return bms


def test_fresh_data_is_published(clock, popen_calls):
    bms = _make_bms(_status(last_update=clock.now - 1))

    assert bms.refresh_data() is True
    assert bms.voltage == 13.2


def test_stale_data_is_never_published_as_fresh(clock, popen_calls, no_hold):
    """Before the fix, stale data was only rejected when its age was an exact multiple of 15 s."""
    status = _status(last_update=clock.now)
    bms = _make_bms(status)

    results = []
    # BMS goes silent: poll once per second for two minutes, with some jitter so that
    # the integer age skips values, as it does on a busy system
    for step in range(120):
        clock.now += 1.3 if step % 3 == 0 else 1.0
        if clock.now - status["last_update"] >= 15:
            results.append(bms.refresh_data())

    assert results, "test did not reach the stale period"
    assert not any(results)


def test_stale_data_log_is_rate_limited(clock, popen_calls, no_hold):
    status = _status(last_update=clock.now - 15)
    bms = _make_bms(status)

    for _ in range(30):
        assert bms.refresh_data() is False
        clock.now += 1

    # 30 polls over 30 s of stale data -> logged (and bluetoothctl run) twice, not 30 times
    assert len(popen_calls) == 2


def test_recovers_when_data_is_fresh_again(clock, popen_calls, no_hold):
    status = _status(last_update=clock.now - 20)
    bms = _make_bms(status)

    assert bms.refresh_data() is False

    status["last_update"] = clock.now
    assert bms.refresh_data() is True


def test_short_disconnect_holds_last_values(clock, popen_calls, hold_60):
    status = _status(last_update=clock.now)
    bms = _make_bms(status)
    assert bms.refresh_data() is True
    voltage = bms.voltage

    # no data for 59 s: the last values are still published
    for _ in range(59):
        clock.now += 1
        assert bms.refresh_data() is True
    assert bms.voltage == voltage
    assert popen_calls == []  # no "connection interrupted" diagnostics while holding


def test_values_are_dropped_after_hold_time(clock, popen_calls, hold_60):
    status = _status(last_update=clock.now)
    bms = _make_bms(status)

    clock.now += 60
    assert bms.refresh_data() is False
    clock.now += 30
    assert bms.refresh_data() is False


def test_fresh_data_after_short_disconnect(clock, popen_calls, hold_60):
    status = _status(last_update=clock.now)
    bms = _make_bms(status)

    clock.now += 40
    assert bms.refresh_data() is True
    assert bms.holding_last_values is True

    status["last_update"] = clock.now
    status["cell_info"]["total_voltage"] = 13.4
    assert bms.refresh_data() is True
    assert bms.holding_last_values is False
    assert bms.voltage == 13.4
