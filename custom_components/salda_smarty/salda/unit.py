"""Salda MCB register map (from "MCB 1.30 Modbus table") and the panel's reads/writes.

Addresses are used exactly as printed in the table; on this unit they are the raw
Modbus addresses (no -1 offset).
"""
import time
from datetime import datetime

STATES = {
    0: 'Stand-by', 1: 'Building protection', 2: 'Economy', 3: 'Comfort',
    4: 'Emergency run', 5: 'Preparing', 6: 'Opening dampers', 7: 'Boost',
    8: 'Cooling heaters', 9: 'Closing dampers', 10: 'Night cooling',
    11: 'Critical alarm', 12: 'Fire alarm', 13: 'Heat exchanger frost protection',
    14: 'Change filters', 15: 'Low room humidity, limiting speed',
    16: 'DX cooler defrosting', 17: 'Fire damper testing',
}

# States the unit passes through on its way somewhere else (shown as "in progress").
BUSY_STATES = {5, 6, 8, 9, 16, 17}

MODES = {0: 'Stand-by', 1: 'Building protection', 2: 'Economy', 3: 'Comfort'}

ACCESS_LEVELS = {0: 'Locked', 1: 'Adjuster', 2: 'Service'}

SEASONS = {0: 'Summer', 1: 'Winter', 2: 'By date', 3: 'By outdoor temperature'}

# Holding register that stores the temperature setpoint for each mode (speed).
SETPOINT_REG = {1: 6, 2: 4, 3: 2}

