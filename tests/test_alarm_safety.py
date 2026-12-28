"""Isolated alarm regression tests; no Qt, network, hardware or real PIN needed.

Run: python -m unittest discover -s tests -p test_alarm_safety.py -v
The production methods are compiled from the source to avoid starting the
appliance services or importing Qt on a development machine.
"""
import ast
import copy
import pathlib
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
NATIVE = ast.parse((ROOT / 'native_app/main.py').read_text())
SERVER = ast.parse((ROOT / 'server.py').read_text())
EID = 'alarm_control_panel.test'
PIN = '1234'  # synthetic test credential only


def load_methods(class_name, names, namespace):
    cls = next(x for x in NATIVE.body if isinstance(x, ast.ClassDef) and x.name == class_name)
    methods = [x for x in cls.body if isinstance(x, ast.FunctionDef) and x.name in names]
    assert len(methods) == len(names)
    node = ast.ClassDef(name=class_name, bases=[], keywords=[], body=methods, decorator_list=[])
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), '<native alarm methods>', 'exec'), namespace)
    return namespace[class_name]


def state_fixture():
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 100.0
    cls = load_methods('AppState', {'ha', 'alarm_connection_key', 'alarm_request', 'live_alarm_entity', 'fetch_alarm_state', 'apply_alarm_state'}, {
        'time': clock, 'ALARM_STATE_POLL_SECONDS': 5, 'trace_runtime': Mock(),
        'nested_get': lambda d, *keys, default=None: d.get(keys[0], {}).get(keys[1], default),
    })
    obj = cls()
    obj.config = {'integrations': {'homeAssistant': {'url': 'http://test', 'token': 'dummy', 'alarmEntity': {'entityId': EID, 'state': 'disarmed'}}}, 'alarm': {'disarmCode': PIN}}
    obj.api = Mock()
    obj._alarm_live = {}
    obj._alarm_live_key = None
    obj._alarm_last_request = 0.0
    obj.alarm_state_refreshed_at = 0.0
    return obj, clock


class LiveStateTests(unittest.TestCase):
    def test_saved_disarmed_is_never_authoritative(self):
        obj, _ = state_fixture()
        self.assertEqual(obj.live_alarm_entity()['state'], 'unknown')
        req = obj.alarm_request()
        obj.apply_alarm_state({'request': req, 'alarm': {'entityId': EID, 'state': 'armed_home'}})
        obj.config = copy.deepcopy(obj.config)
        self.assertEqual(obj.live_alarm_entity()['state'], 'armed_home')
        self.assertEqual(obj.ha()['alarmEntity']['state'], 'disarmed')

    def test_out_of_order_disarmed_response_rejected(self):
        obj, clock = state_fixture()
        old = obj.alarm_request()
        clock.monotonic.return_value = 101
        new = obj.alarm_request()
        obj.apply_alarm_state({'request': new, 'alarm': {'entityId': EID, 'state': 'armed_away'}})
        self.assertIsNone(obj.apply_alarm_state({'request': old, 'alarm': {'entityId': EID, 'state': 'disarmed'}}))
        self.assertEqual(obj.live_alarm_entity()['state'], 'armed_away')

    def test_missing_failed_and_wrong_entity_reads_unknown(self):
        for response in ({'alarms': []}, {'alarms': [{'entityId': 'alarm_control_panel.other', 'state': 'disarmed'}]}, RuntimeError('offline')):
            obj, _ = state_fixture()
            if isinstance(response, Exception):
                obj.api.post.side_effect = response
            else:
                obj.api.post.return_value = response
            self.assertEqual(obj.apply_alarm_state(obj.fetch_alarm_state())['state'], 'unknown')

    def test_stale_connection_and_expired_state(self):
        obj, clock = state_fixture()
        req = obj.alarm_request()
        obj.apply_alarm_state({'request': req, 'alarm': {'entityId': EID, 'state': 'disarmed'}})
        clock.monotonic.return_value = 116
        self.assertEqual(obj.live_alarm_entity()['state'], 'unknown')
        obj.ha()['token'] = 'changed'
        self.assertIsNone(obj.apply_alarm_state({'request': req, 'alarm': {'entityId': EID, 'state': 'disarmed'}}))


