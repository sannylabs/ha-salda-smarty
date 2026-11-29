"""Salda's own gateway pages (Adjuster and Service space), served by the panel.

The pages live at mcb.salda.lt and are downloaded on first use into a local cache, never shipped
with the panel. They talk to "the gateway" with GET /FUNC(4,<unit>,<fc>,<address>,<count or value>)
and expect the values back as "v1;v2;...;". Salda's MB-Gateway answers that itself; the Waveshare
converter in front of this unit only speaks Modbus TCP, so the panel answers instead. Serving the
pages from the same address as those answers is what lets Chrome allow them: it blocks an http://
internet page (mcb.salda.lt) from calling addresses on the home network.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .modbus import ModbusError

BASE_URL = 'http://mcb.salda.lt/mcbconf/control/'
START_PAGES = ('adjuster.htm', 'service.htm')
TYPES = {'.htm': 'text/html; charset=utf-8', '.html': 'text/html; charset=utf-8',
         '.js': 'application/javascript', '.css': 'text/css', '.png': 'image/png', '.gif': 'image/gif'}

FUNC = re.compile(r'^/FUNC\((\d+),(\d+),(\d+),(\d+),(\d+)\)$')
READS = {1, 2, 3, 4}       # coils, discrete inputs, holding, input registers
WRITES = {5, 6}            # single coil, single register (the pages use 16 only if MULTI_WRITE is on)
PASSWORDS = {198: 'adjuster', 199: 'service'}   # password input registers: written, never logged
LEVELS = {198: 1, 199: 2}  # access level each password register unlocks
ACCESS_LEVEL = 106         # input register: 0 locked, 1 adjuster, 2 service


class SavedLogin:
    """The admin password, kept so the panel can log Salda's pages in by itself.

    The unit locks itself about an hour after each login and clears HR198/199. A password typed in
    the pages is saved (owner-only file, never logged) once the unit reports the access level it
    unlocks, and written again whenever a page finds the unit locked. The pages' Logout forgets it.
    """

    RETRY_SECONDS = 30     # a saved password that stopped working is not retried on every read

    def __init__(self, path):
        self.path = Path(path)
        self._pending = None
        self._next_try = 0.0
        self._lock = threading.Lock()

    def _load(self):
        try:
            saved = json.loads(self.path.read_text())
            return int(saved['register']), int(saved['value'])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self, addr, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
            json.dump({'register': addr, 'value': value}, f)
        os.chmod(tmp, 0o600)       # the mode above only applies to a new file
        os.replace(tmp, self.path)

    def typed(self, addr, value):
        """A password a page just wrote. Kept in memory until the unit shows it worked; 0 is a
        logout. Returns True if that removed a saved password."""
        with self._lock:
            self._pending = (addr, value) if value else None
            if value:
                return False
            try:
                self.path.unlink()
                return True
            except FileNotFoundError:
                return False

    def level_read(self, client, level):
        """Called with each access level a page reads: saves a pending password that worked, or
        writes the saved one to a locked unit. Returns True if it wrote the saved password."""
        with self._lock:
            if self._pending and level >= LEVELS[self._pending[0]]:
                self._save(*self._pending)
                self._pending = None
            saved = self._load()
            if saved is None or level >= LEVELS.get(saved[0], 2) or time.monotonic() < self._next_try:
                return False
            self._next_try = time.monotonic() + self.RETRY_SECONDS
        client.write_register(*saved)
        return True


class PageCache:
    """Salda's pages and everything they reference, downloaded once into `root`."""

    def __init__(self, root, base_url=BASE_URL):
        self.root = Path(root)
        self.base_url = base_url
        self._lock = threading.Lock()

    def _download(self):
        top = '/' + urlsplit(self.base_url).path.strip('/').split('/')[0] + '/'
        queue, seen = [urljoin(self.base_url, page) for page in START_PAGES], set()
        while queue:
            url = queue.pop()
            path = urlsplit(url).path
            if path in seen or not path.startswith(top):
                continue
            seen.add(path)
            try:
                with urllib.request.urlopen(url, timeout=15) as r:
                    data = r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:       # Salda's own site lacks ../login.js too
                    continue
                raise
            dest = self.root / path.lstrip('/')
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            text = data.decode('latin-1')
            if path.endswith(('.htm', '.html')):
                refs = re.findall(r'(?:src|href)="([^"#:]+)"', text, re.I)
            elif path.endswith('.css'):
                refs = re.findall(r'url\(\s*[\'"]?([^\'")]+)', text, re.I)
            else:
                refs = []
            queue += [urljoin(url, ref) for ref in refs]
        (self.root / '.complete').touch()

    def get(self, path):
        """(bytes, content type) of a cached file, or None. Raises OSError if the site can't be reached."""
        with self._lock:
            if not (self.root / '.complete').exists():
                self._download()
        root = self.root.resolve()
        file = (root / path.lstrip('/')).resolve()
        if root not in file.parents or not file.is_file() or file.name.startswith('.'):
            return None
        return file.read_bytes(), TYPES.get(file.suffix, 'application/octet-stream')


