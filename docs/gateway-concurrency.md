# Salda gateway: Home Assistant drops caused by concurrent clients

Investigated 2026-10-25. Times are local: EEST (UTC+3) until Oct 25 03:00, EET (UTC+2) after.

## Summary

Home Assistant's Salda Smarty device was going **Unavailable every few minutes**.
The cause was this panel: it polled the MB-Gateway every 3 s, and the gateway does not queue
requests from different connections. When the panel's requests and Home Assistant's overlap,
Home Assistant gets no reply and marks the device unavailable. With the panel stopped, the drops
stopped.

## Setup

| What | Address |
|---|---|
| Salda MB-Gateway (Modbus TCP, unit ID 1) | `192.168.68.249:502` |
| Home Assistant (Smarty integration, `pysmarty2` + `pymodbus`) | `192.168.68.108` |
| Mac running this panel | `192.168.68.125` |

Other client: the Salda Air phone app talks to the same gateway directly.

## Symptom

- Smarty entities flip between their value and `unavailable`, each drop lasting about 30 s
  (one Home Assistant update cycle).
- Home Assistant system log, logged 843 times by Oct 25:
  `Unexpected error fetching Smarty data` →
  `pymodbus.exceptions.ModbusIOException: ... No response received of the last requests
  (default: retries+3), CLOSING CONNECTION.`
  It fails on ordinary reads such as holding registers 1–37 and 200–202. `pymodbus` retries
  three times and still gets no answer.

## Evidence

- **No drops before the panel existed.** `fan.state` history shows no `unavailable` from Oct 17
  until Oct 21 13:27. An earlier check of late September found one two-minute dropout in ten days.
- **Start matches.** The first Smarty error was Oct 21 14:07, during manual Modbus probing of the
  gateway. The panel was first started at 14:11.
- **Rate while the panel ran:** about 18 drops per hour (one every ~3.3 min), from Oct 23 21:00
  until Oct 25 09:45 without a break.
- **Controlled test:** the panel was stopped on Oct 25 at 09:45:21 and Home Assistant was watched
  for 15 minutes. At the previous rate that window should have had 4–5 drops. It had **zero**.
- Not fully explained: there were long quiet stretches (Oct 21 16:00–21:00 and Oct 22 07:00 to
  Oct 23 21:00) while the old panel process was alive and the Mac was not always asleep. A likely
  but unverified explanation is that the Mac was away from the home network then.

## Why it happens

- The gateway passes requests to the unit's RS-485 bus one at a time and does not queue requests
  from different TCP connections. An overlapping request is simply not answered.
- The panel's load: 10 requests every 3 s (3 holding, 4 input, 2 coil, 1 discrete block), plus
  5 more every 15 s for settings. That is about 3.7 requests per second, around the clock.
- Home Assistant sends one batch every 30 s, so roughly one batch in seven landed while the
  gateway was busy with the panel.
- The panel itself saw the same thing from its side: about 1 in 10 requests timed out, and its
  client has to skip stale replies by transaction ID.

## Current state (Oct 25)

- **The panel is stopped.** It is not set up to start at login. It starts polling again only if
  someone runs `python3 server.py` or opens the `salda-panel` preview in the Claude desktop app.
- Home Assistant has had the gateway to itself since then and stayed connected.
- Unfinished work: the Monitor graphs feature was interrupted. `tests/test_panel.py` already
  imports `salda.history`, which does not exist yet, so the test suite fails to load until that is
  finished or removed. A panel that records its own history has to poll continuously, which is the
  load that causes the drops; Home Assistant's own history is the better source for graphs.

## Options for several clients

1. **Modbus proxy on Home Assistant (recommended).** An add-on such as
   [ha-modbusproxy](https://github.com/Akulatraxas/ha-modbusproxy) (built on
   [modbus-proxy](https://github.com/tiagocoutinho/modbus-proxy)) keeps the only connection to
   the gateway and queues requests from all clients first come, first served, so busy moments mean
   a short wait instead of a failure.
   - The Smarty integration accepts only an IP and always uses port 502, so the proxy must listen
     on port 502 on the Home Assistant machine (`192.168.68.108`); point the integration there.
   - Start the panel with `--unit-host 192.168.68.108`.
   - If Home Assistant is down, the panel cannot reach the unit either.
   - The Salda Air app probably still connects to the gateway directly unless it accepts a custom
     address; occasional use is a small risk.
   - Capacity is still limited: the panel should poll every 5–10 s, not every 3 s.
2. **One client owns the gateway; others read from it.** For example, the panel reads live values
   and history from Home Assistant and sends commands through it. Limitation: the Smarty
   integration only exposes temperatures, fan speeds, boost, alarm/warning and the filter timer,
   not the schedule, setpoints, airflow or calibration settings the panel edits. Those would still
   need direct gateway access, or the Smarty integration would have to be replaced with Home
   Assistant's generic Modbus integration listing every register.
3. **Send less traffic.** Poll only while a panel page is open, every 10 s, and read settings only
   when Settings is opened. Drops would stop while the panel is closed and become rare while it is
   open, but not impossible. Good together with option 1.
4. **Replace the gateway hardware** with an RS-485-to-Ethernet gateway that has a "multi-host"
   Modbus mode and queues requests itself. Most work: rewiring, and the Salda Air app may only work
   with Salda's own MB-Gateway.

Suggested path: option 1 plus the gentler polling from option 3.

## Update 2026-11-15: the gateway already has multi-host mode (now on)

The "MB-Gateway" turned out to be a **Waveshare RS485-to-Ethernet converter** (device name
WSDEV0001, firmware V1.486; web settings at `http://192.168.68.249/`). Under "Multi-host Settings"
it had Protocol "Modbus TCP to RTU", **Enable Multi-host: No**, **Instruction Time out: 0**.

The user set **Enable Multi-host: Yes** and **Instruction Time out: 480 ms** (must be a multiple
of 32), leaving the rest unchanged. Same read-only test before and after: clients on separate
connections each reading IR1-32 every 0.25 s, single attempts with a 1.5 s timeout, while Home
Assistant kept polling:

| | Before | After |
|---|---|---|
| 1 client, 20 s | 52 answered, 2 lost (3.7%) | 52 answered, 2 lost (3.7%) |
| 3 clients, 45 s | 60 answered, 45 lost (**43%**) | 396 answered, 3 lost (**0.8%**) |

Home Assistant's Salda entities stayed available after the gateway restarted. Overlapping clients
are now queued instead of dropped, so options 1 and 4 above are no longer needed. The ~4% loss with
a single client is separate and unchanged; the integration's retry and missed-poll tolerance cover
it. To undo: Multi-host **No**, timeout **0**.

## How to check again

- Clients connected from the computer running the panel: `lsof -nP -iTCP@192.168.68.249`
- Home Assistant: Settings → System → Logs, search `smarty`; or the history of the Smarty fan entity
  for `unavailable` entries.
- A fair test needs 15 minutes or more: at ~18 drops per hour, 15 minutes without a drop is strong
  evidence; 2–3 minutes is not.
