#!/usr/bin/env python3
"""Back up every register of the Salda unit to a file, compare, and restore the settings.

  python3 backup.py export [FILE]          read every register in the Modbus table (read-only)
  python3 backup.py compare FILE           what differs between FILE and the unit now
  python3 backup.py restore FILE           show what a restore would write (writes nothing)
  python3 backup.py restore FILE --apply   write the saved settings back

Restore writes only settings whose value differs from the backup. It never writes commands
("1: Activate" in the table: restart, save, factory reset, filter reset, boost...), passwords, the
clock, alarm status or the alarm log, live values from expansion modules, or manufacturer registers.
Adjuster and service settings need the unit unlocked first (type the password in Salda admin).
"""
import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from salda.modbus import ModbusClient, ModbusError

ROOT = Path(__file__).resolve().parent
# Salda's "MCB Modbus table" as text. It is Salda's document, so it is not published with the code.
TABLE = ROOT / 'docs' / 'modbus-table.txt'
MISSING_TABLE = ("docs/modbus-table.txt not found. It is Salda's document and is not published with the "
                 "code: get Salda's \"MCB Modbus table\" spreadsheet (.xlsx) and run "
                 "python3 docs/dump_xlsx.py <table>.xlsx > docs/modbus-table.txt")
BACKUPS = ROOT / 'backups'

SHEETS = {'Holding registers': 'holding', 'Coils': 'coils', 'Input register': 'inputs', 'Discrete inputs': 'discrete'}
LEVELS = ('User', 'Adjuster', 'Service')          # index = access level the unit reports in IR106
ACCESS = ('Locked', 'Adjuster', 'Service')
READERS = {'holding': 'read_holding', 'coils': 'read_coils', 'inputs': 'read_input', 'discrete': 'read_discrete'}
MAX_BLOCK = {'holding': 100, 'inputs': 100, 'coils': 400, 'discrete': 400}
SETTINGS = ('holding', 'coils')                   # the writable tables

# Holding registers the unit (or the factory) manages: never written back.
NEVER_RESTORE = (set(range(100, 108))             # clock staging, boost time left
                 | {198, 199}                     # password inputs
                 | {200, 201}                     # alarm / warning status
                 | set(range(330, 391))           # alarm log page and entries
                 | set(range(820, 829))           # live values from a remote expansion module
                 | set(range(850, 864)))          # manufacturer: clear memory, calibration, PUK, test mode, AHU ID
# The unit keeps the last password typed in these, readable by anyone: never store or show them.
SECRET = {198, 199}


class Locked(Exception):
    """The unit's access level is too low for some of the settings to restore."""


@dataclass(frozen=True)
class Register:
    kind: str
    addr: int
    define: str
    name: str
    values: str
    level: str

    @property
    def command(self):
        return re.search(r'1\s*:\s*Activate', self.values, re.I) is not None


def restorable(reg):
    return (reg.kind in SETTINGS and not reg.command
            and not (reg.kind == 'holding' and reg.addr in NEVER_RESTORE))


@dataclass
class Change:
    reg: Register
    saved: int
    now: int

    @property
    def restorable(self):
        return restorable(self.reg)


@dataclass
class Result:
    written: int
    failed: list


def load_table(path=None):
    """Salda's Modbus table (default TABLE), parsed; None if the file is not there."""
    path = Path(path) if path else TABLE
    if not path.exists():
        return None
    return parse_table(path.read_text(encoding='utf-8'))


def parse_table(text):
    """Registers per table from the text dump of 'MCB 1.30 Modbus table' (docs/dump_xlsx.py)."""
    regs = {kind: {} for kind in SHEETS.values()}
    kind = None
    for line in text.splitlines():
        sheet = re.match(r'=+ (.+?) xl/', line)
        if sheet:
            kind = SHEETS.get(sheet.group(1).strip())
            continue
        f = [part.strip() for part in line.split(' | ')]
        if kind is None or len(f) < 4 or not re.fullmatch(r'\d+(\.0)?', f[2]) or f[3].lower().startswith('reserv'):
            continue
        addr = int(float(f[2]))
        level = next((part for part in f[4:] if part in LEVELS), 'User')
        regs[kind][addr] = Register(kind, addr, f[1], f[3], f[4] if len(f) > 4 else '', level)
    return regs


def _blocks(addrs, max_count, max_gap=16):
    addrs = sorted(addrs)
    out, start, prev = [], addrs[0], addrs[0]
    for a in addrs[1:]:
        if a - prev > max_gap or a - start >= max_count:
            out.append((start, prev - start + 1))
            start = a
        prev = a
    out.append((start, prev - start + 1))
    return out


def _refused(error):
    return 'rejected' in str(error)


def read_all(client, regs):
    """{table: {address: value}} for every register in the table; None where the unit refuses."""
    data = {}
    for kind, table in regs.items():
        read, values = getattr(client, READERS[kind]), {}
        if kind == 'holding':
            table = {a: r for a, r in table.items() if a not in SECRET}
        for start, count in _blocks(table, MAX_BLOCK[kind]) if table else []:
            try:
                got = read(start, count)
            except ModbusError as e:
                if not _refused(e):
                    raise
                got = []
                for a in range(start, start + count):
                    try:
                        got += read(a, 1)
                    except ModbusError as e1:
                        if not _refused(e1):
                            raise
                        got.append(None)
            values.update({a: v for a, v in zip(range(start, start + count), got) if a in table})
        data[kind] = values
    return data


