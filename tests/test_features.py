"""Test catalog discovery and speaker-reported sensor and selector states."""

from dataclasses import replace

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from py_uma import (
    AckStatus,
    CommandRejected,
    Feature,
    FeatureKind,
    Quantity,
    SpeakerCatalog,
    SpeakerResult,
)

HEATER = Feature(
    16,
    "panel_heater",
    FeatureKind.SELECT,
    "",
    0,
    False,
    False,
    ("off", "low", "medium", "high"),
    None,
)
BANK = Feature(
    2,
    "microphone_bank",
    FeatureKind.SELECT,
    "",
    0,
    False,
    False,
    ("im73d122", "lmd3526b261", "md_lra371"),
    None,
)
TEMPERATURE = Feature(
    13,
    "panel_temperature",
    FeatureKind.NUMBER,
    "°C",
    2,
    True,
    False,
    (),
    Quantity.TEMPERATURE,
)


def sample(snapshot, features, values, revision=42):
    """Build a complete snapshot for a single catalog revision."""
    info = replace(snapshot.catalog.info, catalog_revision=revision)
    catalog = SpeakerCatalog(info, {f.key: f for f in features})
    return replace(snapshot, catalog=catalog, values=values)


async def test_sensors(hass, setup_speaker, snapshot, entity_registry, updates):
    """Expose the catalog's units, precision, measurements and diagnostics."""
    numbers = {
        "esp32_temperature": ("°C", 2, "temperature", 40.25),
        "stm32_temperature": ("°C", 2, "temperature", -3.5),
        "pcb_temperature": ("°C", 2, "temperature", 0.0),
        "amp_temperature": ("°C", 2, "temperature", None),
        "panel_temperature": ("°C", 2, "temperature", 21.5),
        "panel_humidity": ("%", 2, "humidity", 52.0),
        "panel_illuminance": ("lx", 1, "illuminance", 0.0),
        "usb_c_voltage": ("V", 0, "voltage", 12.0),
        "amp_voltage": ("V", 3, "voltage", 19.125),
        "supply_voltage": ("V", 3, "voltage", 19.875),
        "usb_pd_current_limit": ("A", 2, "current", 3.25),
        "uptime": ("min", 0, "duration", 75.0),
    }
    texts = {
        "main_firmware_revision": "v2.1-main",
        "audio_firmware_revision": "v1.7-audio",
        "audio_processor_status": "Online",
        "wifi_ip_address": "192.0.2.45",
        "ethernet_ip_address": None,
        "usb_power_protocol": "USB PD",
    }
    features = [
        Feature(
            i,
            key,
            FeatureKind.NUMBER,
            unit,
            decimals,
            key != "uptime",
            not key.startswith("panel_"),
            (),
            Quantity(device_class),
        )
        for i, (key, (unit, decimals, device_class, _)) in enumerate(numbers.items(), 1)
    ]
    features.extend(
        Feature(i, key, FeatureKind.TEXT, "", 0, False, True, (), None)
        for i, key in enumerate(texts, len(features) + 1)
    )
    values = {key: data[3] for key, data in numbers.items()} | texts
    first = sample(snapshot, features, values)
    await setup_speaker(first)

    for key, value in values.items():
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "uma", f"{snapshot.node_id:016x}_{key}"
        )
        entry = entity_registry.async_get(entity_id)
        state = hass.states.get(entity_id)
        assert state.state == (STATE_UNAVAILABLE if value is None else str(value))
        assert entry.translation_key == key
        assert entry.entity_category == (
            None if key.startswith("panel_") else EntityCategory.DIAGNOSTIC
        )
        if key in numbers:
            unit, decimals, device_class, _ = numbers[key]
            assert entry.unit_of_measurement == unit
            assert entry.original_device_class == device_class
            assert entry.options["sensor"]["suggested_display_precision"] == decimals
            assert state.attributes.get("state_class") == (
                None if key == "uptime" else "measurement"
            )
        else:
            assert entry.unit_of_measurement is None
            assert entry.original_device_class is None

    assert (
        hass.states.get("sensor.kitchen_usb_c_voltage").name == "Kitchen USB-C voltage"
    )
    await updates.put(replace(first, values=values | {"panel_temperature": None}))
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.kitchen_panel_temperature").state == STATE_UNAVAILABLE
    )


