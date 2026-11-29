"""Long-term record: readings per minute and settings changes (no unit, no network)."""
import csv
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from salda.history import History  # noqa: E402

T0 = 1_794_700_800      # a whole minute (2026-11-14 00:00 UTC)


def reading(supply=20.0, outdoor=5.0, extract=21.0, required=22.5, mode=1, state=1, sup=100, ext=110,
            boost=False, alarms=()):
    return {
        'mode': mode, 'state': state, 'required_supply': required,
        'temperature': {'outdoor': outdoor, 'supply': supply, 'extract': extract, 'exhaust': None, 'after_hx': None},
        'humidity': {'supply': None, 'extract': None}, 'co2': {'supply': None, 'extract': None},
        'air': {'supply': {'rpm': 2500, 'percent': 50.0, 'm3h': sup}, 'extract': {'rpm': 2400, 'percent': 48.0, 'm3h': ext}},
        'pressure': {'supply': 0.0, 'extract': 0.0},
        'boost': {'active': boost}, 'recovery': {'efficiency': 80, 'bypass': 0.0},
        'filter_days_left': 89, 'alarms': [{'label': a} for a in alarms],
    }


class Reg:
    def __init__(self, name, values=''):
        self.name, self.values = name, values


REGS = {'holding': {32: Reg('Night cooling: Supply air setpoint', '0-300*0,1°C'), 450: Reg('Supply fan speed 1')},
        'coils': {4: Reg('Night cooling function')}}


def settings(hr32=150, hr450=250, coil4=0):
    return {'holding': {32: hr32, 450: hr450}, 'coils': {4: coil4}}


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.h = History()

    def test_readings_are_averaged_per_minute(self):
        for i, supply in enumerate((20.0, 21.0, 22.0)):
            self.h.add(reading(supply=supply, sup=100 + i), T0 + 10 * i)
        self.h.add(reading(supply=30.0), T0 + 60)          # next minute: the first one is stored
        rows = self.h.rows(T0, T0 + 59)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['t'], rows[0]['samples'], rows[0]['supply'], rows[0]['supply_m3h']),
                         (T0, 3, 21.0, 101.0))
        self.assertEqual((rows[0]['mode'], rows[0]['state'], rows[0]['boost'], rows[0]['filter_days']), (1, 1, 0, 89))

    def test_the_minute_in_progress_is_included(self):
        self.h.add(reading(supply=20.0), T0 + 5)
        self.assertEqual([r['supply'] for r in self.h.rows(T0, T0 + 59)], [20.0])

    def test_required_temperature_means_nothing_in_standby(self):
        self.h.add(reading(mode=0, required=22.5), T0)
        self.assertIsNone(self.h.rows(T0, T0 + 59)[0]['required'])

    def test_last_state_and_alarms_of_the_minute_win(self):
        self.h.add(reading(state=6), T0)
        self.h.add(reading(state=2, boost=True, alarms=('W.08', 'A.38')), T0 + 30)
        row = self.h.rows(T0, T0 + 59)[0]
        self.assertEqual((row['state'], row['boost'], row['alarms']), (2, 1, 'W.08 A.38'))

    def test_every_input_register_is_kept(self):
        self.h.add(reading(), T0, inputs={18: 209, 89: 350, 132: -12})
        self.assertEqual(json.loads(self.h.rows(T0, T0 + 59)[0]['inputs']), {'18': 209, '89': 350, '132': -12})

    def test_graph_query_buckets_minutes(self):
        for m in range(10):
            self.h.add(reading(supply=20.0 + m), T0 + 60 * m)
        q = self.h.query(hours=2, now=T0 + 600)
        self.assertEqual(q['step'], 60)
        self.assertEqual(q['supply'][:3], [20.0, 21.0, 22.0])
        q = self.h.query(hours=48, now=T0 + 600)            # 4-minute buckets
        self.assertEqual((q['step'], q['supply'][:2]), (240, [21.5, 25.5]))

    def test_graph_query_rejects_odd_ranges(self):
        for hours in (0, 24 * 366 + 1, 2.5, True, '2'):
            with self.subTest(hours=hours), self.assertRaises(ValueError):
                self.h.query(hours)

    def test_readings_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'h.sqlite3'
            h = History(path)
            h.add(reading(supply=20.0), T0)
            h.close()                                       # flushes the minute in progress
            again = History(path)
            self.assertEqual([r['supply'] for r in again.rows(T0, T0 + 59)], [20.0])
            again.close()

    def test_readings_csv(self):
        self.h.add(reading(supply=20.0), T0)
        self.h.add(reading(supply=21.0), T0 + 60)
        rows = list(csv.DictReader(io.StringIO(self.h.readings_csv(T0, T0 + 119))))
        self.assertEqual([r['supply'] for r in rows], ['20.0', '21.0'])
        self.assertIn('time', rows[0])
        self.assertNotIn('inputs', rows[0])


class SettingsChangeTests(unittest.TestCase):
    def setUp(self):
        self.h = History()

    def test_first_sweep_is_only_the_baseline(self):
        self.assertEqual(self.h.track(settings(), REGS, T0), [])
        self.assertEqual(self.h.changes(), [])

    def test_changes_are_recorded_old_to_new(self):
        self.h.track(settings(), REGS, T0)
        new = self.h.track(settings(hr32=155, coil4=1), REGS, T0 + 60)
        self.assertEqual([(c['kind'], c['addr'], c['old'], c['new']) for c in new],
                         [('holding', 32, 150, 155), ('coils', 4, 0, 1)])
        latest = self.h.changes()[0]
        self.assertEqual((latest['name'], latest['t'], latest['hint']),
                         ('Night cooling function', T0 + 60, ''))
        self.assertEqual(self.h.changes()[1]['scale'], 0.1)  # from "*0,1" in the register table

    def test_unreadable_values_are_skipped(self):
        self.h.track(settings(), REGS, T0)
        values = settings()
        values['holding'][32] = None
        self.assertEqual(self.h.track(values, REGS, T0 + 60), [])
        self.assertEqual(self.h.track(settings(hr32=160), REGS, T0 + 120)[0]['old'], 150)

    def test_changes_made_while_the_panel_was_off_are_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'h.sqlite3'
            h = History(path)
            h.track(settings(), REGS, T0)
            h.close()
            again = History(path)
            self.assertEqual(len(again.track(settings(hr450=300), REGS, T0 + 3600)), 1)
            again.close()

    def test_changes_are_listed_newest_first_with_paging(self):
        self.h.track(settings(), REGS, T0)
        for i in range(1, 6):
            self.h.track(settings(hr32=150 + i), REGS, T0 + 60 * i)
        page = self.h.changes(limit=2)
        self.assertEqual([c['new'] for c in page], [155, 154])
        older = self.h.changes(limit=2, before=page[-1]['id'])
        self.assertEqual([c['new'] for c in older], [153, 152])

    def test_changes_csv(self):
        self.h.track(settings(), REGS, T0)
        self.h.track(settings(hr32=155), REGS, T0 + 60)
        rows = list(csv.DictReader(io.StringIO(self.h.changes_csv())))
        self.assertEqual((rows[0]['register'], rows[0]['old'], rows[0]['new']), ('HR32', '150', '155'))


class FileTests(unittest.TestCase):
    def test_database_copy_is_a_complete_sqlite_file(self):
        h = History()
        h.add(reading(), T0)
        h.track(settings(), REGS, T0)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'copy.sqlite3'
            h.copy_to(copy)
            with sqlite3.connect(copy) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM readings').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM settings').fetchone()[0], 3)


if __name__ == '__main__':
    unittest.main()
