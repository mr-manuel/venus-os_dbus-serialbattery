# -*- coding: utf-8 -*-
"""Tests for the JKBMS BLE connection loop (bms/jkbms_brn.py)."""

import asyncio
import os
import sys
import threading
import types
from time import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery", "ext", "velib_python"))

import pytest  # noqa: E402

import bms.jkbms_brn as jkbms_brn  # noqa: E402
from bms.jkbms_brn import Jkbms_Brn  # noqa: E402

MAC = "C8:47:80:00:00:01"


class FakeBleakClient:
    """Connects instantly and reports connected until disconnect() is called. Sends no data by itself."""

    instances = []
    disconnect_hangs = False
    connect_hangs = False

    def __init__(self, address, *args, **kwargs):
        self.address = address
        self.is_connected = False
        self.disconnect_calls = 0
        FakeBleakClient.instances.append(self)

    async def connect(self, *args, **kwargs):
        if FakeBleakClient.connect_hangs:
            await asyncio.Event().wait()  # never returns, like a BlueZ call that gets no reply
        self.is_connected = True

    async def start_notify(self, *args, **kwargs):
        pass

    async def write_gatt_char(self, *args, **kwargs):
        pass

    async def disconnect(self):
        self.disconnect_calls += 1
        if FakeBleakClient.disconnect_hangs:
            await asyncio.Event().wait()  # never returns, like a BlueZ call that gets no reply
        self.is_connected = False


@pytest.fixture
def jk(monkeypatch):
    FakeBleakClient.instances = []
    FakeBleakClient.disconnect_hangs = False
    FakeBleakClient.connect_hangs = False
    monkeypatch.setattr(jkbms_brn, "BleakClient", FakeBleakClient)
    monkeypatch.setattr(jkbms_brn, "NO_DATA_RECONNECT_S", 0.3, raising=False)
    monkeypatch.setattr(jkbms_brn, "DISCONNECT_TIMEOUT_S", 0.2, raising=False)
    monkeypatch.setattr(jkbms_brn, "CONNECT_TIMEOUT_S", 0.2, raising=False)
    monkeypatch.setattr(jkbms_brn, "REQUEST_RETRY_S", 0.1, raising=False)
    monkeypatch.setattr(jkbms_brn, "get_device", None, raising=False)

    jk = Jkbms_Brn(MAC)
    jk.bms_status = {}  # class attribute by default, keep tests independent
    jk.main_thread = threading.current_thread()

    async def no_request(rtype, client):
        pass

    jk.request_bt = no_request
    return jk


def test_reconnects_when_bms_goes_silent_while_connected(jk):
    """Before the fix, the loop kept waiting forever as long as BlueZ reported the link as connected."""
    jk.bms_status["last_update"] = time() - 60  # data from an earlier session

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))

    client = FakeBleakClient.instances[-1]
    assert client.disconnect_calls == 1
    assert jk.run is False


def test_keeps_connection_while_data_arrives(jk):
    async def scenario():
        task = asyncio.ensure_future(jk.asy_connect_and_scrape())
        # feed frames for 1 s, more than three times NO_DATA_RECONNECT_S
        end = time() + 1.0
        while time() < end:
            jk.bms_status["last_update"] = time()
            await asyncio.sleep(0.05)
        assert not task.done(), "reconnected although data was arriving"
        jk.run = False
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_translate_grows_existing_array_after_reconnect(jk):
    """A voltages list left from an earlier session (adapted to 16 cells) must not make
    decoding fail when the table now in use has 32 entries (IndexError seen after a reconnect)."""
    fb = bytearray(300)
    for c in range(32):
        fb[6 + c * 2 : 8 + c * 2] = (3300 + c).to_bytes(2, "little")
    jk.bms_status["cell_info"] = {"voltages": [None] * 16}

    jk.translate(fb, [["cell_info", "voltages", 32], 6, "<H", 0.001], jk.bms_status)

    voltages = jk.bms_status["cell_info"]["voltages"]
    assert len(voltages) == 32
    assert voltages[0] == pytest.approx(3.300)
    assert voltages[31] == pytest.approx(3.331)


def test_exits_for_clean_restart_after_connections_without_data(jk, monkeypatch):
    exit_codes = []
    monkeypatch.setattr(jkbms_brn.os, "_exit", lambda code: exit_codes.append(code))

    for _ in range(jkbms_brn.MAX_CONNECTIONS_WITHOUT_DATA - 1):
        asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))
        jk.exit_if_reconnects_get_no_data()
    assert exit_codes == []

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))
    jk.exit_if_reconnects_get_no_data()
    assert exit_codes == [1]


