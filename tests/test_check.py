from collections import Counter
from unittest import TestCase
from unittest.mock import Mock, patch

from pitop.common.common_ids import FirmwareDeviceID
from pitop.common.firmware_device import (
    FirmwareDevice,
    PTInvalidFirmwareDeviceException,
)

from pt_fw_updater import check, utils

HUB = FirmwareDeviceID.pt4_hub
FOUNDATION = FirmwareDeviceID.pt4_foundation_plate
EXPANSION = FirmwareDeviceID.pt4_expansion_plate


def address(device_enum):
    return FirmwareDevice.device_info[device_enum]["i2c_addr"]


class StopLoop(Exception):
    pass


class Plate:
    def __init__(self, device_enum, version, schematic, version_errors):
        self.device_enum = device_enum
        self.version = version
        self.schematic = schematic
        self.version_errors = list(version_errors)


class FakeBus:
    """Devices attached by I2C address.

    A FirmwareDevice reads whatever is attached at its address; reads
    are counted per checker entry.
    """

    def __init__(self):
        self.attached = {}
        self.reads = Counter()

    def attach(self, device_enum, version, schematic, version_errors=()):
        return {
            address(device_enum): Plate(device_enum, version, schematic, version_errors)
        }

    def plate_at(self, device_enum):
        self.reads[device_enum.name] += 1
        plate = self.attached.get(address(device_enum))
        if plate is None:
            raise OSError(121, "Remote I/O error")
        return plate

    def get_fw_version(self, device_enum):
        plate = self.plate_at(device_enum)
        error = plate.version_errors.pop(0) if plate.version_errors else None
        if error:
            raise error
        return plate.version

    def firmware_device(self, device_enum):
        if self.plate_at(device_enum).device_enum != device_enum:
            raise PTInvalidFirmwareDeviceException("Part name provided does not match.")
        device = Mock()
        device.str_name = device_enum.name
        device.get_fw_version.side_effect = lambda: self.get_fw_version(device_enum)
        device.get_sch_hardware_version_major.side_effect = lambda: self.attached[
            address(device_enum)
        ].schematic
        device.has_extended_build_info.return_value = False
        return device


