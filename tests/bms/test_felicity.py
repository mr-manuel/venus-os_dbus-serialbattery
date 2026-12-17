# -*- coding: utf-8 -*-
"""
Tests for the Felicity battery management system driver.
"""

from unittest.mock import patch

from bms.felicity import Felicity


def test_read_cell_data_reports_a_failed_read():
    """A failed cell voltage read is reported as a failure, not a crash (#565).

    read_serial_data_felicity returns False on a bad checksum or no response.
    read_cell_data took len() of it and raised TypeError, which stopped the
    driver.
    """
    battery = Felicity(port="/dev/ttyUSB0", baud=9600, address=b"\x01")
    with patch.object(battery, "read_serial_data_felicity", return_value=False):
        assert battery.read_cell_data() is False


def test_refresh_data_reports_a_failed_cell_read():
    """refresh_data returns False when only the cell voltage read fails."""
    battery = Felicity(port="/dev/ttyUSB0", baud=9600, address=b"\x01")
    with (
        patch.object(battery, "read_soc_data", return_value=True),
        patch.object(battery, "read_serial_data_felicity", return_value=False),
        patch.object(battery, "read_temperature_data", return_value=True),
    ):
        assert battery.refresh_data() is False