# Discrete input address -> (panel code, message). Codes starting with "A" stop
# or endanger the unit; "W" are warnings; "F" is informational.
ALARMS = {
    1: ("W.01", "Warning! Rotor broken belt alarm"),
    2: ("A.02", "Alarm! Fireplace protection activated"),
    3: ("W.03", "Warning! Dryness protection activated"),
    4: ("W.04", "Warning! Plate heat exchanger frost protection activated"),
    5: ("A.05", "Alarm! Frost protection. System stopped."),
    6: ("W.06", "Warning! Plate heat exchanger frost protection (pressure relay)"),
    7: ("A.07", "Alarm! Hydronic heater frost protection. System stopped."),
    8: ("W.08", "Warning! Too low supply temperature"),
    9: ("W.09", "Warning! Too high supply temperature"),
    10: ("A.10", "Alarm! Too low supply temperature. System stopped."),
    11: ("A.11", "Alarm! Too high supply temperature. System stopped."),
    12: ("W.12", "Warning! Change supply air filter (pressure relay)."),
    13: ("W.13", "Warning! Change extract air filter (pressure relay)."),
    14: ("W.14", "Warning! Change supply and extract filters (timeout)"),
    15: ("A.15", "Alarm! Power supply failure. Please, check F1 fuse."),
    16: ("W.16", "Warning! Supply air temperature sensor failure. Emergency run."),
    17: ("W.17", "Warning! Extract air temperature sensor failure. Emergency run."),
    18: ("W.18", "Warning! Exhaust air temperature sensor failure. Emergency run."),
    19: ("W.19", "Warning! Outdoor air temperature sensor failure. Emergency run."),
    20: ("W.20", "Warning! Hydronic heater water temperature sensor failure. Emergency run."),
    21: ("W.21", "Warning! Hydronic pre-heater water temperature sensor failure. Emergency run."),
    22: ("W.22", "Warning! Hydronic cooler water temperature sensor failure. Emergency run."),
    23: ("W.23", "Warning! Controller cabinet temperature sensor failure. Emergency run."),
    24: ("A.24", "Alarm! Supply air temperature sensor failure. System stopped."),
    25: ("A.25", "Alarm! Extract air temperature sensor failure. System stopped."),
    26: ("A.26", "Alarm! Exhaust air temperature sensor failure. System stopped."),
    27: ("A.27", "Alarm! Outdoor air temperature sensor failure. System stopped."),
    28: ("A.28", "Alarm! Hydronic heater water temperature sensor failure. System stopped."),
    29: ("A.29", "Alarm! Hydronic pre-heater water temperature sensor failure. System stopped."),
    30: ("A.30", "Alarm! Hydronic cooler water temperature sensor failure. System stopped."),
    31: ("A.31", "Alarm! Controller cabinet temperature sensor failure. System stopped."),
    32: ("F.32", "Fire damper test OK"),
    33: ("W.33", "Warning! Fire damper test failed"),
    34: ("A.34", "Alarm! Heater manual protection. System stopped!"),
    35: ("W.35", "Warning! Heater automatic protection"),
    36: ("A.36", "Alarm! Pre-heater manual protection. System stopped!"),
    37: ("W.37", "Warning! Pre-heater automatic protection"),
    38: ("A.38", "Alarm! Supply fan failure"),
    39: ("A.39", "Alarm! Extract fan failure"),
    40: ("W.40", "Warning! DX cooler failure"),
    41: ("A.41", "Alarm! Fire"),
    42: ("A.42", "Alarm! Supply fan pressure protection. System stopped."),
    43: ("A.43", "Alarm! Extract fan pressure protection. System stopped."),
    44: ("A.44", "Alarm! Internal system error."),
    45: ("A.45", "Alarm! Heater manual protection. Boosting."),
    46: ("A.46", "Alarm! Pre-heater manual protection. Boosting."),
    47: ("A.47", "Alarm! Internal communication error"),
    48: ("W.48", "Warning! DX cooler defrosting"),
    49: ("W.49", "Warning! Too high 3 days extract humidity. Increasing air flow."),
    50: ("W.50", "Warning! Too high extract humidity. Boosting."),
    51: ("A.51", "Alarm! Rotor broken belt alarm. System stopped."),
    52: ("W.52", "Warning! Gas heater failure"),
    53: ("W.53", "Warning! Gas pre-heater failure"),
    54: ("W.54", "Warning! Too high condensation level"),
    55: ("W.55", "Warning! Supply fan failure. Emergency run."),
    56: ("W.56", "Warning! Extract fan failure. Emergency run."),
    57: ("W.57", "Warning! Too low supply air flow for DX cooler"),
    58: ("A.58", "Alarm! Bypass damper failure. System stopped."),
    59: ("A.59", "Alarm! Hydronic heater/pre-heater circ. pump failure. System stopped."),
    60: ("W.60", "Warning! Hydronic heater/pre-heater circ. pump failure."),
    61: ("A.61", "Alarm! Remote heater failure!"),
    62: ("W.62", "Warning! Remote heater failure!"),
    63: ("A.63", "Alarm! Remote pre-heater failure!"),
    64: ("W.64", "Warning! Remote pre-heater failure!"),
    65: ("A.65", "Alarm! Remote cooler failure!"),
    66: ("W.66", "Warning! Remote cooler failure!"),
    67: ("A.67", "Alarm! Fire protection 2"),
    68: ("W.68", "Warning! Remote heater failure! Boosting."),
    69: ("W.69", "Warning! Remote pre-heater failure! Boosting."),
    70: ("A.70", "Alarm! Fire damper failure"),
    71: ("W.71", "Warning! After heat exchanger temperature sensor failure. Emergency run."),
    72: ("A.72", "Alarm! After heat exchanger temperature sensor failure. System stopped."),
}


def _block(read, start, count):
    return dict(zip(range(start, start + count), read(start, count)))


