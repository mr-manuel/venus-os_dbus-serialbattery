# -*- coding: utf-8 -*-

# Notes
# Added by https://github.com/KoljaWindeler

from battery import Battery, Cell
from utils import BATTERY_ADDRESSES, SOC_CALCULATION, logger, capture_raw_data, get_bool_from_config, get_float_from_config, get_int_from_config, get_list_from_config
from struct import unpack_from
import serial
import serial.rs485
import sys
import time


class Jkbms_pb(Battery):
    def __init__(self, port, baud, address):
        super(Jkbms_pb, self).__init__(port, baud, address)
        self.type = self.BATTERYTYPE
        self.unique_identifier_tmp = ""
        self.cell_count = 0
        self.address = address
        self.command_status = b"\x10\x16\x20\x00\x01\x02\x00\x00"
        self.command_settings = b"\x10\x16\x1e\x00\x01\x02\x00\x00"
        self.command_about = b"\x10\x16\x1c\x00\x01\x02\x00\x00"
        self.history.exclude_values_to_calculate = ["charge_cycles"]
        self.use_async_refresh = True
        # self.has_settings = True
        # self.callbacks_available = ["callback_heating_turn_off"]

    BATTERYTYPE = "JKBMS PB Model"
    LENGTH_CHECK = 0  # ignored
    LENGTH_POS = 2  # ignored
    LENGTH_SIZE = "H"  # ignored

    # Plausible cell count range. JK PB hardware supports up to 32 cells.
    CELL_COUNT_MIN = 3
    CELL_COUNT_MAX = 32

    _shared_ser = None  # shared serial port, kept open across calls
    _close_ser_after_read = get_bool_from_config(BATTERYTYPE, "CLOSE_PORT_AFTER_READ") # close the serial port after each read call

    # RS485settings enables tx_rts control and flush after write
    # here timeouts can bes specified etc.
    # see: /usr/lib/python3.12/site-packages/serial/rs485.py
    _shared_ser_rs485_mode = serial.rs485.RS485Settings()

    _shared_ser_rs485_mode.rts_level_for_tx = get_bool_from_config(BATTERYTYPE, "USE_TX_CTRL") # default True
    _shared_ser_rs485_mode.rts_level_for_rx = get_bool_from_config(BATTERYTYPE, "USE_RX_CTRL") # default False

    timing_tx=get_int_from_config(BATTERYTYPE,"DELAY_TX_MS", -1)
    _shared_ser_rs485_mode.delay_before_tx = timing_tx/1000 if timing_tx > 0 else None # default None
    timing_rx=get_int_from_config(BATTERYTYPE,"DELAY_RX_MS", -1)
    _shared_ser_rs485_mode.delay_before_rx = timing_rx/1000 if timing_rx > 0 else None # default None

    baud_rate = get_int_from_config(BATTERYTYPE,"BAUD_RATE",115200) # default 115200

    _show_timing = get_bool_from_config(BATTERYTYPE, "SHOW_TIMING")
    _consecutive_failures = 0
    # Recycle the shared port after this many consecutive failed reads. pyserial
    # leaves is_open=True after a USB device disappears, so without this the
    # driver keeps reusing a stale fd indefinitely.
    _RECYCLE_THRESHOLD = 8
    _validAbout = None
    _showNewFirmwareAvailable=get_bool_from_config(BATTERYTYPE, "SHOW_NEW_FIRMWARE_INFO")

    @property
    def addr_str(self):
        return "0x" + self.address.hex()

    def _get_ser(self):
        """Return the shared serial port, opening it if needed."""
        if Jkbms_pb._shared_ser is None or not Jkbms_pb._shared_ser.is_open:
            try:
                #Jkbms_pb._shared_ser = serial.Serial(self.port, baudrate=self.baud_rate, timeout=0.1)
                Jkbms_pb._shared_ser = serial.rs485.RS485(self.port, baudrate=self.baud_rate, timeout=0.1)
                # RS485settings enables tx_rts control, timeouts and flush after write
                # see: /usr/lib/python3.12/site-packages/serial/rs485.py
                Jkbms_pb._shared_ser.rs485_mode = self._shared_ser_rs485_mode
            except Exception as e:
                raise (e)

        return Jkbms_pb._shared_ser

    def _recycle_port(self):
        """Force the next _get_ser() to reopen the port (e.g. after USB re-plug)."""
        logger.warning(f"[{self.addr_str}] recycling serial port after {Jkbms_pb._consecutive_failures} consecutive failures")
        try:
            if Jkbms_pb._shared_ser is not None:
                Jkbms_pb._shared_ser.close()
        except Exception:
            pass
        Jkbms_pb._shared_ser = None
        Jkbms_pb._consecutive_failures = 0

    def _read_with_retry(self, command, timeout=0.1, retry=True, attempts=2): 
        """Send command and read response, retry on failure."""
        result=None
        for i in range(attempts):
            result = self._get_data_from_BMS(command, timeout=timeout)
            if not result:
                Jkbms_pb._consecutive_failures += 1
                if retry==True:
                    logger.warning(f"[{self.addr_str}] retry command: {command[1:5].hex()} {i+1}/{attempts}")
                    continue
                else:
                    break
            if result:
                Jkbms_pb._consecutive_failures = 0
                break
        
        if Jkbms_pb._consecutive_failures >= Jkbms_pb._RECYCLE_THRESHOLD:
            self._recycle_port()
        return result

    def test_connection(self):
        """
        call a function that will connect to the battery, send a command and retrieve the result.
        The result or call should be unique to this BMS. Battery name or version, etc.
        Return True if success, False for failure
        """
        result = False
        addr_str = self.addr_str
        t0 = time.monotonic()
        try:
            # first we collect information about the BMS (Vendor, Serial, etc.).
            # When we got no information, we have no connection
            # this is to prepare later an fast scan of all addresses from 1 to 15
            result = self.get_about(retry=get_bool_from_config(self.BATTERYTYPE,"TEST_CONNECTION_WITH_RETRY")) # detect bms
            if result != False: 
                dt_ms = (time.monotonic() - t0) * 1000
                logger.info(f"[{addr_str}] BMS found in {dt_ms:.0f}ms")
                # this shouldn't be necessary but there is an initialization issue that the cell count info 
                # is not available and the dbushelper is throwing an exception because of division by zero
                result = result and self.get_settings() # get settings like cellcount, max and min voltages etc.
                result = result and self.refresh_data() # refresh all actual data like cell voltage etc.
        except Exception as e:
            (
                exception_type,
                exception_object,
                exception_traceback,
            ) = sys.exc_info()
            file = exception_traceback.tb_frame.f_code.co_filename
            line = exception_traceback.tb_lineno
            logger.error(f"[{addr_str}] Exception occurred: {repr(exception_object)} of type {exception_type} in {file} line #{line}", exc_info=e )
            result = False

        dt_ms = (time.monotonic() - t0) * 1000
        logger.info(f"[{addr_str}] test_connection: {'OK' if result else 'FAILED'} in {dt_ms:.0f}ms")
        return result

    def get_about(self, retry=True):
        newerFirmwareAvailable=False
        t0 = time.monotonic()
        if self._validAbout!=None and t0 - self._validAbout <= 60:
            return self._validAbout

        addr_str = self.addr_str
        if self._show_timing:
            logger.info (f"[{addr_str}] refresh about data")
        else:
            logger.debug (f"[{addr_str}] refresh about data")

        t0 = time.monotonic()
        status_data = self._read_with_retry(self.command_about, retry=retry)
        dt_ms = (time.monotonic() - t0) * 1000
        message=f"[{addr_str}] about_data: {dt_ms:.0f}ms"
        if self._show_timing:
            logger.info(message)
        else:
            logger.debug(message)
        if status_data:
            self._validAbout=t0

        if not status_data:
            # default values needed for get_settings to calculate heating values
            if not self.version:
                self.version = ""
                self.hardware_version = ""
                self.hardware_version_jk = ""
            logger.debug("command_about: no response, keeping previous version info")
            return False
        else:
            vendor_id = status_data[6:21].decode("utf-8").split("\x00", 1)[0]  # 16 chars
            hw_version = status_data[22:29].decode("utf-8").split("\x00", 1)[0]  # 8 chars
            sw_version = status_data[30:37].decode("utf-8").split("\x00", 1)[0]  # 8 chars
            bms_version = hw_version + " / " + sw_version

            ODDRunTime = unpack_from("<I", status_data, 38)[0]  # 1 unit32 # runtime of the system in seconds
            PWROnTimes = unpack_from("<I", status_data, 42)[0]  # 1 unit32 # how many startups the system has done
            serial_nr = status_data[46:61].decode("utf-8").split("\x00", 1)[0].strip()  # serialnumber 16 chars max
            usrData = status_data[102:117].decode("utf-8").split("\x00", 1)[0].strip()  # usrData 16 chars max
            pin = status_data[118:133].decode("utf-8").split("\x00", 1)[0].strip()  # pin 16 chars max
            usrData2 = status_data[134:149].decode("utf-8").split("\x00", 1)[0].strip()  # usrData 2 16 chars max
            ble_id = serial_nr + "-" + str(addr_str)

            self.pin = pin
            self.unique_identifier_tmp = serial_nr
            self.version = sw_version
            self.hardware_version = bms_version
            self.hardware_version_jk = hw_version
            self.vendor_identifier = vendor_id

            if usrData != "":
                self.custom_field = usrData
            if usrData2 != "":
                if self.custom_field != "":
                    self.custom_field+=" "
                self.custom_field += usrData2

            VERSION=get_float_from_config(self.BATTERYTYPE,("VER_"+hw_version),-1)
            if VERSION > -1:
                if (float(self.version) < VERSION):
                    newerFirmwareAvailable=True
            else:
                logger.info(f"No Firmware Version information found in config.ini for VER_{hw_version}")


            if self._showNewFirmwareAvailable and newerFirmwareAvailable:
                self._showNewFirmwareAvailable=False # log the message only once
                logger.info(f"[{addr_str}] Your BMS Firmware {sw_version} is not on the newest level {VERSION}.")
                logger.info(f"[{addr_str}] Newer version for modell {vendor_id} available https://www.jkbms.net/downloads/firmware")


            logger.debug("Serial Nr: " + str(serial_nr))
            logger.debug("Ble Id: " + str(ble_id))
            logger.debug("Vendor ID: " + str(vendor_id))
            logger.debug("HW Version: " + str(hw_version))
            logger.debug("SW Version: " + str(sw_version))
            logger.debug("BMS Version: " + str(bms_version))
            logger.debug("User data: " + str(usrData))
            logger.debug("User data 2: " + str(usrData2))
            logger.debug("Custom field: " + str(self.custom_field))
            logger.debug("pin: " + str(pin))
            logger.debug("PWROnTimes: " + str(PWROnTimes))
            minutes=divmod(ODDRunTime,60)
            hours=divmod(minutes[0],60)
            days=divmod(hours[0],24)
            years=divmod(days[0],365)
            logger.debug(
                "ODDRunTime: "
                + str(years[0])
                + "y; "
                + str(days[1])
                + "d; "
                + str(days[1])
                + "h; "
                + str(hours[1])
                + "m; "
                + str(minutes[1])
                + "s; "
            )

        return True

    def get_settings(self):
        # After successful connection get_settings() will be called to set up the battery
        # Set the current limits, populate cell count, etc
        # Return True if success, False for failure
        addr_str = self.addr_str

        # The sum8 checksum is weak (1/256 of corrupted frames pass), so also
        # sanity check the cell count and re-read if it is implausible.
        status_data = None
        t0 = time.monotonic()

        status_data = self._read_with_retry(self.command_settings, retry=True)
        if not status_data:
            logger.warning(f"get_settings: command_settings failed for addr {addr_str}")
            return False
        if not self._cell_count_valid(unpack_from("<i", status_data, 114)[0], status_data):
            logger.warning(f"get_settings: wrong cell count for addr {addr_str}")
            return False

        dt_ms = (time.monotonic() - t0) * 1000
        message=f"[{addr_str}] get_settings: {dt_ms:.0f}ms"
        if self._show_timing:
            logger.info(message)
        else:
            logger.debug(message)


        if status_data is None:
            # keep the previous cell_count (0 on first start, driver retries the connection)
            return False

        VolSmartSleep = unpack_from("<i", status_data, 6)[0] / 1000
        VolCellUV = unpack_from("<i", status_data, 10)[0] / 1000
        VolCellUVPR = unpack_from("<i", status_data, 14)[0] / 1000
        VolCellOV = unpack_from("<i", status_data, 18)[0] / 1000
        VolCellOVPR = unpack_from("<i", status_data, 22)[0] / 1000
        VolBalanTrig = unpack_from("<i", status_data, 26)[0] / 1000
        VolSOC_full = unpack_from("<i", status_data, 30)[0] / 1000
        VolSOC_empty = unpack_from("<i", status_data, 34)[0] / 1000
        VolRCV = unpack_from("<i", status_data, 38)[0] / 1000  # Voltage Cell Request Charge Voltage (RCV)
        VolRFV = unpack_from("<i", status_data, 42)[0] / 1000  # Voltage Cell Request Float Voltage (RFV)
        VolSysPwrOff = unpack_from("<i", status_data, 46)[0] / 1000
        CurBatCOC = unpack_from("<i", status_data, 50)[0] / 1000
        TIMBatCOCPDly = unpack_from("<i", status_data, 54)[0]
        TIMBatCOCPRDly = unpack_from("<i", status_data, 58)[0]
        CurBatDcOC = unpack_from("<i", status_data, 62)[0] / 1000
        TIMBatDcOCPDly = unpack_from("<i", status_data, 66)[0]
        TIMBatDcOCPRDly = unpack_from("<i", status_data, 70)[0]
        TIMBatSCPRDly = unpack_from("<i", status_data, 74)[0]
        CurBalanMax = unpack_from("<i", status_data, 78)[0] / 1000
        TMPBatCOT = unpack_from("<I", status_data, 82)[0] / 10
        TMPBatCOTPR = unpack_from("<I", status_data, 86)[0] / 10
        TMPBatDcOT = unpack_from("<I", status_data, 90)[0] / 10
        TMPBatDcOTPR = unpack_from("<I", status_data, 94)[0] / 10
        TMPBatCUT = unpack_from("<I", status_data, 98)[0] / 10
        TMPBatCUTPR = unpack_from("<I", status_data, 102)[0] / 10
        TMPMosOT = unpack_from("<I", status_data, 106)[0] / 10
        TMPMosOTPR = unpack_from("<I", status_data, 110)[0] / 10
        CellCount = unpack_from("<i", status_data, 114)[0]
        BatChargeEN = unpack_from("<i", status_data, 118)[0]
        BatDisChargeEN = unpack_from("<i", status_data, 122)[0]
        BalanEN = unpack_from("<i", status_data, 126)[0]
        CapBatCell = unpack_from("<i", status_data, 130)[0] / 1000
        SCPDelay = unpack_from("<i", status_data, 134)[0]
        StartBalVol = unpack_from("<i", status_data, 138)[0] / 1000  # Start Balance Voltage
        DevAddr = unpack_from("<i", status_data, 270)[0]  # Device Addr
        TIMPDischarge = unpack_from("<i", status_data, 274)[0]
        TMPStartHeating = unpack_from("<b", status_data, 284)[0]
        TMPStopHeating = unpack_from("<b", status_data, 285)[0]

        CtrlBitMask = unpack_from("<H", status_data, 282)[0]  # Controls
        # Bit0: Heating enabled
        HeatEN = 0x1 & CtrlBitMask
        # Bit1: Disable Temp.-Sensor
        DisTempSens = 0x10 # & (CtrlBitMask >> 1)
        # Bit2: GPS Heartbeat
        GPSHeartbeat = 0x100 # & (CtrlBitMask >> 2)
        # Bit3: Port Switch 1:RS485 0: CAN
        PortSwitch = 0x1000 # & (CtrlBitMask >> 3)
        # Bit4: LCD Always ON
        LCDAlwaysOn = 0x10000 # & (CtrlBitMask >> 4)
        # Bit5: Special Charger
        SpecialCharger = 0x100000 # & (CtrlBitMask >> 5)
        # Bit6: Smart Sleep
        SmartSleep = 0x1000000 # & (CtrlBitMask >> 6)

        TIMSmartSleep = unpack_from("<b", status_data, 286)[0]  # uint 8

        # balancer enabled
        self.balance_fet = True if BalanEN != 0 else False

        # heating enabled
        self.heater_fet = True if HeatEN != 0 else False

        # count of all cells in pack
        self.cell_count = CellCount

        # total Capaity in Ah
        self.capacity = CapBatCell

        # Continued discharge current
        self.max_battery_discharge_current = CurBatDcOC

        # Continued charge current
        self.max_battery_charge_current = CurBatCOC

        logger.debug("VolSmartSleep: " + str(VolSmartSleep))
        logger.debug("VolCellUV: " + str(VolCellUV))
        logger.debug("VolCellUVPR: " + str(VolCellUVPR))
        logger.debug("VolCellOV: " + str(VolCellOV))
        logger.debug("VolCellOVPR: " + str(VolCellOVPR))
        logger.debug("VolBalanTrig: " + str(VolBalanTrig))
        logger.debug("VolSOC_full: " + str(VolSOC_full))
        logger.debug("VolSOC_empty: " + str(VolSOC_empty))
        logger.debug("VolRCV: " + str(VolRCV))
        logger.debug("VolRFV: " + str(VolRFV))
        logger.debug("VolSysPwrOff: " + str(VolSysPwrOff))
        logger.debug("CurBatCOC: " + str(CurBatCOC))
        logger.debug("TIMBatCOCPDly: " + str(TIMBatCOCPDly))
        logger.debug("TIMBatCOCPRDly: " + str(TIMBatCOCPRDly))
        logger.debug("CurBatDcOC: " + str(CurBatDcOC))
        logger.debug("TIMBatDcOCPDly: " + str(TIMBatDcOCPDly))
        logger.debug("TIMBatDcOCPRDly: " + str(TIMBatDcOCPRDly))
        logger.debug("TIMBatSCPRDly: " + str(TIMBatSCPRDly))
        logger.debug("CurBalanMax: " + str(CurBalanMax))
        logger.debug("TMPBatCOT: " + str(TMPBatCOT))
        logger.debug("TMPBatCOTPR: " + str(TMPBatCOTPR))
        logger.debug("TMPBatDcOT: " + str(TMPBatDcOT))
        logger.debug("TMPBatDcOTPR: " + str(TMPBatDcOTPR))
        logger.debug("TMPBatCUT: " + str(TMPBatCUT))
        logger.debug("TMPBatCUTPR: " + str(TMPBatCUTPR))
        logger.debug("TMPMosOT: " + str(TMPMosOT))
        logger.debug("TMPMosOTPR: " + str(TMPMosOTPR))
        logger.debug("CellCount: " + str(CellCount))
        logger.debug("BatChargeEN: " + str(BatChargeEN))
        logger.debug("BatDisChargeEN: " + str(BatDisChargeEN))
        logger.debug("BalanEN: " + str(BalanEN))
        logger.debug("CapBatCell: " + str(CapBatCell))
        logger.debug("SCPDelay: " + str(SCPDelay))
        logger.debug("StartBalVol: " + str(StartBalVol))
        logger.debug("DevAddr: " + str(DevAddr))
        logger.debug("TIMPDischarge: " + str(TIMPDischarge))
        logger.debug("TMPStartHeating: " + str(TMPStartHeating))
        logger.debug("TMPStopHeating: " + str(TMPStopHeating))
        logger.debug("CtrlBitMask: " + str(CtrlBitMask))
        logger.debug("HeatEN: " + str(HeatEN))
        logger.debug("DisTempSens: " + str(DisTempSens))
        logger.debug("GPSHeartbeat: " + str(GPSHeartbeat))
        logger.debug("PortSwitch: " + str(PortSwitch))
        logger.debug("LCDAlwaysOn: " + str(LCDAlwaysOn))
        logger.debug("SpecialCharger: " + str(SpecialCharger))
        logger.debug("SmartSleep: " + str(SmartSleep))
        logger.debug("TIMSmartSleep: " + str(TIMSmartSleep))


        # fall back to safe defaults so get_settings() can still succeed
        if not self.version:
            self.version = ""
            self.hardware_version = ""
            self.heater_temperature_start = TMPBatCUT
            self.heater_temperature_stop = TMPBatCUTPR
        else:
            # hardware newer than 15A and 15A with fw >= 15.41 support the dedicated heating temperature setting
            # older combinations fall back to the Bat Charge Under Temperature and Reset value

            if self.hardware_version_jk > "15A" or (self.hardware_version_jk == "15A" and float(self.version) >= float(15.41)):
                self.heater_temperature_start = TMPStartHeating
                self.heater_temperature_stop = TMPStopHeating
            else:
                self.heater_temperature_start = TMPBatCUT
                self.heater_temperature_stop = TMPBatCUTPR

        logger.debug("Heater temp start: " + str(self.heater_temperature_start))
        logger.debug("Heater temp stop: " + str(self.heater_temperature_stop))

        # init the cell array
        for _ in range(self.cell_count):
            self.cells.append(Cell(False))

        return True

    def _cell_count_valid(self, cell_count, raw):
        """Return True if cell_count is plausible, else log a warning with the raw frame."""
        if self.CELL_COUNT_MIN <= cell_count <= self.CELL_COUNT_MAX:
            return True
        logger.warning(
            f"[{self.addr_str}] ignoring implausible cell count {cell_count} "
            f"(allowed {self.CELL_COUNT_MIN}-{self.CELL_COUNT_MAX}), keeping {self.cell_count}. Raw: {bytes(raw).hex()}"
        )
        return False

    def refresh_data(self):
        addr_str = self.addr_str
        t0 = time.monotonic()
        try:
            status_data = self._read_with_retry(self.command_status) #, timeout=0.3)
        except serial.SerialException as e:
            logger.error(f"[{addr_str}] serial error: {e}")
            return False

        if not status_data:
            #logger.warning(f"[{addr_str}] refresh_data: no response")
            return False

        result = self.read_status_data(status_data)
        self.get_about()
        dt_ms = (time.monotonic() - t0) * 1000
        message=f"[{addr_str}] refresh_data: {dt_ms:.0f}ms"
        if self._show_timing:
            logger.info(message)
        else:
            logger.debug(message)

        return result

    def read_status_data(self, status_data):
        # never parse cell voltages before a valid cell count is known
        if not (self.CELL_COUNT_MIN <= self.cell_count <= self.CELL_COUNT_MAX) or len(self.cells) < self.cell_count:
            logger.warning(f"[{self.addr_str}] status frame skipped: cell count {self.cell_count} not initialised")
            return False

        # cell voltages — EMA low-pass filter to suppress 1mV ADC jitter
        # and reduce dbus write traffic (cache proxy suppresses unchanged values)
        for c in range(self.cell_count):
            raw = unpack_from("<H", status_data, c * 2 + 6)[0] / 1000
            if raw != 0:
                prev = self.cells[c].voltage
                if prev is not None:
                    self.cells[c].voltage = round(0.3 * raw + 0.7 * prev, 3)
                else:
                    self.cells[c].voltage = round(raw, 3)

        # MOSFET temperature
        temperature_mos = unpack_from("<h", status_data, 144)[0] / 10
        self.to_temperature(0, temperature_mos if temperature_mos < 99 else (100 - temperature_mos))

        # Temperature sensors
        temperature_1 = unpack_from("<h", status_data, 162)[0] / 10
        temperature_2 = unpack_from("<h", status_data, 164)[0] / 10
        temperature_3 = unpack_from("<h", status_data, 256)[0] / 10
        temperature_4 = unpack_from("<h", status_data, 258)[0] / 10

        if unpack_from("<B", status_data, 214)[0] & 0x02:
            self.to_temperature(1, temperature_1 if temperature_1 < 99 else (100 - temperature_1))
        if unpack_from("<B", status_data, 214)[0] & 0x04:
            self.to_temperature(2, temperature_2 if temperature_2 < 99 else (100 - temperature_2))
        if unpack_from("<B", status_data, 214)[0] & 0x10:
            self.to_temperature(3, temperature_3 if temperature_3 < 99 else (100 - temperature_3))
        if unpack_from("<B", status_data, 214)[0] & 0x20:
            self.to_temperature(4, temperature_4 if temperature_4 < 99 else (100 - temperature_4))

        # Battery voltage
        self.voltage = unpack_from("<I", status_data, 150)[0] / 1000

        # Battery ampere
        self.current = unpack_from("<i", status_data, 158)[0] / 1000

        # SOC
        self.soc = unpack_from("<B", status_data, 173)[0]

        # SOH
        self.soh = unpack_from("<B", status_data, 190)[0]
        # precharge = unpack_from("<B", status_data, 191)[0]

        # cycles
        self.history.charge_cycles = unpack_from("<i", status_data, 182)[0]

        # capacity
        self.capacity_remain = unpack_from("<i", status_data, 174)[0] / 1000

        # fuses
        self.to_protection_bits(unpack_from("<I", status_data, 166)[0])

        # bits
        bal = unpack_from("<B", status_data, 172)[0]
        charge = unpack_from("<B", status_data, 198)[0]
        discharge = unpack_from("<B", status_data, 199)[0]
        heat = unpack_from("<B", status_data, 215)[0]

        logger.debug("bal: " + str(bal) + " charge: " + str(charge) + " discharge: " + str(discharge) + " heat: " + str(heat))

        self.charge_fet = 1 if charge != 0 else 0
        self.discharge_fet = 1 if discharge != 0 else 0
        self.balancing = 1 if bal != 0 else 0
        self.heating = 1 if heat != 0 else 0

        # HeatCurrent is provided in mA and as signed byte, convert to Ampere
        heater_current_tmp = int(unpack_from("<h", status_data, 236)[0]) / 1000
        if (heater_current_tmp < 0 ): # when negative transform to positive
            heater_current_tmp*=-1
        self.heater_current = heater_current_tmp
        # calculate actual heater power
        self.heater_power = 0.0 if self.heating != 1 else float(self.heater_current * self.voltage)

        # show which cells are balancing
        if self.get_min_cell() is not None and self.get_max_cell() is not None:
            for c in range(self.cell_count):
                if self.balancing and (self.get_min_cell() == c or self.get_max_cell() == c):
                    self.cells[c].balance = True
                else:
                    self.cells[c].balance = False

        return True

    def custom_name(self) -> str:
        """
        Used to set custom name. Mainly coming from the Userdata and Userdata2 field of the BMS
        """
        if get_bool_from_config(self.BATTERYTYPE,"USE_CUSTOM_NAME") and self.custom_field:
            return self.custom_field
        else:
            return ""

    def unique_identifier(self) -> str:
        """
        Used to identify a BMS when multiple BMS are connected. Falls back
        to the bus address (each BMS on the RS485 bus has a unique one)
        until the serial number is parsed from the 'about' frame.
        """
        return self.unique_identifier_tmp or ("0x" + self.address.hex())

    def get_balancing(self):
        return 1 if self.balancing else 0

    def get_min_cell(self):
        min_voltage = 9999
        min_cell = None
        for c in range(min(len(self.cells), self.cell_count)):
            if self.cells[c].voltage is not None and min_voltage > self.cells[c].voltage:
                min_voltage = self.cells[c].voltage
                min_cell = c
        return min_cell

    def get_max_cell(self):
        max_voltage = 0
        max_cell = None
        for c in range(min(len(self.cells), self.cell_count)):
            if self.cells[c].voltage is not None and max_voltage < self.cells[c].voltage:
                max_voltage = self.cells[c].voltage
                max_cell = c
        return max_cell

    def to_protection_bits(self, byte_data):
        """
        Bit 0x00000001: Wire resistance alarm: 1 warning only, 0 nomal -> OK
        Bit 0x00000002: MOS overtemperature alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000004: Cell quantity alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000008: Current sensor error alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000010: Cell OVP alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000020: Bat OVP alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000040: Charge Over current alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000080: Charge SCP alarm: 1 alarm, 0 nomal -> OK
        Bit 0x00000100: Charge OTP: 1 alarm, 0 nomal -> OK
        Bit 0x00000200: Charge UTP: 1 alarm, 0 nomal -> OK
        Bit 0x00000400: CPU Aux Communication: 1 alarm, 0 nomal -> OK
        Bit 0x00000800: Cell UVP: 1 alarm, 0 nomal -> OK
        Bit 0x00001000: Batt UVP: 1 alarm, 0 nomal
        Bit 0x00002000: Discharge Over current: 1 alarm, 0 nomal
        Bit 0x00004000: Discharge SCP: 1 alarm, 0 nomal
        Bit 0x00008000: Discharge OTP: 1 alarm, 0 nomal
        Bit 0x00010000: Charge MOS: 1 alarm, 0 nomal
        Bit 0x00020000: Discharge MOS: 1 alarm, 0 nomal
        Bit 0x00040000: GPS disconnected: 1 alarm, 0 nomal
        Bit 0x00080000: Modify PWD in time: 1 alarm, 0 nomal
        Bit 0x00100000: Discharg on Faied: 1 alarm, 0 nomal
        Bit 0x00200000: Battery over Temp: 1 alarm, 0 nomal
        """

        # low capacity alarm
        if not SOC_CALCULATION:
            self.protection.low_soc = 2 if (byte_data & 0x00001000) else 0
        # MOSFET temperature alarm
        self.protection.high_internal_temperature = 2 if (byte_data & 0x00000002) else 0
        # charge over voltage alarm
        self.protection.high_voltage = 2 if (byte_data & 0x00000020) else 0
        # discharge under voltage alarm
        self.protection.low_voltage = 2 if (byte_data & 0x00000800) else 0
        # charge overcurrent alarm
        self.protection.high_charge_current = 2 if (byte_data & 0x00000040) else 0
        # discharge over current alarm
        self.protection.high_discharge_current = 2 if (byte_data & 0x00002000) else 0
        # core differential pressure alarm OR unit overvoltage alarm
        self.protection.cell_imbalance = 0
        # cell overvoltage alarm
        self.protection.high_cell_voltage = 2 if (byte_data & 0x00000010) else 0
        # cell undervoltage alarm
        self.protection.low_cell_voltage = 2 if (byte_data & 0x00001000) else 0
        # battery overtemperature alarm OR overtemperature alarm in the battery box
        self.protection.high_charge_temperature = 2 if (byte_data & 0x00000100) else 0
        self.protection.low_charge_temperature = 2 if (byte_data & 0x00000200) else 0
        # check if low/high temp alarm arise during discharging
        self.protection.high_temperature = 2 if (byte_data & 0x00008000) else 0
        self.protection.low_temperature = 0

    # Expected frame types per command
    EXPECTED_FTYPE = {
        b"\x10\x16\x20\x00\x01\x02\x00\x00": 0x0002,  # status
        b"\x10\x16\x1e\x00\x01\x02\x00\x00": 0x0001,  # settings
        b"\x10\x16\x1c\x00\x01\x02\x00\x00": 0x0003,  # about
    }

    def _send_command(self, command):
        """Enforce bus gap, drain stale bytes, send FC16 command, wait for TX complete."""
        addr_str = self.addr_str

        try:
            ser = self._get_ser()
        except serial.SerialException as e:
            logger.error(f"[{addr_str}] serial error: {e}")
            return False

        stale = ser.in_waiting
        if stale:
            stale_bytes = ser.read(stale)
            logger.warning(f"[{addr_str}] PRE-SEND stale={stale}: {stale_bytes.hex()}")

        # when we have not RTS control, then we reset our input_buffer before send out our request
        if not self._shared_ser_rs485_mode.rts_level_for_tx or self._shared_ser_rs485_mode.rts_level_for_tx != True:
            ser.reset_input_buffer()

        modbus_msg = self.address + command + self.modbusCrc(self.address + command)
        ser.write(modbus_msg)
        capture_raw_data(ser.port, "tx", modbus_msg)

    def _receive_data(self, timeout=0.2):
        """Read bytes from serial port until complete response or timeout.

        Returns raw bytearray (may include TX echo prefix).
        Minimum complete = 0x55AA header + 308 bytes (payload + ACK, no padding).
        Some adapters add 0x00 padding (310 bytes total after header).
        """
        PAYLOAD_SIZE = 300
        ACK_SIZE = 8
        MIN_AFTER_HEADER = PAYLOAD_SIZE + ACK_SIZE  # 308

        addr_str = self.addr_str

        try:
            ser = self._get_ser()
        except serial.SerialException as e:
            logger.error(f"[{addr_str}] serial error: {e}")
            return False

        data = bytearray()
        start = time.monotonic()
        deadline = start + timeout

        while time.monotonic() <= deadline:
            n = ser.in_waiting
            if n > 0:
                data.extend(ser.read(n))
                hdr = data.find(b"\x55\xaa")
                if hdr >= 0 and len(data) >= hdr + MIN_AFTER_HEADER:
                    # Got enough; settle briefly for trailing padding bytes
                    time.sleep(0.005)
                    n = ser.in_waiting
                    if n > 0:
                        data.extend(ser.read(n))
                    break
            else:
                if not data:
                    time.sleep(0.01)
                else:
                    time.sleep(0.005)

        capture_raw_data(ser.port, "rx", data)

        # self healing part for serial communication
        if not data: # self healing 
            tx_timeout_max=0.100
            tx_timeout=self._shared_ser_rs485_mode.delay_before_tx

            if not tx_timeout:
                tx_timeout=0

            if tx_timeout < tx_timeout_max:
                if tx_timeout <= 0:
                    tx_timeout_new=0.005 # 5ms start, when there was no timeout sepcified
                else:
                    tx_timeout_new=tx_timeout + 0.005 # add additional 5ms
                
                self._shared_ser_rs485_mode.delay_before_tx=tx_timeout_new
                if self._show_timing:
                    logger.info (f"[{addr_str}]: increase tx_timeout from {(tx_timeout*1000):.0f}ms to {(tx_timeout_new*1000):.0f}ms")
                else:
                    logger.debug (f"[{addr_str}]: increase tx_timeout from {(tx_timeout*1000):.0f}ms to {(tx_timeout_new*1000):.0f}ms")

            return False
        return data

    def _validate_response(self, data, command):
        """Validate a raw response and extract the 300-byte payload.

        Checks: 0x55AA header, 0xEB90 marker, frame type, sum8 checksum,
        padding bytes, FC16 ACK (address + register + CRC), total byte count.

        Returns payload (bytes) or False on any validation failure.
        """
        PAYLOAD_SIZE = 300
        ACK_SIZE = 8
        addr_str = self.addr_str

        if not data:
            logger.warning(f"[{addr_str}]: no response")
            return False

        hdr = data.find(b"\x55\xaa")
        if hdr < 0:
            logger.warning(f"[{addr_str}] no 0x55AA in {len(data)} bytes: {data[:40].hex()}")
            return False

        if len(data) < hdr + PAYLOAD_SIZE:
            logger.warning(f"[{addr_str}] truncated: {len(data) - hdr}/{PAYLOAD_SIZE} bytes after 0x55AA")
            return False

        payload = bytes(data[hdr : hdr + PAYLOAD_SIZE])

        if payload[2:4] != b"\xeb\x90":
            logger.warning(f"[{addr_str}] bad frame marker: {payload[2:4].hex()} (expected eb90)")
            return False

        ftype = payload[4] | payload[5] << 8
        ftype = payload[4] # only payload[4] is the same as EXPECTED_FTYPE value
        expected = self.EXPECTED_FTYPE.get(command)
