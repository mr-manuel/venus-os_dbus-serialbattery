# -*- coding: utf-8 -*-
"""Tests that the JKBMS BLE connection loop (bms/jkbms_brn.py) does not leave D-Bus connections open."""

import asyncio
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext", "velib_python"))

import pytest  # noqa: E402

import bms.jkbms_brn as jkbms_brn  # noqa: E402
from bms.jkbms_brn import Jkbms_Brn  # noqa: E402

MAC = "C8:47:80:00:00:01"


class FakeBus:
    def __init__(self):
        self.disconnect_calls = 0

    def disconnect(self):
        self.disconnect_calls += 1


class FakeBleakClient:
    """
    Connects instantly. The link drops right after the notifications are started, like a BMS that
    goes out of range. disconnect() closes the D-Bus connection like bleak does, also when the device
    is no longer connected.
    """

    instances = []
    disconnect_error = None

    def __init__(self, address, *args, **kwargs):
        self.address = address
        self.is_connected = False
        self.disconnect_calls = 0
        self._backend = type("Backend", (), {})()
        self._backend._bus = FakeBus()
        FakeBleakClient.instances.append(self)

    async def connect(self, *args, **kwargs):
        self.is_connected = True

    async def start_notify(self, *args, **kwargs):
        self.is_connected = False

    async def write_gatt_char(self, *args, **kwargs):
        pass

    async def disconnect(self):
        self.disconnect_calls += 1
        if FakeBleakClient.disconnect_error is not None:
            raise FakeBleakClient.disconnect_error
        self._backend._bus.disconnect()
        self.is_connected = False


@pytest.fixture
def jk(monkeypatch):
    FakeBleakClient.instances = []
    FakeBleakClient.disconnect_error = None
    monkeypatch.setattr(jkbms_brn, "BleakClient", FakeBleakClient)
    jk = Jkbms_Brn(MAC)
    jk.main_thread = threading.current_thread()

    # the fake BMS never answers, so do not wait for replies
    async def request_bt(rtype, client):
        pass

    monkeypatch.setattr(jk, "request_bt", request_bt)
    yield jk
    if getattr(jk, "bt_loop", None) is not None:
        jk.bt_loop.close()


def run_in_thread(target):
    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_reconnects_reuse_one_event_loop(jk, monkeypatch):
    """
    bleak keeps one BlueZ manager with its own D-Bus connection per event loop and never closes it.
    A new event loop per reconnect therefore left one unread D-Bus connection behind per reconnect.
    """
    loops = []

    async def record_loop():
        loops.append(asyncio.get_running_loop())

    monkeypatch.setattr(jk, "asy_connect_and_scrape", record_loop)

    # every reconnect runs in a new thread, see monitor_scraping()
    run_in_thread(jk.connect_and_scrape)
    run_in_thread(jk.connect_and_scrape)
    run_in_thread(jk.connect_and_scrape)

    assert len(loops) == 3
    assert loops[0] is loops[1] is loops[2]
    assert not loops[0].is_closed()


def test_client_is_closed_after_the_bms_dropped_the_link(jk):
    """The client's D-Bus connection holds the BlueZ notification registration, it must be closed."""
    run_in_thread(jk.connect_and_scrape)

    assert len(FakeBleakClient.instances) == 1
    client = FakeBleakClient.instances[0]
    assert client.disconnect_calls == 1
    assert client._backend._bus.disconnect_calls == 1


def test_closed_client_is_garbage_collected(jk, monkeypatch):
    """dbus-fast releases the socket of a closed D-Bus connection only when the object is garbage collected."""
    collected = []
    monkeypatch.setattr(jkbms_brn.gc, "collect", lambda: collected.append(True))

    run_in_thread(jk.connect_and_scrape)

    assert collected


def test_client_dbus_connection_is_closed_when_disconnect_fails(jk):
    FakeBleakClient.disconnect_error = RuntimeError("BlueZ did not answer")

    run_in_thread(jk.connect_and_scrape)

    client = FakeBleakClient.instances[0]
    assert client.disconnect_calls == 1
    assert client._backend._bus.disconnect_calls == 1
