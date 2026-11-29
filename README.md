# Salda Smarty control panel and Home Assistant integration

A small web panel for a Salda Smarty 3X recuperator behind an MB-Gateway (Modbus TCP), and a
[Home Assistant integration](#home-assistant) built on the same code.
Python 3 standard library only — nothing to install.

An unofficial project, not affiliated with or endorsed by Salda.

```bash
python3 server.py
```

Open http://localhost:8765, or the "From your phone" address it prints, from any device on
the home network. Options: `--unit-host 192.168.68.249 --unit-port 502 --unit-id 1 --port 8765`.

The unit's status message ("Opening dampers…", "Closing dampers…", "Boost", alarms) is always
shown at the top of every screen.

- **Home** – S-touch style screen: clock, mode, temperatures, setpoint, airflow (or CO2 if fitted).
- **Monitor** – state, alarms, whether the pre-heater is heating, all temperatures, fan RPM / % / m³/h, filter days, unit clock,
  a log of what the panel has seen since it started, and the unit's own alarm history (50 entries).
- **Adjust** – stand-by / speed 1-3, boost start/stop and duration, setpoint per speed,
  season mode, filter timer reset, alarm reset, and syncing the unit's clock to this computer.
- **Settings** – weekly schedule (10 events), holidays (5), night cooling, humidity boost and
  dryness protection, season dates and limits; and, at adjuster level, fan power per speed and
  sensor calibration. If the unit is locked, type the adjuster PIN in the panel; it is kept in
  memory only and forgotten when the server stops.
- **History** – graphs of temperatures and airflow (6 h to 30 days), every change to the unit's
  settings (all 573 restorable settings are compared once a minute, old → new), and downloads:
  readings and changes as CSV, or the whole database. Stored in `data/salda.sqlite3`: one row of
  readings per minute (averages, plus the raw input registers the panel polls as JSON), kept indefinitely
  (about 1.3 MB a day). Changes made while the panel was off show up at its next start.
- **Salda admin ↗** – Salda's own Adjuster and Service pages, as on Salda's MB-Gateway. The panel
  downloads them from mcb.salda.lt the first time (cached in `.cache/salda-pages/`, not part of
  the project) and answers their `/FUNC(…)` requests itself. Type the adjuster or service
  password in the page once: once it has unlocked the unit, the panel saves it in
  `data/salda-admin-login.json` (readable by the panel only) and logs the pages in by itself
  whenever the unit has locked (it does so about an hour after each login). **Logout** in the page
  forgets it. Anyone on your network who opens Salda admin then has that access. Every change
  made there is logged in Monitor as old → new; passwords never are. The page polls about 4
  times a second while open, so close it when done. The pages get the panel's look from
  `static/salda-theme.css`, linked into the served copy after Salda's own stylesheets. It only
  restyles: Salda's markup and scripts are untouched, so every control and label stays.

There is no login: anyone on your Wi-Fi can open the panel (the gateway itself is equally open).

Register addresses come from `MCB 1.30 Modbus table` and are used as-is (no -1 offset).

Salda's Modbus table itself is not included: it is Salda's document. The settings-change history
and `backup.py` need it as `docs/modbus-table.txt`; get the "MCB Modbus table" spreadsheet from
Salda and run `python3 docs/dump_xlsx.py <table>.xlsx > docs/modbus-table.txt`. Without it the panel
runs as usual, only without the settings-change history.

## Backup and restore

`backup.py` saves every register in the Modbus table to `backups/salda-<date>.json` and can put
the settings back:

```bash
python3 backup.py export
python3 backup.py compare backups/salda-2026-11-15-114531.json
python3 backup.py restore backups/salda-2026-11-15-114531.json
python3 backup.py restore backups/salda-2026-11-15-114531.json --apply
```

`restore` without `--apply` only lists what it would write. It writes only settings that differ,
never commands (restart, save, factory reset, filter reset, boost…), passwords, the clock, alarm
status or log, expansion-module values or manufacturer registers. Adjuster and service settings
need the unit unlocked first (password in Salda admin). The unit keeps the last password typed
in HR198/199; backups never store those two registers.

## Home Assistant

[custom_components/salda_smarty](custom_components/salda_smarty) is a Home Assistant integration
built on the same code, replacing the built-in Smarty integration. It offers everything the panel's
Adjust and Settings tabs do, including the weekly schedule, holidays and the alarm log. Install and
switch-over steps:
[docs/home-assistant.md](docs/home-assistant.md). Don't run the panel and the integration against
the gateway at the same time.

## Tests

Tests run against a fake unit and never touch the real one:

```bash
python3 -m unittest discover -s tests
```

## License

MIT, see [LICENSE](LICENSE). Salda's documents and pages that the panel uses are not covered and
not included.
