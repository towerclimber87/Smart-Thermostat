import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server
from native_app.api import ApiClient, ApiError


class SettingsPinTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.primary = Path(tmp.name) / 'panel-config.json'
        self.backup = Path(tmp.name) / 'panel-config.backup.json'
        mocks = patch.multiple(server, PANEL_CONFIG_FILE=self.primary, PANEL_CONFIG_BACKUP_FILE=self.backup)
        mocks.start()
        self.addCleanup(mocks.stop)
        mock = patch.object(server, '_read_thermostat_record', return_value={'thermostat': {}})
        mock.start()
        self.addCleanup(mock.stop)

    def save(self, code):
        server._write_panel_config_record({'security': {'settingsCode': code}, 'alarm': {'disarmCode': '7890'}}, allow_settings_pin_change=True)

    def test_saved_pin_only(self):
        self.save('1818')
        self.assertTrue(server._verify_settings_pin({'code':'1818'})['valid'])
        for pin in ['3762','7890','1234','181','١٨١٨',1818,None]:
            result = server._verify_settings_pin({'code':pin})
            self.assertFalse(result['valid'])
            self.assertNotIn('config', result)

    def test_latest_pin_used(self):
        self.save('1818')
        self.save('0123')
        self.assertFalse(server._verify_settings_pin({'code':'1818'})['valid'])
        self.assertEqual(server._verify_settings_pin({'code':'0123'})['config']['security']['settingsCode'], '0123')

    def test_backup_recovery(self):
        self.save('1818')
        self.primary.write_text('invalid')
        self.assertTrue(server._verify_settings_pin({'code':'1818'})['valid'])
        self.assertFalse(server._verify_settings_pin({'code':'3762'})['valid'])

    def test_corrupt_records_fail_closed(self):
        self.primary.write_text('invalid')
        self.backup.write_text('invalid')
        with self.assertRaises(RuntimeError):
            server._verify_settings_pin({'code':'3762'})

    def test_factory_setup_when_both_files_absent(self):
        self.assertTrue(server._verify_settings_pin({'code':'3762'})['valid'])
        self.assertFalse(server._verify_settings_pin({'code':'1818'})['valid'])
        self.assertFalse(self.primary.exists())

    def test_verification_is_read_only(self):
        self.save('1818')
        before = self.primary.read_bytes(), self.backup.read_bytes()
        server._verify_settings_pin({'code':'1818'})
        self.assertEqual(before, (self.primary.read_bytes(), self.backup.read_bytes()))

    def test_client_rejects_bad_response(self):
        api = ApiClient()
        for result in [{}, {'ok':True,'valid':'yes'}, {'ok':True,'valid':True}]:
            with patch.object(api,'post',return_value=result), self.assertRaises(ApiError):
                api.verify_settings_pin('1818')

    def test_client_does_not_swallow_connection_failure(self):
        api = ApiClient()
        with patch.object(api,'post',side_effect=ApiError('offline')), self.assertRaises(ApiError):
            api.verify_settings_pin('1818')


if __name__ == '__main__':
    unittest.main()