def snapshot(client, regs, gateway):
    data = read_all(client, regs)
    snap = {'format': 1, 'created': datetime.now().isoformat(timespec='seconds'), 'gateway': gateway,
            'software': data['inputs'].get(2), 'access_level': data['inputs'].get(106)}
    for kind, values in data.items():
        snap[kind] = {str(a): {'value': v, 'name': regs[kind][a].name, 'level': regs[kind][a].level}
                      for a, v in sorted(values.items())}
    return snap


def export(client, regs, path, gateway):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot(client, regs, gateway), indent=1, ensure_ascii=False) + '\n')
    return path


def compare(saved, now, regs):
    """Settings (holding registers and coils) whose value differs between a backup and `now`."""
    changes = []
    for kind in SETTINGS:
        for key, entry in saved.get(kind, {}).items():
            addr = int(key)
            reg, current = regs[kind].get(addr), now[kind].get(addr)
            if reg and None not in (entry['value'], current) and entry['value'] != current:
                changes.append(Change(reg, entry['value'], current))
    return sorted(changes, key=lambda c: (SETTINGS.index(c.reg.kind), c.reg.addr))


def plan_restore(saved, client, regs):
    return [c for c in compare(saved, read_all(client, regs), regs) if c.restorable]


def _write(client, change):
    if change.reg.kind == 'coils':
        client.write_coil(change.reg.addr, bool(change.saved))
    else:
        client.write_register(change.reg.addr, change.saved)


def restore(saved, client, regs, passes=3):
    """Write the saved values of every changed setting. Writes the unit refuses are retried after
    the others (some settings depend on each other, like fan power per speed); returns what is
    still different afterwards."""
    plan = plan_restore(saved, client, regs)
    if not plan:
        return Result(0, [])
    need = max(LEVELS.index(c.reg.level) for c in plan)
    level = client.read_input(106, 1)[0]
    if level < need:
        raise Locked(f'The unit is {ACCESS[max(level, 0)].lower()}; restoring these settings needs '
                     f'{LEVELS[need]} access. Unlock it in Salda admin with the password, then run restore again.')
    written, pending = 0, plan
    for _ in range(passes):
        refused = []
        for change in pending:
            try:
                _write(client, change)
                written += 1
            except ModbusError as e:
                if not _refused(e):
                    raise
                refused.append(change)
        if not refused or len(refused) == len(pending):
            pending = refused
            break
        pending = refused
    now = read_all(client, regs)
    failed = [c for c in plan if now[c.reg.kind].get(c.reg.addr) != c.saved]
    return Result(written, failed)


def _line(change):
    where = f'{"HR" if change.reg.kind == "holding" else "coil"} {change.reg.addr:>4}'
    return f'  {where}  {change.reg.name[:52]:<52} {change.saved!s:>6} → {change.now!s:<6} ({change.reg.level})'


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--unit-host', default='192.168.68.249', help='MB-Gateway IP address')
    p.add_argument('--unit-port', type=int, default=502)
    p.add_argument('--unit-id', type=int, default=1)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('export').add_argument('file', nargs='?')
    sub.add_parser('compare').add_argument('file')
    r = sub.add_parser('restore')
    r.add_argument('file')
    r.add_argument('--apply', action='store_true', help='write the settings (otherwise only show them)')
    args = p.parse_args()

    regs = load_table()
    if regs is None:
        sys.exit(MISSING_TABLE)
    client = ModbusClient(args.unit_host, args.unit_port, args.unit_id, timeout=3)
    gateway = f'{args.unit_host}:{args.unit_port}'
    try:
        if args.cmd == 'export':
            path = args.file or BACKUPS / f'salda-{datetime.now():%Y-%m-%d-%H%M%S}.json'
            path = export(client, regs, path, gateway)
            snap = json.loads(path.read_text())
            counts = ', '.join(f'{len(snap[k])} {k}' for k in SHEETS.values())
            print(f'Saved {path} ({counts}; access level {snap["access_level"]})')
            return
        saved = json.loads(Path(args.file).read_text())
        print(f'Backup from {saved["created"]}.')
        changes = compare(saved, read_all(client, regs), regs)
        if args.cmd == 'compare':
            settings = [c for c in changes if c.restorable]
            managed = [c for c in changes if not c.restorable]
            print(f'{len(settings)} setting(s) differ (backup → now):' if settings else 'No settings differ.')
            print('\n'.join(map(_line, settings)))
            if managed:
                print(f'{len(managed)} value(s) the unit manages itself also differ (never restored):')
                print('\n'.join(map(_line, managed)))
            return
        plan = [c for c in changes if c.restorable]
        if not plan:
            print('Nothing to restore: every setting matches the backup.')
            return
        if not args.apply:
            print(f'Restore would write {len(plan)} setting(s) back (now → backup), for example:')
            print('\n'.join(_line(c) for c in plan))
            print('Run again with --apply to write them.')
            return
        result = restore(saved, client, regs)
        print(f'Wrote {result.written} value(s).')
        if result.failed:
            print(f'{len(result.failed)} setting(s) still differ (the unit refused them):')
            print('\n'.join(map(_line, result.failed)))
        print("If Salda admin shows unsaved changes, press Save Changes there so they survive a power cut.")
    except Locked as e:
        raise SystemExit(str(e))
    except ModbusError as e:
        raise SystemExit(f'The gateway did not answer: {e}')
    finally:
        client.close()


if __name__ == '__main__':
    main()
