# -*- coding: utf-8 -*-
"""Tests for the Daly UART/RS485 protocol (13-byte frames, 8-bit sum checksum)."""

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dbus-serialbattery"))

import bms.daly as daly  # noqa: E402
from bms.daly import Daly  # noqa: E402
from battery import Cell  # noqa: E402


def frame(command, data):
    """Build a reply frame from BMS address 0x01 as the Daly sends it."""
    assert len(data) == 8
    body = bytes([0xA5, 0x01, command, 0x08]) + bytes(data)
    return body + bytes([sum(body) & 0xFF])


# 13.2 V, 0x3E8 unused, current 30000 - 52 -> 5.2 A, SOC 55.0 %
SOC_FRAME = frame(0x90, [0x00, 0x84, 0x03, 0xE8, 0x74, 0xFC, 0x02, 0x26])
# cells 1-3: 3.300, 3.301, 3.302 V; cells 4-6: 3.303 V and unused
CELLS_1 = frame(0x95, [0x01, 0x0C, 0xE4, 0x0C, 0xE5, 0x0C, 0xE6, 0x00])
CELLS_2 = frame(0x95, [0x02, 0x0C, 0xE7, 0x00, 0x00, 0x00, 0x00, 0x00])
# max 25 C on sensor 1, min 20 C on sensor 2 (offset 40)
TEMP_FRAME = frame(0x92, [0x41, 0x01, 0x3C, 0x02, 0x00, 0x00, 0x00, 0x00])
# max cell 3.303 V on cell 4, min cell 3.300 V on cell 1
MINMAX_FRAME = frame(0x91, [0x0C, 0xE7, 0x04, 0x0C, 0xE4, 0x01, 0x00, 0x00])


def flip(raw, *bits):
    """Flip bits given as (byte index, bit number) pairs."""
    out = bytearray(raw)
    for index, bit in bits:
        out[index] ^= 1 << bit
    return bytes(out)


class FakeSerial:
    """Serial stand-in: each write() makes the next queued reply readable."""

    port = "/dev/fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.rx = b""

    def flushOutput(self):
        pass

    def flushInput(self):
        self.rx = b""

    def write(self, data):
        self.rx = self.replies.pop(0) if self.replies else b""

    def read_until(self, terminator):
        idx = self.rx.find(terminator)
        if idx < 0:
            out, self.rx = self.rx, b""
            return out
        out, self.rx = self.rx[: idx + 1], self.rx[idx + 1 :]
        return out

    def inWaiting(self):
        return len(self.rx)

    def read(self, n):
        out, self.rx = self.rx[:n], self.rx[n:]
        return out


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(daly, "sleep", lambda s: None)


def make_bms(cell_count=4):
    bms = Daly("/dev/fake", 9600, b"\x40")
    bms.cell_count = cell_count
    bms.cells = [Cell(True) for _ in range(cell_count)]
    return bms


class TestFrames:
    def test_command_checksum(self):
        cmd = make_bms().generate_command(Daly.command_soc)
        assert cmd[:3] == b"\xa5\x40\x90"
        assert cmd[12] == sum(cmd[:12]) & 0xFF

    def test_soc_frame_decodes(self):
        bms = make_bms()
        assert bms.read_soc_data(FakeSerial([SOC_FRAME])) is True
        assert bms.voltage == pytest.approx(13.2)
        assert bms.soc == pytest.approx(55.0)

    def test_single_bit_error_rejected(self):
        for index in range(13):
            for bit in range(8):
                ser = _feed(flip(SOC_FRAME, (index, bit)))
                assert make_bms().read_sentence(ser, b"\x90") is False

    def test_cell_voltages_decode(self):
        bms = make_bms()
        assert bms.read_cells_volts(FakeSerial([CELLS_1 + CELLS_2])) is True
        assert [c.voltage for c in bms.cells] == pytest.approx([3.300, 3.301, 3.302, 3.303])

    def test_temperatures_decode(self):
        bms = make_bms()
        assert bms.read_temperature_range_data(FakeSerial([TEMP_FRAME])) is True
        assert (bms.temperature_1, bms.temperature_2) == (20, 25)


def _feed(raw):
    ser = FakeSerial([raw])
    ser.write(b"")
    return ser


class TestChecksumCollisions:
    """Two bit errors whose effects cancel in the 8-bit sum pass the checksum.

    The tests document what the driver stores today.
    """

    def test_pack_voltage_jumps(self):
        # voltage high byte +1 (bit 0 set), unused field -1 (bit 0 cleared): 13.2 V -> 38.8 V, inside 8-70 V
        bad = flip(SOC_FRAME, (4, 0), (6, 0))
        bms = make_bms()
        assert bms.read_soc_data(FakeSerial([bad])) is True
        assert bms.voltage == pytest.approx(38.8)

    def test_cell_voltage_above_max_is_kept(self):
        # cell 1 high byte +1 (bit 0 set), cell 2 low byte -1 (bit 0 cleared): 3.300 V -> 3.556 V, 3.301 -> 3.300 V
        bad = flip(CELLS_1, (5, 0), (8, 0))
        bms = make_bms()
        assert bms.read_cells_volts(FakeSerial([bad + CELLS_2])) is True
        assert bms.cells[0].voltage == pytest.approx(3.556)
        assert bms.get_max_cell_voltage() == pytest.approx(3.556)

    def test_wrong_frame_number_is_ignored(self):
        # frame number 1 -> 0 (bit 0 cleared) and the unused byte +1 (bit 0 set); without the frame-number check,
        # cellnum = (0 - 1) * 3 + idx = -3, -2, -1 and Python would write cells 2, 3 and 4 instead of 1, 2 and 3
        bad = flip(CELLS_1, (4, 0), (11, 0))
        bms = make_bms()
        assert bms.read_cells_volts(FakeSerial([bad + CELLS_2])) is True  # a single bad read is tolerated
        assert [c.voltage for c in bms.cells] == [None, None, None, None]
        assert bms.cells_volts_data_lastreadbad is True

    def test_negative_temperature_is_rejected(self):
        # +0x80 in max temperature and +0x80 in the unused byte would read 25 C as -103 C
        bad = flip(TEMP_FRAME, (4, 7), (8, 7))
        bms = make_bms()
        assert bms.read_temperature_range_data(FakeSerial([bad])) is False
        assert (bms.temperature_1, bms.temperature_2) == (None, None)

    def test_min_max_cell_decodes(self):
        bms = make_bms()
        assert bms.read_cell_voltage_range_data(FakeSerial([MINMAX_FRAME])) is True
        assert (bms.cell_max_voltage, bms.cell_max_no, bms.cell_min_voltage, bms.cell_min_no) == (3.303, 3, 3.300, 0)

    def test_min_max_cell_number_out_of_range_is_rejected(self):
        # max cell number 4 -> 132 (+0x80) and the unused byte +0x80
        bad = flip(MINMAX_FRAME, (6, 7), (10, 7))
        bms = make_bms()
        assert bms.read_cell_voltage_range_data(FakeSerial([bad])) is False
        assert bms.cell_max_no is None
