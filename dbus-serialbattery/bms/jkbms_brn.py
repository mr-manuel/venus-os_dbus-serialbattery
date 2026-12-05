# -*- coding: utf-8 -*-

# Notes
# Added by https://github.com/baranator
# https://github.com/Louisvdw/dbus-serialbattery/pull/372
# Updated by https://github.com/mr-manuel

from struct import unpack_from, calcsize
from bleak import BleakScanner, BleakClient, exc

try:
    # looks up a device in the BlueZ object cache without scanning
    from bleak_retry_connector import get_device
except ImportError:
    get_device = None
from time import sleep, time
import asyncio
import os
import threading
import sys

# if used as standalone script then use custom logger
# else import logger from utils
if __name__ == "__main__":
    import logging

    logger = logging.basicConfig(level=logging.DEBUG)

    def bytearray_to_string(data):
        return "".join("\\x" + format(byte, "02x") for byte in data)

    def capture_raw_data(port, direction, data):
        pass

else:
    from utils import bytearray_to_string, logger, capture_raw_data

# zero means parse all incoming data (every second)
CELL_INFO_REFRESH_S = 0
# reconnect, if no frame was received for this many seconds while BlueZ still reports the link as connected
NO_DATA_RECONNECT_S = 20
# maximum time to wait for BlueZ to confirm a disconnect
DISCONNECT_TIMEOUT_S = 10
# maximum time for a whole connection attempt (device lookup/scan and connect)
CONNECT_TIMEOUT_S = 60
# exit the driver for a clean restart, if this many connections in a row delivered no data at all
MAX_CONNECTIONS_WITHOUT_DATA = 3
# request settings or device info again, if no reply was received within this many seconds
REQUEST_RETRY_S = 5
# an identical notification within this time is a duplicate delivered by BlueZ, not new data
DUPLICATE_NOTIFICATION_S = 0.01
CHAR_HANDLE = "0000ffe1-0000-1000-8000-00805f9b34fb"
CHAR_HANDLE_FAILOVER = 4
MODEL_NBR_UUID = "00002a24-0000-1000-8000-00805f9b34fb"

COMMAND_SETTINGS = 0x96
COMMAND_DEVICE_INFO = 0x97

FRAME_VERSION_JK04 = 0x01
FRAME_VERSION_JK02 = 0x02
FRAME_VERSION_JK02_32S = 0x03
PROTOCOL_VERSION_JK02 = 0x02

JK_REGISTER_OVPR = 0x05
JK_REGISTER_OVP = 0x04

protocol_version = PROTOCOL_VERSION_JK02


MIN_RESPONSE_SIZE = 300
MAX_RESPONSE_SIZE = 320

TRANSLATE_DEVICE_INFO = [
    [["device_info", "hw_rev"], 22, "8s"],
    [["device_info", "sw_rev"], 30, "8s"],
    [["device_info", "uptime"], 38, "<L"],
    [["device_info", "vendor_id"], 6, "16s"],
    [["device_info", "manufacturing_date"], 78, "8s"],
    [["device_info", "serial_number"], 86, "10s"],
    [["device_info", "production"], 102, "8s"],
]

TRANSLATE_SETTINGS = [
    [["settings", "cell_uvp"], 10, "<L", 0.001],
    [["settings", "cell_uvpr"], 14, "<L", 0.001],
    [["settings", "cell_ovp"], 18, "<L", 0.001],
    [["settings", "cell_ovpr"], 22, "<L", 0.001],
    [["settings", "balance_trigger_voltage"], 26, "<L", 0.001],
    [["settings", "power_off_voltage"], 46, "<L", 0.001],
    [["settings", "max_charge_current"], 50, "<L", 0.001],
    [["settings", "max_discharge_current"], 62, "<L", 0.001],
    [["settings", "max_balance_current"], 50, "<L", 0.001],
    [["settings", "cell_count"], 114, "<L"],
    [["settings", "charging_switch"], 118, "4?"],
    [["settings", "discharging_switch"], 122, "4?"],
    [["settings", "balancing_switch"], 126, "4?"],
]

