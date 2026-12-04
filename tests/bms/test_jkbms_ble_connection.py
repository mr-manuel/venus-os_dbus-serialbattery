# -*- coding: utf-8 -*-
"""Tests for Jkbms_Ble.test_connection() (bms/jkbms_ble.py)."""

import os
import sys
import threading
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext", "velib_python"))

import pytest  # noqa: E402

import bms.jkbms_ble as jkbms_ble  # noqa: E402
from bms.jkbms_ble import Jkbms_Ble  # noqa: E402
from bms.jkbms_brn import Jkbms_Brn  # noqa: E402

MAC = "C8:47:80:00:00:01"


class FakeJk(Jkbms_Brn):
    """Real get_status()/bms_status handling, but the BLE thread is simulated by the test."""

    def __init__(self):
        super().__init__(MAC)
        self.bms_status = {}  # class attribute by default, keep tests independent
        self.bt_client = types.SimpleNamespace(is_connected=False)
        self.stopped = False

    def start_scraping(self):
        pass

    def stop_scraping(self):
        self.stopped = True
        return True


@pytest.fixture
def bms(monkeypatch):
    # poll faster than once per second to keep the tests short
    monkeypatch.setattr(jkbms_ble, "sleep", lambda s: time.sleep(0.05))
    bms = Jkbms_Ble(port="Jkbms_Ble", baud=None, address=MAC)
    bms.jk = FakeJk()
    bms.get_settings = lambda: True
    bms.refresh_data = lambda: True
    return bms


def _after(seconds, func):
    timer = threading.Timer(seconds, func)
    timer.start()
    return timer


def test_waits_for_device_info_that_arrives_after_settings_and_cell_info(bms):
    """Before the fix, test_connection() continued as soon as settings and cell info were there and
    failed with KeyError('device_info'), since device info is requested only after the settings reply."""
    jk = bms.jk
    jk.bt_client.is_connected = True

    def settings_and_cell_info():
        jk.bms_status["settings"] = {"cell_count": 16}
        jk.bms_status["cell_info"] = {"voltages": [3.3] * 16}

    def device_info():
        jk.bms_status["device_info"] = {"vendor_id": "JK-B2A24S15P"}

    _after(0.1, settings_and_cell_info)
    _after(0.5, device_info)

    assert bms.test_connection() is True
    assert jk.stopped is False


def test_missing_device_info_fails_without_exception(bms, monkeypatch, caplog):
    monkeypatch.setattr(jkbms_ble, "DATA_WAIT_S", 0.3)
    jk = bms.jk
    jk.bt_client.is_connected = True
    jk.bms_status["settings"] = {"cell_count": 16}
    jk.bms_status["cell_info"] = {"voltages": [3.3] * 16}

    assert bms.test_connection() is False
    assert jk.stopped is True
    assert "Exception occurred" not in caplog.text


def test_connection_that_never_comes_up_does_not_block_forever(bms, monkeypatch):
    """Before the fix, test_connection() waited forever while the BLE thread was stuck connecting."""
    monkeypatch.setattr(jkbms_ble, "CONNECT_WAIT_S", 0.3, raising=False)
    monkeypatch.setattr(jkbms_ble, "DATA_WAIT_S", 0.3, raising=False)
    bms.jk.run = True  # BLE thread still trying, is_connected stays False

    result = {}
    worker = threading.Thread(target=lambda: result.setdefault("value", bms.test_connection()), daemon=True)
    worker.start()
    worker.join(timeout=5)

    assert not worker.is_alive(), "test_connection() did not return"
    assert result["value"] is False