def read_raw(mb):
    hr, ir = {}, {}
    hr.update(_block(mb.read_holding, 1, 41))
    hr.update(_block(mb.read_holding, 100, 8))
    hr.update(_block(mb.read_holding, 200, 6))
    ir.update(_block(mb.read_input, 1, 32))
    ir.update(_block(mb.read_input, 55, 10))
    ir.update(_block(mb.read_input, 77, 16))     # 87-92: heater and pre-heater control outputs
    ir.update(_block(mb.read_input, 93, 40))
    coils = _block(mb.read_coils, 1, 9)
    coils.update(_block(mb.read_coils, 141, 1))  # air-pressure scale: 0 = 0.1 Pa, 1 = 1 Pa
    di = _block(mb.read_discrete, 1, 72)
    di.update(_block(mb.read_discrete, 300, 6))  # heater / pre-heater power lines and protections
    return hr, ir, coils, di


def _tenths(raw):
    return round(raw / 10, 1)


def _sensor(raw, scale=10):
    """Optional sensors read exactly 0 when they are not fitted."""
    return None if raw == 0 else round(raw / scale, 1)


def _pa(raw):
    """Analog pressure that reads 0 when the sensor is not fitted."""
    return None if raw == 0 else raw


def _duct_pa(raw, tenths):
    """Duct pressure. Coil 141 = 0 stores the value in units of 0.1 Pa. 0 Pa is a real reading."""
    return round(raw / 10, 1) if tenths else raw


def _preheater(ir, di):
    """The electric pre-heater heats only when its control output (IR91) and its power line
    (DI303) are both on. None where Home Assistant's smaller reads left the registers out."""
    demand = _tenths(ir[91]) if 91 in ir else None
    power = bool(di[303]) if 303 in di else None
    return {
        'on': None if demand is None or power is None else demand > 0 and power,
        'demand': demand,
        'power': power,
        'target': _tenths(ir[131]) if 131 in ir else None,   # pre-heating air setpoint
    }


def _clock_drift(ir, now):
    """Seconds the unit's clock is ahead of `now` (negative = behind), or None."""
    if now is None:
        return None
    try:
        unit_time = datetime(2000 + ir[4], ir[5], ir[6], ir[8], ir[9], ir[10])
    except ValueError:
        return None
    return round((unit_time - now).total_seconds())


def _level(label):
    return {'A': 'alarm', 'W': 'warning'}.get(label[0], 'info')


def decode(hr, ir, coils, di, now=None):
    mode = hr[1]
    state = ir[1]
    setpoints = {m: (None if hr[reg] == 0 else _tenths(hr[reg])) for m, reg in SETPOINT_REG.items()}
    alarms = [
        {'code': n, 'label': ALARMS[n][0], 'text': ALARMS[n][1], 'level': _level(ALARMS[n][0])}
        for n, active in sorted(di.items()) if active and n in ALARMS
    ]
    return {
        'state': state,
        'state_name': STATES.get(state, f'State {state}'),
        'busy': state in BUSY_STATES,
        'access_level': ir[106],
        'mode': mode,
        'mode_name': MODES.get(mode, f'Mode {mode}'),
        'setpoints': {str(m): v for m, v in setpoints.items()},
        'active_setpoint': setpoints.get(mode),
        'required_supply': _tenths(ir[17]),
        'temperature': {
            'supply': _tenths(ir[18]),
            'extract': _tenths(ir[19]),
            'outdoor': _tenths(ir[21]),
            'exhaust': _sensor(ir[20]),
            'after_hx': _sensor(ir[124]),
        },
        'humidity': {'supply': _sensor(ir[22]), 'extract': _sensor(ir[24])},
        'co2': {'supply': _sensor(ir[23], 1), 'extract': _sensor(ir[25], 1)},
        'air': {
            'supply': {'rpm': ir[55], 'percent': _tenths(ir[58]), 'm3h': ir[60]},
            'extract': {'rpm': ir[56], 'percent': _tenths(ir[62]), 'm3h': ir[64]},
        },
        'pressure': {
            'supply': _duct_pa(ir[59], coils.get(141, 0) == 0),
            'extract': _duct_pa(ir[63], coils.get(141, 0) == 0),
            'supply_filter': _pa(ir[112]),
            'extract_filter': _pa(ir[115]),
            'heat_exchanger': _pa(ir[118]),
            'dx_coil': _pa(ir[121]),
            'supply_2': _pa(ir[129]),
            'extract_2': _pa(ir[130]),
        },
        'speed_flows': [ir[77], ir[78], ir[79], ir[80]],
        'speed_flows_extract': [ir[83], ir[84], ir[85], ir[86]],
        'boost': {'active': state == 7 or coils[5] == 1, 'seconds_left': ir[13], 'duration': hr[14]},
        'recovery': {'efficiency': ir[125], 'bypass': _tenths(ir[93]), 'rotor_rpm': ir[94]},
        'preheater': _preheater(ir, di),
        'filter_days_left': ir[30],
        'season': hr[15],
        'season_name': SEASONS.get(hr[15], str(hr[15])),
        'alarms': alarms,
        'clock': f'20{ir[4]:02d}-{ir[5]:02d}-{ir[6]:02d} {ir[8]:02d}:{ir[9]:02d}',
        'clock_drift': _clock_drift(ir, now),
        'working_days': ir[11],
        'software': ir[2],
    }


