"""Salda's own admin pages served by the panel (never touches the real unit or mcb.salda.lt)."""
import functools
import http.client
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402
from salda import mcbconf  # noqa: E402
from salda.modbus import ModbusError  # noqa: E402


class MemoryUnit:
    """Stands in for ModbusClient: dict-backed tables, refusals and an offline switch."""

    def __init__(self):
        self.hr, self.ir, self.coils, self.di = {}, {}, {}, {}
        self.writes = []
        self.refuse = set()        # (table, address) whose reads the unit answers with an exception
        self.refuse_write = set()  # ('hr' | 'coil', address) the unit won't let you change
        self.offline = False
        self.pins = {}             # password register (198 adjuster, 199 service) -> its password

    def _read(self, kind, table, addr, count):
        if self.offline:
            raise ModbusError('gateway not responding (timed out)')
        if any((kind, a) in self.refuse for a in range(addr, addr + count)):
            raise ModbusError('device rejected function 3 (exception code 2)')
        return [table.get(a, 0) for a in range(addr, addr + count)]

    def read_holding(self, addr, count):
        return self._read('hr', self.hr, addr, count)

    def read_input(self, addr, count):
        return self._read('ir', self.ir, addr, count)

    def read_coils(self, addr, count):
        return self._read('coil', self.coils, addr, count)

    def read_discrete(self, addr, count):
        return self._read('di', self.di, addr, count)

    def write_register(self, addr, value):
        if ('hr', addr) in self.refuse_write:
            raise ModbusError('device rejected function 6 (exception code 2)')
        self.hr[addr] = value
        self.writes.append(('hr', addr, value))
        if addr in (198, 199) and value == 0:
            self.ir[106] = 0                              # logout
        elif addr in (198, 199) and self.pins.get(addr) == value:
            self.ir[106] = {198: 1, 199: 2}[addr]          # access level

    def write_coil(self, addr, on):
        if ('coil', addr) in self.refuse_write:
            raise ModbusError('device rejected function 5 (exception code 2)')
        self.coils[addr] = int(on)
        self.writes.append(('coil', addr, int(on)))

    def close(self):
        pass


