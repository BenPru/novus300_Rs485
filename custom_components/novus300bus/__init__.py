"""Paul Novus 300 RS-485 Bus integration."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_HARDWARE_PROFILE,
    CONF_XOR_PANEL,
    DOMAIN,
    LEGACY_PROFILE_XOR_TFT,
    PROFILE_XOR,
    XOR_REMOVED_SENSORS,
    XOR_TFT_REMOVED_SENSORS,
)
from .coordinator import NovusCoordinator

SUB_DEVICES = (
    ("serial_panel", "panel", "Bedienteil", "TFT"),
    ("serial_fan_slave", "fan_slave", "Lüfter-Slave", "Slave"),
    ("serial_defroster", "defroster", "Defroster", "Defroster"),
)


def _register_sub_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Create the connected components as sub-devices of the unit."""
    registry = dr.async_get(hass)
    if entry.runtime_data.read_only:
        for _, slug, _, _ in SUB_DEVICES:
            device = registry.async_get_device(identifiers={(DOMAIN, f"novus300_{slug}")})
            if device is not None and entry.entry_id in device.config_entries:
                registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
        main = registry.async_get_device(identifiers={(DOMAIN, "novus300")})
        if main is not None:
            registry.async_update_device(
                main.id, model="Novus 300 (XOR, experimental)", sw_version=None
            )
        return
    values = entry.runtime_data.data
    main = registry.async_get_device(identifiers={(DOMAIN, "novus300")})
    if main is None:
        return
    for key, slug, name, model in SUB_DEVICES:
        serial = values.get(key)
        if isinstance(serial, str):
            device = registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, f"novus300_{slug}")},
                via_device_id=main.id,
                name=f"Paul Novus 300 {name}",
                manufacturer="Paul",
                model=model,
                sw_version=serial,
            )
            registry.async_update_device(
                device.id,
                name=f"Paul Novus 300 {name}",
                model=model,
                sw_version=serial,
                serial_number=None,
            )

PLATFORMS = (
    Platform.SENSOR,
    Platform.FAN,
    Platform.BUTTON,
    Platform.SELECT,
    Platform.SWITCH,
)

def _platforms(coordinator: NovusCoordinator) -> tuple[Platform, ...]:
    if coordinator.xor_tft:
        # The regular entities; writes go through 07 with write access via EWT-Klappe
        # (mode, standby, boost, filter reset, settings, clock) and raise without it.
        return (Platform.SENSOR, Platform.BUTTON, Platform.SELECT, Platform.SWITCH)
    if coordinator.read_only:
        # XOR with the LED panel, or the panel not detected yet: run state switch only.
        return (Platform.SENSOR, Platform.BUTTON, Platform.SWITCH)
    return PLATFORMS


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the manual clock synchronization and filter reset services."""

    async def _sync_clock(call: ServiceCall) -> None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("No loaded Novus 300 entry")
        for entry in entries:
            await entry.runtime_data.async_sync_clock()

    async def _reset_filter(call: ServiceCall) -> None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("No loaded Novus 300 entry")
        for entry in entries:
            await entry.runtime_data.async_reset_filter()

    # Serve the dashboard graphic so no file has to be copied to config/www.
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                "/novus300bus",
                str(Path(__file__).parent / "www"),
                cache_headers=False,
            )
        ]
    )
    hass.services.async_register(DOMAIN, "sync_clock", _sync_clock)
    hass.services.async_register(DOMAIN, "reset_filter", _reset_filter)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the Novus integration from a config entry."""
    _migrate_xor_tft_profile(hass, entry)
    config = {**entry.data, **entry.options}
    coordinator = NovusCoordinator(hass, config, entry.entry_id)
    entry.runtime_data = coordinator
    if coordinator.read_only:
        coordinator.on_xor_panel_detected = lambda panel: _save_xor_panel(hass, entry, panel)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(coordinator))
    _register_sub_devices(hass, entry)
    _sync_bypass_entity(hass, entry)
    _remove_obsolete_entities(hass)
    if coordinator.read_only:
        _remove_xor_noise(hass, coordinator.xor_tft)
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: _register_sub_devices(hass, entry))
    )
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: _sync_bypass_entity(hass, entry))
    )
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: _sync_settings_to_options(hass, entry))
    )
    return True


def _migrate_xor_tft_profile(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Replace the pre-release "xor_tft" profile by "xor" with the TFT panel saved."""
    if LEGACY_PROFILE_XOR_TFT not in (
        entry.data.get(CONF_HARDWARE_PROFILE),
        entry.options.get(CONF_HARDWARE_PROFILE),
    ):
        return
    data = {**entry.data, CONF_XOR_PANEL: "tft"}
    options = dict(entry.options)
    for target in (data, options):
        if target.get(CONF_HARDWARE_PROFILE) == LEGACY_PROFILE_XOR_TFT:
            target[CONF_HARDWARE_PROFILE] = PROFILE_XOR
    hass.config_entries.async_update_entry(entry, data=data, options=options)


def _save_xor_panel(hass: HomeAssistant, entry: ConfigEntry, panel: str) -> None:
    """Keep the detected XOR panel; the update listener reloads with its entities."""
    if entry.data.get(CONF_XOR_PANEL) != panel:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_XOR_PANEL: panel}
        )


def _remove_xor_noise(hass: HomeAssistant, tft: bool) -> None:
    """Drop XOR beta sensors that are diagnostics only, or shown by the mode select (TFT)."""
    registry = er.async_get(hass)
    for key in XOR_TFT_REMOVED_SENSORS if tft else XOR_REMOVED_SENSORS:
        if entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"novus300bus_{key}"):
            registry.async_remove(entity_id)


def _remove_obsolete_entities(hass: HomeAssistant) -> None:
    """Drop the installed-part binary sensors; they are fan attributes now."""
    registry = er.async_get(hass)
    for key in (
        "bypass_present",
        "reheater_present",
        "ewt_present",
        "defroster_present",
        "brine_defroster_present",
    ):
        if entity_id := registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"novus300bus_{key}"
        ):
            registry.async_remove(entity_id)


def _sync_bypass_entity(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Enable bypass feedback or summer ventilation for the matching equipment.

    Only a state set by the integration is changed; a user's choice is kept.
    """
    present = entry.runtime_data.bypass_present
    if present is None:
        return
    registry = er.async_get(hass)
    for key in ("bypass", "summer_ventilation"):
        enabled = present if key == "bypass" else not present
        entity_id = registry.async_get_entity_id("switch", DOMAIN, f"novus300bus_{key}")
        if entity_id is None or (reg := registry.async_get(entity_id)) is None:
            continue
        if enabled and reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
            registry.async_update_entity(entity_id, disabled_by=None)
        elif not enabled and reg.disabled_by is None:
            registry.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
            )


def _sync_settings_to_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Store menu settings sent by the unit in the options (no reload)."""
    coordinator = entry.runtime_data
    seen = coordinator.settings_from_bus()
    if not seen or all(entry.options.get(k) == v for k, v in seen.items()):
        return
    coordinator.options_synced = True
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, **seen}
    )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the integration after its options change."""
    if getattr(entry.runtime_data, "options_synced", False):
        entry.runtime_data.options_synced = False
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the Novus integration."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, _platforms(entry.runtime_data))
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded
