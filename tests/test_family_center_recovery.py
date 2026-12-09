"""Family Center regression tests using the actual source methods, no hardware/network."""
import ast
import copy
import importlib.util
import io
import pathlib
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER = ast.parse((ROOT / 'server.py').read_text())
NATIVE = ast.parse((ROOT / 'native_app/main.py').read_text())


def server_fixture():
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 100.0
    cfg = {'url': 'http://test', 'apiKey': 'fcapi_test_key'}
    upstream = Mock(side_effect=lambda url, key, path: {'kids': [{'id': 1, 'name': 'Test', 'score': 42}]} if path.endswith('/kids') else {'privileges': []})
    ns = {'time': clock, '_FAMILY_CENTER_CACHE': None, '_FAMILY_CENTER_CACHE_LOCK': threading.RLock(),
          '_FAMILY_CENTER_FETCH_LOCK': threading.Lock(), '_FAMILY_CENTER_CACHE_TTL_SECONDS': 10.0,
          '_family_center_config': lambda: dict(cfg), '_deepcopy_json': copy.deepcopy,
          '_normalize_family_center_url': lambda x, **kw: x,
          '_normalize_family_center_api_key': lambda x, **kw: x,
          '_family_center_http_json': upstream, 'print': Mock()}
    names = {'_family_center_status_payload', '_family_center_fetch_payload', '_family_center_available_privileges'}
    mod = ast.Module(body=[x for x in SERVER.body if isinstance(x, ast.FunctionDef) and x.name in names], type_ignores=[])
    exec(compile(ast.fix_missing_locations(mod), '<server family>', 'exec'), ns)
    return ns, clock, cfg, upstream


class BackendTests(unittest.TestCase):
    def test_success_cache_uses_completion_time(self):
        ns, clock, cfg, upstream = server_fixture()
        def slow(url, key, path):
            clock.monotonic.return_value += 3
            return {'kids': []} if path.endswith('/kids') else {'privileges': []}
        upstream.side_effect = slow
        fetch = ns['_family_center_status_payload']
        self.assertTrue(fetch()['ok'])
        self.assertEqual(ns['_FAMILY_CENTER_CACHE'][0], 106)
        clock.monotonic.return_value = 115
        self.assertTrue(fetch()['ok'])
        self.assertEqual(upstream.call_count, 2)
        clock.monotonic.return_value = 116
        fetch()
        self.assertEqual(upstream.call_count, 4)

    def test_failure_not_cached_and_invalidates_previous_success(self):
        ns, clock, cfg, upstream = server_fixture()
        fetch = ns['_family_center_status_payload']
        self.assertTrue(fetch()['ok'])
        upstream.side_effect = TimeoutError('test')
        self.assertFalse(fetch(force=True)['ok'])
        self.assertIsNone(ns['_FAMILY_CENTER_CACHE'])
        upstream.side_effect = lambda u,k,p: {'kids': []} if p.endswith('/kids') else {'privileges': []}
        self.assertTrue(fetch()['ok'])
        self.assertEqual(upstream.call_count, 5)

    def test_full_key_identity_and_disable(self):
        ns, clock, cfg, upstream = server_fixture()
        fetch = ns['_family_center_status_payload']
        cfg['apiKey'] = 'fcapi_abcdef1'
        fetch()
        cfg['apiKey'] = 'fcapi_abcdef2'
        fetch()
        self.assertEqual(upstream.call_count, 4)
        cfg['apiKey'] = ''
        self.assertFalse(fetch()['configured'])
        self.assertIsNone(ns['_FAMILY_CENTER_CACHE'])

    def test_malformed_payload_is_not_empty_success(self):
        ns, clock, cfg, upstream = server_fixture()
        upstream.side_effect = None
        upstream.return_value = {}
        self.assertFalse(ns['_family_center_status_payload']()['ok'])
        self.assertIsNone(ns['_FAMILY_CENTER_CACHE'])

    def test_no_overlapping_upstream_fetches(self):
        ns, clock, cfg, upstream = server_fixture()
        with ns['_FAMILY_CENTER_FETCH_LOCK']:
            self.assertFalse(ns['_family_center_status_payload'](force=True)['ok'])
        upstream.assert_not_called()
        self.assertTrue(ns['_family_center_status_payload']()['ok'])

    def test_configuration_change_during_fetch(self):
        ns, clock, cfg, upstream = server_fixture()
        def changed(u,k,p):
            cfg['apiKey'] = 'fcapi_new'
            return {'kids': []} if p.endswith('/kids') else {'privileges': []}
        upstream.side_effect = changed
        self.assertFalse(ns['_family_center_status_payload']()['ok'])
        self.assertIsNone(ns['_FAMILY_CENTER_CACHE'])