class CheckerMainLoopTestCase(TestCase):
    def setUp(self):
        check.devices_notified_this_session.clear()
        check.fw_device_cache.clear()
        utils.processed_firmware_files.clear()

        self.bus = FakeBus()
        fw_device_class = Mock(side_effect=self.bus.firmware_device)
        fw_device_class.device_info = FirmwareDevice.device_info

        self.run_command = Mock()
        for target, value in (
            ("FirmwareDevice", fw_device_class),
            ("PTLock", Mock(return_value=Mock(is_locked=Mock(return_value=False)))),
            ("run_command", self.run_command),
            ("i2c_addr_found", lambda addr: addr in self.bus.attached),
        ):
            patcher = patch.object(check, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_loops(self, attached_per_loop):
        """Run one checker loop per entry; return the read counts and updater
        commands seen after each loop."""
        reads, updater_runs = [], []
        loops = iter(attached_per_loop)
        self.bus.attached = next(loops)

        def after_loop(_):
            reads.append(Counter(self.bus.reads))
            updater_runs.append([c.args[0] for c in self.run_command.call_args_list])
            try:
                self.bus.attached = next(loops)
            except StopIteration:
                raise StopLoop

        with patch.object(check, "sleep", side_effect=after_loop):
            with self.assertRaises(StopLoop):
                check.main()
        return reads, updater_runs

    def test_up_to_date_device_is_read_once_until_it_reappears(self):
        hub = self.bus.attach(HUB, "5.6", 9)

        reads, updater_runs = self.run_loops([hub, hub, hub, hub, {}, hub, hub])

        hub_reads = [r[HUB.name] for r in reads]
        self.assertGreater(hub_reads[0], 0)
        self.assertEqual(hub_reads[:5], [hub_reads[0]] * 5)
        self.assertGreater(hub_reads[5], hub_reads[0])
        self.assertEqual(hub_reads[6], hub_reads[5])
        self.assertEqual(updater_runs[-1], [])

    def test_outdated_device_runs_updater_once_until_it_reappears(self):
        hub = self.bus.attach(HUB, "5.4", 9)

        reads, updater_runs = self.run_loops([hub, hub, hub, {}, hub, hub])

        self.assertEqual([len(u) for u in updater_runs], [1, 1, 1, 1, 2, 2])
        self.assertIn("pt4_hub-v5.6-sch9-release.bin", updater_runs[-1][-1])
        self.assertEqual([r[HUB.name] for r in reads[:4]], [reads[0][HUB.name]] * 4)

    def test_other_plate_at_the_same_address_stops_being_read(self):
        # Foundation is probed first, so it finds Expansion not yet identified
        for attached, other, other_reads in (
            (FOUNDATION, EXPANSION, 1),
            (EXPANSION, FOUNDATION, 2),
        ):
            with self.subTest(attached=attached.name):
                self.setUp()
                plate = self.bus.attach(attached, "22.0", 3)

                reads, updater_runs = self.run_loops([plate] * 5)

                self.assertEqual(reads[-1][other.name], other_reads)
                self.assertEqual(reads[-1][attached.name], reads[0][attached.name])
                self.assertEqual(updater_runs[-1], [])

    def test_misread_part_name_does_not_hide_the_attached_plate(self):
        # 0x2222 read as 0x1111 (one bit shift) builds the Foundation entry
        plate = self.bus.attach(EXPANSION, "21.4", 3)
        misreads = [FOUNDATION]

        def firmware_device(device_enum):
            if device_enum == FOUNDATION and misreads:
                attached = self.bus.attached
                self.bus.attached = self.bus.attach(misreads.pop(), "21.4", 3)
                try:
                    device = self.bus.firmware_device(device_enum)
                finally:
                    self.bus.attached = attached
                return device
            return self.bus.firmware_device(device_enum)

        check.FirmwareDevice.side_effect = firmware_device

        _, updater_runs = self.run_loops([plate] * 3)

        self.assertEqual([len(u) for u in updater_runs], [1, 1, 1])
        self.assertIn("pt4_expansion_plate-v22.0-sch3-release.bin", updater_runs[-1][0])
        self.assertTrue(updater_runs[-1][0].endswith(" pt4_expansion_plate"))

    def test_other_plate_entry_is_marked_again_after_a_missed_ping(self):
        plate = self.bus.attach(FOUNDATION, "6.5", 3)
        pings = Counter()

        def i2c_addr_found(addr):
            pings[addr] += 1
            # loop 2: the Expansion entry's ping (the 4th at 0x04) is missed
            return addr in self.bus.attached and pings[addr] != 4

        with patch.object(check, "i2c_addr_found", i2c_addr_found):
            reads, _ = self.run_loops([plate] * 6)

        self.assertEqual([r[EXPANSION.name] for r in reads], [1, 1, 2, 2, 2, 2])

    def test_swapped_plate_is_checked_and_updated(self):
        foundation = self.bus.attach(FOUNDATION, "6.5", 3)
        expansion = self.bus.attach(EXPANSION, "21.4", 3)

        reads, updater_runs = self.run_loops(
            [foundation, foundation, {}, expansion, expansion, expansion]
        )

        self.assertEqual([len(u) for u in updater_runs], [0, 0, 0, 1, 1, 1])
        self.assertIn("pt4_expansion_plate-v22.0-sch3-release.bin", updater_runs[-1][0])
        self.assertTrue(updater_runs[-1][0].endswith(" pt4_expansion_plate"))
        self.assertEqual(reads[-1], reads[4])

    def test_plate_swapped_back_is_identified_again(self):
        foundation = self.bus.attach(FOUNDATION, "6.5", 3)
        expansion = self.bus.attach(EXPANSION, "22.0", 3)

        reads, updater_runs = self.run_loops(
            [foundation, {}, expansion, {}, foundation, foundation]
        )

        self.assertEqual(updater_runs[-1], [])
        self.assertGreater(reads[4][FOUNDATION.name], reads[3][FOUNDATION.name])

    def test_device_with_no_firmware_file_is_read_once(self):
        hub = self.bus.attach(HUB, "5.6", 7)

        reads, updater_runs = self.run_loops([hub] * 5)

        self.assertGreater(reads[0][HUB.name], 0)
        self.assertEqual([r[HUB.name] for r in reads], [reads[0][HUB.name]] * 5)
        self.assertEqual(updater_runs[-1], [])

    def test_transient_read_error_is_retried_next_loop(self):
        # Fail the first, then the second, version read of the first check
        for version_errors in ([OSError(121, "Remote I/O error")], [None, OSError()]):
            with self.subTest(version_errors=version_errors):
                self.setUp()
                hub = self.bus.attach(HUB, "5.4", 9, version_errors)

                reads, updater_runs = self.run_loops([hub] * 4)

                self.assertEqual([len(u) for u in updater_runs], [0, 1, 1, 1])
                self.assertEqual(reads[-1][HUB.name], reads[1][HUB.name])

    def test_transient_error_identifying_a_plate_is_retried_next_loop(self):
        plate = self.bus.attach(EXPANSION, "21.4", 3)
        failures = [OSError(121, "Remote I/O error")]

        def flaky_firmware_device(device_enum):
            if device_enum == EXPANSION and failures:
                raise failures.pop()
            return self.bus.firmware_device(device_enum)

        check.FirmwareDevice.side_effect = flaky_firmware_device

        _, updater_runs = self.run_loops([plate] * 4)

        self.assertEqual([len(u) for u in updater_runs], [0, 1, 1, 1])
