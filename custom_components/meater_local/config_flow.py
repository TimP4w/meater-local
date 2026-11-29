"""Config flow for MEATER Local (single hub entry)."""
from __future__ import annotations

import random
from typing import Any

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN
from .protocol import parse_manufacturer_data, product_name, COMPANY_ID


class MeaterLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovered: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        adv = parse_manufacturer_data(discovery_info.manufacturer_data.get(COMPANY_ID, b""))
        if adv is None:
            return self.async_abort(reason="not_supported")
        self._discovered = product_name(adv.product_code)
        self.context["title_placeholders"] = {"name": self._discovered}
        return await self.async_step_user()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(
                title="MEATER Local",
                data={"client_id": random.getrandbits(63) | 1},
            )
        return self.async_show_form(
            step_id="user",
            description_placeholders={"name": self._discovered or "MEATER"},
        )
