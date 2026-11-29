"""Fixtures: an in-memory fake unit stands in for the Modbus client (never the real one)."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homeassistant.const import CONF_HOST, CONF_PORT  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.salda_smarty.const import CONF_UNIT_ID, DOMAIN  # noqa: E402
from custom_components.salda_smarty.salda.modbus import ModbusError  # noqa: E402

pytest_plugins = "pytest_homeassistant_custom_component"

GATEWAY = {CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1}

PIN = 1234


async def call(hass, domain, service, entity_id, **data):
    await hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)


def _alarm_log(*events):
    """Ten (yy, mm, dd, h, min, alarm id) slots as the unit stores them in HR331-390."""
    words = [part for event in events for part in event]
    return words + [0] * (60 - len(words))


class FakeClient:
    """Dict-backed registers with ModbusClient's read/write methods.

    Starts like the real unit on 2026-11-02: speed 2 (Economy), no exhaust, RH or CO2
    sensors, no alarms, unlocked to service level. Two weekly events (one on), no holidays,
    two W.08 warnings on the newest alarm-log page.
    """

    def __init__(self):
        self.hr = {1: 2, 2: 210, 4: 0, 6: 225, 14: 900, 15: 0, 16: 11, 17: 1, 18: 3, 19: 1,
                   20: 5, 21: 70, 22: 50, 23: 30, 24: 30, 25: 20, 27: 8, 29: 190, 30: 170,
                   31: 100, 32: 150, 330: 1}
        # Weekly event = state, speed, temp, days, hour, minute from HR250; -1 = deleted.
        self.hr.update(zip(range(250, 262), (0, 2, -1, 31, 7, 0, 1, 1, 0, 96, 22, 30)))
        self.hr.update({250 + 6 * i: -1 for i in range(2, 10)})
        self.hr.update({210 + 8 * i: -1 for i in range(5)})
        self.hr.update(zip(range(450, 454), (250, 500, 700, 1000)))
        self.hr.update(zip(range(456, 460), (250, 500, 700, 1000)))
        self.hr[415] = -1  # bypass position: Auto (factory default)
        self.ir = {93: 250,  # bypass at 25.0 %
                   1: 2, 2: 127, 4: 26, 5: 11, 6: 2, 8: 14, 9: 0, 10: 0, 11: 817, 13: 0,
                   17: 225, 18: 183, 19: 185, 21: 160, 30: 89, 55: 3183, 56: 3120, 58: 1000,
                   60: 266, 62: 1000, 64: 282, 77: 112, 78: 225, 79: 315, 80: 450,
                   83: 112, 84: 225, 85: 315, 86: 450, 106: 2, 125: 78}
        self.alarm_log = {1: _alarm_log((26, 9, 26, 3, 12, 8), (26, 9, 25, 2, 40, 8)),
                          2: _alarm_log((26, 8, 21, 4, 0, 8))}
        self.coils, self.di = {}, {}
        self.writes = []
        self.offline = False
        self.reads = 0
        self.closed = False

    def _check(self):
        if self.offline:
            raise ModbusError("gateway not responding (timed out)")

    def _words(self, table, addr, count):
        self._check()
        self.reads += 1
        return [table.get(a, 0) for a in range(addr, addr + count)]

    def read_holding(self, addr, count):
        if addr == 331:  # the alarm-log page selected by HR330
            self._check()
            self.reads += 1
            return self.alarm_log.get(self.hr[330], _alarm_log())[:count]
        return self._words(self.hr, addr, count)

    def read_input(self, addr, count):
        return self._words(self.ir, addr, count)

    def read_coils(self, addr, count):
        return self._words(self.coils, addr, count)

    def read_discrete(self, addr, count):
        return self._words(self.di, addr, count)

    def write_register(self, addr, value):
        self._check()
        self.hr[addr] = value
        self.writes.append(("hr", addr, value))
        if addr == 198 and value == PIN:
            self.ir[106] = 1

    def write_coil(self, addr, on):
        self._check()
        self.coils[addr] = int(on)
        self.writes.append(("coil", addr, int(on)))

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def fake_unit():
    fake = FakeClient()
    with (
        patch("custom_components.salda_smarty.ModbusClient", return_value=fake),
        patch("custom_components.salda_smarty.config_flow.ModbusClient", return_value=fake),
    ):
        yield fake


@pytest.fixture
def config_entry():
    return MockConfigEntry(domain=DOMAIN, title="Salda Smarty", data=dict(GATEWAY))


@pytest.fixture
async def setup_integration(hass, fake_unit, config_entry):
    """Set up the integration against the fake unit; returns the config entry."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture
def entity_id(hass):
    """Look up an entity id by platform and description key."""

    def lookup(platform, key):
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")

    return lookup