async def test_panel_discovery(hass, setup_speaker, snapshot, updates, client):
    """Reuse entities after a panel disappears and returns with new choices."""
    await setup_speaker(snapshot)
    heater = "select.kitchen_panel_humidity_sensor_heater"
    temperature = "sensor.kitchen_panel_temperature"
    assert hass.states.get(heater) is None
    assert hass.states.get(temperature) is None

    panel = sample(
        snapshot,
        [HEATER, TEMPERATURE],
        {"panel_heater": "off", "panel_temperature": 0.0},
    )
    await updates.put(panel)
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "0.0"
    assert hass.states.get(heater).state == "off"
    assert hass.states.get(heater).attributes["options"] == list(HEATER.choices)

    await updates.put(snapshot)
    await hass.async_block_till_done()
    assert hass.states.get(heater).state == STATE_UNAVAILABLE
    assert hass.states.get(temperature).state == STATE_UNAVAILABLE

    changed = replace(HEATER, id=22, choices=("high", "off"))
    current = sample(
        snapshot,
        [changed, TEMPERATURE],
        {"panel_heater": None, "panel_temperature": 15.5},
        revision=43,
    )
    await updates.put(current)
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "15.5"
    assert hass.states.get(heater).state == STATE_UNKNOWN
    assert hass.states.get(heater).attributes["options"] == ["high", "off"]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": heater, "option": "off"}, blocking=True
    )
    client.set_feature.assert_awaited_once_with(
        snapshot.node_id, "panel_heater", "off", catalog=current.catalog
    )


async def test_new_features(hass, setup_speaker, snapshot):
    """Classify untranslated readings by quantity even if units are ambiguous."""
    speed = replace(TEMPERATURE, key="fan_speed", unit="%", quantity=None)
    humidity = replace(speed, id=14, key="room_humidity", quantity=Quantity.HUMIDITY)
    mode = replace(HEATER, key="fan_mode", choices=("auto", "manual"))
    await setup_speaker(
        sample(
            snapshot,
            [speed, humidity, mode],
            {"fan_speed": 50.0, "room_humidity": 45.0, "fan_mode": "auto"},
        )
    )
    state = hass.states.get("sensor.kitchen_fan_speed")
    assert state.name == "Kitchen Fan speed"
    assert state.attributes["unit_of_measurement"] == "%"
    assert "device_class" not in state.attributes
    state = hass.states.get("sensor.kitchen_room_humidity")
    assert state.name == "Kitchen Room humidity"
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["device_class"] == "humidity"
    assert hass.states.get("select.kitchen_fan_mode").state == "auto"


async def test_sensor_catalog_update(
    hass, setup_speaker, snapshot, entity_registry, updates
):
    """Reclassify a probe when a new catalog identifies its quantity."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    probe = Feature(13, "probe", FeatureKind.NUMBER, "", 0, False, True, (), None)
    await setup_speaker(sample(snapshot, [probe], {"probe": 512.0}))
    entity_id = "sensor.kitchen_probe"
    original = entity_registry.async_get(entity_id)
    assert original.original_device_class is None
    assert original.entity_category == EntityCategory.DIAGNOSTIC
    assert original.unit_of_measurement is None
    assert original.options["sensor"]["suggested_display_precision"] == 0

    temperature = replace(TEMPERATURE, key="probe")
    await updates.put(sample(snapshot, [temperature], {"probe": 20.0}, revision=43))
    await hass.async_block_till_done()
    current = entity_registry.async_get(entity_id)
    assert current.id == original.id
    assert current.original_device_class == "temperature"
    assert current.entity_category is None
    assert current.unit_of_measurement == "°F"
    assert current.options["sensor"]["suggested_display_precision"] == 2
    state = hass.states.get(entity_id)
    assert state.attributes["device_class"] == "temperature"
    assert state.attributes["state_class"] == "measurement"
    assert state.attributes["unit_of_measurement"] == "°F"
    assert float(state.state) == 68


async def test_select(hass, setup_speaker, snapshot, updates, client):
    """Use choice tokens and wait for confirmation, even after an accepted write."""
    first = sample(snapshot, [BANK], {"microphone_bank": "im73d122"})
    await setup_speaker(first)
    entity_id = "select.kitchen_microphone_bank"

    async def select(option):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": entity_id, "option": option},
            blocking=True,
        )

    assert hass.states.get(entity_id).attributes["options"] == list(BANK.choices)
    with pytest.raises(ServiceValidationError):
        await select("invalid")
    client.set_feature.assert_not_awaited()

    await select("md_lra371")
    client.set_feature.assert_awaited_once_with(
        snapshot.node_id, "microphone_bank", "md_lra371", catalog=first.catalog
    )
    assert hass.states.get(entity_id).state == "im73d122"
    await updates.put(replace(first, values={"microphone_bank": "lmd3526b261"}))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "lmd3526b261"

    client.set_feature.side_effect = CommandRejected(
        snapshot.node_id, AckStatus.FAILED, speaker_result=SpeakerResult.STALE_CATALOG
    )
    with pytest.raises(HomeAssistantError):
        await select("im73d122")
    assert client.set_feature.await_count == 2
    assert hass.states.get(entity_id).state == "lmd3526b261"
