"""Tests for the JKBMS serial (TTL/RS485) driver."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))

import bms.jkbms as jkbms  # noqa: E402

# (field id, data length) in the order of a status reply; 0x79 holds the cell voltages
LAYOUT = (
    "80:2 81:2 82:2 83:2 84:2 85:1 86:1 87:2 89:4 8a:2 8b:2 8c:2 8e:2 8f:2 90:2 91:2 92:2 93:2 94:2 95:2 96:2 97:2 "
    "98:2 99:2 9a:2 9b:2 9c:2 9d:1 9e:2 9f:2 a0:2 a1:2 a2:2 a3:2 a4:2 a5:2 a6:2 a7:2 a8:2 a9:1 aa:4 ab:1 ac:1 ad:2 "
    "ae:1 af:1 b0:2 b1:1 b2:10 b3:1 b4:8 b5:4 b6:4 b7:15 b8:1 b9:4 ba:24 c0:1"
)


def status_frame(values=None, cells=16, cell_mv=3300):
    """Build a status reply with a valid checksum. `values` maps a field id to an integer."""
    values = {0x8A: cells, 0x83: 5280, 0x80: 26, 0x81: 18, 0x82: 18, **(values or {})}
    body = bytes([0x79, 3 * cells]) + b"".join(bytes([n + 1]) + cell_mv.to_bytes(2, "big") for n in range(cells))
    for item in LAYOUT.split():
        field, length = item.split(":")
        body += bytes([int(field, 16)]) + values.get(int(field, 16), 0).to_bytes(int(length), "big")
    frame = b"\x4e\x57\x00\x00" + bytes(4) + b"\x06\x00\x01" + body + bytes(4) + b"\x68"
    frame = bytearray(frame + bytes(4))
    frame[2:4] = (len(frame) - 2).to_bytes(2, "big")
    frame[-2:] = (sum(frame[:-4]) & 0xFFFF).to_bytes(2, "big")
    return frame


def read(monkeypatch, frame):
    monkeypatch.setattr(jkbms, "read_serial_data", lambda *args, **kwargs: frame)
    bms = jkbms.Jkbms("/dev/fake", 115200, b"\x01")
    bms.cells = [jkbms.Cell(False) for _ in range(16)]
    return bms, bms.refresh_data()


def test_status_frame_is_decoded(monkeypatch):
    bms, ok = read(monkeypatch, status_frame())
    assert ok
    assert bms.cell_count == 16
    assert [cell.voltage for cell in bms.cells] == [3.3] * 16
    assert bms.voltage == 52.8
    assert (bms.temperature_mos, bms.temperature_1, bms.temperature_2) == (26, 18, 18)


@pytest.mark.parametrize("raw, celsius", [(0, 0), (98, 98), (99, 99), (100, 100), (101, -1), (120, -20)])
def test_temperature_encoding(monkeypatch, raw, celsius):
    """The protocol sends 0..100 as is and 101..140 as -1..-40 degrees."""
    bms, ok = read(monkeypatch, status_frame({0x80: raw, 0x81: raw, 0x82: raw}))
    assert ok
    assert (bms.temperature_mos, bms.temperature_1, bms.temperature_2) == (celsius, celsius, celsius)


@pytest.mark.parametrize("field", [b"\x79", b"\x8a", b"\x83", b"\x97"])
def test_damaged_field_id_fails_the_poll(monkeypatch, field):
    """A damaged field id with a matching checksum must not raise: an exception stops the driver."""
    frame = status_frame()
    position = 11 if field == b"\x79" else frame.index(field + (16 if field == b"\x8a" else 5280 if field == b"\x83" else 0).to_bytes(2, "big"))
    frame[position] = 0x00
    frame[-2:] = (sum(frame[:-4]) & 0xFFFF).to_bytes(2, "big")
    _, ok = read(monkeypatch, frame)
    assert ok is False