#        expected = expected | 0x500 # this value is not at EXPECTED_FTYPE or we got wrong data or s.th. other is wrong
        if expected is not None and ftype != expected:
            logger.warning(f"[{addr_str}] wrong frame type: 0x{ftype:04X} (expected 0x{expected:04X}) 0x{payload[4]:04X} 0x{payload[5]:04X}")
            return False

        if not self._verify_checksum(payload):
            logger.warning(f"[{addr_str}] checksum fail: computed={sum(payload[:299]) & 0xFF} stored={payload[299]}")
            return False

        # Scan for FC16 ACK after payload: look for [address][0x10] pattern
        tail = data[hdr + PAYLOAD_SIZE :]
        ack_marker = self.address + b"\x10"
        ack_pos = tail.find(ack_marker)
        if ack_pos >= 0 and len(tail) >= ack_pos + ACK_SIZE:
            ack = bytes(tail[ack_pos : ack_pos + ACK_SIZE])
            if not self._verify_ack(ack, command):
                # wrong address/register/CRC: the frame may belong to another BMS on the bus
                logger.warning(f"[{addr_str}] ACK validation failed, frame rejected: {ack.hex()}")
                return False
        elif ack_pos >= 0:
            logger.warning(f"[{addr_str}] ACK truncated: {len(tail) - ack_pos}/{ACK_SIZE} bytes")
        else:
            logger.warning(f"[{addr_str}] no ACK found in {len(tail)} trailing bytes")

        return payload

    def _get_data_from_BMS(self, command, timeout=0.2): 
        """Send FC16 command and return validated 300-byte payload, or False."""
        addr_str = self.addr_str
        t0 = time.monotonic()
        self._send_command(command)
        data = self._receive_data(timeout=timeout)
        dt_ms = (time.monotonic() - t0) * 1000
        message=f"[{addr_str}] get_data_from_bms: {dt_ms:.0f}ms"
        if self._show_timing:
            logger.info(message)
        else:
            logger.debug(message)

        valide = self._validate_response(data, command)


        # fix the problem, that unwanted data comes into the serial line 
        # because of sharing resources, stale fd or PySerial instance etc.
        if self._close_ser_after_read or valide == False:
            try:
                ser = self._get_ser()
                ser.close()
                self._shared_ser=None
            except serial.SerialException as e:
                logger.error(f"[{addr_str}] serial error: {e}")
                return False

        return valide

    @staticmethod
    def _verify_checksum(data):
        """Verify sum8 checksum at byte 299 of a 300-byte 0x55AA response."""
        if len(data) != 300:
            return False
        return sum(data[:299]) & 0xFF == data[299]

    def _verify_ack(self, ack, command):
        """Verify an 8-byte FC16 write-ACK matches our address and command register."""
        if len(ack) != 8:
            return False
        if ack[0:1] != self.address:
            return False
        if ack[1] != 0x10:
            return False
        if ack[2:6] != command[1:5]:
            return False
        expected_crc = self.modbusCrc(ack[:6])
        if ack[6:8] != expected_crc:
            return False
        return True

    def modbusCrc(self, msg: str):
        """
        copied from https://stackoverflow.com/a/75328573
        to calculate the needed checksum
        """
        crc = 0xFFFF
        for n in range(len(msg)):
            crc ^= msg[n]
            for i in range(8):
                if crc & 1:
                    crc >>= 1
                    crc ^= 0xA001
                else:
                    crc >>= 1
        return crc.to_bytes(2, "little")

    def callback_heating_turn_off(self, path: str, value: int) -> bool:
        return False
