"""Polls the unit and sends commands to it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from functools import partial
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PIN, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAILED_POLLS_BEFORE_UNAVAILABLE,
    SETTINGS_INTERVAL,
)
from .salda import unit
from .salda.modbus import ModbusClient, ModbusError

_LOGGER = logging.getLogger(__name__)

type SaldaConfigEntry = ConfigEntry[SaldaCoordinator]


@dataclass
class SaldaData:
    """One poll: live state (unit.decode), settings (unit.decode_settings), alarm log page 1."""

    state: dict[str, Any]
    settings: dict[str, Any]
    history: list[dict[str, Any]]


def _block(read, start, count):
    return dict(zip(range(start, start + count), read(start, count), strict=True))


def read_raw(client: ModbusClient, coil_141: int) -> tuple[dict, dict, dict, dict]:
    """Read what unit.decode and unit.decode_settings need, in six requests.

    The panel's unit.read_raw takes ten; fewer, larger blocks leave the gateway free
    for other clients such as the Salda Air app. Coil 141 (duct pressure scale) is
    configuration, so it is read once and passed in.
    """
    hr = _block(client.read_holding, 1, 41)
    ir = _block(client.read_input, 1, 32)
    ir.update(_block(client.read_input, 55, 38))  # to 92: heater and pre-heater outputs
    ir.update(_block(client.read_input, 93, 38))
    coils = _block(client.read_coils, 1, 9)
    coils[141] = coil_141
    di = _block(client.read_discrete, 1, 305)  # alarms 1-72 and power lines 300-305 in one read
    return hr, ir, coils, di


def read_settings_raw(client: ModbusClient) -> dict[int, int]:
    """Holiday and weekly schedule, fan power per speed, sensor corrections: three requests.

    The manual bypass position (HR415) is read separately, see SaldaCoordinator._read_bypass.
    """
    hr = _block(client.read_holding, 210, 100)
    hr.update(_block(client.read_holding, 450, 13))
    hr.update(_block(client.read_holding, 480, 12))
    return hr


class SaldaCoordinator(DataUpdateCoordinator[SaldaData]):
    """Keeps the latest unit snapshot and applies commands."""

    config_entry: SaldaConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SaldaConfigEntry, client: ModbusClient) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self._coil_141: int | None = None
        self._failed_polls = 0
        self._polls = 0
        self._settings_every = max(1, SETTINGS_INTERVAL // interval)
        self._settings_due = True
        self._settings_hr: dict[int, int] = {}
        self._bypass_hr: int | None = None  # HR415, last value read
        self._bypass_due = True
        self._history: list[dict[str, Any]] = []
        self._alarm_codes: set[int] = set()
        # The adjuster PIN: saved in the options (Configure), or typed into the Unlock action,
        # which overrides it in memory until the next restart.
        saved_pin = entry.options.get(CONF_PIN)
        self._pin: int | None = int(saved_pin) if saved_pin else None

    def _read(self) -> SaldaData:
        if self._coil_141 is None:
            self._coil_141 = self.client.read_coils(141, 1)[0]
        hr, ir, coils, di = read_raw(self.client, self._coil_141)
        # The unit's clock is local time without a zone; compare it with HA's local time.
        now = dt_util.now().replace(tzinfo=None)
        state = unit.decode(hr, ir, coils, di, now=now)
        codes = {a["code"] for a in state["alarms"]}
        if self._settings_due or self._polls % self._settings_every == 0:
            self._settings_hr = read_settings_raw(self.client)
            self._history = unit.read_alarm_history(self.client)
            self._settings_due = False
            self._bypass_due = True
        elif codes - self._alarm_codes:
            self._history = unit.read_alarm_history(self.client)
        if self._bypass_due:
            self._read_bypass()
        self._alarm_codes = codes
        self._polls += 1
        bypass = {} if self._bypass_hr is None else {415: self._bypass_hr}
        settings = unit.decode_settings({**self._settings_hr, **bypass, **hr}, coils)
        return SaldaData(state, settings, self._history)

    def _read_bypass(self) -> None:
        """Read HR415 on its own (the registers between it and 450 are partly undefined).

        Manual control is the one register outside the blocks the integration was built on, so
        a failed read must not take the whole unit down: keep the last value (or none, shown as
        unknown) and try again on the next poll.
        """
        try:
            self._bypass_hr = self.client.read_holding(415, 1)[0]
        except ModbusError as err:
            _LOGGER.debug("Bypass position (HR415) not read (%s); trying again next poll", err)
            return
        self._bypass_due = False

    async def _async_update_data(self) -> SaldaData:
        try:
            data = await self.hass.async_add_executor_job(self._read)
        except ModbusError as err:
            self._failed_polls += 1
            if self.data is not None and self._failed_polls < FAILED_POLLS_BEFORE_UNAVAILABLE:
                _LOGGER.debug("Poll %s failed (%s); keeping last values", self._failed_polls, err)
                return self.data
            # A real outage, e.g. a power cut, which may also have ended a manual bypass hold:
            # read the settings as soon as the unit answers again.
            self._settings_due = True
            raise UpdateFailed(f"Unit not responding: {err}") from err
        self._failed_polls = 0
        return data

    async def _async_write(self, func, *args) -> None:
        try:
            await self.hass.async_add_executor_job(func, *args)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        except ModbusError as err:
            raise HomeAssistantError(f"Could not write to the unit: {err}") from err
        await self.async_request_refresh()

    async def async_command(self, action: str, value: Any = None) -> None:
        """Run one of unit.run_command's everyday actions, then refresh."""
        now = dt_util.now().replace(tzinfo=None) if action == "sync_clock" else None
        await self._async_write(partial(unit.run_command, now=now), self.client, action, value)

    async def async_set_settings(self, changes: dict[str, Any]) -> None:
        """Validate and write settings (unit.FIELDS names), then re-read them all.

        Adjuster-level settings need the unit unlocked; with a PIN from the unlock
        action, the unit is unlocked again whenever it has locked itself.
        """
        try:
            writes = unit.validate_settings(changes, self.data.settings)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        pin = None
        if any(field.level == "adjuster" for field, _ in writes) and self.data.state["access_level"] < 1:
            if self._pin is None:
                raise ServiceValidationError(
                    "The unit is locked. Run the Salda Smarty: Unlock action with the adjuster PIN first."
                )
            pin = self._pin
        self._settings_due = True
        await self._async_write(self._write_settings, writes, pin)

    def _write_settings(self, writes: list, pin: int | None) -> None:
        if pin is not None:
            unit.unlock(self.client, pin)
        unit.write_settings(self.client, writes)

    async def async_unlock(self, pin: int) -> None:
        """Enter the adjuster PIN and remember it until Home Assistant restarts."""
        await self._async_write(unit.unlock, self.client, pin)
        self._pin = pin

    async def async_alarm_history(self, page: int) -> list[dict[str, Any]]:
        """One page of the unit's alarm log (1 newest .. 5 oldest)."""
        try:
            return await self.hass.async_add_executor_job(unit.read_alarm_history, self.client, page)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        except ModbusError as err:
            raise HomeAssistantError(f"Could not read the unit: {err}") from err
