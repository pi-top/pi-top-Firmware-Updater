from os import path, remove
from pathlib import Path
from unittest import TestCase
from unittest.mock import ANY, MagicMock, patch

from pitop.common.common_ids import FirmwareDeviceID
from pitop.common.firmware_device import FirmwareDevice

from pt_fw_updater import update as pt_firmware_updater
from pt_fw_updater.core import notification_manager
from pt_fw_updater.core.firmware_file_object import FirmwareFileObject
from pt_fw_updater.core.firmware_updater import PTInvalidFirmwareFile

INTERVAL = 0.1


class PatchedTestCase(TestCase):
    def patch(self, *args, **kwargs):
        patcher = patch.object(*args, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def setUp(self):
        self.patch(pt_firmware_updater, "i2c_addr_found", return_value=True)
        self.patch(pt_firmware_updater, "PTLock", MagicMock())
        patcher = patch("pitop.common.firmware_device.I2CDevice")
        patcher.start()
        self.addCleanup(patcher.stop)


class FirmwareUpdaterFunctionsTestCase(PatchedTestCase):
    def test_main_fails_with_invalid_files(self):
        for _path in ("/tmp", "/tmp/not_existant_file"):
            with self.assertRaises(ValueError):
                pt_firmware_updater.main(device="pt4_hub", force=False, path=_path)

    def test_get_device_data_returns_tuple_with_correct_values(self):
        for device_str in ("pt4_hub", "pt4_foundation_plate", "pt4_expansion_plate"):
            device_enum, device_addr = pt_firmware_updater.get_device_data(device_str)
            self.assertTrue(isinstance(device_enum, FirmwareDeviceID))
            self.assertTrue((isinstance(device_addr, int)))

    def test_get_device_data_raises_error_on_incorrect_device(self):
        for device_str in ("hub", "qwe", 123):
            with self.assertRaises(AttributeError):
                pt_firmware_updater.get_device_data(device_str)

    def test_create_fw_device_raises_on_invalid_device_id(self):
        for device_id in ("hub", "qwe", 123):
            with self.assertRaises(AttributeError):
                pt_firmware_updater.create_firmware_device(device_id, INTERVAL)

    def test_create_fw_device_succeeds_if_connected(self):
        device_to_mock = FirmwareDeviceID.pt4_hub
        self.patch(
            FirmwareDevice,
            "get_part_name",
            return_value=FirmwareDevice.device_info.get(device_to_mock).get(
                "part_name"
            ),
        )

        fw_device = pt_firmware_updater.create_firmware_device(device_to_mock, INTERVAL)
        self.assertTrue(isinstance(fw_device, FirmwareDevice))

    def test_create_fw_updater_calls_create_fw_device(self):
        device_to_mock = FirmwareDeviceID.pt4_hub
        self.patch(
            FirmwareDevice,
            "get_part_name",
            return_value=FirmwareDevice.device_info.get(device_to_mock).get(
                "part_name"
            ),
        )

        self.patch(pt_firmware_updater.FirmwareUpdater, "set_current_device_info")

        with patch.object(
            pt_firmware_updater,
            "create_firmware_device",
            wraps=pt_firmware_updater.create_firmware_device,
        ) as wrapped_call:
            pt_firmware_updater.create_fw_updater_object(device_to_mock, INTERVAL)
            wrapped_call.assert_called_with(device_to_mock, INTERVAL)

    def test_create_fw_updater_raises_on_invalid_device_id(self):
        for device_id in ("hub", "qwe", 123):
            with self.assertRaises(AttributeError):
                pt_firmware_updater.create_fw_updater_object(device_id, INTERVAL)

    def test_create_fw_updater_succeeds_if_connected(self):
        device_to_mock = FirmwareDeviceID.pt4_hub
        self.patch(
            FirmwareDevice,
            "get_part_name",
            side_effect=[
                FirmwareDevice.device_info.get(device_to_mock).get("part_name")
            ],
        )
        self.patch(pt_firmware_updater.FirmwareUpdater, "set_current_device_info")

        fw_updater = pt_firmware_updater.create_fw_updater_object(
            device_to_mock, INTERVAL
        )
        self.assertTrue(isinstance(fw_updater, pt_firmware_updater.FirmwareUpdater))


class FirmwareUpdaterFlowsTestCase(PatchedTestCase):
    def setUp(self):
        super().setUp()
        self.device_to_mock = FirmwareDeviceID.pt4_hub
        self.path_to_fw_device = "/tmp/pt4_hub-v5.1-sch8-release.bin"
        self.path_to_fw_to_upgrade = "/tmp/pt4_hub-v5.2-sch8-release.bin"

        for f in (self.path_to_fw_device, self.path_to_fw_to_upgrade):
            Path(f).touch()

        # Mock internals
        self.patch(
            FirmwareDevice,
            "get_part_name",
            side_effect=[
                FirmwareDevice.device_info.get(self.device_to_mock).get("part_name")
            ],
        )
        updater_class = pt_firmware_updater.FirmwareUpdater
        self.patch(updater_class, "set_current_device_info")
        self.patch(updater_class, "install_updates", return_value=(True, False))
        self.patch(
            updater_class,
            "device_info",
            FirmwareFileObject.from_file(self.path_to_fw_device),
            create=True,
        )
        self.patch(updater_class, "fw_downloaded_successfully", return_value=False)
        self.send_notification_mock = self.patch(
            notification_manager, "send_notification", return_value="1"
        )
        self.patch(
            notification_manager.NotificationManager,
            "_NotificationManager__notification_ids",
            dict(),
        )

    def tearDown(self):
        for f in (self.path_to_fw_device, self.path_to_fw_to_upgrade):
            if path.isfile(f):
                remove(f)

    def test_downgrade_succeeds_with_force_parameter(self):
        kwargs = dict(
            device=self.device_to_mock.name,
            force=True,
            path=self.path_to_fw_device,
            notify_user=False,
        )
        try:
            pt_firmware_updater.main(**kwargs)
        except Exception as e:
            self.fail(f"Unexpected exception: {e}")

    def test_fails_when_trying_to_downgrade_without_force_parameter(self):
        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_device,
            notify_user=False,
        )

        with self.assertRaises(PTInvalidFirmwareFile):
            pt_firmware_updater.main(**kwargs)

    def test_notifies_user_if_notify_param_is_provided(self):
        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )

        pt_firmware_updater.main(**kwargs)
        self.send_notification_mock.assert_called_with(
            title="Firmware Device Update",
            text="There's a firmware update available\nfor your pi-top [4].",
            icon_name="messagebox_info",
            timeout=0,
            notification_id=-1,
            capture_notification_id=True,
            actions_manager=ANY,
        )

    def test_doesnt_update_if_user_rejects_notification(self):
        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )

        with patch.object(
            pt_firmware_updater, "apply_update", wraps=pt_firmware_updater.apply_update
        ) as wrapped_apply_update:
            pt_firmware_updater.main(**kwargs)
            wrapped_apply_update.assert_not_called()

    def test_updates_if_user_accepts_notification(self):
        self.send_notification_mock.return_value = "0\nOK"

        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )

        with patch.object(
            pt_firmware_updater, "apply_update", wraps=pt_firmware_updater.apply_update
        ) as wrapped_apply_update:
            pt_firmware_updater.main(**kwargs)
            wrapped_apply_update.assert_called_once()

    def test_notifies_user_if_update_failed(self):
        self.send_notification_mock.return_value = "0\nOK"
        self.patch(pt_firmware_updater, "apply_update", return_value=[False, False])

        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )

        pt_firmware_updater.main(**kwargs)
        text_fields = [
            "A problem was encountered while attempting",
            "to update your pi-top [4].",
            "Please reboot and try again.",
            "If you are repeatedly experiencing",
            "this issue, please contact pi-top support.",
        ]
        self.send_notification_mock.assert_called_with(
            title="Firmware Device Update",
            text="\n".join(text_fields),
            icon_name="messagebox_critical",
            timeout=0,
            notification_id=-1,
            capture_notification_id=False,
            actions_manager=ANY,
        )

    def test_notifies_user_if_update_succeeds(self):
        self.send_notification_mock.return_value = "0\nOK"
        self.patch(pt_firmware_updater, "apply_update", return_value=[True, False])

        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )
        pt_firmware_updater.main(**kwargs)
        self.send_notification_mock.assert_called_with(
            title="Firmware Device Update",
            text="Your pi-top [4] has been updated and is ready to use.",
            icon_name="vcs-normal",
            timeout=0,
            notification_id=-1,
            capture_notification_id=False,
            actions_manager=ANY,
        )

    def test_notifies_user_about_required_reboot(self):
        self.send_notification_mock.return_value = "0\nOK"
        self.patch(pt_firmware_updater, "apply_update", return_value=[True, True])

        kwargs = dict(
            device=self.device_to_mock.name,
            force=False,
            path=self.path_to_fw_to_upgrade,
            notify_user=True,
        )
        pt_firmware_updater.main(**kwargs)
        self.send_notification_mock.assert_called_with(
            title="Firmware Device Update",
            text="Reboot your pi-top [4] to apply changes.",
            icon_name="vcs-normal",
            timeout=0,
            notification_id=-1,
            capture_notification_id=False,
            actions_manager=ANY,
        )