THEME_LINK = b'<link rel="stylesheet" href="/salda-theme.css">'
HOME_LINK = b'<a id="salda-panel-home" href="/">&larr; Salda panel</a>'


def with_theme(html):
    """A page with the panel's stylesheet linked after Salda's own (static/salda-theme.css) and a
    link back to the panel before the Adjuster / Service space links. Only the served copy
    changes; the cached page and its scripts stay as Salda made them."""
    html = re.sub(rb'(?i)</head>', lambda m: THEME_LINK + m.group(0), html, count=1)
    return re.sub(rb'<a id="adjuster"', lambda m: HOME_LINK + m.group(0), html, count=1)


def parse(path):
    """(fc, address, count or value) of a valid /FUNC(...) request, or None."""
    m = FUNC.match(path)
    if not m:
        return None
    _, _, fc, addr, n = map(int, m.groups())
    if fc in READS and 1 <= n <= 125 or fc in WRITES and n <= 0xFFFF:
        return fc, addr, n
    return None


def _signed(value):
    value &= 0xFFFF
    return value - 0x10000 if value > 0x7FFF else value


def _read_block(client, fc, addr, count):
    if fc == 3:
        return [_signed(v) for v in client.read_holding(addr, count)]
    if fc == 4:
        return [_signed(v) for v in client.read_input(addr, count)]
    if fc == 1:
        return client.read_coils(addr, count)
    return client.read_discrete(addr, count)


def _refused(error):
    return 'rejected' in str(error)


def read(client, fc, addr, count):
    """Values as the pages expect them: registers signed, so "Auto" reads as -1 and a value the page
    just wrote reads back as the page holds it. Addresses the unit refuses read as 0:
    the pages wait on a block until it succeeds, so one refused address would stall them."""
    try:
        return _read_block(client, fc, addr, count)
    except ModbusError as e:
        if not _refused(e):
            raise
    values = []
    for a in range(addr, addr + count):
        try:
            values += _read_block(client, fc, a, 1)
        except ModbusError as e:
            if not _refused(e):
                raise
            values.append(0)
    return values


def write(client, fc, addr, value, login=None):
    """Write one coil or register as the pages send it. Returns (reply, event log line).
    With a SavedLogin, passwords that work are remembered and a logout forgets them."""
    coil = fc == 5
    what = f'coil {addr}' if coil else f'HR{addr}'
    password = None if coil else PASSWORDS.get(addr)
    old = None if password else _read_block(client, 1 if coil else 3, addr, 1)[0]
    try:
        if coil:
            client.write_coil(addr, value != 0)
        else:
            client.write_register(addr, value - 0x10000 if value > 0x7FFF else value)
    except ModbusError as e:
        if not _refused(e):
            raise
        # Answer with what the unit holds (unsigned, as the page sent it); the page reads it back
        # and stops retrying.
        current = _read_block(client, 1 if coil else 3, addr, 1)[0]
        return f'{current & 0xFFFF};', f'Salda admin: the unit refused to change {what}'
    if password:
        forgotten = login is not None and login.typed(addr, value)
        if value == 0:
            return f'{value};', 'Salda admin: logged out' + (', saved password forgotten' if forgotten else '')
        return f'{value};', f'Salda admin: {password} password entered'
    new = int(value != 0) if coil else _signed(value)
    return f'{value};', f'Salda admin: {what} {old} → {new}'