def _int(value, lo, hi, what):
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f'{what} must be a whole number {lo}-{hi}')
    return value


def run_command(mb, action, value=None, now=None):
    """Validate a panel command and write it to the unit. Raises ValueError on bad input."""
    if action == 'set_mode':
        mb.write_register(1, _int(value, 0, 3, 'Mode'))
    elif action == 'set_setpoint':
        if not isinstance(value, dict):
            raise ValueError('Setpoint needs a mode and a temperature')
        mode = _int(value.get('mode'), 1, 3, 'Mode')
        temp = value.get('temp')
        if temp is None:
            if mode == 3:
                raise ValueError('Comfort mode has no energy-saving option')
            raw = 0
        else:
            if isinstance(temp, bool) or not isinstance(temp, (int, float)):
                raise ValueError('Temperature must be a number')
            raw = round(temp * 10)
            if not 160 <= raw <= 300:
                raise ValueError('Temperature must be 16.0-30.0 °C')
        mb.write_register(SETPOINT_REG[mode], raw)
    elif action == 'boost_start':
        mb.write_coil(5, True)
    elif action == 'boost_stop':
        # Coil 5 stays on while boosting; clearing it ends boost (writing HR107=0 does not).
        mb.write_coil(5, False)
    elif action == 'set_boost_minutes':
        mb.write_register(14, _int(value, 1, 300, 'Boost duration') * 60)
    elif action == 'set_season':
        mb.write_register(15, _int(value, 0, 3, 'Season'))
    elif action == 'reset_filters':
        mb.write_coil(1, True)
    elif action == 'reset_alarms':
        mb.write_register(202, 1)
    elif action == 'sync_clock':
        # Stage the date/time in HR100-106 (103 is reserved), then coil 2 applies it.
        now = now or datetime.now()
        for reg, part in ((100, now.year % 100), (101, now.month), (102, now.day),
                          (104, now.hour), (105, now.minute), (106, now.second)):
            mb.write_register(reg, part)
        mb.write_coil(2, True)
    else:
        raise ValueError(f'Unknown action: {action!r}')


def describe(action, value=None):
    """Plain-language line for the panel's event log."""
    if action == 'set_mode' and value in MODES:
        return f'Mode set to {MODES[value]}' if value else 'Switched to stand-by'
    if action == 'set_setpoint' and isinstance(value, dict):
        temp = value.get('temp')
        return f"Speed {value.get('mode')} setpoint set to {'energy saving' if temp is None else f'{temp} °C'}"
    if action == 'set_season' and value in SEASONS:
        return f'Season set to {SEASONS[value]}'
    if action == 'set_boost_minutes':
        return f'Boost duration set to {value} min'
    if action == 'set' and isinstance(value, dict):
        groups = sorted({name.split('.')[0].replace('_', ' ') for name in value})
        return 'Settings changed: ' + ', '.join(groups)
    return {
        'boost_start': 'Boost started', 'boost_stop': 'Boost stopped',
        'reset_filters': 'Filter timer reset', 'reset_alarms': 'Alarms reset',
        'sync_clock': "Unit clock set to this Mac's time", 'unlock': 'Adjuster settings unlocked',
        'forget_pin': 'Panel forgot the adjuster PIN',
    }.get(action, action)