def serve(handler):
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class PanelServer(unittest.TestCase):
    pages = None

    def setUp(self):
        self.unit = MemoryUnit()
        self.unit.hr.update({32: 150, 33: 7, 38: -1})
        self.unit.ir.update({18: 209})
        self.unit.di.update({8: 1})
        self.tmp = tempfile.TemporaryDirectory()
        self.login_file = Path(self.tmp.name) / 'salda-admin-login.json'
        self.panel = server.Panel(self.unit, login_file=self.login_file)
        self.httpd = serve(server.make_handler(self.panel, self.pages))
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def get(self, path, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', path, headers=headers or {})
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, body.decode('latin-1'), r

    def page_write(self, path):
        """A write the way Salda's page sends it: a same-origin GET."""
        return self.get(path, {'Sec-Fetch-Site': 'same-origin'})

    def events(self):
        return [e['text'] for e in self.panel.refresh()['events']]


class FuncReadTests(PanelServer):
    def test_registers_come_back_semicolon_separated(self):
        self.assertEqual(self.get('/FUNC(4,1,3,32,2)')[1], '150;7;')
        self.assertEqual(self.get('/FUNC(4,1,4,18,1)')[1], '209;')

    def test_negative_registers_are_read_as_negative(self):
        # The page compares them with -1 ("Auto") and with its own value after a write.
        self.assertEqual(self.get('/FUNC(4,1,3,37,3)')[1], '0;-1;0;')
        self.unit.ir[131] = -294
        self.assertEqual(self.get('/FUNC(4,1,4,131,1)')[1], '-294;')

    def test_coils_and_discrete_inputs(self):
        self.assertEqual(self.get('/FUNC(4,1,2,7,3)')[1], '0;1;0;')
        self.assertEqual(self.get('/FUNC(4,1,1,4,1)')[1], '0;')

    def test_cache_busting_query_is_ignored(self):
        self.assertEqual(self.get('/FUNC(4,1,3,32,1)?_=1794734487546')[1], '150;')

    def test_refused_addresses_read_as_zero_so_the_page_does_not_stall(self):
        # The page only moves on once a block succeeds; one refused address must not block it.
        self.unit.refuse.add(('hr', 33))
        self.assertEqual(self.get('/FUNC(4,1,3,32,7)')[1], '150;0;0;0;0;0;-1;')

    def test_bad_requests_are_rejected(self):
        for path in ('/FUNC(4,1,7,1,1)', '/FUNC(4,1,3,1,0)', '/FUNC(4,1,3,1,126)', '/FUNC(4,1,6,1,65536)'):
            with self.subTest(path=path):
                self.assertEqual(self.page_write(path)[0], 400)
        self.assertEqual(self.unit.writes, [])

    def test_gateway_timeout_is_reported(self):
        self.unit.offline = True
        self.assertEqual(self.get('/FUNC(4,1,3,32,1)')[0], 504)


class FuncWriteTests(PanelServer):
    def test_register_write_is_logged_old_to_new(self):
        status, body, _ = self.page_write('/FUNC(4,1,6,32,155)')
        self.assertEqual((status, body), (200, '155;'))
        self.assertEqual(self.unit.writes, [('hr', 32, 155)])
        self.assertIn('Salda admin: HR32 150 → 155', self.events())

    def test_unsigned_values_are_written_as_signed_registers(self):
        # The page sends -1 as 65535 and expects that echoed back, then reads -1.
        status, body, _ = self.page_write('/FUNC(4,1,6,38,65535)')
        self.assertEqual((status, body), (200, '65535;'))
        self.assertEqual(self.get('/FUNC(4,1,3,38,1)')[1], '-1;')
        self.page_write('/FUNC(4,1,6,41,65516)')
        self.assertEqual(self.unit.hr[41], -20)

    def test_negative_values_are_logged_as_negative(self):
        self.page_write('/FUNC(4,1,6,38,1000)')
        self.page_write('/FUNC(4,1,6,38,65535)')
        texts = self.events()
        self.assertIn('Salda admin: HR38 -1 → 1000', texts)
        self.assertIn('Salda admin: HR38 1000 → -1', texts)

    def test_coil_write(self):
        status, body, _ = self.page_write('/FUNC(4,1,5,4,65280)')
        self.assertEqual((status, body), (200, '65280;'))
        self.assertEqual(self.unit.coils[4], 1)
        self.assertIn('Salda admin: coil 4 0 → 1', self.events())

    def test_passwords_are_written_but_never_logged(self):
        self.page_write('/FUNC(4,1,6,198,4321)')
        self.page_write('/FUNC(4,1,6,199,8765)')
        self.assertEqual(self.unit.writes, [('hr', 198, 4321), ('hr', 199, 8765)])
        snap = self.panel.refresh()
        texts = [e['text'] for e in snap['events']]
        self.assertIn('Salda admin: adjuster password entered', texts)
        self.assertIn('Salda admin: service password entered', texts)
        # Timestamps are left out: their digits could contain a PIN by chance.
        visible = json.dumps({k: v for k, v in snap.items() if k not in ('updated', 'events')}) + ' '.join(texts)
        self.assertNotIn('4321', visible)
        self.assertNotIn('8765', visible)

    def test_refused_write_answers_the_current_value(self):
        # The page then reads back and stops retrying instead of hammering the gateway.
        self.unit.refuse_write.add(('hr', 600))
        self.unit.hr[600] = 12
        status, body, _ = self.page_write('/FUNC(4,1,6,600,99)')
        self.assertEqual((status, body), (200, '12;'))
        self.assertIn('Salda admin: the unit refused to change HR600', self.events())

    def test_writes_from_other_websites_are_refused(self):
        # Without this, any web page you visit could change the unit with a plain <img src=...>.
        for site in ('cross-site', 'same-site', 'none'):
            with self.subTest(site=site):
                status, _, _ = self.get('/FUNC(4,1,6,32,155)', {'Sec-Fetch-Site': site})
                self.assertEqual(status, 403)
        self.assertEqual(self.unit.writes, [])


class SavedLoginTests(PanelServer):
    """The unit locks itself about an hour after a login; the panel logs the pages in again."""

    def setUp(self):
        super().setUp()
        self.unit.pins = {199: 4321}

    def page_reads_level(self):
        """The access level (IR106) as the page sees it in its usual IR100-109 block."""
        return self.get('/FUNC(4,1,4,100,10)')[1].split(';')[6]

    def log_in(self):
        self.page_write('/FUNC(4,1,6,199,4321)')
        return self.page_reads_level()

    def unit_locks(self):
        self.unit.ir[106], self.unit.hr[199] = 0, 0

    def test_password_is_saved_only_once_it_has_unlocked_the_unit(self):
        self.page_write('/FUNC(4,1,6,199,1111)')
        self.assertEqual(self.page_reads_level(), '0')
        self.assertFalse(self.login_file.exists())
        self.assertEqual(self.log_in(), '2')
        self.assertEqual(self.login_file.stat().st_mode & 0o777, 0o600)

    def test_locked_unit_is_logged_in_again_with_the_saved_password(self):
        self.log_in()
        self.unit_locks()
        self.unit.writes.clear()
        self.assertEqual(self.page_reads_level(), '2')
        self.assertEqual(self.unit.writes, [('hr', 199, 4321)])
        texts = self.events()
        self.assertIn('Salda admin: logged in with the saved password', texts)
        self.assertNotIn('4321', ' '.join(texts))

    def test_saved_password_survives_a_restart(self):
        self.log_in()
        self.unit_locks()
        panel = server.Panel(self.unit, login_file=self.login_file)
        self.assertEqual(panel.salda_func(4, 100, 10).split(';')[6], '2')

    def test_logout_forgets_the_saved_password(self):
        self.log_in()
        self.page_write('/FUNC(4,1,6,198,0)')
        self.page_write('/FUNC(4,1,6,199,0)')
        self.assertFalse(self.login_file.exists())
        self.assertEqual(self.page_reads_level(), '0')
        self.assertIn('Salda admin: logged out, saved password forgotten', self.events())

    def test_a_saved_password_that_stops_working_is_not_retried_on_every_read(self):
        self.log_in()
        self.unit_locks()
        self.unit.pins = {199: 9999}     # the password was changed on the unit
        self.unit.writes.clear()
        self.page_reads_level()
        self.page_reads_level()
        self.assertEqual(self.unit.writes, [('hr', 199, 4321)])


class FakeSaldaSite:
    """A local stand-in for mcb.salda.lt with a page that references scripts, styles and images."""

    FILES = {
        'mcbconf/control/adjuster.htm': '<head><script src="js/lib.js"></script><link href="css/s.css"></head>'
                                        '<a id="adjuster" href="adjuster.htm">A</a><a href="service.htm">S</a>'
                                        '<script src="../login.js"></script>ADJUSTER',
        'mcbconf/control/service.htm': '<script src="js/lib.js"></script>SERVICE',
        'mcbconf/control/js/lib.js': 'var x=1;',
        'mcbconf/control/css/s.css': 'body{background:url(img/bg.png)}',
        'mcbconf/control/css/img/bg.png': 'PNG',
    }

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        for name, text in self.FILES.items():
            path = Path(self.dir.name) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        self.httpd = serve(functools.partial(Quiet, directory=self.dir.name))
        self.base_url = f'http://127.0.0.1:{self.httpd.server_address[1]}/mcbconf/control/'

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.dir.cleanup()


class PageTests(PanelServer):
    def setUp(self):
        self.site = FakeSaldaSite()
        self.cache = tempfile.TemporaryDirectory()
        self.pages = mcbconf.PageCache(self.cache.name, base_url=self.site.base_url)
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.site.close()
        self.cache.cleanup()

    def test_pages_are_downloaded_once_then_served_without_the_site(self):
        status, body, r = self.get('/mcbconf/control/adjuster.htm')
        self.assertEqual((status, r.getheader('Content-Type')), (200, 'text/html; charset=utf-8'))
        self.assertIn('ADJUSTER', body)
        self.site.close()
        self.assertIn('SERVICE', self.get('/mcbconf/control/service.htm')[1])
        self.assertEqual(self.get('/mcbconf/control/js/lib.js')[1], 'var x=1;')
        self.assertEqual(self.get('/mcbconf/control/css/img/bg.png')[1], 'PNG')

    def test_pages_get_the_panel_theme_after_their_own_styles(self):
        body = self.get('/mcbconf/control/adjuster.htm')[1]
        link = '<link rel="stylesheet" href="/salda-theme.css">'
        self.assertLess(body.index('css/s.css'), body.index(link))
        self.assertLess(body.index(link), body.index('</head>'))
        # Only the served copy changes: the cached page and its scripts stay as Salda made them.
        self.assertNotIn(link, (Path(self.cache.name) / 'mcbconf/control/adjuster.htm').read_text())
        self.assertEqual(self.get('/mcbconf/control/js/lib.js')[1], 'var x=1;')

    def test_pages_link_back_to_the_panel(self):
        body = self.get('/mcbconf/control/adjuster.htm')[1]
        home = '<a id="salda-panel-home" href="/">'
        self.assertLess(body.index(home), body.index('<a id="adjuster"'))
        self.assertNotIn(home, (Path(self.cache.name) / 'mcbconf/control/adjuster.htm').read_text())

    def test_theme_stylesheet_is_served(self):
        status, body, r = self.get('/salda-theme.css')
        self.assertEqual((status, r.getheader('Content-Type')), (200, 'text/css; charset=utf-8'))
        self.assertIn('.info-container', body)

    def test_salda_link_points_the_page_at_this_panel(self):
        status, _, r = self.get('/salda', {'Host': '192.168.68.125:8765'})
        self.assertEqual(status, 302)
        self.assertEqual(r.getheader('Location'), '/mcbconf/control/adjuster.htm#ip=192.168.68.125:8765|mb_id=1')

    def test_files_outside_the_cache_are_not_served(self):
        for path in ('/mcbconf/control/../../../server.py', '/mcbconf/.complete'):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)

    def test_unreachable_salda_site_is_reported(self):
        self.site.close()
        status, body, _ = self.get('/mcbconf/control/adjuster.htm')
        self.assertEqual(status, 502)
        self.assertIn('mcb.salda.lt', body)

    def test_panel_links_to_salda_admin(self):
        self.assertIn('href="/salda"', self.get('/')[1])


if __name__ == '__main__':
    unittest.main()
