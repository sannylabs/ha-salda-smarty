"""Config flow: gateway address; polling interval and the adjuster PIN as options."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_PIN, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_UNIT_ID,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UNIT_ID,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .salda.modbus import ModbusClient, ModbusError

GATEWAY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=65535)
        ),
        # A number box: a plain int with this small a range is drawn as a slider.
        vol.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): vol.All(
            NumberSelector(
                NumberSelectorConfig(min=0, max=247, step=1, mode=NumberSelectorMode.BOX)
            ),
            vol.Coerce(int),
        ),
    }
)


def _probe(host: str, port: int, unit_id: int) -> None:
    """Read the system state and software version; raises ModbusError if nothing answers."""
    client = ModbusClient(host, port, unit_id, timeout=3)
    try:
        client.read_input(1, 2)
    finally:
        client.close()


class SaldaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a unit by its gateway address."""

    VERSION = 1

    async def _async_check(self, user_input: dict[str, Any]) -> dict[str, str]:
        try:
            await self.hass.async_add_executor_job(
                _probe, user_input[CONF_HOST], user_input[CONF_PORT], user_input[CONF_UNIT_ID]
            )
        except ModbusError:
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(
                {k: user_input[k] for k in (CONF_HOST, CONF_PORT, CONF_UNIT_ID)}
            )
            errors = await self._async_check(user_input)
            if not errors:
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(GATEWAY_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the gateway address (e.g. after it got a new IP)."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_check(user_input)
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                GATEWAY_SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> SaldaOptionsFlow:
        return SaldaOptionsFlow()


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)
        ),
        # Optional adjuster PIN, so adjuster-level settings work without the Unlock action,
        # also after a restart. Stored in the entry options (and so in HA backups).
        vol.Optional(CONF_PIN): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
    }
)


def _valid_pin(pin: str) -> bool:
    return pin.isascii() and pin.isdigit() and int(pin) <= 9999


class SaldaOptionsFlow(OptionsFlowWithReload):
    """Polling interval and adjuster PIN; the entry reloads when they change."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            options = {k: v for k, v in user_input.items() if k != CONF_PIN}
            pin = (user_input.get(CONF_PIN) or "").strip()  # empty removes the saved PIN
            if pin and not _valid_pin(pin):
                errors[CONF_PIN] = "invalid_pin"
            elif pin:
                options[CONF_PIN] = pin
            if not errors:
                return self.async_create_entry(data=options)
        # The saved PIN is filled in (masked), so saving after changing only the interval keeps it.
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, user_input or self.config_entry.options
            ),
            errors=errors,
        )