# ---------------------------------------------------------------------------
# Settings: everything below the everyday controls, described once and used
# for reading, validating and writing.

class Locked(Exception):
    """An adjuster-level setting was changed while the unit is locked."""


class Field:
    def __init__(self, table, addr, lo=None, hi=None, scale=1, special=None, level='user'):
        self.table, self.addr, self.lo, self.hi, self.scale = table, addr, lo, hi, scale
        self.special = special or {}   # label -> raw value allowed outside lo..hi
        self.level = level

    def decode(self, raw):
        if self.table == 'coil':
            return bool(raw)
        for label, special_raw in self.special.items():
            if raw == special_raw:
                return label
        return raw if self.scale == 1 else round(raw / self.scale, 1)

    def encode(self, value, name):
        if self.table == 'coil':
            if not isinstance(value, bool):
                raise ValueError(f'{name} must be on or off')
            return value
        if isinstance(value, str) and value in self.special:
            return self.special[value]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f'{name}: expected a number')
        if not self.lo <= value <= self.hi:
            raise ValueError(f'{name} must be between {self.lo} and {self.hi}')
        raw = round(value * self.scale)
        if self.scale == 1 and raw != value:
            raise ValueError(f'{name} must be a whole number')
        return raw


def _build_fields():
    f = {
        'season.winter_start_month': Field('hr', 16, 1, 12),
        'season.winter_start_day': Field('hr', 17, 1, 31),
        'season.winter_end_month': Field('hr', 18, 1, 12),
        'season.winter_end_day': Field('hr', 19, 1, 31),
        'season.limit': Field('hr', 20, 0, 30),
        'season.correction': Field('hr', 41, -15, 15, scale=10),
        'humidity.enabled': Field('coil', 8),
        'humidity.summer': Field('hr', 21, 0, 100),
        'humidity.winter': Field('hr', 22, 0, 100),
        'humidity.boost_minutes': Field('hr', 23, 1, 600),
        'dryness.enabled': Field('coil', 3),
        'dryness.limit': Field('hr', 24, 0, 100),
        'night_cooling.enabled': Field('coil', 4),
        'night_cooling.start_hour': Field('hr', 25, 0, 23),
        'night_cooling.start_minute': Field('hr', 26, 0, 59),
        'night_cooling.stop_hour': Field('hr', 27, 0, 23),
        'night_cooling.stop_minute': Field('hr', 28, 0, 59),
        'night_cooling.extract_start': Field('hr', 29, 13, 30, scale=10),
        'night_cooling.extract_stop': Field('hr', 30, 13, 30, scale=10),
        'night_cooling.outdoor_stop': Field('hr', 31, 0, 30, scale=10),
        'night_cooling.supply_setpoint': Field('hr', 32, 0, 30, scale=10),
    }
    for i in range(10):            # weekly schedule: 10 events x 6 registers from HR250
        base, p = 250 + 6 * i, f'week.{i + 1}.'
        f[p + 'state'] = Field('hr', base, -1, 1)          # -1 deleted, 0 off, 1 on
        f[p + 'speed'] = Field('hr', base + 1, 0, 4)
        f[p + 'temp'] = Field('hr', base + 2, 16, 30, scale=10, special={'auto': -1, 'eco': 0})
        f[p + 'days'] = Field('hr', base + 3, 0, 127)       # bit 0 = Monday
        f[p + 'hour'] = Field('hr', base + 4, 0, 23)
        f[p + 'minute'] = Field('hr', base + 5, 0, 59)
    for i in range(5):             # holiday schedule: 5 intervals x 8 registers from HR210
        base, p = 210 + 8 * i, f'holiday.{i + 1}.'
        parts = [('state', -1, 1), ('start_month', 1, 12), ('start_day', 1, 31), ('start_hour', 0, 23),
                 ('end_month', 1, 12), ('end_day', 1, 31), ('end_hour', 0, 23), ('mode', 0, 3)]
        for offset, (name, lo, hi) in enumerate(parts):
            f[p + name] = Field('hr', base + offset, lo, hi)
    for i in range(4):             # fan power per speed (4 = boost)
        f[f'airflow.supply.{i + 1}'] = Field('hr', 450 + i, 10, 100, scale=10, level='adjuster')
        f[f'airflow.extract.{i + 1}'] = Field('hr', 456 + i, 10, 100, scale=10, level='adjuster')
    for name, addr in (('supply', 480), ('extract', 481), ('exhaust', 482), ('outdoor', 483), ('after_hx', 491)):
        f[f'calibration.{name}'] = Field('hr', addr, -10, 10, scale=10, level='adjuster')
    # Manual control of the bypass damper: 'auto' lets the unit run it, a percentage holds it
    # there (ignoring the unit's own logic) until set back to 'auto'.
    f['bypass.position'] = Field('hr', 415, 0, 100, scale=10, special={'auto': -1}, level='adjuster')
    return f


