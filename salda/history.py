"""Long-term record of the unit in SQLite: one row of readings per minute, and every settings change.

Readings are averaged over each minute from the panel's polls (mode, state, boost, filter days and
alarms keep the last value of the minute). The input registers the panel polls are stored with them
as JSON, so values the panel doesn't decode yet can still be analysed later.

Settings changes are found by comparing each sweep of the unit's settings with the last values
seen. Those survive restarts, so a change made while the panel was off is recorded at the next sweep.
"""
import csv
import io
import json
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

# Readings column -> its value in unit.decode()'s output.
COLUMNS = {
    'mode': lambda d: d['mode'],
    'state': lambda d: d['state'],
    'boost': lambda d: int(bool(d['boost']['active'])),
    'outdoor': lambda d: d['temperature']['outdoor'],
    'supply': lambda d: d['temperature']['supply'],
    'extract': lambda d: d['temperature']['extract'],
    'exhaust': lambda d: d['temperature']['exhaust'],
    'after_hx': lambda d: d['temperature']['after_hx'],
    'required': lambda d: d['required_supply'] if d['mode'] else None,   # meaningless in stand-by
    'supply_rh': lambda d: d['humidity']['supply'],
    'extract_rh': lambda d: d['humidity']['extract'],
    'supply_co2': lambda d: d['co2']['supply'],
    'extract_co2': lambda d: d['co2']['extract'],
    'supply_rpm': lambda d: d['air']['supply']['rpm'],
    'extract_rpm': lambda d: d['air']['extract']['rpm'],
    'supply_pct': lambda d: d['air']['supply']['percent'],
    'extract_pct': lambda d: d['air']['extract']['percent'],
    'supply_m3h': lambda d: d['air']['supply']['m3h'],
    'extract_m3h': lambda d: d['air']['extract']['m3h'],
    'supply_pa': lambda d: d['pressure']['supply'],
    'extract_pa': lambda d: d['pressure']['extract'],
    'bypass': lambda d: d['recovery']['bypass'],
    'efficiency': lambda d: d['recovery']['efficiency'],
    'filter_days': lambda d: d['filter_days_left'],
    'alarms': lambda d: ' '.join(a['label'] for a in d['alarms']),
}
LAST = {'mode', 'state', 'boost', 'filter_days', 'alarms'}   # the rest are averaged
GRAPH = ('outdoor', 'supply', 'extract', 'required', 'supply_m3h', 'extract_m3h', 'supply_pct', 'extract_pct')
MAX_HOURS = 24 * 366
POINTS = 720                                                  # at most this many points per graph

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS readings (
    t INTEGER PRIMARY KEY,   -- start of the minute, Unix time
    samples INTEGER,
    {', '.join(f'{c} {"TEXT" if c == "alarms" else "INTEGER" if c in LAST else "REAL"}' for c in COLUMNS)},
    inputs TEXT              -- every input register at the last poll of the minute, JSON
);
CREATE TABLE IF NOT EXISTS settings (kind TEXT, addr INTEGER, value INTEGER, PRIMARY KEY (kind, addr));
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, kind TEXT, addr INTEGER, name TEXT, hint TEXT,
    old INTEGER, new INTEGER
);
"""


def _scale(hint):
    """Register scale from the Modbus table's value column ("Value*0,1 °C" -> 0.1)."""
    m = re.search(r'\*\s*(0[.,]0*1)(?!\d)', hint or '')
    return float(m.group(1).replace(',', '.')) if m else None


def label(kind, addr):
    return f'HR{addr}' if kind == 'holding' else f'coil {addr}'


def _local(t):
    return datetime.fromtimestamp(t).isoformat(sep=' ', timespec='minutes')


