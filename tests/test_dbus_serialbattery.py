# -*- coding: utf-8 -*-
"""Tests for the polling logic in dbus-serialbattery.py."""

import importlib.util
import os
import sys
import time
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "dbus-serialbattery")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "ext"))
sys.path.insert(0, os.path.join(ROOT, "ext", "velib_python"))

# conftest.py stubs dbus.mainloop.glib without DBusGMainLoop
if not hasattr(sys.modules.get("dbus.mainloop.glib"), "DBusGMainLoop"):
    sys.modules["dbus.mainloop.glib"].DBusGMainLoop = MagicMock()


def _load_module():
    spec = importlib.util.spec_from_file_location("dbus_serialbattery_main", os.path.join(ROOT, "dbus-serialbattery.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dbus_serialbattery = _load_module()

KEY = "0x00"
SLOW_REFRESH_S = 0.3
# the driver rounds the measured runtime plus 50 ms up to the next half second
EXPECTED_INTERVAL_MS = 500


class SlowHelper:
    """DbusHelper stand-in whose publish takes longer than the poll interval."""

    def __init__(self, battery):
        self.battery = battery

    def publish_battery(self, loop):
        time.sleep(SLOW_REFRESH_S)
        self.battery.last_refresh_duration = SLOW_REFRESH_S


@pytest.fixture
def setup(monkeypatch):
    glib = MagicMock()
    monkeypatch.setattr(dbus_serialbattery, "GLib", glib)
    monkeypatch.setattr(dbus_serialbattery, "delayed_loop_count", 0)
    battery = {KEY: types.SimpleNamespace(poll_interval=200, last_refresh_duration=0)}
    helper = {KEY: SlowHelper(battery[KEY])}
    return glib, battery, helper


def _poll(battery, helper, from_timer):
    return dbus_serialbattery.poll_batteries(MagicMock(), battery, helper, KEY, from_timer=from_timer)


def test_slow_polling_restarts_timer_with_new_interval(setup):
    """Before the fix only poll_interval was changed while the GLib timer kept the old interval."""
    glib, battery, helper = setup

    results = [_poll(battery, helper, from_timer=True) for _ in range(dbus_serialbattery.count_for_loops)]

    # the first polls keep the timer, the one that changes the interval replaces it
    assert results[:-1] == [True] * (dbus_serialbattery.count_for_loops - 1)
    assert results[-1] is False
    assert battery[KEY].poll_interval == EXPECTED_INTERVAL_MS
    glib.timeout_add.assert_called_once()
    interval, callback = glib.timeout_add.call_args[0]
    assert interval == EXPECTED_INTERVAL_MS and isinstance(interval, int)

    # the new timer keeps polling
    assert callback() is True


def test_callback_driven_polling_does_not_create_timers(setup):
    glib, battery, helper = setup

    results = [_poll(battery, helper, from_timer=False) for _ in range(dbus_serialbattery.count_for_loops)]

    assert all(results)
    assert battery[KEY].poll_interval == EXPECTED_INTERVAL_MS
    glib.timeout_add.assert_not_called()


def test_fast_polling_keeps_timer(setup):
    glib, battery, helper = setup
    battery[KEY].poll_interval = 5000  # longer than SLOW_REFRESH_S

    assert all(_poll(battery, helper, from_timer=True) for _ in range(dbus_serialbattery.count_for_loops + 1))
    assert battery[KEY].poll_interval == 5000
    glib.timeout_add.assert_not_called()