TRANSLATE_CELL_INFO_24S = [
    [["cell_info", "voltages", 32], 6, "<H", 0.001],
    [["cell_info", "average_cell_voltage"], 58, "<H", 0.001],
    [["cell_info", "delta_cell_voltage"], 60, "<H", 0.001],
    [["cell_info", "max_voltage_cell"], 62, "<B"],
    [["cell_info", "min_voltage_cell"], 63, "<B"],
    [["cell_info", "resistances", 32], 64, "<H", 0.001],
    [["cell_info", "total_voltage"], 118, "<H", 0.001],
    [["cell_info", "current"], 126, "<l", 0.001],
    [["cell_info", "temperature_sensor_1"], 130, "<H", 0.1],
    [["cell_info", "temperature_sensor_2"], 132, "<H", 0.1],
    [["cell_info", "temperature_mos"], 134, "<H", 0.1],
    [["cell_info", "balancing_current"], 138, "<H", 0.001],
    [["cell_info", "balancing_action"], 140, "<B", 0.001],
    [["cell_info", "battery_soc"], 141, "B"],
    [["cell_info", "capacity_remain"], 142, "<L", 0.001],
    [["cell_info", "capacity_nominal"], 146, "<L", 0.001],
    [["cell_info", "cycle_count"], 150, "<L"],
    [["cell_info", "cycle_capacity"], 154, "<L", 0.001],
    [["cell_info", "charging_switch_enabled"], 166, "1?"],
    [["cell_info", "discharging_switch_enabled"], 167, "1?"],
    [["cell_info", "balancing_active"], 191, "1?"],
]

TRANSLATE_CELL_INFO_32S = [
    [["cell_info", "voltages", 32], 6, "<H", 0.001],
    [["cell_info", "average_cell_voltage"], 58, "<H", 0.001],
    [["cell_info", "delta_cell_voltage"], 60, "<H", 0.001],
    [["cell_info", "max_voltage_cell"], 62, "<B"],
    [["cell_info", "min_voltage_cell"], 63, "<B"],
    [["cell_info", "resistances", 32], 64, "<H", 0.001],
    [["cell_info", "total_voltage"], 118, "<H", 0.001],
    [["cell_info", "current"], 126, "<l", 0.001],
    [["cell_info", "temperature_sensor_1"], 130, "<H", 0.1],
    [["cell_info", "temperature_sensor_2"], 132, "<H", 0.1],
    [["cell_info", "temperature_mos"], 112, "<H", 0.1],
    [["cell_info", "balancing_current"], 138, "<H", 0.001],
    [["cell_info", "balancing_action"], 140, "<B", 0.001],
    [["cell_info", "battery_soc"], 141, "B"],
    [["cell_info", "capacity_remain"], 142, "<L", 0.001],
    [["cell_info", "capacity_nominal"], 146, "<L", 0.001],
    [["cell_info", "cycle_count"], 150, "<L"],
    [["cell_info", "cycle_capacity"], 154, "<L", 0.001],
    [["cell_info", "charging_switch_enabled"], 166, "1?"],
    [["cell_info", "discharging_switch_enabled"], 167, "1?"],
    [["cell_info", "balancing_active"], 191, "1?"],
]


