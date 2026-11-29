#!/usr/bin/env python3
"""Salda Smarty control panel: polls the unit over Modbus TCP and serves a web UI."""
import argparse
import json
import re
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from datetime import date, datetime
from urllib.parse import parse_qs, unquote, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import backup
from salda import history, mcbconf, unit
from salda.modbus import ModbusClient, ModbusError

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / 'static' / 'index.html'
THEME = ROOT / 'static' / 'salda-theme.css'   # the panel's look for Salda's admin pages
SALDA_PAGES = ROOT / '.cache' / 'salda-pages'
DATA = ROOT / 'data' / 'salda.sqlite3'


def tracked_settings(path=None):
    """Every setting a backup can restore (see backup.py), from the Modbus table.

    Without the table (it is Salda's document, not published with the code) the panel runs as
    usual, only without the settings-change history.
    """
    table = backup.load_table(path)
    if table is None:
        print(f'Settings-change history is off. {backup.MISSING_TABLE}', file=sys.stderr, flush=True)
        return {}
    return {kind: {a: r for a, r in table[kind].items() if backup.restorable(r)} for kind in backup.SETTINGS}


class Panel:
    """Keeps the latest unit snapshot fresh, logs what happens, and applies commands.

    With a `history` (salda/history.py) it also records every poll and, once a minute, reads the
    `tracked` settings ({kind: {address: Register}}) and records what changed.
    """

    SETTINGS_EVERY = 5   # read the (slow-changing) settings on every 5th poll
    SWEEP_SECONDS = 60   # read every tracked setting this often

    def __init__(self, client, interval=3.0, history=None, tracked=None, login_file=None):
        self.client = client
        self.interval = interval
        self.history = history
        self.tracked = tracked or {}
        self.login = mcbconf.SavedLogin(login_file) if login_file else None   # Salda admin password
        self._lock = threading.Lock()
        self._snapshot = {'ok': False, 'error': 'Connecting to the unit…', 'updated': None,
                          'data': None, 'settings': None, 'events': [], 'pin_saved': False}
        self._events = deque(maxlen=100)
        self._last_state = None
        self._last_alarms = set()
        self._pin = None     # typed by the user in the panel; kept in memory only
        self._stop = threading.Event()

    def _log(self, kind, text):
        self._events.append({'time': time.time(), 'kind': kind, 'text': text})

    def _track(self, data):
        if data['state'] != self._last_state:
            self._log('state', data['state_name'])
            self._last_state = data['state']
        active = {a['code']: a for a in data['alarms']}
        for code in sorted(active.keys() - self._last_alarms):
            self._log(active[code]['level'], f"{active[code]['label']} {active[code]['text']}")
        for code in sorted(self._last_alarms - active.keys()):
            self._log('cleared', f'{unit.ALARMS[code][0]} cleared')
        self._last_alarms = set(active)

    def refresh(self, settings=False):
        try:
            raw = unit.read_raw(self.client)
            new = {'data': unit.decode(*raw, now=datetime.now())}
            if settings:
                new['settings'] = unit.decode_settings(*unit.read_settings_raw(self.client))
        except ModbusError as e:
            with self._lock:
                self._snapshot = {**self._snapshot, 'ok': False, 'error': str(e)}
                return dict(self._snapshot)
        if self.history is not None:
            self.history.add(new['data'], time.time(), inputs=raw[1])
        with self._lock:
            self._track(new['data'])
            self._snapshot = {**self._snapshot, **new, 'ok': True, 'error': None, 'updated': time.time(),
                              'events': list(reversed(self._events))[:50], 'pin_saved': self._pin is not None}
            return dict(self._snapshot)

    def snapshot(self):
        with self._lock:
            return dict(self._snapshot)

    def command(self, action, value=None):
        if action == 'set':
            self._apply_settings(value)
        elif action == 'unlock':
            unit.unlock(self.client, value)
            self._pin = value
        elif action == 'forget_pin':
            self._pin = None
        else:
            unit.run_command(self.client, action, value)
        with self._lock:
            self._log('command', unit.describe(action, value))
        return self.refresh(settings=True)

    def _apply_settings(self, changes):
        snap = self.snapshot()
        if snap['settings'] is None or snap['data'] is None:
            snap = self.refresh(settings=True)
            if not snap['ok']:
                raise ModbusError(snap['error'])
        writes = unit.validate_settings(changes, snap['settings'])
        if any(field.level == 'adjuster' for field, _ in writes) and snap['data']['access_level'] < 1:
            if self._pin is None:
                raise unit.Locked('The unit is locked. Enter the adjuster PIN first.')
            unit.unlock(self.client, self._pin)
        unit.write_settings(self.client, writes)

    def alarm_history(self, page):
        return unit.read_alarm_history(self.client, page)

    def salda_func(self, fc, addr, n):
        """Answer one request from Salda's own pages (see salda/mcbconf.py)."""
        if fc not in mcbconf.WRITES:
            values = mcbconf.read(self.client, fc, addr, n)
            at = mcbconf.ACCESS_LEVEL - addr
            if fc == 4 and 0 <= at < n and self.login and self.login.level_read(self.client, values[at]):
                locked = values[at]
                for _ in range(3):          # the unit can take a moment to raise the level
                    values = mcbconf.read(self.client, fc, addr, n)
                    if values[at] > locked:
                        break
                    time.sleep(0.3)
                with self._lock:
                    self._log('command', 'Salda admin: logged in with the saved password' if values[at] > locked
                              else 'Salda admin: the saved password did not log in; type it in the page')
            return ''.join(f'{v};' for v in values)
        reply, text = mcbconf.write(self.client, fc, addr, n, login=self.login)
        with self._lock:
            self._log('command', text)
        return reply

    def sweep_settings(self):
        """Read every tracked setting and record what changed since the last sweep."""
        if self.history is None or not self.tracked:
            return []
        try:
            values = backup.read_all(self.client, self.tracked)
        except ModbusError:
            return []                    # the next sweep catches up
        changes = self.history.track(values, self.tracked, time.time())
        with self._lock:
            for c in changes:
                self._log('setting', f"Setting changed: {c['name']} ({history.label(c['kind'], c['addr'])}) "
                                     f"{c['old']} → {c['new']}")
        return changes

    def start(self):
        def loop():
            polls, next_sweep = 0, 0.0
            while not self._stop.is_set():
                try:
                    self.refresh(settings=polls % self.SETTINGS_EVERY == 0)
                    if time.monotonic() >= next_sweep:
                        next_sweep = time.monotonic() + self.SWEEP_SECONDS
                        self.sweep_settings()
                except Exception as e:
                    # Keep polling: a dead poller freezes the page and History while the web
                    # server still answers. The traceback goes to the service log.
                    traceback.print_exc()
                    with self._lock:
                        self._snapshot = {**self._snapshot, 'ok': False, 'error': f'Unexpected error: {e}'}
                polls += 1
                self._stop.wait(self.interval)
        threading.Thread(target=loop, name='poller', daemon=True).start()

    def stop(self):
        self._stop.set()


