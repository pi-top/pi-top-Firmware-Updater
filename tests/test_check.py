from unittest import TestCase
from unittest.mock import Mock, patch

from pitop.common.common_ids import FirmwareDeviceID

from pt_fw_updater import check, utils


class StopLoop(Exception):
    pass


class CheckerMainLoopTestCase(TestCase):
    def setUp(self):
        check.devices_notified_this_session.clear()
        check.fw_device_cache.clear()
        utils.processed_firmware_files.clear()

        self.hub = Mock()
        self.hub.str_name = "pt4_hub"
        self.hub.get_sch_hardware_version_major.return_value = 9
        self.hub.has_extended_build_info.return_value = False

        fw_device_class = Mock(return_value=self.hub)
        fw_device_class.device_info = {FirmwareDeviceID.pt4_hub: {"i2c_addr": 0x11}}

        self.run_command = Mock()
        for target, value in (
            ("FirmwareDevice", fw_device_class),
            ("PTLock", Mock(return_value=Mock(is_locked=Mock(return_value=False)))),
            ("run_command", self.run_command),
        ):
            patcher = patch.object(check, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_loops(self, hub_present):
        """Run one checker loop per entry in hub_present; return the number of
        hub firmware version reads and updater runs seen after each loop."""
        reads, updater_runs = [], []

        def after_loop(_):
            reads.append(self.hub.get_fw_version.call_count)
            updater_runs.append(self.run_command.call_count)
            if len(reads) == len(hub_present):
                raise StopLoop

        with patch.object(
            check, "i2c_addr_found", side_effect=hub_present
        ), patch.object(check, "sleep", side_effect=after_loop):
            with self.assertRaises(StopLoop):
                check.main()
        return reads, updater_runs

    def test_up_to_date_device_is_read_once_until_it_reappears(self):
        self.hub.get_fw_version.return_value = "5.6"

        reads, updater_runs = self.run_loops(
            [True, True, True, True, False, True, True]
        )

        first_check = reads[0]
        self.assertGreater(first_check, 0)
        self.assertEqual(reads[:5], [first_check] * 5)
        self.assertGreater(reads[5], first_check)
        self.assertEqual(reads[6], reads[5])
        self.assertEqual(updater_runs, [0] * 7)

    def test_outdated_device_runs_updater_once_until_it_reappears(self):
        self.hub.get_fw_version.return_value = "5.4"

        reads, updater_runs = self.run_loops([True, True, True, False, True, True])

        self.assertEqual(updater_runs, [1, 1, 1, 1, 2, 2])
        self.assertIn("pt4_hub-v5.6-sch9-release.bin", self.run_command.call_args[0][0])
        self.assertEqual(reads[:4], [reads[0]] * 4)