class History:
    """Thread-safe: the poller adds, web requests read. `path=None` keeps everything in memory."""

    def __init__(self, path=None):
        if path is not None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(':memory:' if path is None else str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._minute = None

    # --- readings -----------------------------------------------------------------------------

    def add(self, data, t, inputs=None):
        """One poll's decoded state (unit.decode) and, optionally, its raw input registers."""
        minute = int(t) // 60 * 60
        with self._lock:
            if self._minute is not None and minute != self._minute:
                self._store_minute()
                self._minute = None
            if self._minute is None:
                self._minute, self._samples, self._sums, self._last, self._inputs = minute, 0, {}, {}, None
            self._samples += 1
            for col, get in COLUMNS.items():
                try:
                    value = get(data)
                except (KeyError, TypeError):
                    value = None
                if col in LAST:
                    self._last[col] = value
                elif value is not None:
                    total = self._sums.setdefault(col, [0.0, 0])
                    total[0] += value
                    total[1] += 1
            if inputs is not None:
                self._inputs = {str(a): v for a, v in sorted(inputs.items())}

    def _minute_row(self):
        row = {'t': self._minute, 'samples': self._samples}
        for col in COLUMNS:
            if col in LAST:
                row[col] = self._last.get(col)
            else:
                total, n = self._sums.get(col, (0.0, 0))
                row[col] = round(total / n, 2) if n else None
        row['inputs'] = None if self._inputs is None else json.dumps(self._inputs, separators=(',', ':'))
        return row

    def _store_minute(self):
        row = self._minute_row()
        cols = ', '.join(row)
        self._db.execute(f'INSERT OR REPLACE INTO readings ({cols}) VALUES ({", ".join("?" * len(row))})',
                         list(row.values()))
        self._db.commit()

    def rows(self, start, end):
        """Readings rows from `start` to `end` (Unix time), the minute in progress included."""
        with self._lock:
            found = {r['t']: dict(r) for r in self._db.execute(
                'SELECT * FROM readings WHERE t BETWEEN ? AND ? ORDER BY t', (start, end))}
            if self._minute is not None and start <= self._minute <= end:
                found[self._minute] = self._minute_row()
        return [found[t] for t in sorted(found)]

    def query(self, hours, now=None):
        """Graph data for the last `hours`: averages per bucket, at most POINTS buckets."""
        if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_HOURS:
            raise ValueError(f'The range must be a whole number of hours, 1-{MAX_HOURS}')
        now = time.time() if now is None else now
        step = max(60, -(-hours * 3600 // POINTS // 60) * 60)
        buckets = {}
        for row in self.rows(now - hours * 3600, now):
            bucket = buckets.setdefault(row['t'] // step * step, {c: [] for c in GRAPH})
            for col in GRAPH:
                if row[col] is not None:
                    bucket[col].append(row[col])
        out = {'hours': hours, 'step': step, 't': sorted(buckets)}
        for col in GRAPH:
            out[col] = [round(sum(v) / len(v), 2) if (v := buckets[t][col]) else None for t in out['t']]
        return out

    def readings_csv(self, start, end):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(['time', 'samples', *COLUMNS])
        for row in self.rows(start, end):
            writer.writerow([_local(row['t']), row['samples'], *('' if row[c] is None else row[c] for c in COLUMNS)])
        return out.getvalue()

    # --- settings -----------------------------------------------------------------------------

    def track(self, values, regs, t):
        """Compare one sweep ({kind: {address: value}}, None = unreadable) with the last values seen.
        Records and returns the changes; the very first sweep only sets the baseline."""
        with self._lock:
            last = {(k, a): v for k, a, v in self._db.execute('SELECT kind, addr, value FROM settings')}
            found = []
            for kind, table in values.items():
                for addr in sorted(table):
                    value = table[addr]
                    if value is None or last.get((kind, addr)) == value:
                        continue
                    if (kind, addr) in last:
                        reg = regs.get(kind, {}).get(addr)
                        found.append({'t': t, 'kind': kind, 'addr': addr, 'name': reg.name if reg else '',
                                      'hint': reg.values if reg else '', 'old': last[(kind, addr)], 'new': value})
                    self._db.execute('INSERT OR REPLACE INTO settings VALUES (?, ?, ?)', (kind, addr, value))
            self._db.executemany(
                'INSERT INTO changes (t, kind, addr, name, hint, old, new) VALUES (?, ?, ?, ?, ?, ?, ?)',
                [(c['t'], c['kind'], c['addr'], c['name'], c['hint'], c['old'], c['new']) for c in found])
            self._db.commit()
        return found

    def changes(self, limit=100, before=None):
        """Recorded changes, newest first; `before` is the id of the last one already shown."""
        with self._lock:
            rows = self._db.execute(
                'SELECT * FROM changes WHERE id < ? ORDER BY id DESC LIMIT ?',
                (before if before is not None else 2 ** 62, limit)).fetchall()
        return [{**dict(r), 'register': label(r['kind'], r['addr']), 'scale': _scale(r['hint'])} for r in rows]

    def changes_csv(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(['time', 'register', 'name', 'old', 'new', 'scale', 'values'])
        with self._lock:
            rows = self._db.execute('SELECT * FROM changes ORDER BY id').fetchall()
        for r in rows:
            writer.writerow([_local(r['t']), label(r['kind'], r['addr']), r['name'], r['old'], r['new'],
                             _scale(r['hint']) or '', r['hint']])
        return out.getvalue()

    # --- the file -----------------------------------------------------------------------------

    def copy_to(self, path):
        """A consistent copy of the whole database, the minute in progress included."""
        with self._lock:
            if self._minute is not None:
                self._store_minute()
            with sqlite3.connect(str(path)) as copy:
                self._db.backup(copy)

    def close(self):
        with self._lock:
            if self._minute is not None:
                self._store_minute()
                self._minute = None
            self._db.close()