def test_connection_with_data_resets_counter(jk):
    jk.connections_without_data = 2

    async def scenario():
        task = asyncio.ensure_future(jk.asy_connect_and_scrape())
        await asyncio.sleep(0.1)
        jk.bms_status["last_update"] = time()  # one frame, then silence
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert jk.connections_without_data == 0


def test_hanging_connect_does_not_block_reconnect(jk):
    FakeBleakClient.connect_hangs = True

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))

    assert jk.run is False


def test_hanging_disconnect_does_not_block_reconnect(jk):
    FakeBleakClient.disconnect_hangs = True

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))

    assert FakeBleakClient.instances[-1].disconnect_calls == 1


def _run_until_stopped(jk, seconds):
    async def scenario():
        task = asyncio.ensure_future(jk.asy_connect_and_scrape())
        end = time() + seconds
        while time() < end:
            jk.bms_status["last_update"] = time()  # data keeps flowing
            await asyncio.sleep(0.05)
        jk.run = False
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_lost_settings_reply_is_requested_again(jk):
    requests = []

    async def record_request(rtype, client):
        requests.append(rtype)
        if rtype == "settings" and requests.count("settings") == 2:
            jk.bms_status["settings"] = {"cell_count": 16}  # second request is answered
        if rtype == "device_info":
            jk.bms_status["device_info"] = {"vendor_id": "JK-B2A24S15P"}

    jk.request_bt = record_request
    _run_until_stopped(jk, 0.5)

    assert requests[:2] == ["settings", "device_info"]  # initial requests
    assert requests.count("settings") == 2  # lost reply requested again, then answered
    assert requests.count("device_info") == 1


def test_no_requests_repeated_when_replies_arrive(jk):
    requests = []

    async def record_request(rtype, client):
        requests.append(rtype)
        jk.bms_status[rtype] = {}

    jk.request_bt = record_request
    _run_until_stopped(jk, 0.5)

    assert requests == ["settings", "device_info"]


def test_reconnect_uses_device_known_to_bluez(jk, monkeypatch):
    known_device = types.SimpleNamespace(address=MAC, details={"path": "/org/bluez/hci0/dev_C8_47_80_00_00_01"})  # like a BLEDevice

    async def fake_get_device(address):
        assert address == MAC
        return known_device

    monkeypatch.setattr(jkbms_brn, "get_device", fake_get_device)
    jk.bms_status["last_update"] = time() - 60

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))

    assert FakeBleakClient.instances[-1].address is known_device


def test_unknown_device_falls_back_to_address(jk, monkeypatch):
    async def fake_get_device(address):
        return None

    monkeypatch.setattr(jkbms_brn, "get_device", fake_get_device)
    jk.bms_status["last_update"] = time() - 60

    asyncio.run(asyncio.wait_for(jk.asy_connect_and_scrape(), timeout=5))

    assert FakeBleakClient.instances[-1].address == MAC


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _feed(jk, monkeypatch, chunks_with_gaps):
    """Feed (gap_in_seconds, chunk) pairs to ncallback and return what reaches frame assembly."""
    clock = Clock()
    monkeypatch.setattr(jkbms_brn, "time", clock)
    assembled = []
    jk.assemble_frame = lambda data: assembled.append(bytes(data))
    for gap, chunk in chunks_with_gaps:
        clock.now += gap
        jk.ncallback(0, bytearray(chunk))
    return assembled


def test_duplicate_notifications_are_dropped(jk, monkeypatch):
    """After a reconnect BlueZ delivered every notification twice, about 0.4 ms apart."""
    frame_chunks = [b"\x55\xaa\xeb\x90\x02" + bytes([i]) * 20 for i in range(3)]
    feed = []
    for chunk in frame_chunks:
        feed += [(0.05, chunk), (0.0004, chunk), (0.0003, chunk)]  # sent once, delivered three times

    assert _feed(jk, monkeypatch, feed) == frame_chunks


def test_identical_chunks_far_apart_are_kept(jk, monkeypatch):
    keepalive = b"\xaa\x55\x90\xeb"
    assert _feed(jk, monkeypatch, [(0.1, keepalive), (0.1, keepalive), (0.1, keepalive)]) == [keepalive] * 3