def make_handler(panel, pages=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body, content_type='application/json', filename=None):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            if filename:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def _history(self, path, query):
            """Recorded readings and settings changes (salda/history.py), as JSON or downloads."""
            q = {k: v[0] for k, v in parse_qs(query).items()}
            today = date.today().isoformat()
            try:
                if path == '/api/history':
                    return self._send(200, panel.history.query(int(q.get('hours', '24'))))
                if path == '/api/changes':
                    limit = int(q.get('limit', '100'))
                    before = int(q['before']) if 'before' in q else None
                    if not 1 <= limit <= 1000:
                        raise ValueError('limit must be 1-1000')
                    return self._send(200, {'changes': panel.history.changes(limit, before)})
                if path == '/api/export/readings.csv':
                    days = int(q.get('days', '30'))
                    if not 1 <= days <= 3660:
                        raise ValueError('days must be 1-3660')
                    body = panel.history.readings_csv(time.time() - days * 86400, time.time()).encode()
                    return self._send(200, body, 'text/csv; charset=utf-8', f'salda-readings-{today}.csv')
                if path == '/api/export/changes.csv':
                    body = panel.history.changes_csv().encode()
                    return self._send(200, body, 'text/csv; charset=utf-8', f'salda-changes-{today}.csv')
                if path == '/api/export/database':
                    with tempfile.TemporaryDirectory() as tmp:
                        copy = Path(tmp) / 'copy.sqlite3'
                        panel.history.copy_to(copy)
                        body = copy.read_bytes()
                    return self._send(200, body, 'application/vnd.sqlite3', f'salda-{today}.sqlite3')
            except ValueError as e:
                return self._send(400, {'error': str(e)})
            self._send(404, {'error': 'Not found'})

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path == '/api/state':
                self._send(200, panel.snapshot())
            elif (path in ('/api/history', '/api/changes') or path.startswith('/api/export/')) \
                    and panel.history is not None:
                self._history(path, url.query)
            elif path == '/api/alarm_history':
                try:
                    page = int(parse_qs(url.query).get('page', ['1'])[0])
                    self._send(200, {'page': page, 'events': panel.alarm_history(page)})
                except ValueError as e:
                    self._send(400, {'error': str(e)})
                except ModbusError as e:
                    self._send(502, {'error': str(e)})
            elif path in ('/', '/index.html'):
                self._send(200, INDEX.read_bytes(), 'text/html; charset=utf-8')
            elif path == '/salda-theme.css':
                self._send(200, THEME.read_bytes(), 'text/css; charset=utf-8')
            elif mcbconf.FUNC.match(unquote(path)):
                self._salda_func(unquote(path))
            elif path == '/salda':
                self._salda_redirect()
            elif path.startswith('/mcbconf/') and pages is not None:
                self._salda_page(unquote(path))
            else:
                self._send(404, {'error': 'Not found'})

        def _salda_func(self, path):
            req = mcbconf.parse(path)
            if req is None:
                return self._send(400, b'Bad request', 'text/plain')
            fc, addr, n = req
            # Salda's pages change the unit with plain GETs, so a write must come from the panel's
            # own pages; otherwise any web page you visit could change the unit with an <img src=...>.
            if fc in mcbconf.WRITES and self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin':
                return self._send(403, b"Writes are only accepted from the panel's own pages", 'text/plain')
            try:
                reply = panel.salda_func(fc, addr, n)
            except ModbusError as e:
                return self._send(504, str(e).encode(), 'text/plain')
            self._send(200, reply.encode(), 'text/plain')

        def _salda_redirect(self):
            # The page sends its requests to the "IP" in its URL: point it back at this panel.
            host = self.headers.get('Host', '')
            if not re.fullmatch(r'[\w.:\[\]-]+', host):
                host = f'localhost:{self.server.server_address[1]}'
            self.send_response(302)
            self.send_header('Location', f'/mcbconf/control/adjuster.htm#ip={host}|mb_id={getattr(panel.client, "unit", 1)}')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def _salda_page(self, path):
            try:
                found = pages.get(path)
            except OSError as e:
                return self._send(502, f"Couldn't download Salda's pages from mcb.salda.lt ({e})".encode(),
                                  'text/plain; charset=utf-8')
            if found is None:
                return self._send(404, {'error': 'Not found'})
            body, content_type = found
            if content_type.startswith('text/html'):
                body = mcbconf.with_theme(body)
            self._send(200, body, content_type)

        def do_POST(self):
            if self.path != '/api/command':
                return self._send(404, {'error': 'Not found'})
            # Requiring a JSON content type stops other web pages from posting commands
            # (browsers must ask permission first, and this server never grants it).
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                return self._send(415, {'error': 'Expected application/json'})
            length = int(self.headers.get('Content-Length') or 0)
            if length > 10_000:
                return self._send(413, {'error': 'Request too large'})
            try:
                req = json.loads(self.rfile.read(length) or b'{}')
            except json.JSONDecodeError:
                req = None
            if not isinstance(req, dict):
                return self._send(400, {'error': 'Malformed request'})
            try:
                snap = panel.command(req.get('action'), req.get('value'))
            except unit.Locked as e:
                return self._send(403, {'error': str(e)})
            except ValueError as e:
                return self._send(400, {'error': str(e)})
            except ModbusError as e:
                return self._send(502, {'error': str(e)})
            self._send(200, snap)

    return Handler


