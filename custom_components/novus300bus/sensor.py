"""Sensors for the Paul Novus 300 bus."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import NovusCoordinator
from .protocol import MESSAGES
from .xor_protocol import (
    BUS_FAULT_PREFIX,
    CAPTURE_CONFIRMED_STAGES,
    FAN_STAGES,
    OPERATING_MODES,
    PANEL_LED,
    PANEL_TFT,
    bus_fault_text,
)


# message key -> (text, possible cause / action), after the Paul Novus 300 manual
MESSAGE_INFO = {
    "none": ("Keine Meldung", ""),
    "filter_change": ("Filter wechseln", "Filterlaufzeit abgelaufen"),
    "sensor_1_error": ("Fehler Sensor 1", "Sensor T1 defekt oder Kurzschluss: prüfen/ersetzen"),
    "sensor_2_error": ("Fehler Sensor 2", "Sensor T2 defekt oder Kurzschluss: prüfen/ersetzen"),
    "input_error": ("Fehler Sensor 3", "Sensor T3 defekt oder Kurzschluss: prüfen/ersetzen"),
    "sensor_4_error": ("Fehler Sensor 4", "Sensor T4 defekt oder Kurzschluss: prüfen/ersetzen"),
    "supply_air_too_low": ("Zulufttemperatur zu niedrig", "Geht weg, wenn die Temperatur über Sollwert + 1 K steigt"),
    "intake_air_too_low": ("Außenlufttemperatur zu niedrig", "Länger als 30 min unter Sollwert; nach 1 h erneut geprüft"),
    "fan_1_hall_error": ("Fehler Lüfter 1 (Hall)", "Lüfterdrehzahl wird nicht gemeldet: Lüfter prüfen"),
    "fan_2_hall_error": ("Fehler Lüfter 2 (Hall)", "Lüfterdrehzahl wird nicht gemeldet: Lüfter prüfen"),
    "bypass_error": ("Fehler Bypass", "Keine Endlage erreicht: Bypass testen (öffnen/schließen)"),
    "bus_version_incompatible": ("BUS-Version inkompatibel", "Software der Komponenten passt nicht zusammen"),
    "too_many_devices": ("Zu viele Geräte am BUS", "Überzählige Komponenten entfernen"),
    "fan_slave_missing": ("Lüfter-Slave nicht verbunden", "Lüfter-Slave anschließen"),
    "fan_slave_comm_error": ("Kommunikationsfehler Lüfter-Slave", "BUS-Verbindung prüfen"),
    "comm_error_general": ("Kommunikationsfehler allgemein", "Anlage vom Netz trennen und neu starten"),
    "heater_comm_error": ("Kommunikationsfehler Nachheizung", "BUS-Verbindung prüfen"),
    "ghe_flap_comm_error": ("Kommunikationsfehler EWT-Klappe", "BUS-Verbindung prüfen"),
    "defroster_comm_error": ("Kommunikationsfehler Defroster", "BUS-Verbindung prüfen"),
    "heating_not_switching_off": ("Heizung schaltet nicht ab", "BUS-Thermostat prüfen/ersetzen"),
    "control_unit_error": ("Allgemeiner Fehler Bedienteil", "BUS-Verbindung zum Bedienteil prüfen"),
}
MESSAGE_TEXTS = {key: text for key, (text, _) in MESSAGE_INFO.items()}

DETAIL_TEXTS = {
    "Out of range": "Wert außerhalb des Bereichs",
}


STATUS_EVENT_TEXTS = {
    "run_state": {
        "stopped": "Anlage ausgeschaltet",
        "running": "Anlage läuft",
        "starting": "Anlage fährt hoch",
        "unknown": "Anlagenstatus unbekannt",
    },
    "air_path": {
        "heat_recovery": "Wärmerückgewinnung aktiv",
        "bypass": "Bypass offen",
        "transition": "Bypass in Bewegung",
        "unknown": "Luftweg unbekannt",
    },
}


def describe_status_event(event: dict[str, str], transient: bool = False) -> str:
    """Return a readable text for a run state or air path change."""
    if transient and event["kind"] == "run_state" and event["state"] == "stopped":
        return "Anlage fährt runter"
    text = STATUS_EVENT_TEXTS[event["kind"]].get(event["state"], event["state"])
    if event["state"] == "unknown" and event.get("raw"):
        text = f"{text} (Wert {event['raw']})"
    return text


def message_text(key: str) -> str:
    """Return the text of a message key (XOR bus faults: "Busfehler Gerät X (name)")."""
    if key.startswith(BUS_FAULT_PREFIX):
        return bus_fault_text(int(key.removeprefix(BUS_FAULT_PREFIX)))
    return MESSAGE_TEXTS.get(key, f"Meldung {key.removeprefix('code_')}")


def message_hint(key: str) -> str:
    """Return the possible cause / action of a message key."""
    if key.startswith(BUS_FAULT_PREFIX):
        hint = "Gerät antwortet nicht am Bus: Verbindung prüfen; Anlage 30 s vom Netz trennen"
        if key == f"{BUS_FAULT_PREFIX}7":
            hint += (
                ". Bei angehakter EWT-Klappe für den Schreibzugang: Home Assistant oder der "
                "Keep-alive war länger als 10 s weg; EWT-Klappe abhaken behebt es sofort"
            )
        return hint
    return MESSAGE_INFO.get(key, ("", ""))[1]


def describe_message(entry: dict[str, str | int]) -> str:
    """Return a readable line: time, code, message and translated detail."""
    code = int(entry["code"])
    text = MESSAGE_TEXTS.get(MESSAGES.get(code, ""), f"Meldung {code}")
    detail = str(entry["detail"])
    if detail.startswith("TempFromBu"):
        detail = f"Temperatur vom Bus ({detail})"
    detail = DETAIL_TEXTS.get(detail, detail)
    moment = datetime.fromisoformat(str(entry["time"]))
    line = f"{moment:%d.%m.%Y %H:%M:%S} · Code {code} · {text}"
    return f"{line} – {detail}" if detail else line


LIVE_KEYS = (
    "supply_air_temperature",
    "outdoor_air_temperature",
    "extract_air_temperature",
    "exhaust_air_temperature",
)


@dataclass(frozen=True)
class NovusSensorDescription:
    """Describe a Novus sensor."""

    key: str
    name: str
    device_class: SensorDeviceClass | None = None
    native_unit_of_measurement: str | None = None
    state_class: SensorStateClass | None = None
    entity_category: EntityCategory | None = None
    options: tuple[str, ...] | None = None
    translation_key: str | None = None
    enabled_default: bool = True


TEMPERATURE_ICONS = {
    "outdoor_air_temperature": "mdi:sun-thermometer-outline",
    "supply_air_temperature": "mdi:thermometer-chevron-up",
    "exhaust_air_temperature": "mdi:thermometer-chevron-down",
    "extract_air_temperature": "mdi:home-thermometer-outline",
}

SENSORS = (
    NovusSensorDescription(
        "supply_air_temperature",
        "2 Zuluft Temperatur Räume",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    NovusSensorDescription(
        "outdoor_air_temperature",
        "1 Außenluft Temperatur",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    NovusSensorDescription(
        "extract_air_temperature",
        "3 Abluft Temperatur Räume",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    NovusSensorDescription(
        "exhaust_air_temperature",
        "4 Fortluft Temperatur",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    NovusSensorDescription(
        "message",
        "Aktuelle Meldung",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "register_44",
        "Register 0x44 (Rohwert, unbekannt)",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        enabled_default=False,
    ),
    NovusSensorDescription(
        "register_62",
        "Register 0x62 (Rohwert, unbekannt)",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        enabled_default=False,
    ),
    NovusSensorDescription(
        "operating_time",
        "Gesamtbetriebszeit",
        SensorDeviceClass.DURATION,
        UnitOfTime.HOURS,
        SensorStateClass.TOTAL_INCREASING,
        EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "fan_operating_time",
        "Lüfterbetriebszeit",
        SensorDeviceClass.DURATION,
        UnitOfTime.HOURS,
        SensorStateClass.TOTAL_INCREASING,
        EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "filter_time_remaining",
        "Filter Restlaufzeit",
        SensorDeviceClass.DURATION,
        UnitOfTime.DAYS,
        SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "param_25",
        "Hardware-Konfigurations-ID",
        entity_category=EntityCategory.DIAGNOSTIC,
        enabled_default=False,
    ),
    NovusSensorDescription(
        "param_44",
        "Systemstatus-Bits",
        entity_category=EntityCategory.DIAGNOSTIC,
        enabled_default=False,
    ),
)

XOR_SENSORS = (
    NovusSensorDescription(
        "xor_fan_stage", "Selected fan stage (experimental)",
    ),
    NovusSensorDescription(
        "xor_operating_mode", "Operating mode (experimental)",
        device_class=SensorDeviceClass.ENUM,
        options=tuple(OPERATING_MODES.values()),
    ),
    NovusSensorDescription(
        "xor_frames_received", "XOR frames received",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "xor_clock", "Bus clock (experimental)",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "xor_last_page", "Last XOR data page",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

# XOR, both panels: regular counters, filter time left and the bypass thresholds.
XOR_COMMON_SENSORS = (
    *(
        d for d in SENSORS
        if d.key in ("message", "operating_time", "fan_operating_time", "filter_time_remaining")
    ),
    NovusSensorDescription(
        "xor_bypass_upper_temperature", "Bypass upper threshold",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NovusSensorDescription(
        "xor_bypass_lower_temperature", "Bypass lower threshold",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)
# TFT panel: stage and mode are shown by the mode select.
XOR_TFT_SENSORS = XOR_COMMON_SENSORS
# LED panel: the 7-step stage and the air mode have no regular entity.
XOR_LED_SENSORS = (
    *(d for d in XOR_SENSORS if d.key in ("xor_fan_stage", "xor_operating_mode")),
    *XOR_COMMON_SENSORS,
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up Novus sensors."""
    coordinator: NovusCoordinator = entry.runtime_data
    if not coordinator.read_only:
        descriptions = SENSORS
    elif coordinator.xor_panel == PANEL_LED:
        descriptions = XOR_LED_SENSORS
    elif coordinator.xor_panel == PANEL_TFT:
        descriptions = XOR_TFT_SENSORS
    else:
        descriptions = XOR_COMMON_SENSORS  # panel not detected yet; reloaded once it is
    async_add_entities(
        [NovusSensor(coordinator, description) for description in descriptions]
    )


