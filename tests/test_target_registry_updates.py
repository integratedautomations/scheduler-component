"""Registry changes while a timeslot is active: only entities that newly joined
a target may be acted on, entities that were already targeted are left alone."""
import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.scheduler import const

from .conftest import action, add_schedule, fire_later


async def add_active_schedule(hass, coordinator, *actions, **slot):
    """add a schedule with a single timeslot that spans the whole day"""
    coordinator.async_create_schedule(const.ADD_SCHEDULE_SCHEMA({
        "name": "Active",
        "repeat_type": "repeat",
        "timeslots": [{"start": "00:00:00", "stop": "00:00:00", "actions": list(actions), **slot}],
    }))
    await settle(hass)


async def settle(hass):
    """let the debounced registry listener run"""
    await hass.async_block_till_done()
    fire_later(hass, const.TARGET_REGISTRY_UPDATE_DEBOUNCE + 1)
    await hass.async_block_till_done()


def called(calls):
    """entity IDs of the recorded service calls; clears the record"""
    output = []
    for call in calls:
        ids = call.data["entity_id"]
        output.extend([ids] if isinstance(ids, str) else ids)
    calls.clear()
    return sorted(output)


@pytest.fixture
async def turn_on(hass, scheduler, world):
    """an active schedule turning on all lights of the kitchen"""
    calls = async_mock_service(hass, "light", "turn_on")
    await add_active_schedule(hass, scheduler, action({"area_id": [world["kitchen"].id]}))
    # exactly once: adding the schedule's own switch is a registry change too
    assert called(calls) == sorted([world["lamp"], world["other"]])
    return calls


async def test_unrelated_registry_changes_do_not_rerun(hass, scheduler, world, turn_on):
    er.async_get(hass).async_get_or_create("sensor", "test", "new")
    await settle(hass)
    assert called(turn_on) == []

    await add_schedule(hass, scheduler, "Another", [action({"entity_id": [world["solo"]]}, "light.turn_off")])
    await settle(hass)
    assert called(turn_on) == []


async def test_only_joined_entity_is_acted_on(hass, world, turn_on):
    entities = er.async_get(hass)
    entities.async_update_entity(world["solo"], area_id=world["kitchen"].id)
    await settle(hass)
    assert called(turn_on) == [world["solo"]]

    # leaving does nothing, joining again counts as new
    entities.async_update_entity(world["solo"], area_id=None)
    await settle(hass)
    assert called(turn_on) == []
    entities.async_update_entity(world["solo"], area_id=world["kitchen"].id)
    await settle(hass)
    assert called(turn_on) == [world["solo"]]


async def test_renamed_entity_is_not_new(hass, world, turn_on):
    hass.states.async_remove(world["lamp"])
    er.async_get(hass).async_update_entity(world["lamp"], new_entity_id="light.renamed")
    hass.states.async_set("light.renamed", "off")
    await settle(hass)
    assert called(turn_on) == []


async def test_joined_entity_respects_conditions(hass, scheduler, world):
    hass.states.async_set("input_boolean.guest", "off")
    calls = async_mock_service(hass, "light", "turn_on")
    await add_active_schedule(
        hass, scheduler, action({"area_id": [world["kitchen"].id]}),
        conditions=[{"entity_id": "input_boolean.guest", "value": "on", "match_type": "is"}],
        condition_type="and",
    )
    er.async_get(hass).async_update_entity(world["solo"], area_id=world["kitchen"].id)
    await settle(hass)
    assert called(calls) == []
