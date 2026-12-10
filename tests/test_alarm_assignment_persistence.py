"""Exercise real configuration writes in an isolated temporary directory."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import server

ALARM_A = 'alarm_control_panel.test_a'
ALARM_B = 'alarm_control_panel.test_b'


def alarm(eid):
    return {'entityId': eid, 'domain': 'alarm_control_panel', 'name': eid, 'state': 'disarmed'}


class ConfigPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.primary = Path(self.tmp.name) / 'panel-config.json'
        self.backup = Path(self.tmp.name) / 'panel-config.backup.json'
        mocks = patch.multiple(server, PANEL_CONFIG_FILE=self.primary, PANEL_CONFIG_BACKUP_FILE=self.backup)
        mocks.start()
        self.addCleanup(mocks.stop)
        thermostat = patch.object(server, '_read_thermostat_record', return_value={'thermostat': {}})
        thermostat.start()
        self.addCleanup(thermostat.stop)
        self.initial = {'alarm': {'disarmCode': '1111'}, 'security': {'settingsCode': '2222'},
                        'integrations': {'homeAssistant': {'url': 'http://test', 'token': 'dummy', 'alarmEntity': alarm(ALARM_A), 'alarmAvailableEntities': [alarm(ALARM_A)]}},
                        'blinds': {'rooms': {'bedroom': {'blinds': []}}}}
        server._write_panel_config_record(copy.deepcopy(self.initial))

    def current(self):
        return server._read_panel_config_record()['config']

    def test_stale_and_partial_saves_keep_alarm_and_pin(self):
        stale = {'alarm': {'disarmCode': ''}, 'integrations': {'homeAssistant': {'alarmEntity': None, 'alarmAvailableEntities': []}}}
        server._write_panel_config_record(stale)
        self.assertEqual(self.current()['integrations']['homeAssistant']['alarmEntity']['entityId'], ALARM_A)
        self.assertEqual(self.current()['alarm']['disarmCode'], '1111')
        self.assertEqual(self.current()['blinds'], self.initial['blinds'])
        self.assertEqual(self.current()['integrations']['homeAssistant']['token'], 'dummy')

    def test_assignment_survives_stale_nonsecurity_write(self):
        with patch.object(server, '_fetch_ha_alarm_state', return_value=alarm(ALARM_B)) as lookup:
            result = server._alarm_assignment_payload({'entityId': ALARM_B})
            lookup.assert_called_once_with('http://test', 'dummy', ALARM_B)
        self.assertEqual(result['alarmEntity']['entityId'], ALARM_B)
        server._write_panel_config_record(copy.deepcopy(self.initial))
        self.assertEqual(self.current()['integrations']['homeAssistant']['alarmEntity']['entityId'], ALARM_B)
        self.assertEqual(self.current()['alarm']['disarmCode'], '1111')

    def test_invalid_and_offline_assignment_do_not_write(self):
        before = self.primary.read_bytes()
        with self.assertRaises(ValueError):
            server._alarm_assignment_payload({'entityId': 'switch.test'})
        with patch.object(server, '_fetch_ha_alarm_state', side_effect=RuntimeError('offline')):
            with self.assertRaises(RuntimeError):
                server._alarm_assignment_payload({'entityId': ALARM_B})
        self.assertEqual(self.primary.read_bytes(), before)

    def test_explicit_pin_change_and_full_restore(self):
        updated = copy.deepcopy(self.initial)
        updated['alarm']['disarmCode'] = '3333'
        server._write_panel_config_record(updated, allow_alarm_code=True)
        self.assertEqual(self.current()['alarm']['disarmCode'], '3333')
        restored = copy.deepcopy(self.initial)
        restored['integrations']['homeAssistant']['alarmEntity'] = None
        server._write_panel_config_record(restored, full_restore=True)
        self.assertIsNone(self.current()['integrations']['homeAssistant']['alarmEntity'])
        self.assertEqual(self.current()['alarm']['disarmCode'], '1111')

    def test_empty_or_invalid_primary_uses_backup(self):
        for bad in ({'version': 999, 'config': {}}, {'version': 'not an integer', 'config': self.initial}):
            self.primary.write_text(json.dumps(bad))
            self.assertEqual(self.current()['integrations']['homeAssistant']['alarmEntity']['entityId'], ALARM_A)


if __name__ == '__main__':
    unittest.main()
