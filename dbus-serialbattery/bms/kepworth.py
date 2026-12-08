# -*- coding: utf-8 -*-

"""Kepworth protocol driver.

Frame: B5 5B SRC DST LEN_LO LEN_HI CMD DATA... CRC_LO CRC_HI C5 5C
LEN counts command plus data. CRC is CRC-16/CCITT (poly 0x1021,
init 0x0000, no reflection/xorout) and is stored little-endian.
"""

import sys
from struct import unpack_from
from time import sleep, monotonic

import serial

from battery import Battery, Cell
from utils import MAX_BATTERY_CHARGE_CURRENT, MAX_BATTERY_DISCHARGE_CURRENT, logger


class Kepworth(Battery):
    BATTERYTYPE = "Kepworth"

    START = b"\xb5\x5b"
    END = b"\xc5\x5c"
    PC_ADDRESS = 0x00
    OVERHEAD = 10
    MAX_LENGTH = 256

    CMD_REALTIME_BUS = 0x20
    CMD_REALTIME = 0x30
    CMD_PARAMS = 0x33
    CMD_CAPACITY = 0x36
    CMD_PACK_SN = 0x38
    CMD_VERSION = 0x3A
    CMD_BMS_SN = 0x3C

    READ_TIMEOUT = 1.5
    READ_RETRIES = 3
    REALTIME_RETRIES = 1

    def __init__(self, port, baud, address):
        super(Kepworth, self).__init__(port, baud, address)
        self.type = self.BATTERYTYPE
        self.address = address
        self.bms_address = self._address_to_int(address)
        self.history.exclude_values_to_calculate = ["charge_cycles"]

        self.design_capacity = None
        self.parameter_limits = {}

        # Optional 0x30 extension. Diagnostic only until captured on hardware.
        self.battery_out_ampere_1 = None
        self.battery_out_ampere_2 = None
        self.battery_charge_ampere = None

        # Raw status is retained for diagnostics and unmapped vendor bits.
        self.sys_status_raw = 0
        self.alarm_status_raw = 0
        self.protect_status_1_raw = 0
        self.protect_status_2_raw = 0
        self.protect_status_3_raw = 0
        self.fault_status_raw = 0
        self.output2_protection = False
        self.shutdown_protection = False
        self.battery_state = "normal"
        self.heater_state_raw = False

    def test_connection(self):
        result = False
        try:
            result = self.get_settings()
            result = result and self.refresh_data()
        except Exception:
            exception_type, exception_object, exception_traceback = sys.exc_info()
            file = exception_traceback.tb_frame.f_code.co_filename
            line = exception_traceback.tb_lineno
            logger.error(f"Exception occurred: {repr(exception_object)} of type " f"{exception_type} in {file} line #{line}")
        return result

    def unique_identifier(self) -> str:
        """Use the configured RS485 address, not the non-unique vendor serial.

        Kepworth packs can report identical serial numbers. Each battery on
        one RS485 bus must have a distinct address, which gives stable D-Bus
        settings identity even if the vendor serial is duplicated or blank.
        The vendor-reported serial remains available as metadata.
        """
        return f"Kepworth_{self.bms_address:02X}"

    def get_settings(self):
        """Read data which is only needed once at startup."""
        data = self.read_command(self.CMD_VERSION, 0x3D)
        if data is None:
            return False

        hardware = self._ascii(data, 0, 20)
        boot = self._ascii(data, 20, 20)
        app = self._ascii(data, 40, 20)
        self.hardware_version = f"{hardware} {app}".strip()
        logger.info(f"BMS {self.bms_address}: hardware={hardware}, boot={boot}, app={app}")

        bms_sn = self.read_command(self.CMD_BMS_SN, (0x15, 0x1F))
        if bms_sn is not None:
            self.serial_number = self._ascii(bms_sn, 0, len(bms_sn))

        pack_sn = self.read_command(self.CMD_PACK_SN, (0x15, 0x1F))
        if pack_sn is not None and not self.serial_number:
            self.serial_number = self._ascii(pack_sn, 0, len(pack_sn))

        self.max_battery_charge_current = MAX_BATTERY_CHARGE_CURRENT
        self.max_battery_discharge_current = MAX_BATTERY_DISCHARGE_CURRENT
        self.read_params()
        self.read_capacity_data()

        return self.read_realtime_data()

    def refresh_data(self):
        """Only realtime command 0x30 is polled continuously."""
        return self.read_realtime_data()

    def read_realtime_data(self):
        data = self.read_command(self.CMD_REALTIME)
        return data is not None and self.parse_realtime_data(data)

    def parse_realtime_data(self, data: bytes) -> bool:
        """Parse data bytes after command 0x30/0x20."""
        if len(data) < 31:
            logger.error(f"BMS {self.bms_address}: realtime payload too short " f"({len(data)} bytes)")
            return False

        sys_status, alarm, protect1, protect2, protect3, fault = unpack_from("<6H", data, 0)
        switch_status = data[12]
        voltage, current = unpack_from("<Hh", data, 13)
        soc = data[17]
        soh = unpack_from("<b", data, 18)[0]
        capacity_remain, capacity_total, cycles = unpack_from("<IIH", data, 19)

        temp_count = max(0, unpack_from("<b", data, 29)[0])
        position = 30
        if len(data) < position + temp_count + 1:
            logger.error(f"BMS {self.bms_address}: incomplete temperature block")
            return False

        temperatures = list(unpack_from(f"<{temp_count}b", data, position)) if temp_count else []
        position += temp_count

        cell_count = max(0, unpack_from("<b", data, position)[0])
        position += 1
        if len(data) < position + 2 * cell_count:
            logger.error(f"BMS {self.bms_address}: payload too short for " f"{cell_count} cells")
            return False

        cell_voltages = unpack_from(f"<{cell_count}H", data, position)
        position += 2 * cell_count

        if not self._parse_optional_currents(data, position):
            return False

        self.voltage = voltage / 100
        self.current = current / 100
        self.soc = soc
        self.soh = soh
        self.capacity = capacity_total / 1000
        self.capacity_remain = capacity_remain / 1000
        self.history.charge_cycles = cycles

        self.charge_fet = bool(sys_status & 0x0001)
        self.discharge_fet = bool(sys_status & 0x0002)
        self.balance_fet = bool(sys_status & 0x0080)

        state = (sys_status & 0x0300) >> 8
        self.battery_state = "normal" if state == 0 else "full" if state == 1 else "empty" if state == 2 else "unknown"
        # Vendor wording is contradictory (Heat-Open / Heater Off), so the
        # raw bit is not published as a definitive heater state.
        self.heater_state_raw = bool(sys_status & 0x0020)

        if self.cell_count != cell_count or len(self.cells) != cell_count:
            self.cell_count = cell_count
            self.cells = [Cell(False) for _ in range(cell_count)]
        for index, value in enumerate(cell_voltages):
            self.cells[index].voltage = value / 1000 if value else None

        self._set_temperatures(temperatures)
        self._set_raw_status(sys_status, alarm, protect1, protect2, protect3, fault)
        self.set_protection(alarm, protect1, protect2, protect3, fault)

        logger.debug(
            f"BMS {self.bms_address}: sys=0x{sys_status:04X}, "
            f"alarm=0x{alarm:04X}, "
            f"protect=0x{protect1:04X}/0x{protect2:04X}/0x{protect3:04X}, "
            f"fault=0x{fault:04X}, switch=0x{switch_status:02X}"
        )
        return True

    def _parse_optional_currents(self, data, position):
        """Parse optional 0x30 extension: K followed by K signed currents."""
        self.battery_out_ampere_1 = None
        self.battery_out_ampere_2 = None
        self.battery_charge_ampere = None
        if position == len(data):
            return True

        count = data[position]
        position += 1
        if position + 2 * count != len(data):
            logger.warning(f"BMS {self.bms_address}: invalid realtime extension: " f"K={count}, remaining={len(data) - position}")
            return False

        currents = [value / 100 for value in unpack_from(f"<{count}h", data, position)]
        if count > 0:
            self.battery_out_ampere_1 = currents[0]
        if count > 1:
            self.battery_out_ampere_2 = currents[1]
        if count > 2:
            self.battery_charge_ampere = currents[2]
        return True

    def _set_temperatures(self, temperatures):
        """Map vendor order MOS1, ENV, MOS2, CELL1-3, MOS3-6."""
        valid = [value if value >= -100 else None for value in temperatures]
        mos = [value for index, value in enumerate(valid) if value is not None and index in (0, 2, 6, 7, 8, 9)]
        cell = [value for index, value in enumerate(valid) if value is not None and index in (3, 4, 5)]
        environment = valid[1] if len(valid) > 1 else None

        if mos:
            self.to_temperature(0, max(mos))
        for sensor, value in enumerate(cell[:3], start=1):
            self.to_temperature(sensor, value)
        if environment is not None:
            self.to_temperature(4, environment)

    def _set_raw_status(self, sys_status, alarm, protect1, protect2, protect3, fault):
        self.sys_status_raw = sys_status
        self.alarm_status_raw = alarm
        self.protect_status_1_raw = protect1
        self.protect_status_2_raw = protect2
        self.protect_status_3_raw = protect3
        self.fault_status_raw = fault
        self.output2_protection = bool(protect3 & 0x0010)
        self.shutdown_protection = bool(protect3 & 0x0020)

    def read_capacity_data(self):
        """Read design, remaining and total capacity from 0x36 in mAh."""
        data = self.read_command(self.CMD_CAPACITY, 0x0D)
        if data is None:
            return False

        design, remaining, total = unpack_from("<III", data, 0)
        self.design_capacity = design / 1000 if design else None
        if total:
            self.capacity = total / 1000
        elif design:
            self.capacity = design / 1000
        if remaining:
            self.capacity_remain = remaining / 1000

        logger.info(f"BMS {self.bms_address}: capacities: design={design} mAh, " f"remaining={remaining} mAh, total={total} mAh")
        return True

    def read_params(self):
        """Read 0x33 once and derive static CCL/DCL ceilings."""
        data = self.read_command(self.CMD_PARAMS)
        if data is None:
            return False

        short_variant = len(data) == 0x4B
        if not short_variant and len(data) < 0x56:
            logger.warning(f"BMS {self.bms_address}: unsupported 0x33 payload length " f"{len(data)}")
            return False
        shift = -2 if short_variant else 0

        def u16(frame_offset):
            return unpack_from("<H", data, frame_offset - 7 + shift)[0]

        self.parameter_limits = {
            "cell_ov_alarm_v": u16(0x09) / 1000,
            "cell_ov_protect_v": u16(0x0B) / 1000,
            "chg_oc_alarm_a": u16(0x11),
            "chg_oc_protect_a": u16(0x13),
            "dsg_oc_alarm_a": u16(0x17),
            "dsg_oc_1_protect_a": u16(0x19),
            "dsg_oc_2_protect_a": u16(0x1D),
            "pack_ov_alarm_v": u16(0x23) / 100,
            "pack_ov_protect_v": u16(0x25) / 100,
            "cell_uv_alarm_v": u16(0x39) / 1000,
            "cell_uv_protect_v": u16(0x3B) / 1000,
            "pack_uv_alarm_v": u16(0x4C) / 100,
            "pack_uv_protect_v": u16(0x4E) / 100,
        }

        charge = self.parameter_limits["chg_oc_alarm_a"]
        discharge = self.parameter_limits["dsg_oc_alarm_a"]
        if 0 < charge < 0xFFFF:
            self.max_battery_charge_current = min(MAX_BATTERY_CHARGE_CURRENT, charge)
        if 0 < discharge < 0xFFFF:
            self.max_battery_discharge_current = min(MAX_BATTERY_DISCHARGE_CURRENT, discharge)

        logger.info(
            f"BMS {self.bms_address}: 0x33 current ceilings: "
            f"charge={self.max_battery_charge_current} A, "
            f"discharge={self.max_battery_discharge_current} A"
        )
        return True

    def set_protection(self, alarm, protect1, protect2, protect3, fault):
        """Map AlarmStatus to warning 1 and Protect/Fault to alarm 2."""

        def level(warning, protection):
            return 2 if protection else 1 if warning else 0

        self.protection.high_cell_voltage = level(alarm & 0x0001, protect1 & 0x0001)
        self.protection.high_voltage = level(alarm & 0x0002, protect1 & 0x0002)
        self.protection.low_cell_voltage = level(alarm & 0x0004, protect2 & 0x0001)
        self.protection.low_voltage = level(alarm & 0x0008, protect2 & 0x0002)
        self.protection.cell_imbalance = level(alarm & 0x0010, protect3 & 0x0008)
        self.protection.high_charge_current = level(alarm & 0x0020, protect1 & 0x0004)
        self.protection.high_discharge_current = level(
            alarm & 0x0040,
            protect2 & (0x0004 | 0x0008 | 0x0040 | 0x0100),
        )
        self.protection.high_internal_temperature = level(alarm & 0x0080, protect3 & 0x0001)
        self.protection.high_charge_temperature = level(alarm & 0x0400, 0)
        self.protection.low_charge_temperature = level(alarm & 0x0800, protect1 & 0x0010)
        self.protection.high_temperature = level(alarm & (0x0100 | 0x1000), protect3 & 0x0002)
        self.protection.low_temperature = level(
            alarm & (0x0200 | 0x2000),
            (protect3 & 0x0004) or (protect2 & 0x0020),
        )
        self.protection.low_soc = level(alarm & (0x4000 | 0x8000), 0)

        # AFE communication fault, shutdown, and Afuse1-9 all indicate an
        # internal BMS failure. Protection has no separate published fuse field.
        self.protection.internal_failure = 2 if (fault & 0x03FF) or (protect3 & 0x0020) else 0

    def read_command(self, command: int, expected_length=None):
        """Send a read request; return bytes following the response command."""
        request = self.build_request(self.bms_address, command)
        if isinstance(expected_length, int):
            expected_length = (expected_length,)

        retries = self.REALTIME_RETRIES if command == self.CMD_REALTIME else self.READ_RETRIES
        for attempt in range(retries):
            try:
                with serial.Serial(self.port, baudrate=self.baud_rate, timeout=0.1) as connection:
                    connection.reset_input_buffer()
                    connection.write(request)
                    connection.flush()
                    frame = self.read_answer(connection, command)
            except serial.SerialException as exception:
                logger.error(f"BMS {self.bms_address}: serial error {exception}")
                return None

            if frame is not None:
                length = frame[4] | (frame[5] << 8)
                if expected_length is not None and length not in expected_length:
                    logger.debug(f"BMS {self.bms_address}: unexpected length {length} " f"for 0x{command:02X}")
                    return None
                return bytes(frame[7 : 6 + length])

            logger.debug(f"BMS {self.bms_address}: no answer on 0x{command:02X} " f"(attempt {attempt + 1}/{retries})")
            sleep(0.05)
        return None

    def read_answer(self, connection, command: int):
        """Read until this battery returns a valid response to address 00."""
        buffer = bytearray()
        deadline = monotonic() + self.READ_TIMEOUT

        while monotonic() < deadline:
            chunk = connection.read(connection.in_waiting or 1)
            if chunk:
                buffer.extend(chunk)

            while True:
                start = buffer.find(self.START)
                if start < 0:
                    del buffer[: max(0, len(buffer) - 1)]
                    break
                if start:
                    del buffer[:start]
                if len(buffer) < 7:
                    break

                length = buffer[4] | (buffer[5] << 8)
                if length < 1 or length > self.MAX_LENGTH:
                    del buffer[0]
                    continue

                total = length + self.OVERHEAD
                if len(buffer) < total:
                    break

                frame = bytes(buffer[:total])
                received_crc = frame[-4] | (frame[-3] << 8)
                if frame[-2:] != self.END or self.crc16(frame[:-4]) != received_crc:
                    del buffer[0]
                    continue

                del buffer[:total]
                if frame[2] == self.bms_address and frame[3] == self.PC_ADDRESS and frame[6] == command and length > 1:
                    return frame
        return None

    @classmethod
    def build_request(cls, destination: int, command: int) -> bytes:
        frame = bytearray(cls.START)
        frame += bytes([cls.PC_ADDRESS, destination & 0xFF, 0x01, 0x00, command & 0xFF])
        crc = cls.crc16(frame)
        frame += bytes([crc & 0xFF, crc >> 8])
        frame += cls.END
        return bytes(frame)

    @staticmethod
    def crc16(data) -> int:
        crc = 0
        for byte in data:
            crc ^= byte << 8
            for _ in range(8):
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        return crc

    @staticmethod
    def _address_to_int(address) -> int:
        if address is None:
            return 0x01
        if isinstance(address, (bytes, bytearray)):
            return address[0] if address else 0x01
        if isinstance(address, int):
            return address
        return int(str(address), 0)

    @staticmethod
    def _ascii(data: bytes, offset: int, count: int) -> str:
        raw = data[offset : offset + count].split(b"\x00", 1)[0]
        return raw.decode("utf-8", errors="ignore").strip()