FIELDS = _build_fields()


def read_settings_raw(mb):
    hr = {}
    hr.update(_block(mb.read_holding, 1, 41))
    hr.update(_block(mb.read_holding, 210, 100))
    hr.update(_block(mb.read_holding, 450, 13))
    hr.update(_block(mb.read_holding, 480, 12))
    return hr, _block(mb.read_coils, 1, 9)


def decode_settings(hr, coils):
    out = {}
    for name, field in FIELDS.items():
        table = coils if field.table == 'coil' else hr
        if field.addr in table:
            out[name] = field.decode(table[field.addr])
    return out


def validate_settings(changes, current):
    """Check every change before anything is written. Returns [(field, raw value)]."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError('Nothing to change')
    writes = []
    for name, value in changes.items():
        field = FIELDS.get(name)
        if field is None:
            raise ValueError(f'Unknown setting: {name}')
        writes.append((field, field.encode(value, name)))
    merged = {**current, **changes}
    for side in ('supply', 'extract'):
        names = [f'airflow.{side}.{i}' for i in range(1, 5)]
        levels = [merged.get(n) for n in names]
        if any(n in changes for n in names) and None not in levels and levels != sorted(levels):
            raise ValueError(f'{side.capitalize()} airflow must not decrease from speed 1 to boost')
    return writes


def write_settings(mb, writes):
    for field, raw in writes:
        if field.table == 'coil':
            mb.write_coil(field.addr, raw)
        else:
            mb.write_register(field.addr, raw)


def unlock(mb, pin):
    """Enter the adjuster PIN (HR198) and return the access level the unit reports."""
    mb.write_register(198, _int(pin, 0, 9999, 'PIN'))
    for _ in range(3):
        level = mb.read_input(106, 1)[0]
        if level >= 1:
            return level
        time.sleep(0.3)
    raise ValueError('PIN not accepted')


def read_alarm_history(mb, page=1):
    """Ten logged alarms per page, page 1 newest. Leaves the unit's page register on 1."""
    page = _int(page, 1, 5, 'Page')
    if page != 1:
        mb.write_register(330, page)
    try:
        raw = mb.read_holding(331, 60)
    finally:
        if page != 1:
            mb.write_register(330, 1)
    events = []
    for k in range(10):
        year, month, day, hour, minute, code = raw[6 * k:6 * k + 6]
        if code == 0:
            continue
        label, text = ALARMS.get(code, (f'#{code}', f'Event {code}'))
        events.append({'time': f'20{year:02d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}',
                       'code': code, 'label': label, 'text': text, 'level': _level(label)})
    return events