class KeypadTests(unittest.TestCase):
    def test_four_digits_do_not_send_until_explicit_confirmation(self):
        obj, _ = state_fixture()
        cls = load_methods('AlarmControlDialog', {'add_code_digit', 'confirm_disarm', 'invalid_disarm_code', 'backspace_code'}, {'time': time})
        dlg = cls()
        dlg.s = obj
        dlg.keypad_input_allowed = Mock(return_value=True)
        dlg.code_buffer = ''
        dlg.title = Mock()
        dlg.header_html = Mock()
        dlg.state_text = Mock()
        dlg.update_code_display = Mock()
        dlg.send_action = Mock()
        for digit in PIN:
            dlg.add_code_digit(digit)
        dlg.send_action.assert_not_called()
        dlg.confirm_disarm()
        dlg.send_action.assert_called_once()
        self.assertIs(dlg.send_action.call_args.kwargs['confirmation']['explicitSubmit'], True)
        self.assertEqual(dlg.code_buffer, '')
        dlg.confirm_disarm()
        self.assertEqual(dlg.send_action.call_count, 1)
        dlg.code_buffer = '9999'
        dlg.confirm_disarm()
        self.assertEqual(dlg.send_action.call_count, 1)
        self.assertEqual(dlg.code_buffer, '')
        dlg.keypad_input_allowed.return_value = False
        dlg.code_buffer = PIN
        dlg.confirm_disarm()
        self.assertEqual(dlg.send_action.call_count, 1)

    def test_render_clear_and_close_clear_pin(self):
        cls = load_methods('AlarmControlDialog', {'clear_body', 'prepare_for_close'}, {'trace_runtime': Mock()})
        dlg = cls()
        dlg.code_buffer = PIN
        dlg._keypad_active = True
        dlg._clear_layout = Mock()
        dlg.body = Mock()
        dlg.clear_body()
        self.assertEqual(dlg.code_buffer, '')
        self.assertFalse(dlg._keypad_active)
        dlg.code_buffer = PIN
        dlg._keypad_active = True
        dlg.countdown_timer = Mock()
        dlg.prepare_for_close('test')
        self.assertEqual(dlg.code_buffer, '')
        self.assertFalse(dlg._keypad_active)


class BackendTests(unittest.TestCase):
    def setUp(self):
        func = next(x for x in SERVER.body if isinstance(x, ast.FunctionDef) and x.name == '_call_alarm_service')
        self.read = Mock(side_effect=[{'entityId': EID, 'state': 'armed_home'}, {'entityId': EID, 'state': 'disarmed'}])
        self.post = Mock()
        self.audit = Mock()
        ns = {'time': time, '_read_panel_config_record': lambda: {'config': {'alarm': {'disarmCode': PIN}}}, '_audit_alarm_action': self.audit, '_fetch_ha_alarm_state': self.read, '_ha_json_request': self.post, '_invalidate_ha_state_cache': Mock(), '_require_ha_actions_available': Mock()}
        exec(compile(ast.Module(body=[func], type_ignores=[]), '<backend alarm service>', 'exec'), ns)
        self.call = ns['_call_alarm_service']
        self.confirm = {'method': 'keypad', 'explicitSubmit': True, 'digits': 4, 'confirmedAt': int(time.time()*1000)}

    def disarm(self, code=PIN, confirmation=None):
        return self.call('http://test', 'dummy', EID, 'disarm', code, self.confirm if confirmation is None else confirmation, 'test')

    def test_missing_explicit_wrong_and_expired_confirmation_rejected(self):
        for code, confirm in ((PIN, {}), (PIN, dict(self.confirm, explicitSubmit=False)), ('9999', self.confirm), ('', self.confirm), (PIN, dict(self.confirm, confirmedAt=1))):
            with self.assertRaises(ValueError):
                self.disarm(code, confirm)
        self.post.assert_not_called()

    def test_unknown_state_blocks_disarm(self):
        self.read.side_effect = None
        self.read.return_value = {'entityId': EID, 'state': 'unavailable'}
        with self.assertRaises(ValueError):
            self.disarm()
        self.post.assert_not_called()

    def test_already_disarmed_no_service_call(self):
        self.read.side_effect = None
        self.read.return_value = {'entityId': EID, 'state': 'disarmed'}
        self.assertTrue(self.disarm()['actionVerified'])
        self.post.assert_not_called()

    def test_valid_confirmed_disarm_one_service_call(self):
        result = self.disarm()
        self.assertEqual(result['state'], 'disarmed')
        self.assertTrue(result['actionVerified'])
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[3], '/api/services/alarm_control_panel/alarm_disarm')

    def test_post_verification_failure_never_claims_disarmed(self):
        self.read.side_effect = [{'entityId': EID, 'state': 'armed_home'}, RuntimeError('offline')]
        result = self.disarm()
        self.assertEqual(result['state'], 'unknown')
        self.assertFalse(result['actionVerified'])
        self.post.assert_called_once()

    def test_unchanged_state_not_success(self):
        self.read.side_effect = None
        self.read.return_value = {'entityId': EID, 'state': 'armed_home'}
        result = self.disarm()
        self.assertFalse(result['actionVerified'])
        self.assertEqual(result['state'], 'armed_home')

    def test_arm_pending_remains_supported(self):
        self.read.side_effect = None
        self.read.return_value = {'entityId': EID, 'state': 'arming'}
        result = self.call('http://test', 'dummy', EID, 'arm_away')
        self.assertTrue(result['actionVerified'])
        self.assertEqual(result['state'], 'arming')
        self.post.assert_called_once()


if __name__ == '__main__':
    unittest.main()
