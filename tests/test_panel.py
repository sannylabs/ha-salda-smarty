"""Tests against an in-memory fake Modbus unit (never touches the real recuperator)."""
import json
import socketserver
import struct
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backup  # noqa: E402
import server  # noqa: E402
from salda import unit  # noqa: E402
from salda.history import History  # noqa: E402
from salda.modbus import ModbusClient, ModbusError  # noqa: E402


class FakeUnit:
    """Speaks Modbus TCP function codes 1-6 over dict-backed registers."""

    def __init__(self):
        self.hr, self.ir, self.coils, self.di = {}, {}, {}, {}
        self.writes = []
        self.reject = set()           # holding addresses that answer with an exception
        self.send_stale_reply = False  # send a reply with a wrong transaction id first
        self.malformed_reply = None    # bytes to answer the next request with instead
        self.pin = None                # writing this to HR198 raises the access level (IR106)
        fake = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                while True:
                    head = self._recv(7)
                    if not head:
                        return
                    tid, _, length, uid = struct.unpack('>HHHB', head)
                    resp = fake.answer(self._recv(length - 1))
                    if fake.send_stale_reply:
                        fake.send_stale_reply = False
                        self.request.sendall(struct.pack('>HHHB', (tid - 1) & 0xFFFF, 0, 3, uid) + b'\x03\x00\x00')
                    self.request.sendall(struct.pack('>HHHB', tid, 0, len(resp) + 1, uid) + resp)

            def _recv(self, n):
                buf = b''
                while len(buf) < n:
                    chunk = self.request.recv(n - len(buf))
                    if not chunk:
                        return b''
                    buf += chunk
                return buf

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, pdu):
        if self.malformed_reply is not None:
            reply, self.malformed_reply = self.malformed_reply, None
            return reply
        fc = pdu[0]
        addr, val = struct.unpack('>HH', pdu[1:5])
        if fc in (3, 4):
            table = self.hr if fc == 3 else self.ir
            data = struct.pack(f'>{val}h', *(table.get(a, 0) for a in range(addr, addr + val)))
            return bytes([fc, len(data)]) + data
        if fc in (1, 2):
            table = self.coils if fc == 1 else self.di
            bits = [table.get(a, 0) for a in range(addr, addr + val)]
            data = bytes(sum(b << i for i, b in enumerate(bits[k:k + 8])) for k in range(0, val, 8))
            return bytes([fc, len(data)]) + data
        if fc == 6:
            if addr in self.reject:
                return bytes([fc | 0x80, 2])
            value = struct.unpack('>h', pdu[3:5])[0]
            self.hr[addr] = value
            if addr == 198 and value == self.pin:
                self.ir[106] = 1
            self.writes.append(('hr', addr, value))
            return pdu
        if fc == 5:
            self.coils[addr] = int(val == 0xFF00)
            self.writes.append(('coil', addr, self.coils[addr]))
            return pdu
        return bytes([fc | 0x80, 1])

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeUnit()
        self.fake.hr.update({1: 1, 2: 210, 4: 0, 6: 225, 14: 1362, 15: 0})
        self.fake.ir.update({1: 1, 13: 0, 17: 225, 18: 176, 19: 177, 20: 0, 21: -130,
                             30: 89, 55: 2570, 56: 2281, 58: 611, 60: 129, 62: 563, 64: 90,
                             77: 112, 78: 225, 79: 315, 80: 450, 125: 78})
        self.mb = ModbusClient('127.0.0.1', self.fake.port, timeout=1)

    def tearDown(self):
        self.mb.close()
        self.fake.close()

    def state(self):
        return unit.decode(*unit.read_raw(self.mb))

    def test_decodes_live_values(self):
        s = self.state()
        self.assertEqual(s['state_name'], 'Building protection')
        self.assertEqual(s['temperature']['supply'], 17.6)
        self.assertEqual(s['temperature']['outdoor'], -13.0)
        self.assertIsNone(s['temperature']['exhaust'])
        self.assertEqual(s['active_setpoint'], 22.5)
        self.assertEqual(s['setpoints'], {'1': 22.5, '2': None, '3': 21.0})
        self.assertEqual(s['air']['supply'], {'rpm': 2570, 'percent': 61.1, 'm3h': 129})
        self.assertEqual(s['speed_flows'], [112, 225, 315, 450])
        self.assertEqual(s['pressure']['supply'], 0.0)
        self.assertEqual(s['pressure']['extract'], 0.0)
        self.assertIsNone(s['pressure']['supply_filter'])
        self.assertFalse(s['boost']['active'])
        self.assertEqual(s['alarms'], [])

    def test_decodes_duct_pressure_in_tenths(self):
        # Coil 141 = 0 means IR59/IR63 are in units of 0.1 Pa.
        self.fake.ir.update({59: 282, 63: 131, 112: 40, 115: 0, 118: 12, 129: 7})
        p = self.state()['pressure']
        self.assertEqual(p['supply'], 28.2)
        self.assertEqual(p['extract'], 13.1)
        self.assertEqual(p['supply_filter'], 40)
        self.assertIsNone(p['extract_filter'])
        self.assertEqual(p['heat_exchanger'], 12)
        self.assertEqual(p['supply_2'], 7)
        self.assertIsNone(p['dx_coil'])

    def test_duct_pressure_uses_whole_pascals_when_factor_is_on(self):
        self.fake.ir.update({59: 282, 63: 131})
        self.fake.coils[141] = 1
        p = self.state()['pressure']
        self.assertEqual(p['supply'], 282)
        self.assertEqual(p['extract'], 131)

    def test_decodes_active_alarms(self):
        self.fake.di.update({14: 1, 38: 1})
        alarms = self.state()['alarms']
        self.assertEqual([(a['label'], a['level']) for a in alarms], [('W.14', 'warning'), ('A.38', 'alarm')])

    def test_pre_heater_heats_only_with_both_control_output_and_power_line(self):
        # IR91 is the pre-heater control output (AO4), DI303 its power line (DO2). On the real unit a
        # forced 100 % output with the power line off gave no heat (P1 meter), so both must be on.
        self.fake.ir.update({91: 1000, 131: -24})
        self.fake.di.update({303: 1})
        self.assertEqual(self.state()['preheater'], {'on': True, 'demand': 100.0, 'power': True, 'target': -2.4})
        self.fake.di[303] = 0
        self.assertFalse(self.state()['preheater']['on'])
        self.fake.ir[91], self.fake.di[303] = 0, 1
        self.assertFalse(self.state()['preheater']['on'])

    def test_pre_heater_is_unknown_when_its_registers_were_not_read(self):
        # Home Assistant reads fewer register blocks and decodes with this same function.
        hr, ir, coils, di = unit.read_raw(self.mb)
        for addr in (*range(87, 93), 131):
            del ir[addr]
        del di[303]
        self.assertEqual(unit.decode(hr, ir, coils, di)['preheater'],
                         {'on': None, 'demand': None, 'power': None, 'target': None})

    def test_set_mode(self):
        unit.run_command(self.mb, 'set_mode', 3)
        self.assertEqual(self.fake.writes, [('hr', 1, 3)])

    def test_rejects_bad_values_without_writing(self):
        bad = [('set_mode', 4), ('set_mode', True), ('set_mode', '2'),
               ('set_setpoint', {'mode': 3, 'temp': None}),
               ('set_setpoint', {'mode': 1, 'temp': 31}),
               ('set_setpoint', {'mode': 1, 'temp': 15.5}),
               ('set_setpoint', 21), ('set_boost_minutes', 0), ('set_season', 5), ('format_disk', 1)]
        for action, value in bad:
            with self.subTest(action=action, value=value), self.assertRaises(ValueError):
                unit.run_command(self.mb, action, value)
        self.assertEqual(self.fake.writes, [])

    def test_setpoints_go_to_the_right_register(self):
        unit.run_command(self.mb, 'set_setpoint', {'mode': 3, 'temp': 21.5})
        unit.run_command(self.mb, 'set_setpoint', {'mode': 1, 'temp': 16})
        unit.run_command(self.mb, 'set_setpoint', {'mode': 2, 'temp': None})
        self.assertEqual(self.fake.writes, [('hr', 2, 215), ('hr', 6, 160), ('hr', 4, 0)])

    def test_boost_and_maintenance_writes(self):
        unit.run_command(self.mb, 'boost_start')
        unit.run_command(self.mb, 'boost_stop')
        unit.run_command(self.mb, 'set_boost_minutes', 30)
        unit.run_command(self.mb, 'reset_filters')
        unit.run_command(self.mb, 'reset_alarms')
        self.assertEqual(self.fake.writes, [('coil', 5, 1), ('coil', 5, 0), ('hr', 14, 1800),
                                            ('coil', 1, 1), ('hr', 202, 1)])

    def test_sync_clock_stages_time_then_applies_it(self):
        unit.run_command(self.mb, 'sync_clock', now=datetime(2026, 10, 21, 13, 51, 7))
        self.assertEqual(self.fake.writes, [('hr', 100, 26), ('hr', 101, 10), ('hr', 102, 21),
                                            ('hr', 104, 13), ('hr', 105, 51), ('hr', 106, 7),
                                            ('coil', 2, 1)])

    def test_clock_drift(self):
        self.fake.ir.update({4: 26, 5: 10, 6: 21, 8: 13, 9: 25, 10: 0})
        raw = unit.read_raw(self.mb)
        self.assertEqual(unit.decode(*raw, now=datetime(2026, 10, 21, 13, 51, 0))['clock_drift'], -1560)
        self.assertIsNone(unit.decode(*raw)['clock_drift'])
        self.fake.ir[5] = 0  # month 0: clock not set
        self.assertIsNone(unit.decode(*unit.read_raw(self.mb), now=datetime.now())['clock_drift'])

    def test_boost_shows_active_while_coil_is_set(self):
        self.fake.coils[5] = 1
        self.assertTrue(self.state()['boost']['active'])

    def test_device_exception_becomes_modbus_error(self):
        self.fake.reject.add(1)
        with self.assertRaises(ModbusError):
            unit.run_command(self.mb, 'set_mode', 2)

    def test_malformed_reply_becomes_modbus_error_and_the_next_request_works(self):
        # On 2026-11-26 the gateway answered with an exception flag but no exception code; the
        # IndexError that followed killed the panel's poller.
        for reply in (bytes([0x83]), b''):
            with self.subTest(reply=reply):
                self.fake.malformed_reply = reply
                with self.assertRaises(ModbusError):
                    self.mb.read_holding(1, 1)
                self.assertEqual(self.mb.read_input(18, 2), [176, 177])

    def test_skips_stale_reply_from_earlier_request(self):
        self.fake.send_stale_reply = True
        self.assertEqual(self.mb.read_input(18, 2), [176, 177])

    def test_unreachable_gateway_raises_modbus_error(self):
        port = self.fake.port
        self.fake.close()
        with self.assertRaises(ModbusError):
            ModbusClient('127.0.0.1', port, timeout=0.5).read_input(1, 1)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeUnit()
        self.fake.hr.update({16: 11, 17: 1, 29: 190, 41: -15,
                             250: 1, 251: 2, 252: -1, 253: 127, 254: 8, 255: 0,
                             256: -1, 258: 0,
                             450: 250, 451: 500, 452: 700, 453: 1000,
                             456: 250, 457: 500, 458: 700, 459: 1000})
        self.fake.coils[4] = 1
        self.mb = ModbusClient('127.0.0.1', self.fake.port, timeout=1)

    def tearDown(self):
        self.mb.close()
        self.fake.close()

    def settings(self):
        return unit.decode_settings(*unit.read_settings_raw(self.mb))

    def test_decodes_settings(self):
        s = self.settings()
        self.assertEqual(s['night_cooling.extract_start'], 19.0)
        self.assertTrue(s['night_cooling.enabled'])
        self.assertEqual(s['season.correction'], -1.5)
        self.assertEqual((s['week.1.state'], s['week.1.speed'], s['week.1.temp'], s['week.1.days']), (1, 2, 'auto', 127))
        self.assertEqual(s['week.2.state'], -1)
        self.assertEqual(s['week.2.temp'], 'eco')
        self.assertEqual(s['airflow.supply.2'], 50.0)

    def test_writes_settings_to_the_right_places(self):
        writes = unit.validate_settings({'week.2.state': 1, 'week.2.temp': 21.5, 'week.3.temp': 'auto',
                                         'night_cooling.enabled': False, 'season.correction': 2.5},
                                        self.settings())
        unit.write_settings(self.mb, writes)
        self.assertEqual(self.fake.writes, [('hr', 256, 1), ('hr', 258, 215), ('hr', 264, -1),
                                            ('coil', 4, 0), ('hr', 41, 25)])

    def test_rejects_bad_settings_without_writing(self):
        current = self.settings()
        bad = [{}, [], {'service.password': 1}, {'week.1.hour': 24}, {'week.1.temp': 'hot'},
               {'week.1.temp': 31}, {'night_cooling.enabled': 1}, {'week.1.days': 1.5},
               {'airflow.supply.2': 80}, {'airflow.extract.1': 60, 'airflow.extract.2': 55}]
        for changes in bad:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                unit.validate_settings(changes, current)
        self.assertEqual(self.fake.writes, [])

    def test_bypass_position_is_auto_or_a_percentage(self):
        self.assertEqual(unit.decode_settings({415: -1}, {})['bypass.position'], 'auto')
        self.assertEqual(unit.decode_settings({415: 375}, {})['bypass.position'], 37.5)
        writes = unit.validate_settings({'bypass.position': 'auto'}, {})
        self.assertEqual([(f.addr, raw, f.level) for f, raw in writes], [(415, -1, 'adjuster')])
        writes = unit.validate_settings({'bypass.position': 100}, {})
        self.assertEqual([(f.addr, raw) for f, raw in writes], [(415, 1000)])
        for bad in (101, -1, 'open', True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                unit.validate_settings({'bypass.position': bad}, {})

    def test_airflow_can_rise_together(self):
        writes = unit.validate_settings({'airflow.supply.3': 80, 'airflow.supply.4': 100}, self.settings())
        self.assertEqual([(f.addr, raw) for f, raw in writes], [(452, 800), (453, 1000)])

    def test_alarm_history_pages(self):
        self.fake.hr.update({331: 26, 332: 9, 333: 26, 334: 20, 335: 44, 336: 8})
        events = unit.read_alarm_history(self.mb, 1)
        self.assertEqual(events, [{'time': '2026-09-26 20:44', 'code': 8, 'label': 'W.08',
                                   'text': 'Warning! Too low supply temperature', 'level': 'warning'}])
        self.assertEqual(self.fake.writes, [])
        unit.read_alarm_history(self.mb, 3)
        self.assertEqual(self.fake.writes, [('hr', 330, 3), ('hr', 330, 1)])

    def test_unlock(self):
        self.fake.pin = 4321
        self.assertEqual(unit.unlock(self.mb, 4321), 1)
        self.fake.ir[106] = 0
        with self.assertRaises(ValueError):
            unit.unlock(self.mb, 1234)


# A few real settings to track (the panel tracks every restorable one), as parse_table reads them
# from Salda's Modbus table. Spelled out so the tests run without docs/modbus-table.txt.
TRACKED = {
    'holding': {
        2: backup.Register('holding', 2, 'HR_USER_CONFIG_COMFORT_MODE_TEMPERATURE_SET_POINT',
                           'Comfort mode temperature Set Point', '160..300*0,1 °C', 'User'),
        32: backup.Register('holding', 32, 'HR_NIGHT_COOLING_SETPOINT', 'Night cooling: Supply air setpoint',
                            '0-300*0,1°C', 'User'),
    },
    'coils': {4: backup.Register('coils', 4, 'COIL_NIGHT_COOLING_FUNCTION', 'Night cooling function',
                                 '0: Disabled, 1:Enabled', 'User')},
}


class WithoutModbusTableTests(unittest.TestCase):
    """Salda's Modbus table is their document and is not published with the code."""

    def test_panel_runs_without_settings_history(self):
        missing = Path(__file__).with_name('no-such-modbus-table.txt')
        with mock.patch('sys.stderr'):
            self.assertEqual(server.tracked_settings(missing), {})


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeUnit()
        self.fake.hr.update({1: 0, 2: 210, 6: 225, 14: 600, 32: 150})
        self.panel = server.Panel(ModbusClient('127.0.0.1', self.fake.port, timeout=1),
                                  history=History(), tracked=TRACKED)
        self.panel.refresh(settings=True)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.make_handler(self.panel))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.panel.client.close()
        self.fake.close()

    def post(self, body, content_type='application/json'):
        req = urllib.request.Request(f'{self.base}/api/command', data=json.dumps(body).encode(),
                                     headers={'Content-Type': content_type}, method='POST')
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_state_and_page(self):
        with urllib.request.urlopen(f'{self.base}/api/state') as r:
            snap = json.load(r)
        self.assertTrue(snap['ok'])
        self.assertEqual(snap['data']['mode_name'], 'Stand-by')
        with urllib.request.urlopen(self.base + '/') as r:
            self.assertIn(b'Salda Smarty', r.read())

    def test_poller_keeps_running_after_an_unexpected_error(self):
        # A dead poller leaves the page and History frozen while the web server still answers.
        panel = server.Panel(self.panel.client, interval=0.02)
        real_refresh, calls = panel.refresh, []

        def refresh(settings=False):
            calls.append(settings)
            if len(calls) == 1:
                raise RuntimeError('boom')
            return real_refresh(settings)

        with mock.patch.object(panel, 'refresh', side_effect=refresh):
            panel.start()
            for _ in range(100):
                if panel.snapshot()['ok']:
                    break
                time.sleep(0.02)
            panel.stop()
        self.assertGreater(len(calls), 1)
        self.assertTrue(panel.snapshot()['ok'])

    def test_command_writes_and_returns_fresh_state(self):
        status, snap = self.post({'action': 'set_mode', 'value': 2})
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.hr[1], 2)
        self.assertEqual(snap['data']['mode'], 2)

    def test_rejects_invalid_and_cross_site_posts(self):
        self.assertEqual(self.post({'action': 'set_mode', 'value': 9})[0], 400)
        self.assertEqual(self.post(['set_mode'])[0], 400)
        self.assertEqual(self.post({'action': 'set_mode', 'value': 2}, 'text/plain')[0], 415)
        self.assertEqual(self.fake.writes, [])

    def test_gateway_failure_is_reported(self):
        self.fake.reject.add(1)
        status, body = self.post({'action': 'set_mode', 'value': 1})
        self.assertEqual(status, 502)
        self.assertIn('rejected', body['error'])

    def get(self, path):
        with urllib.request.urlopen(f'{self.base}{path}') as r:
            return r.status, r.headers, r.read()

    def test_history_endpoint_returns_recorded_readings(self):
        body = json.loads(self.get('/api/history?hours=2')[2])
        self.assertEqual(body['hours'], 2)
        self.assertEqual(len(body['t']), 1)
        self.assertLessEqual({'outdoor', 'supply', 'extract', 'required', 'supply_m3h', 'extract_m3h'}, set(body))
        for bad in ('0', '9000', 'x'):
            with self.subTest(hours=bad), self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(f'{self.base}/api/history?hours={bad}')
            self.assertEqual(cm.exception.code, 400)

    def test_settings_sweep_records_changes_and_logs_them(self):
        self.panel.sweep_settings()                  # baseline
        self.fake.hr[32] = 155
        self.fake.coils[4] = 1
        self.panel.sweep_settings()
        changes = json.loads(self.get('/api/changes')[2])['changes']
        self.assertEqual([(c['register'], c['old'], c['new']) for c in changes], [('coil 4', 0, 1), ('HR32', 150, 155)])
        self.assertEqual(changes[1]['name'], 'Night cooling: Supply air setpoint')
        texts = [e['text'] for e in self.panel.refresh()['events']]
        self.assertIn('Setting changed: Night cooling: Supply air setpoint (HR32) 150 → 155', texts)

    def test_failed_sweep_is_skipped_quietly(self):
        port = self.fake.port
        self.panel.client.close()
        self.panel.client = ModbusClient('127.0.0.1', port + 1, timeout=0.3)   # nothing listens there
        self.assertEqual(self.panel.sweep_settings(), [])

    def test_exports(self):
        self.panel.sweep_settings()
        self.fake.hr[2] = 215
        self.panel.sweep_settings()
        status, headers, body = self.get('/api/export/readings.csv?days=1')
        self.assertEqual(headers['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('attachment', headers['Content-Disposition'])
        lines = body.decode().splitlines()
        self.assertTrue(lines[0].startswith('time,samples,mode,state'))
        self.assertEqual(len(lines), 2)
        self.assertIn('HR2,Comfort mode temperature Set Point,210,215', self.get('/api/export/changes.csv')[2].decode())
        status, headers, body = self.get('/api/export/database')
        self.assertTrue(body.startswith(b'SQLite format 3\x00'))
        self.assertIn('salda-', headers['Content-Disposition'])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(f'{self.base}/api/export/readings.csv?days=0')
        self.assertEqual(cm.exception.code, 400)


class PanelSettingsTests(HttpTests):
    """Settings, adjuster lock and the event log through the HTTP API."""

    def setUp(self):
        super().setUp()
        self.fake.hr.update({450: 250, 451: 500, 452: 700, 453: 1000})
        self.fake.pin = 4321
        self.panel.refresh(settings=True)

    def test_user_setting_saves(self):
        status, snap = self.post({'action': 'set', 'value': {'night_cooling.enabled': True}})
        self.assertEqual(status, 200)
        self.assertTrue(snap['settings']['night_cooling.enabled'])

    def test_adjuster_setting_needs_pin_when_locked(self):
        status, body = self.post({'action': 'set', 'value': {'airflow.supply.1': 30}})
        self.assertEqual(status, 403)
        self.assertEqual(self.fake.writes, [])

    def test_wrong_pin_is_refused(self):
        status, body = self.post({'action': 'unlock', 'value': 1111})
        self.assertEqual(status, 400)
        self.assertIn('PIN', body['error'])
        self.assertFalse(self.panel.snapshot()['pin_saved'])

    def test_saved_pin_unlocks_before_adjuster_write(self):
        self.assertEqual(self.post({'action': 'unlock', 'value': 4321})[0], 200)
        self.fake.ir[106] = 0          # the unit locks itself again later
        self.panel.refresh()
        self.fake.writes.clear()
        status, snap = self.post({'action': 'set', 'value': {'airflow.supply.1': 30}})
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.writes, [('hr', 198, 4321), ('hr', 450, 300)])
        self.assertEqual(snap['settings']['airflow.supply.1'], 30.0)
        visible = {k: v for k, v in snap.items() if k not in ('updated', 'events')}
        self.assertNotIn('4321', json.dumps(visible) + ' '.join(e['text'] for e in snap['events']))

    def test_event_log_records_commands_and_state_changes(self):
        self.post({'action': 'set_mode', 'value': 2})
        self.fake.ir[1] = 9            # unit reports "Closing dampers"
        snap = self.panel.refresh()
        texts = [e['text'] for e in snap['events']]
        self.assertEqual(texts[:2], ['Closing dampers', 'Mode set to Economy'])

    def test_alarm_history_endpoint(self):
        self.fake.hr.update({331: 26, 332: 9, 333: 26, 334: 20, 335: 44, 336: 8})
        with urllib.request.urlopen(f'{self.base}/api/alarm_history?page=1') as r:
            body = json.load(r)
        self.assertEqual(body['events'][0]['label'], 'W.08')


if __name__ == '__main__':
    unittest.main()
