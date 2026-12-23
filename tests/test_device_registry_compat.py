"""Tests for how targets are looked up in the device registry."""
import pytest
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.scheduler.actions import resolve_target
from custom_components.scheduler.entity_schedules import async_get_entity_schedules

from .conftest import action, add_schedule


async def test_no_deprecated_device_registry_use(hass, scheduler, world, monkeypatch):
    """HA 2027.9 stops supporting the registry's devices as a mapping. HA logs
    each deprecated use only once per run, so fail on the report itself."""

    def report_usage(what, **kwargs):
        pytest.fail(f"deprecated: {what}")

    monkeypatch.setattr(dr, "report_usage", report_usage, raising=False)
    kitchen = {"area_id": [world["kitchen"].id]}
    assert resolve_target(hass, kitchen, "light") == [world["lamp"], world["other"]]
    label = {"label_id": [world["dev_lbl"].label_id]}
    assert resolve_target(hass, label, "light") == [world["lamp"]]


async def test_child_device_inherits_parent_area(hass, scheduler, world):
    """a child device without its own area is in its parent's area, both when
    the schedule runs and in the entity's list of schedules"""
    devices = dr.async_get(hass)
    if not hasattr(devices, "async_get_or_create_child"):
        pytest.skip("this Home Assistant version has no child devices")
    entities = er.async_get(hass)
    source = hass.config_entries.async_get_entry(entities.async_get(world["lamp"]).config_entry_id)
    child = devices.async_get_or_create_child(
        config_entry_id=source.entry_id, identifiers={("test", "child")},
        parent_device_id=world["lamp_dev"].id, name="Child device",
    )
    light = entities.async_get_or_create(
        "light", "test", "child", device_id=child.id, suggested_object_id="child", config_entry=source,
    ).entity_id
    hass.states.async_set(light, "off")

    target = {"area_id": [world["kitchen"].id]}
    assert light in resolve_target(hass, target, "light")
    await add_schedule(hass, scheduler, "Kitchen", [action(target)])
    matches = {r["name"]: r["matched_via"]["type"] for r in async_get_entity_schedules(hass, light)}
    assert matches == {"Kitchen": "area"}

    # its own area wins over the parent's
    devices.async_update_child_device(child.id, area_id=world["hall"].id)
    assert light not in resolve_target(hass, target, "light")
    assert async_get_entity_schedules(hass, light) == []