def ui_fixture():
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 100.0
    cls = next(x for x in NATIVE.body if isinstance(x, ast.ClassDef) and x.name == 'ThermostatScreen')
    method = next(x for x in cls.body if isinstance(x, ast.FunctionDef) and x.name == 'refresh_family_center')
    ns = {'time': clock, 'trace_runtime': Mock()}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), '<ui family>', 'exec'), ns)
    obj = SimpleNamespace(_family_center_config_signature=None, _family_center_generation=0,
        _family_center_polling=False, _family_center_next_poll_at=0.0,
        _family_center_failures=0, _family_center_last_kids=[], _family_center_last_success_at=None,
        family_center_panel=Mock(), kid_device_lock_card=Mock(), position_family_center_panel=Mock(),
        kid_mode_active=Mock(return_value=True), run_async=Mock(), s=SimpleNamespace(api=Mock()))
    cfg = {'url': 'http://test', 'apiKey': 'fcapi_test'}
    obj.family_center_config = lambda: dict(cfg)
    obj.refresh = lambda **kw: ns['refresh_family_center'](obj, **kw)
    obj.callbacks = lambda: obj.run_async.call_args.args[2:4]
    return obj, clock, cfg


class UiTests(unittest.TestCase):
    def test_reconnect_retain_then_recover(self):
        obj, clock, cfg = ui_fixture()
        kids = [{'id': 1, 'score': 42, 'deviceLock': {'active': True}}]
        obj.refresh()
        obj.callbacks()[0]({'ok': True, 'configured': True, 'kids': kids})
        self.assertEqual(obj._family_center_next_poll_at, 115)
        clock.monotonic.return_value = 115
        obj.refresh()
        obj.callbacks()[1]('timeout')
        obj.family_center_panel.set_data.assert_called_with(kids, configured=True, error='Family Center refresh failed', connection='reconnecting')
        self.assertEqual(obj._family_center_next_poll_at, 120)
        clock.monotonic.return_value = 119
        obj.refresh()
        self.assertEqual(obj.run_async.call_count, 2)
        clock.monotonic.return_value = 120
        obj.refresh()
        obj.run_async.call_args.args[1]()
        obj.s.api.family_center_status.assert_called_with(refresh=True)
        obj.callbacks()[0]({'ok': True, 'configured': True, 'kids': []})
        obj.family_center_panel.set_data.assert_called_with([], configured=True)
        self.assertEqual(obj._family_center_failures, 0)

    def test_three_failures_show_unavailable_then_retry(self):
        obj, clock, cfg = ui_fixture()
        for i in range(3):
            obj.refresh()
            obj.callbacks()[0]({'ok': False, 'configured': True, 'kids': []})
            clock.monotonic.return_value = obj._family_center_next_poll_at
        obj.family_center_panel.set_data.assert_called_with([], configured=True, error='Family Center refresh failed', connection='unavailable')
        obj.refresh()
        obj.callbacks()[0]({'ok': True, 'configured': True, 'kids': []})
        self.assertEqual(obj._family_center_failures, 0)

    def test_invalid_response_not_live_and_one_request_at_time(self):
        obj, clock, cfg = ui_fixture()
        obj.refresh()
        obj.refresh(force=True)
        self.assertEqual(obj.run_async.call_count, 1)
        obj.callbacks()[0]({'configured': True, 'kids': []})
        self.assertEqual(obj._family_center_failures, 1)

    def test_disabled_and_reconfigured_pending_response_discarded(self):
        obj, clock, cfg = ui_fixture()
        obj.refresh()
        success, fail = obj.callbacks()
        cfg['apiKey'] = ''
        obj.refresh()
        cfg['apiKey'] = 'fcapi_new'
        obj.refresh()
        success({'ok': True, 'configured': True, 'kids': [{'id': 99}]})
        self.assertEqual(obj._family_center_last_kids, [])
        obj.refresh()
        self.assertEqual(obj.run_async.call_count, 2)

    def test_old_snapshot_expires(self):
        obj, clock, cfg = ui_fixture()
        obj.refresh()
        obj.callbacks()[0]({'ok': True, 'configured': True, 'kids': [{'id': 1}]})
        clock.monotonic.return_value = 161
        obj.refresh()
        obj.callbacks()[1]('timeout')
        obj.family_center_panel.set_data.assert_called_with([], configured=True, error='Family Center refresh failed', connection='unavailable')


class ClientTests(unittest.TestCase):
    def test_only_family_center_get_uses_extended_timeout(self):
        spec = importlib.util.spec_from_file_location('family_test_api', ROOT / 'native_app/api.py')
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        client = mod.ApiClient(timeout=1.5, family_center_timeout=12)
        class Response(io.BytesIO):
            pass
        with patch.object(mod.request, 'urlopen', side_effect=lambda *a, **kw: Response(b'{}')) as urlopen:
            client.family_center_status(refresh=True)
            self.assertEqual(urlopen.call_args.kwargs['timeout'], 12)
            self.assertTrue(urlopen.call_args.args[0].full_url.endswith('?refresh=1'))
            client.thermostat_status()
            self.assertEqual(urlopen.call_args.kwargs['timeout'], 1.5)


if __name__ == '__main__':
    unittest.main()