class NovusSensor(CoordinatorEntity[NovusCoordinator], SensorEntity, RestoreEntity):
    """Expose a parsed Novus register as a sensor."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: NovusCoordinator, description: NovusSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._description = description
        self._attr_unique_id = f"novus300bus_{description.key}"
        self._attr_device_class = description.device_class
        self._attr_native_unit_of_measurement = description.native_unit_of_measurement
        self._attr_state_class = description.state_class
        self._attr_entity_category = description.entity_category
        self._attr_entity_registry_enabled_default = description.enabled_default
        self._attr_options = description.options
        self._attr_translation_key = description.key
        self._restored_value: float | None = None
        self.entity_id = f"sensor.novus300_{description.key}"
        self._attr_device_info = coordinator.device_info

    async def async_added_to_hass(self) -> None:
        """Restore duration readings until their next bus update."""
        await super().async_added_to_hass()
        if self._description.key not in (
            "operating_time",
            "fan_operating_time",
            "filter_time_remaining",
        ):
            return

        last_state = await self.async_get_last_state()
        if (
            last_state is None
            or self._description.key in self.coordinator.data
            or last_state.attributes.get("unit_of_measurement")
            not in (UnitOfTime.SECONDS, UnitOfTime.HOURS, UnitOfTime.DAYS)
        ):
            return

        try:
            restored_value = float(last_state.state)
        except ValueError:
            return

        previous_unit = last_state.attributes["unit_of_measurement"]
        if (
            previous_unit == UnitOfTime.SECONDS
            and self._description.key
            in ("operating_time", "fan_operating_time")
        ):
            restored_value /= 3600
        elif (
            previous_unit == UnitOfTime.SECONDS
            and self._description.key == "filter_time_remaining"
        ):
            restored_value /= 86400

        self._restored_value = round(restored_value, 2)
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return whether this register has been observed."""
        if self.coordinator.is_stopped and self._description.key in LIVE_KEYS:
            return False
        return (
            self._description.key in self.coordinator.data
            or self._restored_value is not None
        )

    @property
    def native_value(self) -> float | int | str | None:
        """Return the decoded register value."""
        value = self.coordinator.data.get(self._description.key)
        if self._description.key == "xor_fan_stage":
            return value if type(value) is int and value in FAN_STAGES else None
        if self._description.key == "xor_operating_mode":
            return value if value in OPERATING_MODES.values() else None
        if value is None:
            return self._restored_value
        if self._description.key == "message":
            transient = self.coordinator.transient_event()
            if transient is not None:
                return describe_status_event(transient, True)
            return message_text(str(value))
        if self._description.key in (
            "operating_time",
            "fan_operating_time",
        ) and isinstance(
            value, float | int
        ):
            return round(value / 3600, 2)
        if (
            self._description.key == "filter_time_remaining"
            and isinstance(value, float | int)
        ):
            return round(value / 86400, 2)
        return value if isinstance(value, float | int | str) else None

    @property
    def icon(self) -> str | None:
        """Return an icon matching the current operating state."""
        if self._description.key in TEMPERATURE_ICONS:
            return TEMPERATURE_ICONS[self._description.key]
        if self._description.key in ("xor_fan_stage", "xor_operating_mode"):
            return "mdi:fan"
        if self._description.key == "message":
            if self.coordinator.transient_event() is not None:
                return "mdi:message-processing-outline"
            return (
                "mdi:message-check-outline"
                if self.native_value == "Keine Meldung"
                else "mdi:message-alert-outline"
            )
        if self._description.key == "filter_time_remaining":
            remaining = self.coordinator.data.get("filter_time_remaining")
            return (
                "mdi:air-filter"
                if not isinstance(remaining, float | int) or remaining > 0
                else "mdi:alert-circle-outline"
            )
        return None

    @property
    def extra_state_attributes(self) -> dict[str, float | int | str]:
        """Expose the message details and observed status changes."""
        if self._description.key == "xor_fan_stage":
            raw = self.coordinator.data.get("xor_fan_stage_raw")
            mode = self.coordinator.data.get("xor_operating_mode")
            attributes: dict[str, float | int | str] = {
                "source": "04:00, data offset 12",
                "interpretation": "Selected LED stage, not measured speed",
                "mapping_status": (
                    "capture_confirmed" if raw in CAPTURE_CONFIRMED_STAGES
                    else "inferred" if raw in FAN_STAGES else "unmapped"
                ),
                "boost_status": (
                    "active" if mode == "boost"
                    else "inactive" if mode in OPERATING_MODES.values() else "unknown"
                ),
            }
            if isinstance(raw, int):
                attributes["raw_value"] = raw
            return attributes
        if self._description.key == "xor_operating_mode":
            raw = self.coordinator.data.get("xor_operating_mode_raw")
            attributes = {
                "source": "04:00, data offset 13",
                "interpretation": "Panel mode, not measured airflow",
                "mapping_status": "capture_confirmed" if raw in OPERATING_MODES else "unmapped",
            }
            if isinstance(raw, int):
                attributes["raw_value"] = raw
            return attributes
        if self._description.key == "xor_last_page":
            return {
                "format": "address:page (hex); data is raw, meaning unconfirmed",
                "data": self.coordinator.data.get("xor_last_page_data", ""),
            }
        if self._description.key == "message":
            attributes = {"code": self.coordinator.data.get("message_code")}
            time = self.coordinator.message_time()
            transient = self.coordinator.transient_event()
            if transient:
                time = datetime.fromisoformat(transient["time"])
            hint = message_hint(str(self.coordinator.data.get("message")))
            if hint:
                attributes["hint"] = hint
            if time is not None:
                attributes["occurred_at"] = time.isoformat(timespec="seconds")
            names = ("previous_message", "previous_message_2", "previous_message_3")
            for name, entry in zip(names, self.coordinator.message_log(), strict=False):
                attributes[name] = describe_message(entry)
            rows = [
                {
                    "row": "Aktuell",
                    "time": attributes.get("occurred_at", ""),
                    "code": attributes["code"],
                    "message": self.native_value,
                    "hint": attributes.get("hint", ""),
                }
            ]
            for number, entry in enumerate(self.coordinator.message_log(), 1):
                code = int(entry["code"])
                key = MESSAGES.get(code, "")
                rows.append(
                    {
                        "row": "Vorher" if number == 1 else f"Vorher {number}",
                        "time": datetime.fromisoformat(str(entry["time"])).isoformat(
                            timespec="seconds"
                        ),
                        "code": code,
                        "message": MESSAGE_TEXTS.get(key, f"Meldung {code}"),
                        "hint": MESSAGE_INFO.get(key, ("", ""))[1],
                    }
                )
            attributes["message_table"] = rows
            attributes["observed"] = self.coordinator.message_history()
            attributes["status_events"] = [
                f"{datetime.fromisoformat(event['time']):%d.%m.%Y %H:%M:%S} · "
                f"{describe_status_event(event)}"
                for event in self.coordinator.status_events()
            ]
            return attributes
        return {}
