"""Backup, compare and restore of every register (never touches the real unit)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backup  # noqa: E402
from salda.modbus import ModbusError  # noqa: E402

TABLE = """\
==================== Holding registers xl/worksheets/sheet1.xml
2  | Holding registers, Read/Write
4  | DEFINE | Address | Name | Values | Default | User level | Updated
5  | HR_MODE | 1.0 | Current system mode | 0: Standby, 1:Building protection | 0.0 | User  | 1
6  | HR_SP | 2 | Comfort mode temperature Set Point | 160..300*0,1 °C | 210.0 | User  | 1
7  |  | 3 | Reserved
8  | HR_CORR | 4 | Setpoint correction | (-150)..150*0.1°C | 0.0 | User | 1
9  | HR_CLOCK | 100 | Date and time set: Years | 0..99 | 0.0 | User | 1
10  | HR_PASS | 198 | Adjuster password input | 0-9999 | 1111.0 | User | 1
11  | HR_RESET | 202 | Alarms Reset | 0:Nothing, 1:Activate | 0.0 | User | 1
12  | HR_FAN1 | 450 | Supply fan speed 1 | 100..1000 | 250 | Adjuster | 1
13  | HR_FAN2 | 451 | Supply fan speed 2 | 100..1000 | 500 | Adjuster | 1
14  | HR_DAMPER | 649 | Extract damper open time | 0..300 s | 184 | Service | 1
==================== Coils xl/worksheets/sheet2.xml
3  | DEFINE | Address | Name | Value | Default | User level | Updated
4  | COIL_FILTER_TIMER_RESET | 1.0 | Filters timer reset | 0: Nothing, 1:Activate | 0.0 | User  | 1
5  | COIL_NIGHT_COOLING_FUNCTION | 4 | Night cooling function | 0: Disabled, 1:Enabled | 0.0 | User  | 1
==================== Discrete inputs xl/worksheets/sheet3.xml
4  | DEFINE | Address | Name | Values | User level | Updated
5  | ALARM_LOW_SUPPLY | 8.0 | Warning! Too low supply temperature | 0:Not active, 1:Active | User  | 1
==================== Input register xl/worksheets/sheet4.xml
3  | DEFINE | Address | Name | Values | User level | Updated
4  | IR_CURRENT_SYSTEM_STATE | 1.0 | Current system state | 0-255 | User  | 1
5  | IR_SOFTWARE_VERSION | 2 | Software version | - | User  | 1
6  | IR_ACTIVE_ACCESS_LEVEL | 106 | Active access level | 1-Adjuster, 2-Service |  | 1
==================== System state xl/worksheets/sheet5.xml
4  | 0 | Stand-by | 1
"""


class MemoryUnit:
    """Stands in for ModbusClient: dict-backed tables and a rule for refused writes."""

    def __init__(self):
        self.hr = {1: 2, 2: 210, 4: -15, 100: 26, 198: 0, 202: 0, 450: 250, 451: 500, 649: 184}
        self.ir = {1: 2, 2: 127, 106: 2}
        self.coils = {1: 0, 4: 1}
        self.di = {8: 0}
        self.writes = []
        self.reads = 0
        self.refuse_read = set()
        self.refuse_write = lambda unit, kind, addr, value: False

    def _read(self, kind, table, addr, count):
        self.reads += 1
        if any((kind, a) in self.refuse_read for a in range(addr, addr + count)):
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

    def _write(self, kind, table, addr, value):
        if self.refuse_write(self, kind, addr, value):
            raise ModbusError('device rejected function 6 (exception code 3)')
        table[addr] = value
        self.writes.append((kind, addr, value))

    def write_register(self, addr, value):
        self._write('hr', self.hr, addr, value)

    def write_coil(self, addr, on):
        self._write('coil', self.coils, addr, int(on))


class TableTests(unittest.TestCase):
    def test_reads_every_sheet_with_names_and_levels(self):
        regs = backup.parse_table(TABLE)
        self.assertEqual(sorted(regs['holding']), [1, 2, 4, 100, 198, 202, 450, 451, 649])  # 3 is reserved
        self.assertEqual(regs['holding'][2].name, 'Comfort mode temperature Set Point')
        self.assertEqual(regs['holding'][450].level, 'Adjuster')
        self.assertEqual(regs['holding'][649].level, 'Service')
        self.assertEqual(regs['inputs'][106].level, 'User')
        self.assertEqual(sorted(regs['coils']), [1, 4])
        self.assertEqual(sorted(regs['discrete']), [8])

    def test_commands_and_unit_managed_registers_are_never_restored(self):
        regs = backup.parse_table(TABLE)
        restorable = {(k, a) for k, t in regs.items() for a, r in t.items() if backup.restorable(r)}
        self.assertEqual(restorable, {('holding', 1), ('holding', 2), ('holding', 4), ('holding', 450),
                                      ('holding', 451), ('holding', 649), ('coils', 4)})

    def test_missing_table_is_explained(self):
        missing = Path(__file__).with_name('no-such-modbus-table.txt')
        self.assertIsNone(backup.load_table(missing))
        with mock.patch.object(backup, 'TABLE', missing), mock.patch('sys.argv', ['backup.py', 'export']), \
                self.assertRaises(SystemExit) as cm:
            backup.main()
        self.assertIn('modbus-table.txt', str(cm.exception.code))
        self.assertIn('dump_xlsx.py', str(cm.exception.code))

    @unittest.skipUnless(backup.TABLE.exists(), "Salda's Modbus table is not published with the code")
    def test_real_table_keeps_dangerous_registers_out_of_restore(self):
        regs = backup.parse_table(backup.TABLE.read_text(encoding='utf-8'))
        self.assertGreater(len(regs['holding']), 500)
        never = [('coils', 1), ('coils', 2), ('coils', 5), ('coils', 51), ('coils', 52), ('coils', 200),
                 ('coils', 202), ('holding', 198), ('holding', 199), ('holding', 202), ('holding', 330),
                 ('holding', 390), ('holding', 850), ('holding', 854), ('holding', 858), ('holding', 825)]
        for kind, addr in never:
            with self.subTest(register=(kind, addr)):
                self.assertFalse(backup.restorable(regs[kind][addr]))
        self.assertTrue(backup.restorable(regs['holding'][32]))     # night cooling supply setpoint
        self.assertTrue(backup.restorable(regs['coils'][4]))        # night cooling on/off


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.regs = backup.parse_table(TABLE)
        self.unit = MemoryUnit()

    def test_snapshot_has_every_defined_register(self):
        snap = backup.snapshot(self.unit, self.regs, gateway='192.0.2.10:502')
        self.assertEqual(snap['holding']['4'], {'value': -15, 'name': 'Setpoint correction', 'level': 'User'})
        self.assertEqual(snap['coils']['4']['value'], 1)
        self.assertEqual(snap['inputs']['2']['value'], 127)
        self.assertEqual((snap['software'], snap['access_level'], snap['gateway']), (127, 2, '192.0.2.10:502'))
        self.assertNotIn('3', snap['holding'])
        json.dumps(snap)  # must be writable as a file

    def test_password_registers_are_never_saved_or_shown(self):
        # The unit keeps the last password typed in HR198/199, readable by anyone.
        self.unit.hr.update({198: 4321})
        snap = backup.snapshot(self.unit, self.regs, gateway='x')
        self.assertNotIn('198', snap['holding'])
        self.assertNotIn('4321', json.dumps(snap))
        self.assertNotIn(198, backup.read_all(self.unit, self.regs)['holding'])

    def test_nearby_registers_are_read_together(self):
        backup.snapshot(self.unit, self.regs, gateway='x')
        # holding 1-4 | 100 | 198-202 | 450-451 | 649, inputs 1-2 | 106, one coil block, one discrete block
        self.assertEqual(self.unit.reads, 9)

    def test_a_refused_address_is_recorded_as_unreadable_and_the_rest_still_read(self):
        self.unit.refuse_read.add(('hr', 2))
        snap = backup.snapshot(self.unit, self.regs, gateway='x')
        self.assertIsNone(snap['holding']['2']['value'])
        self.assertEqual(snap['holding']['4']['value'], -15)

    def test_export_writes_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = backup.export(self.unit, self.regs, Path(tmp) / 'b.json', gateway='x')
            self.assertEqual(json.loads(path.read_text())['holding']['2']['value'], 210)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.regs = backup.parse_table(TABLE)
        self.unit = MemoryUnit()
        self.saved = backup.snapshot(self.unit, self.regs, gateway='x')

    def change(self, **hr):
        self.unit.hr.update({int(k[1:]): v for k, v in hr.items()})

    def test_compare_lists_what_changed(self):
        self.change(r2=225, r100=27)
        self.unit.coils[4] = 0
        changes = backup.compare(self.saved, backup.read_all(self.unit, self.regs), self.regs)
        self.assertEqual([(c.reg.kind, c.reg.addr, c.saved, c.now, c.restorable) for c in changes],
                         [('holding', 2, 210, 225, True), ('holding', 100, 26, 27, False), ('coils', 4, 1, 0, True)])

    def test_plan_has_only_restorable_changes(self):
        self.change(r2=225, r100=27, r198=1111, r202=1)
        plan = backup.plan_restore(self.saved, self.unit, self.regs)
        self.assertEqual([(c.reg.addr, c.saved) for c in plan], [(2, 210)])
        self.assertEqual(self.unit.writes, [])

    def test_apply_writes_saved_values_back_and_verifies(self):
        self.change(r2=225, r4=20)
        self.unit.coils[4] = 0
        result = backup.restore(self.saved, self.unit, self.regs)
        self.assertEqual(self.unit.writes, [('hr', 2, 210), ('hr', 4, -15), ('coil', 4, 1)])
        self.assertEqual((result.written, result.failed), (3, []))

    def test_refused_writes_are_retried_after_the_others(self):
        # Like fan power: speed 1 may not be set above speed 2, so speed 2 has to go up first.
        self.change(r450=300, r451=350)
        self.saved['holding']['450']['value'] = 400
        self.saved['holding']['451']['value'] = 600
        self.unit.refuse_write = lambda u, kind, addr, value: addr == 450 and value > u.hr[451]
        result = backup.restore(self.saved, self.unit, self.regs)
        self.assertEqual((self.unit.hr[450], self.unit.hr[451]), (400, 600))
        self.assertEqual(result.failed, [])

    def test_still_refused_writes_are_reported(self):
        self.change(r2=225)
        self.unit.refuse_write = lambda u, kind, addr, value: addr == 2
        result = backup.restore(self.saved, self.unit, self.regs)
        self.assertEqual([c.reg.addr for c in result.failed], [2])

    def test_locked_unit_is_refused_before_anything_is_written(self):
        self.change(r2=225, r649=200)
        self.unit.ir[106] = 1                      # adjuster, but HR649 needs service
        with self.assertRaises(backup.Locked) as cm:
            backup.restore(self.saved, self.unit, self.regs)
        self.assertIn('Service', str(cm.exception))
        self.assertEqual(self.unit.writes, [])


if __name__ == '__main__':
    unittest.main()