class Jkbms_Brn:
    # entries for translating the bytearray to py-object via unpack
    # [[py dict entry as list, each entry ] ]

    frame_buffer = bytearray()
    bms_status = {}

    waiting_for_response = ""
    last_cell_info = 0

    _new_data_callback = None

    # Variables to control automatic SOC reset for BLE connected JK BMS
    # max_cell_voltage will be updated when a SOC reset is requested
    max_cell_voltage = None
    # OVP and OVPR will be persisted after the first successful readout of the BMS settings
    ovp_initial_voltage = None
    ovpr_initial_voltage = None

    # will be set by get_bms_max_cell_count()
    bms_max_cell_count = None

    # translate info placeholder, since it depends on the bms_max_cell_count
    translate_cell_info = []

    def __init__(self, addr, reset_bt_callback=None):
        self.address = addr
        self.bt_thread = None
        self.bt_thread_monitor = threading.Thread(target=self.monitor_scraping, name="Thread-JKBMS-Monitor")
        self.bt_reset = reset_bt_callback
        self.should_be_scraping = False
        self.trigger_soc_reset = False
        self.bt_client = None
        self.last_status = {"device_info": False, "cell_info": False, "settings": False}
        self.connections_without_data = 0
        self.last_notification = b""
        self.last_notification_time = 0
        self.duplicate_notifications = 0

    async def scanForDevices(self):
        devices = await BleakScanner.discover()
        for d in devices:
            logger.debug(d)

    # check where the bms data starts and
    # if the bms is a 24s or 32s type
    def get_bms_max_cell_count(self):
        fb = self.frame_buffer
        logger.debug(self.frame_buffer)

        # old check to recognize 32s
        # what does this check validate?
        # unfortunately does not work on every system
        # has32s = fb[189] == 0x00 and fb[189 + 32] > 0

        # logger can be removed after releasing next stable
        # current version v1.0.20231102dev
        logger.debug(f"fb[38]: {fb[36]}.{fb[37]}.{fb[38]}.{fb[39]}.{fb[40]}")
        logger.debug(f"fb[54]: {fb[52]}.{fb[53]}.{fb[54]}.{fb[55]}.{fb[56]}")
        logger.debug(f"fb[70]: {fb[68]}.{fb[69]}.{fb[70]}.{fb[71]}.{fb[72]}")
        logger.debug(f"fb[134]: {fb[132]}.{fb[133]}.{fb[134]}.{fb[135]}.{fb[136]}")
        logger.debug(f"fb[144]: {fb[142]}.{fb[143]}.{fb[144]}.{fb[145]}.{fb[146]}")
        logger.debug(f"fb[289]: {fb[287]}.{fb[288]}.{fb[289]}.{fb[290]}.{fb[291]}")

        # if BMS has a max of 32s the data at fb[287] is not empty
        if fb[287] > 0:
            self.bms_max_cell_count = 32
            self.translate_cell_info = TRANSLATE_CELL_INFO_32S
        # if BMS has a max of 24s the data ends at fb[219]
        else:
            self.bms_max_cell_count = 24
            self.translate_cell_info = TRANSLATE_CELL_INFO_24S

        logger.debug(f"bms_max_cell_count recognized: {self.bms_max_cell_count}")

    # iterative implementation maybe later due to referencing
    def translate(self, fb, translation, o, f32s=False, i=0):
        if i == len(translation[0]) - 1:
            # keep things universal by using an n=1 list
            keys = range(0, translation[0][i]) if isinstance(translation[0][i], int) else [translation[0][i]]
            offset = 0
            if f32s:
                if translation[1] >= 112:
                    offset = 32
                elif translation[1] >= 54:
                    offset = 16
            i = 0
            for j in keys:
                if isinstance(translation[2], int):
                    # handle raw bytes without unpack_from;
                    # 3. param gives no format but number of bytes
                    val = bytearray(fb[translation[1] + i + offset : translation[1] + i + translation[2] + offset])
                    i += translation[2]
                else:
                    val = unpack_from(translation[2], bytearray(fb), translation[1] + i + offset)[0]
                    # calculate stepping in case of array
                    i = i + calcsize(translation[2])

                if isinstance(val, bytes):
                    try:
                        val = val.decode("utf-8").rstrip(" \t\n\r\0")
                    except UnicodeDecodeError:
                        val = ""

                elif isinstance(val, int) and len(translation) == 4:
                    val = val * translation[3]
                o[j] = val
        else:
            if translation[0][i] not in o:
                if len(translation[0]) == i + 2 and isinstance(translation[0][i + 1], int):
                    o[translation[0][i]] = [None] * translation[0][i + 1]
                else:
                    o[translation[0][i]] = {}
            elif len(translation[0]) == i + 2 and isinstance(translation[0][i + 1], int) and len(o[translation[0][i]]) < translation[0][i + 1]:
                # The array length comes from the translation table, which changes between frames
                # (24S/32S table, adapted to the cell count by the settings frame). bms_status is
                # kept across reconnects, so an existing list can be shorter than the table now
                # in use. Grow it, else every frame raises IndexError and no data is decoded.
                o[translation[0][i]].extend([None] * (translation[0][i + 1] - len(o[translation[0][i]])))

            self.translate(fb, translation, o[translation[0][i]], f32s=f32s, i=i + 1)

    def decode_warnings(self, fb):
        val = unpack_from("<H", bytearray(fb), 136)[0]

        self.bms_status["cell_info"]["error_bitmask_16"] = hex(val)
        self.bms_status["cell_info"]["error_bitmask_2"] = format(val, "016b")

        if "warnings" not in self.bms_status:
            self.bms_status["warnings"] = {}

        self.bms_status["warnings"]["resistance_too_high"] = bool(val & (1 << 0))
        self.bms_status["warnings"]["cell_count_wrong"] = bool(val & (1 << 2))  # ?
        self.bms_status["warnings"]["charge_overtemp"] = bool(val & (1 << 8))
        self.bms_status["warnings"]["charge_undertemp"] = bool(val & (1 << 9))
        self.bms_status["warnings"]["discharge_overtemp"] = bool(val & (1 << 15))
        self.bms_status["warnings"]["cell_overvoltage"] = bool(val & (1 << 4))
        self.bms_status["warnings"]["cell_undervoltage"] = bool(val & (1 << 11))
        self.bms_status["warnings"]["charge_overcurrent"] = bool(val & (1 << 6))
        self.bms_status["warnings"]["discharge_overcurrent"] = bool(val & (1 << 13))
        # verified until here, rest is guesswork

    def decode_device_info_jk02(self):
        fb = self.frame_buffer
        for t in TRANSLATE_DEVICE_INFO:
            self.translate(fb, t, self.bms_status)

    def decode_cellinfo_jk02(self):
        fb = self.frame_buffer
        has32s = self.bms_max_cell_count == 32
        for t in self.translate_cell_info:
            self.translate(fb, t, self.bms_status, f32s=has32s)
        self.decode_warnings(fb)
        logger.debug("decode_cellinfo_jk02(): self.frame_buffer")
        logger.debug(self.frame_buffer)
        logger.debug(self.bms_status)

    def decode_settings_jk02(self):
        fb = self.frame_buffer
        for t in TRANSLATE_SETTINGS:
            self.translate(fb, t, self.bms_status)
        logger.debug(self.bms_status)

    def decode(self):
        # check what kind of info the frame contains
        info_type = self.frame_buffer[4]
        self.get_bms_max_cell_count()
        if info_type == 0x01:
            logger.info("Processing frame with settings info")
            if protocol_version == PROTOCOL_VERSION_JK02:
                self.decode_settings_jk02()
                # adapt translation table for cell array lengths
                ccount = self.bms_status["settings"]["cell_count"]
                for i, t in enumerate(self.translate_cell_info):
                    if t[0][-2] == "voltages" or t[0][-2] == "voltages":
                        self.translate_cell_info[i][0][-1] = ccount
                self.bms_status["last_update"] = time()
            if self.waiting_for_response == "settings":
                self.waiting_for_response = ""

        elif info_type == 0x02:
            if CELL_INFO_REFRESH_S == 0 or time() - self.last_cell_info > CELL_INFO_REFRESH_S:
                self.last_cell_info = time()
                logger.debug("processing frame with battery cell info")
                if protocol_version == PROTOCOL_VERSION_JK02:
                    self.decode_cellinfo_jk02()
                    self.bms_status["last_update"] = time()
                # power is calculated from voltage x current as
                # register 122 contains unsigned power-value
                self.bms_status["cell_info"]["power"] = self.bms_status["cell_info"]["current"] * self.bms_status["cell_info"]["total_voltage"]

        elif info_type == 0x03:
            logger.debug("processing frame with device info")
            if protocol_version == PROTOCOL_VERSION_JK02:
                self.decode_device_info_jk02()
                self.bms_status["last_update"] = time()
            else:
                return
            if self.waiting_for_response == "device_info":
                self.waiting_for_response = ""

    def set_callback(self, callback):
        self._new_data_callback = callback

    def assemble_frame(self, data: bytearray):
        logger.debug(f"--> assemble_frame() -> self.frame_buffer (before extend) -> length:  {len(self.frame_buffer)}")
        logger.debug(self.frame_buffer)
        if len(self.frame_buffer) > MAX_RESPONSE_SIZE:
            logger.debug("data dropped because it alone was longer than max frame length")
            self.frame_buffer = []

        if data[0] == 0x55 and data[1] == 0xAA and data[2] == 0xEB and data[3] == 0x90:
            # beginning of new frame, clear buffer
            self.frame_buffer = []

        self.frame_buffer.extend(data)

        logger.debug(f"--> assemble_frame() -> self.frame_buffer (after extend) -> length:  {len(self.frame_buffer)}")
        logger.debug(self.frame_buffer)
        if len(self.frame_buffer) >= MIN_RESPONSE_SIZE:
            # check crc; always at position 300, independent of
            # actual frame-lentgh, so crc up to 299
            ccrc = self.crc(self.frame_buffer, 300 - 1)
            rcrc = self.frame_buffer[300 - 1]
            logger.debug(f"compair recvd. crc: {rcrc} vs calc. crc: {ccrc}")
            if ccrc == rcrc:
                logger.debug("great success! frame complete and sane, lets decode")
                self.decode()
                self.frame_buffer = []
                if self._new_data_callback is not None:
                    self._new_data_callback()

    def ncallback(self, sender: int, data: bytearray):
        capture_raw_data(self.address, "rx", data)
        logger.debug(f"--> NEW PACKAGE! length:  {len(data)}")
        logger.debug("ncallback(): " + bytearray_to_string(data))

        # Safety net against duplicated notifications. BlueZ keeps the notification registration of a
        # client for as long as that client's D-Bus connection is open. If the D-Bus connection of a
        # previous client was left open, every notification arrives twice (or more) after a reconnect.
        # Duplicates arrive within about 1 ms, while real chunks are at least ~15 ms apart and never
        # identical back-to-back. Appending a chunk twice breaks every frame (CRC), so no data would be
        # decoded at all.
        now = time()
        if data == self.last_notification and now - self.last_notification_time < DUPLICATE_NOTIFICATION_S:
            self.last_notification_time = now
            self.duplicate_notifications += 1
            if self.duplicate_notifications in (1, 100) or self.duplicate_notifications % 1000 == 0:
                logger.info(f"|- Ignoring duplicate Bluetooth notifications ({self.duplicate_notifications} so far)")
            return
        self.last_notification = bytes(data)
        self.last_notification_time = now

        self.assemble_frame(data)

    def crc(self, arr: bytearray, length: int) -> int:
        crc = 0
        for a in arr[:length]:
            crc = crc + a
        return crc.to_bytes(2, "little")[0]

    async def write_register(
        self,
        address,
        vals: bytearray,
        length: int,
        bleakC: BleakClient,
        awaitresponse: bool,
    ):
        frame = bytearray(20)
        frame[0] = 0xAA  # start sequence
        frame[1] = 0x55  # start sequence
        frame[2] = 0x90  # start sequence
        frame[3] = 0xEB  # start sequence
        frame[4] = address  # holding register
        frame[5] = length  # size of the value in byte
        frame[6] = vals[0]
        frame[7] = vals[1]
        frame[8] = vals[2]
        frame[9] = vals[3]
        frame[10] = 0x00
        frame[11] = 0x00
        frame[12] = 0x00
        frame[13] = 0x00
        frame[14] = 0x00
        frame[15] = 0x00
        frame[16] = 0x00
        frame[17] = 0x00
        frame[18] = 0x00
        frame[19] = self.crc(frame, len(frame) - 1)
        logger.debug("Write register: " + str(address) + " " + str(frame))

        # some JKBMS trow an error
        # BleakError('Multiple Characteristics with this UUID, refer to your desired
        #             characteristic by the `handle` attribute instead.')
        # failover in this case and use handle instead of UUID
        capture_raw_data(self.address, "tx", frame)
        try:
            await bleakC.write_gatt_char(CHAR_HANDLE, frame, response=awaitresponse)
        except exc.BleakError:
            (
                exception_type,
                exception_object,
                exception_traceback,
            ) = sys.exc_info()
            logger.debug(f'Error getting UUID "{CHAR_HANDLE}": {repr(exception_object)} -> failover')
            await bleakC.write_gatt_char(CHAR_HANDLE_FAILOVER, frame, response=awaitresponse)

        if awaitresponse:
            await asyncio.sleep(5)

    async def request_bt(self, rtype: str, client):
        timeout = time()

        while self.waiting_for_response != "" and time() - timeout < 10:
            await asyncio.sleep(1)
            logger.debug(self.waiting_for_response)

        if rtype == "settings":
            cmd = COMMAND_SETTINGS
            self.waiting_for_response = "settings"
        elif rtype == "device_info":
            cmd = COMMAND_DEVICE_INFO
            self.waiting_for_response = "device_info"
        else:
            return

        await self.write_register(cmd, b"\0\0\0\0", 0x00, client, False)

    def get_status(self):
        if "device_info" in self.bms_status and not self.last_status["device_info"]:
            logger.info("   |- Device info received")
            self.last_status["device_info"] = True

        if "cell_info" in self.bms_status and not self.last_status["cell_info"]:
            logger.info("   |- Cell info received")
            self.last_status["cell_info"] = True

        if "settings" in self.bms_status and not self.last_status["settings"]:
            logger.info("   |- Settings received")
            self.last_status["settings"] = True

        if "settings" in self.bms_status and "cell_info" in self.bms_status:
            return self.bms_status
        else:
            return None

    def connect_and_scrape(self):
        asyncio.run(self.asy_connect_and_scrape())

    # self.bt_thread
    async def asy_connect_and_scrape(self):
        logger.debug("--> asy_connect_and_scrape(): connect and scrape on address: " + self.address)
        self.run = True
        while self.run and self.main_thread.is_alive():  # autoreconnect
            self.bt_client = BleakClient(await self.get_ble_device())
            logger.debug("--> asy_connect_and_scrape(): btloop")

            try:
                logger.info("|- Try to connect to Jkbms_Ble at " + self.address)
                # bleak's own timeout does not cover every BlueZ D-Bus call made while connecting,
                # so a BlueZ that stops answering would block this thread (and every reconnect) forever
                await asyncio.wait_for(self.bt_client.connect(), timeout=CONNECT_TIMEOUT_S)
                logger.info("|- Device connected, check if it's really a JKBMS")

                # TODO: Sometimes settings data are received and sometimes not. Did not found yet found why.

                # some JKBMS trow an error
                # BleakError('Multiple Characteristics with this UUID, refer to your desired
                #             characteristic by the `handle` attribute instead.')
                # failover in this case and use handle instead of UUID
                try:
                    await self.bt_client.start_notify(CHAR_HANDLE, self.ncallback)
                except exc.BleakError:
                    (
                        exception_type,
                        exception_object,
                        exception_traceback,
                    ) = sys.exc_info()
                    logger.info(f'Error getting UUID "{CHAR_HANDLE}": {repr(exception_object)} -> failover')
                    await self.bt_client.start_notify(CHAR_HANDLE_FAILOVER, self.ncallback)

                await self.request_bt("settings", self.bt_client)

                await self.request_bt("device_info", self.bt_client)

                connected_at = time()
                request_retry_at = connected_at + REQUEST_RETRY_S
                while self.bt_client.is_connected and self.run and self.main_thread.is_alive():
                    if self.trigger_soc_reset:
                        self.trigger_soc_reset = False
                        await self.reset_soc_jk(self.bt_client)

                    # Settings and device info are requested once per connection. On a weak link a
                    # reply can get lost, which made the driver start fail with "Settings MISSING".
                    if time() >= request_retry_at:
                        request_retry_at = time() + REQUEST_RETRY_S
                        for rtype in ("settings", "device_info"):
                            if rtype not in self.bms_status:
                                logger.info(f"|- No {rtype.replace('_', ' ')} received yet, requesting it again")
                                self.waiting_for_response = ""
                                await self.request_bt(rtype, self.bt_client)
                                break

                    # The BMS can stop sending notifications while BlueZ still reports the link as
                    # connected. Without this check the loop never notices and the driver only
                    # recovers when it exits after BLOCK_ON_DISCONNECT_TIMEOUT_MINUTES.
                    last_update = self.bms_status.get("last_update", 0)
                    if last_update >= connected_at:
                        self.connections_without_data = 0

                    last_data = max(last_update, connected_at)
                    if time() - last_data > NO_DATA_RECONNECT_S:
                        if last_update < connected_at:
                            self.connections_without_data += 1
                        logger.info(f"|- No data received for {int(time() - last_data)} s although connected, reconnecting")
                        break

                    await asyncio.sleep(0.01)

            except exc.BleakDeviceNotFoundError:
                logger.info(f"BLE client not found: {self.address} - is it turned on and nearby?")
                self.run = False

            except Exception:
                (
                    exception_type,
                    exception_object,
                    exception_traceback,
                ) = sys.exc_info()
                file = exception_traceback.tb_frame.f_code.co_filename
                line = exception_traceback.tb_lineno
                logger.info(f"Error while connecting to BLE client: {repr(exception_object)} " + f"of type {exception_type} in {file} line #{line}")
                self.run = False

            finally:
                self.run = False
                if self.bt_client.is_connected:
                    try:
                        # BlueZ may never answer the Disconnect call when it is in a bad state,
                        # which would block this thread (and the reconnect) forever
                        await asyncio.wait_for(self.bt_client.disconnect(), timeout=DISCONNECT_TIMEOUT_S)
                        logger.info("BLE client disconnected")
                    except Exception:
                        (
                            exception_type,
                            exception_object,
                            exception_traceback,
                        ) = sys.exc_info()
                        file = exception_traceback.tb_frame.f_code.co_filename
                        line = exception_traceback.tb_lineno
                        logger.info(f"Error while disconnecting BLE client {repr(exception_object)} " + f"of type {exception_type} in {file} line #{line}")

        logger.debug("--> asy_connect_and_scrape(): Exit")

    def monitor_scraping(self):
        # while self.should_be_scraping is True:
        while self.should_be_scraping is True and self.main_thread.is_alive():
            # create new thread and run connect_and_scrape()
            self.bt_thread = threading.Thread(target=self.connect_and_scrape, name="Thread-JKBMS-Connect-and-Scrape")
            self.bt_thread.start()
            logger.debug("scraping thread started -> main thread id: " + str(self.main_thread.ident) + " scraping thread: " + str(self.bt_thread.ident))
            self.bt_thread.join()
            if self.should_be_scraping is True:
                self.exit_if_reconnects_get_no_data()
                logger.debug("scraping thread ended: reseting bluetooth and restarting")
                if self.bt_reset is not None:
                    self.bt_reset()
                sleep(2)

    async def get_ble_device(self):
        """
        Get the device to connect to.

        A device BlueZ still knows (e.g. right after a short disconnect) is used directly, so the
        reconnect does not need a scan, which takes up to the bleak scan timeout. Otherwise the
        address is returned and bleak scans for the device as before.
        """
        if get_device is not None:
            try:
                device = await asyncio.wait_for(get_device(self.address), timeout=5)
                if device is not None:
                    logger.debug(f"|- Using device known to BlueZ: {device.details.get('path')}")
                    return device
            except Exception as e:
                logger.debug(f"|- Could not get device from BlueZ: {repr(e)}")
        return self.address

    def exit_if_reconnects_get_no_data(self):
        """
        Exit the driver, if several connections in a row were established but delivered no data at all.

        Seen after bluetoothd was unresponsive for a while: every reconnect from the same process
        succeeded but no notification arrived anymore, while a new process got data within seconds.
        Exit so that the service supervisor restarts the driver with a clean state.
        """
        if self.connections_without_data >= MAX_CONNECTIONS_WITHOUT_DATA:
            logger.error(f">>> {self.connections_without_data} connections in a row delivered no data. Exit driver for a clean restart...")
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(1)

    def start_scraping(self):
        self.main_thread = threading.current_thread()
        if self.is_running():
            logger.debug("scraping thread already running")
            return
        self.should_be_scraping = True
        self.bt_thread_monitor.start()

    def stop_scraping(self):
        self.run = False
        self.should_be_scraping = False
        stop = time()
        while self.is_running():
            sleep(0.1)
            if time() - stop > 10:
                return False
        return True

    def is_running(self):
        if self.bt_thread is not None:
            return self.bt_thread.is_alive()
        return False

    async def enable_charging(self, c):
        # these are the registers for the control-buttons:
        # data is 01 00 00 00 for on  00 00 00 00 for off;
        # the following bytes up to 19 are unclear and changing
        # dynamically -> auth-mechanism?
        await self.write_register(0x1D, b"\x01\x00\x00\x00", 4, c, True)
        await self.write_register(0x1E, b"\x01\x00\x00\x00", 4, c, True)
        await self.write_register(0x1F, b"\x01\x00\x00\x00", 4, c, True)
        await self.write_register(0x40, b"\x01\x00\x00\x00", 4, c, True)

    def jk_float_to_hex_little(self, val: float):
        intval = int(val * 1000)
        hexval = f"{intval:0>8X}"
        return bytearray.fromhex(hexval)[::-1]

    async def reset_soc_jk(self, c):
        # Lowering OVPR / OVP based on the maximum cell voltage at the time
        # That will trigger a High Voltage Alert and resets SOC to 100%
        ovp_trigger = round(self.max_cell_voltage - 0.05, 3)
        ovpr_trigger = round(self.max_cell_voltage - 0.10, 3)
        await self.write_register(JK_REGISTER_OVPR, self.jk_float_to_hex_little(ovpr_trigger), 0x04, c, True)
        await self.write_register(JK_REGISTER_OVP, self.jk_float_to_hex_little(ovp_trigger), 0x04, c, True)

        # Give BMS some time to recognize
        await asyncio.sleep(5)

        # Set values back to initial values
        await self.write_register(
            JK_REGISTER_OVP,
            self.jk_float_to_hex_little(self.ovp_initial_voltage),
            0x04,
            c,
            True,
        )
        await self.write_register(
            JK_REGISTER_OVPR,
            self.jk_float_to_hex_little(self.ovpr_initial_voltage),
            0x04,
            c,
            True,
        )

        logger.info("JK BMS SOC reset finished.")


if __name__ == "__main__":
    jk = Jkbms_Brn(sys.argv[1])
    if not jk.test_connection():
        logger.error(">>> ERROR: Unable to connect")
    else:
        jk.start_scraping()
        while True:
            logger.debug(jk.get_status())
            sleep(5)