def lan_address(towards):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((towards, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--unit-host', default='192.168.68.249', help='MB-Gateway IP address')
    p.add_argument('--unit-port', type=int, default=502)
    p.add_argument('--unit-id', type=int, default=1, help='Modbus unit ID')
    p.add_argument('--host', default='0.0.0.0', help='address the panel listens on')
    p.add_argument('--port', type=int, default=8765)
    p.add_argument('--interval', type=float, default=3.0, help='seconds between polls')
    p.add_argument('--data', type=Path, default=DATA, help='SQLite file for readings and settings changes')
    args = p.parse_args()

    store = history.History(args.data)
    panel = Panel(ModbusClient(args.unit_host, args.unit_port, args.unit_id), args.interval,
                  history=store, tracked=tracked_settings(),
                  login_file=args.data.parent / 'salda-admin-login.json')
    # systemd stops the service with SIGTERM: exit through `finally` so the minute in progress is saved.
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    panel.start()
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(panel, mcbconf.PageCache(SALDA_PAGES)))
    print(f'Salda panel on http://localhost:{args.port}', flush=True)
    lan = lan_address(args.unit_host)
    if lan and args.host == '0.0.0.0':
        print(f'From your phone: http://{lan}:{args.port}', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        panel.stop()
        httpd.server_close()
        store.close()


if __name__ == '__main__':
    main()
