"""Tests for skip next, running a chosen timeslot, scheduler.get, add/edit/copy.

All tests run with a frozen clock, at 10:00 on Wednesday 10 June 2026 in the
time zone of the test instance.
"""
from datetime import datetime, timedelta

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.scheduler import const
from custom_components.scheduler.switch import ScheduleEntity

from .conftest import action

GUARD = "binary_sensor.guard"
ENTITY = "switch.schedule_test"


def at(hour, minute=0, second=0, day=10):
    return datetime(
        2026, 6, day, hour, minute, second, tzinfo=dt_util.get_default_time_zone()
    )


@pytest.fixture
def clock(hass, freezer):
    """freeze time; must be requested before the scheduler fixture"""
    freezer.move_to(at(10))
    return freezer


@pytest.fixture
def calls(hass):
    hass.states.async_set(GUARD, "off")
    return async_mock_service(hass, "light", "turn_on")


async def travel(hass, clock, when):
    clock.move_to(when)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def slot(world, start, stop=None, brightness=100, **extra):
    data = {
        "start": start,
        "actions": [
            {
                **action({"entity_id": [world["lamp"]]}),
                "service_data": {"brightness": brightness},
            }
        ],
        **extra,
    }
    if stop:
        data["stop"] = stop
    return data


def condition(value, match_type="is", entity_id=GUARD):
    return {"entity_id": entity_id, "match_type": match_type, "value": value}


async def create(hass, coordinator, slots, name="Test", repeat_type="repeat", **extra):
    data = const.ADD_SCHEDULE_SCHEMA(
        {"name": name, "repeat_type": repeat_type, "timeslots": slots, **extra}
    )
    schedule = coordinator.async_create_schedule(data)
    await hass.async_block_till_done()
    return schedule.schedule_id


async def call(hass, service, **data):
    await hass.services.async_call("scheduler", service, data, blocking=True)
    await hass.async_block_till_done()


async def respond(hass, service, **data):
    result = await hass.services.async_call(
        "scheduler", service, data, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    return result


def attr(hass, name, entity_id=ENTITY):
    return hass.states.get(entity_id).attributes[name]


# skip next


async def test_skip_single_time(hass, clock, scheduler, world, calls):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    assert attr(hass, "next_trigger") == at(16).isoformat()
    assert attr(hass, "skipped_trigger") is None

    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "skipped_trigger") == at(16).isoformat()
    assert attr(hass, "next_trigger") == at(16, day=11).isoformat()
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-10", "start": "16:00:00"}
    ]

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    assert attr(hass, "skipped_trigger") is None
    assert attr(hass, "next_trigger") == at(16, day=11).isoformat()
    assert hass.states.get(ENTITY).state == "on"

    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1


async def test_skip_twice_skips_once(hass, clock, scheduler, world, calls):
    await create(hass, scheduler, [slot(world, "16:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)
    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "skipped_trigger") == at(16).isoformat()
    assert attr(hass, "next_trigger") == at(16, day=11).isoformat()


async def test_skip_one_of_several_timeslots(hass, clock, scheduler, world, calls):
    await create(
        hass,
        scheduler,
        [
            slot(world, "12:00:00", "13:00:00", brightness=10),
            slot(world, "16:00:00", "17:00:00", brightness=20),
        ],
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "skipped_trigger") == at(12).isoformat()
    assert attr(hass, "next_slot") == 1
    assert attr(hass, "next_trigger") == at(16).isoformat()

    await travel(hass, clock, at(12, 0, 1))
    assert len(calls) == 0
    assert attr(hass, "current_slot") is None

    await travel(hass, clock, at(16, 0, 1))
    assert [c.data["brightness"] for c in calls] == [20]


async def test_skip_back_to_back(hass, clock, scheduler, world, calls):
    """skipping while a timeslot is active neither re-runs nor ends it"""
    await create(
        hass,
        scheduler,
        [
            slot(world, "09:00:00", "12:00:00", brightness=10),
            slot(world, "12:00:00", "16:00:00", brightness=20),
        ],
    )
    assert len(calls) == 1

    await call(hass, "skip_next", entity_id=ENTITY)
    assert len(calls) == 1
    assert attr(hass, "current_slot") == 0
    assert attr(hass, "skipped_trigger") == at(12).isoformat()

    await travel(hass, clock, at(12, 0, 1))
    assert len(calls) == 1
    assert attr(hass, "current_slot") is None
    assert attr(hass, "skipped_trigger") is None


@pytest.mark.parametrize("repeat_type", ["single", "pause"])
async def test_skip_does_not_complete_schedule(
    hass, clock, scheduler, world, calls, repeat_type
):
    """the last timeslot ends where the skipped first one begins, which must
    not count as the schedule being finished"""
    sid = await create(
        hass,
        scheduler,
        [
            slot(world, "12:00:00", "16:00:00", brightness=10),
            slot(world, "08:00:00", "12:00:00", brightness=20),
        ],
        repeat_type=repeat_type,
    )
    assert attr(hass, "current_slot") == 1

    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(12, 0, 1))

    assert sid in scheduler.store.schedules
    assert scheduler.store.schedules[sid].enabled is True
    assert hass.states.get(ENTITY).state == "on"


async def test_single_schedule_runs_on_the_next_day(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass, scheduler, [slot(world, "16:00:00")], repeat_type="single"
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(16, 0, 1))
    assert sid in scheduler.store.schedules
    assert len(calls) == 0

    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1
    # one minute later the schedule has finished and is removed
    await travel(hass, clock, at(16, 2, day=11))
    assert sid not in scheduler.store.schedules


async def test_skip_last_occurrence_before_end_date(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [slot(world, "16:00:00")],
        repeat_type="single",
        end_date="2026-06-10",
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "skipped_trigger") == at(16).isoformat()
    assert attr(hass, "next_trigger") is None
    assert hass.states.get(ENTITY).state == "on"

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    assert attr(hass, "skipped_trigger") is None
    assert sid in scheduler.store.schedules


async def test_skip_sunset(hass, clock, scheduler, world, calls):
    def set_sun(sunset):
        hass.states.async_set(
            const.SUN_ENTITY,
            "above_horizon",
            {
                "next_rising": at(5, 45, day=11).isoformat(),
                "next_setting": sunset.isoformat(),
            },
        )

    set_sun(at(20, 30))
    await create(hass, scheduler, [slot(world, "sunset-00:30:00")])
    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "skipped_trigger") == at(20).isoformat()
    assert attr(hass, "next_trigger") == at(20, day=11).isoformat()

    # the sun time drifts while the skip is pending
    set_sun(at(20, 40))
    await hass.async_block_till_done()
    assert attr(hass, "skipped_trigger") == at(20, 10).isoformat()
    assert attr(hass, "next_trigger") == at(20, 10, day=11).isoformat()

    await travel(hass, clock, at(20, 10, 1))
    assert len(calls) == 0
    assert attr(hass, "skipped_trigger") is None


async def test_skip_survives_restart(
    hass, hass_storage, clock, scheduler, world, calls
):
    sid = await create(hass, scheduler, [slot(world, "16:00:00", "17:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)

    await scheduler.store.async_save()
    stored = hass_storage["scheduler.storage"]["data"]["schedules"][0]
    assert stored["skip"] == [{"date": "2026-06-10", "start": "16:00:00"}]

    await travel(hass, clock, at(16, 30))
    # read the schedules from disk and start them as after a restart
    await scheduler.store.async_load()
    async_dispatcher_send(hass, const.EVENT_ITEM_UPDATED, sid)
    await hass.async_block_till_done()

    assert scheduler.store.schedules[sid].skip == stored["skip"]
    assert attr(hass, "current_slot") is None
    assert len(calls) == 0


@pytest.mark.parametrize("cancel", [False, True])
async def test_skipped_timeslot_stays_skipped(
    hass, clock, scheduler, world, calls, cancel
):
    """skipping the next run (and undoing that) while inside a skipped
    timeslot must not bring the running one back to life"""
    sid = await create(
        hass,
        scheduler,
        [slot(world, "16:00:00", "17:00:00")],
        repeat_type="single",
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(16, 30))

    await call(hass, "skip_next", entity_id=ENTITY)
    today = {"date": "2026-06-10", "start": "16:00:00"}
    tomorrow = {"date": "2026-06-11", "start": "16:00:00"}
    assert scheduler.store.schedules[sid].skip == [today, tomorrow]
    assert attr(hass, "skipped_trigger") == at(16, day=11).isoformat()
    if cancel:
        await call(hass, "cancel_skip", entity_id=ENTITY)
        assert scheduler.store.schedules[sid].skip == [today]
        assert attr(hass, "skipped_trigger") is None
    next_run = at(16, day=11 if cancel else 12).isoformat()

    assert attr(hass, "current_slot") is None
    assert attr(hass, "next_trigger") == next_run
    assert len(calls) == 0

    # read the schedules from disk and start them as after a restart
    await scheduler.store.async_save()
    await scheduler.store.async_load()
    async_dispatcher_send(hass, const.EVENT_ITEM_UPDATED, sid)
    await hass.async_block_till_done()
    assert attr(hass, "current_slot") is None
    assert attr(hass, "next_trigger") == next_run
    assert len(calls) == 0

    await travel(hass, clock, at(17, 0, 1))
    assert sid in scheduler.store.schedules
    assert len(calls) == 0


async def test_old_skips_are_dropped(hass, clock, scheduler, world, calls):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    for day in [10, 11, 12]:
        await travel(hass, clock, at(10, day=day))
        await call(hass, "skip_next", entity_id=ENTITY)

    assert [s["date"] for s in scheduler.store.schedules[sid].skip] == [
        "2026-06-11",
        "2026-06-12",
    ]


async def test_cancel_skip(hass, clock, scheduler, world, calls):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)
    await call(hass, "cancel_skip", entity_id=ENTITY)

    assert scheduler.store.schedules[sid].skip is None
    assert attr(hass, "skipped_trigger") is None
    assert attr(hass, "next_trigger") == at(16).isoformat()
    with pytest.raises(ServiceValidationError):
        await call(hass, "cancel_skip", entity_id=ENTITY)

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 1


async def test_skip_errors(hass, clock, scheduler, world, calls):
    await create(hass, scheduler, [slot(world, "16:00:00")], name="Off")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.schedule_off"}, blocking=True
    )
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await call(hass, "skip_next", entity_id="switch.schedule_off")

    await create(
        hass, scheduler, [slot(world, "16:00:00")], name="Old", end_date="2026-06-01"
    )
    with pytest.raises(ServiceValidationError):
        await call(hass, "skip_next", entity_id="switch.schedule_old")


@pytest.mark.parametrize(
    "changes",
    [
        {"weekdays": ["wed", "thu"]},
        {"start_date": "2026-06-01"},
        {"end_date": "2026-07-01"},
        {"timeslots": "moved"},
    ],
)
async def test_edit_of_times_clears_skip(
    hass, clock, scheduler, world, calls, changes
):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)
    if "timeslots" in changes:
        changes = {"timeslots": [slot(world, "17:00:00")]}

    await call(hass, "edit", entity_id=ENTITY, **changes)

    assert scheduler.store.schedules[sid].skip is None
    assert attr(hass, "skipped_trigger") is None


async def test_other_edits_keep_skip(hass, clock, scheduler, world, calls):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)
    skip = scheduler.store.schedules[sid].skip

    # same times, other actions; the card sends everything on each save
    await call(
        hass,
        "edit",
        entity_id=ENTITY,
        weekdays=["daily"],
        start_date=None,
        end_date=None,
        timeslots=[slot(world, "16:00", brightness=50)],
    )
    assert scheduler.store.schedules[sid].skip == skip
    assert attr(hass, "skipped_trigger") == at(16).isoformat()

    for service in ["turn_off", "turn_on"]:
        await hass.services.async_call(
            "switch", service, {"entity_id": ENTITY}, blocking=True
        )
        await hass.async_block_till_done()
    assert attr(hass, "skipped_trigger") == at(16).isoformat()

    await call(hass, "edit", entity_id=ENTITY, name="Renamed")
    entity_id = hass.data["scheduler"]["schedules"][sid].entity_id
    assert scheduler.store.schedules[sid].skip == skip
    assert attr(hass, "skipped_trigger", entity_id) == at(16).isoformat()
    assert attr(hass, "next_trigger", entity_id) == at(16, day=11).isoformat()


# run_action


async def test_run_chosen_timeslot(hass, clock, scheduler, world, calls):
    await create(
        hass,
        scheduler,
        [
            slot(world, "12:00:00", "13:00:00", brightness=10),
            slot(
                world,
                "16:00:00",
                "17:00:00",
                brightness=20,
                conditions=[condition("on")],
            ),
        ],
    )
    # outside of any timeslot nothing runs without a timeslot number
    await call(hass, "run_action", entity_id=ENTITY)
    assert len(calls) == 0

    await call(hass, "run_action", entity_id=ENTITY, timeslot=0)
    assert [c.data["brightness"] for c in calls] == [10]

    # timeslot takes priority over time, and its conditions are checked
    await call(hass, "run_action", entity_id=ENTITY, timeslot=1, time="12:30:00")
    assert len(calls) == 1
    await call(
        hass, "run_action", entity_id=ENTITY, timeslot=1, skip_conditions=True
    )
    assert [c.data["brightness"] for c in calls] == [10, 20]
    assert attr(hass, "next_trigger") == at(12).isoformat()

    with pytest.raises(ServiceValidationError):
        await call(hass, "run_action", entity_id=ENTITY, timeslot=2)


async def test_run_timeslot_of_disabled_schedule(
    hass, clock, scheduler, world, calls
):
    await create(hass, scheduler, [slot(world, "16:00:00")])
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": ENTITY}, blocking=True
    )
    await hass.async_block_till_done()

    await call(hass, "run_action", entity_id=ENTITY, timeslot=0)
    assert len(calls) == 1
    assert hass.states.get(ENTITY).state == "off"


# scheduler.get and attributes


async def test_get_returns_everything(hass, clock, scheduler, world, calls):
    conditions = [condition("off"), condition("on")]
    sid = await create(
        hass,
        scheduler,
        [
            slot(
                world, "12:00:00", "13:00:00", brightness=10,
                conditions=conditions, condition_type="and",
            ),
            slot(
                world, "16:00:00", "17:00:00", brightness=20,
                conditions=conditions,
            ),
            slot(
                world, "18:00:00", "19:00:00",
                conditions=[condition("abc", "below")],
            ),
        ],
        tags=["lights"],
        end_date="2026-12-31",
    )
    await create(hass, scheduler, [slot(world, "20:00:00")], name="Second")

    result = await respond(hass, "get", entity_id=ENTITY)
    assert len(result["schedules"]) == 1
    item = result["schedules"][0]
    assert item["schedule_id"] == sid
    assert item["entity_id"] == ENTITY
    assert item["name"] == "Test"
    assert item["enabled"] is True
    assert item["state"] == "on"
    assert item["weekdays"] == ["daily"]
    assert item["start_date"] is None
    assert item["end_date"] == "2026-12-31"
    assert item["repeat_type"] == "repeat"
    assert item["tags"] == ["lights"]
    assert item["current_slot"] is None
    assert item["next_slot"] == 0
    assert item["next_trigger"] == at(12).isoformat()
    assert item["skipped_trigger"] is None

    first = item["timeslots"][0]
    assert first["start"] == "12:00:00"
    assert first["stop"] == "13:00:00"
    assert first["condition_type"] == "and"
    assert first["track_conditions"] is False
    assert [c["value"] for c in first["conditions"]] == ["off", "on"]
    assert first["actions"] == [
        {
            "service": "light.turn_on",
            "service_data": {"brightness": 10},
            "target": {"entity_id": [world["lamp"]]},
            "target_filter": None,
        }
    ]
    assert [t["conditions_met"] for t in item["timeslots"]] == [False, True, False]

    # conditions_met agrees with what actually runs
    await call(hass, "run_action", entity_id=ENTITY, timeslot=0)
    assert len(calls) == 0
    await call(hass, "run_action", entity_id=ENTITY, timeslot=1)
    assert [c.data["brightness"] for c in calls] == [20]

    assert len((await respond(hass, "get"))["schedules"]) == 2
    both = await respond(hass, "get", entity_id=[ENTITY, "switch.schedule_second"])
    assert [s["name"] for s in both["schedules"]] == ["Test", "Second"]
    with pytest.raises(ServiceValidationError):
        await respond(hass, "get", entity_id="switch.unknown")


async def test_entity_attributes(hass, clock, scheduler, world, calls):
    data = slot(world, "16:00:00", conditions=[condition("on")])
    data["actions"][0]["target_filter"] = {"exclude": ["light.nothing"]}
    await create(hass, scheduler, [data])

    assert attr(hass, "enabled") is True
    assert attr(hass, "repeat_type") == "repeat"
    assert attr(hass, "start_date") is None
    assert attr(hass, "end_date") is None
    schedule = attr(hass, "schedule")
    assert schedule[0]["start"] == "16:00:00"
    assert schedule[0]["conditions"][0]["entity_id"] == GUARD
    assert schedule[0]["actions"][0]["service_data"] == {"brightness": 100}
    assert "target_filter" not in schedule[0]["actions"][0]
    # existing attributes are unchanged
    assert attr(hass, "timeslots") == ["16:00:00"]
    assert "schedule" in ScheduleEntity._unrecorded_attributes


async def test_websocket_skipped_trigger(
    clock, hass, hass_ws_client, scheduler, world, calls
):
    sid = await create(hass, scheduler, [slot(world, "16:00:00")])
    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "scheduler/item", "schedule_id": sid})
    result = (await client.receive_json())["result"]
    assert result["skipped_trigger"] is None

    await call(hass, "skip_next", entity_id=ENTITY)
    await client.send_json({"id": 2, "type": "scheduler"})
    result = (await client.receive_json())["result"][0]
    assert result["skipped_trigger"] == at(16).isoformat()
    assert "skip" not in result


async def test_websocket_is_told_about_a_pending_skip(
    clock, hass, hass_ws_client, scheduler, world, calls
):
    """an open card fetches the schedule again after such an event"""
    sid = await create(
        hass, scheduler, [slot(world, "16:00:00", conditions=[condition("on")])]
    )
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "scheduler_updated"})
    assert (await client.receive_json())["success"]

    for service in ("skip_next", "cancel_skip"):
        await call(hass, service, entity_id=ENTITY)
        event = (await client.receive_json())["event"]
        assert event == {"event": const.EVENT_TIMER_UPDATED, "schedule_id": sid}
        assert attr(hass, "skip_when_conditions_met") is (service == "skip_next")


# add, edit, copy


async def test_add_returns_the_new_entity(hass, clock, scheduler, world, calls):
    data = {
        "name": "Test",
        "repeat_type": "repeat",
        "timeslots": [
            slot(
                world,
                "16:00:00",
                conditions=[condition("on")],
                condition_type="and",
            )
        ],
    }
    first = await respond(hass, "add", **data)
    assert first["entity_id"] == ENTITY
    assert hass.states.get(ENTITY) is not None
    stored = scheduler.store.schedules[first["schedule_id"]]
    assert stored.timeslots[0].conditions[0].value == "on"

    # Home Assistant picks another entity_id when the name is taken
    second = await respond(hass, "add", **data)
    assert second["entity_id"] == "switch.schedule_test_2"
    assert second["schedule_id"] != first["schedule_id"]

    # no response requested
    await call(hass, "add", **data)
    assert len(scheduler.store.schedules) == 3


async def test_copy(hass, clock, scheduler, world, calls):
    sid = await create(
        hass,
        scheduler,
        [slot(world, "16:00:00", conditions=[condition("on")])],
        tags=["lights"],
    )
    await call(hass, "skip_next", entity_id=ENTITY)

    result = await respond(hass, "copy", entity_id=ENTITY, name="Other")
    assert result["entity_id"] == "switch.schedule_other"
    new = scheduler.store.schedules[result["schedule_id"]]
    assert new.skip is None
    assert new.skip_when_met is None
    assert new.timeslots[0].conditions[0].value == "on"
    assert attr(hass, "skip_when_conditions_met", result["entity_id"]) is False
    assert attr(hass, "next_trigger", result["entity_id"]) == at(16).isoformat()
    assert attr(hass, "tags", result["entity_id"]) == ["lights"]
    assert scheduler.store.schedules[sid].skip_when_met is not None

    result = await respond(hass, "copy", entity_id=ENTITY, name=None)
    assert scheduler.store.schedules[result["schedule_id"]].name is None
    assert hass.states.get(result["entity_id"]) is not None

    with pytest.raises(ServiceValidationError):
        await respond(hass, "copy", entity_id="switch.unknown")


async def test_edit_service_keeps_and_clears_dates(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [slot(world, "16:00:00")],
        start_date="2026-06-01",
        end_date="2026-12-31",
    )
    await call(hass, "edit", entity_id=ENTITY, repeat_type="pause")
    assert scheduler.store.schedules[sid].start_date == "2026-06-01"
    assert scheduler.store.schedules[sid].end_date == "2026-12-31"

    await call(hass, "edit", entity_id=ENTITY, end_date=None)
    assert scheduler.store.schedules[sid].start_date == "2026-06-01"
    assert scheduler.store.schedules[sid].end_date is None


async def test_card_edit_view_still_clears_dates(
    clock, hass, hass_client, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [slot(world, "16:00:00")],
        start_date="2026-06-01",
        end_date="2026-12-31",
    )
    client = await hass_client()
    response = await client.post(
        "/api/scheduler/edit", json={"schedule_id": sid, "repeat_type": "pause"}
    )
    assert response.status == 200
    await hass.async_block_till_done()
    assert scheduler.store.schedules[sid].start_date is None
    assert scheduler.store.schedules[sid].end_date is None


# data returned by the component can be sent back to it


async def test_get_timeslots_can_be_sent_back(hass, clock, scheduler, world, calls):
    sid = await create(
        hass,
        scheduler,
        [
            slot(world, "12:00:00", conditions=[condition("on")]),
            slot(world, "16:00:00"),
        ],
    )
    original = scheduler.store.async_get_schedule(sid)["timeslots"]
    item = (await respond(hass, "get", entity_id=ENTITY))["schedules"][0]
    timeslots = item["timeslots"]
    assert timeslots[0]["stop"] is None
    assert timeslots[0]["condition_type"] is None
    assert timeslots[0]["conditions"][0]["attribute"] is None
    assert timeslots[1]["conditions"] == []

    await call(hass, "edit", entity_id=ENTITY, timeslots=timeslots)
    assert scheduler.store.async_get_schedule(sid)["timeslots"] == original
    # the input is left as it was
    assert "conditions_met" in timeslots[0]

    result = await respond(
        hass, "add", name="Again", repeat_type="repeat", timeslots=timeslots
    )
    new = scheduler.store.async_get_schedule(result["schedule_id"])
    assert new["timeslots"] == original


async def test_card_views_accept_null_attribute(
    clock, hass, hass_client, scheduler, world, calls
):
    timeslots = [
        slot(world, "16:00:00", conditions=[{**condition("on"), "attribute": None}])
    ]
    client = await hass_client()

    response = await client.post(
        "/api/scheduler/add",
        json={"name": "Test", "repeat_type": "repeat", "timeslots": timeslots},
    )
    assert response.status == 200
    await hass.async_block_till_done()
    (sid,) = scheduler.store.schedules
    assert scheduler.store.schedules[sid].timeslots[0].conditions[0].value == "on"

    timeslots[0]["conditions"][0]["value"] = "off"
    response = await client.post(
        "/api/scheduler/edit", json={"schedule_id": sid, "timeslots": timeslots}
    )
    assert response.status == 200
    await hass.async_block_till_done()
    stored = scheduler.store.schedules[sid].timeslots[0].conditions[0]
    assert stored.value == "off"
    assert stored.attribute is None


@pytest.mark.parametrize(
    "changes",
    [
        {"start": None},
        {"actions": None},
        {"actions": [{"service": None}]},
        {"conditions": [{"entity_id": GUARD, "match_type": "is", "value": None}]},
    ],
)
def test_required_values_cannot_be_null(changes):
    timeslot = {
        "start": "16:00:00",
        "actions": [{"service": "light.turn_on"}],
    }
    const.TIMESLOT_SCHEMA(timeslot)
    with pytest.raises(vol.Invalid):
        const.TIMESLOT_SCHEMA({**timeslot, **changes})
    with pytest.raises(vol.Invalid):
        const.TIMESLOT_SCHEMA("16:00:00")


# skip next of timeslots with conditions


def pending(scheduler, sid):
    return scheduler.store.schedules[sid].skip_when_met


def guarded(world, start="16:00:00", stop=None, **extra):
    extra.setdefault("conditions", [condition("on")])
    return slot(world, start, stop, **extra)


async def set_guard(hass, value):
    hass.states.async_set(GUARD, value)
    await hass.async_block_till_done()


async def test_skip_waits_for_the_run_which_happens(
    hass, clock, scheduler, world, calls
):
    sid = await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)
    assert pending(scheduler, sid) == {"except": None}
    assert scheduler.store.schedules[sid].skip is None
    assert attr(hass, "skip_when_conditions_met") is True
    assert attr(hass, "skipped_trigger") is None
    assert attr(hass, "next_trigger") == at(16).isoformat()

    for day in [10, 11]:
        await travel(hass, clock, at(16, 0, 1, day=day))
        await travel(hass, clock, at(16, 2, day=day))
        assert len(calls) == 0
        assert attr(hass, "skip_when_conditions_met") is True

    await set_guard(hass, "on")
    await travel(hass, clock, at(16, 0, 1, day=12))
    assert len(calls) == 0
    assert attr(hass, "skip_when_conditions_met") is False
    assert attr(hass, "current_slot") is None
    assert hass.states.get(ENTITY).state == "on"
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-12", "start": "16:00:00"}
    ]
    await travel(hass, clock, at(16, 2, day=12))
    assert len(calls) == 0

    await travel(hass, clock, at(16, 0, 1, day=13))
    assert len(calls) == 1


@pytest.mark.parametrize("second", [0, 1])
@pytest.mark.parametrize("repeat_type", ["single", "pause"])
async def test_used_up_skip_does_not_complete_schedule(
    hass, clock, scheduler, world, calls, repeat_type, second
):
    await set_guard(hass, "on")
    sid = await create(
        hass,
        scheduler,
        [guarded(world, "16:00:00", "17:00:00")],
        repeat_type=repeat_type,
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(16, 0, second))
    for when in [at(16, 2), at(17, 0, 1)]:
        await travel(hass, clock, when)
        assert sid in scheduler.store.schedules
        assert scheduler.store.schedules[sid].enabled is True
        assert hass.states.get(ENTITY).state == "on"
    assert pending(scheduler, sid) is None
    assert len(calls) == 0

    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1


@pytest.mark.parametrize("track_conditions", [False, True])
async def test_used_up_skip_stops_the_whole_timeslot(
    hass, clock, scheduler, world, calls, track_conditions
):
    await set_guard(hass, "on")
    data = guarded(
        world, "16:00:00", "17:00:00", track_conditions=track_conditions
    )
    data["actions"][0]["target"] = {"entity_id": [world["lamp"], world["other"]]}
    data["actions"].append(
        {
            **action({"entity_id": [world["solo"]]}),
            "service_data": {"brightness": 5},
        }
    )
    sid = await create(hass, scheduler, [data])
    await call(hass, "skip_next", entity_id=ENTITY)

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    assert pending(scheduler, sid) is None
    await travel(hass, clock, at(16, 2))
    await set_guard(hass, "off")
    await set_guard(hass, "on")
    assert len(calls) == 0
    assert attr(hass, "current_slot") is None


async def test_skip_used_when_conditions_become_met_in_timeslot(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [guarded(world, "16:00:00", "17:00:00", track_conditions=True)],
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(16, 0, 1))
    await travel(hass, clock, at(16, 2))
    assert attr(hass, "current_slot") == 0
    assert pending(scheduler, sid) is not None

    await set_guard(hass, "on")
    assert len(calls) == 0
    assert pending(scheduler, sid) is None
    assert attr(hass, "current_slot") is None
    await set_guard(hass, "off")
    await set_guard(hass, "on")
    assert len(calls) == 0

    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1


async def test_skip_while_timeslot_is_waiting(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [guarded(world, "09:00:00", "17:00:00", track_conditions=True)],
    )
    assert attr(hass, "current_slot") == 0
    next_trigger = attr(hass, "next_trigger")

    await call(hass, "skip_next", entity_id=ENTITY)
    assert pending(scheduler, sid) == {"except": None}
    assert attr(hass, "next_trigger") == next_trigger

    await set_guard(hass, "on")
    assert len(calls) == 0
    assert pending(scheduler, sid) is None

    await travel(hass, clock, at(9, 0, 1, day=11))
    assert len(calls) == 1


async def test_skip_after_timeslot_ran(hass, clock, scheduler, world, calls):
    """an edit which runs the active timeslot again doesn't use up the skip"""
    await set_guard(hass, "on")
    sid = await create(
        hass, scheduler, [guarded(world, "09:00:00", "17:00:00")]
    )
    assert len(calls) == 1

    await call(hass, "skip_next", entity_id=ENTITY)
    assert pending(scheduler, sid) == {
        "except": {"date": "2026-06-10", "start": "09:00:00"}
    }
    assert len(calls) == 1

    await call(
        hass,
        "edit",
        entity_id=ENTITY,
        timeslots=[guarded(world, "09:00:00", "17:00:00", brightness=50)],
    )
    assert [c.data["brightness"] for c in calls] == [100, 50]
    assert pending(scheduler, sid) is not None

    await travel(hass, clock, at(17, 0, 1))
    await travel(hass, clock, at(9, 0, 1, day=11))
    assert len(calls) == 2
    assert pending(scheduler, sid) is None


async def test_skip_takes_an_unconditional_timeslot(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [
            guarded(world, "12:00:00", "13:00:00", brightness=10),
            slot(world, "16:00:00", "17:00:00", brightness=20),
        ],
    )
    await call(hass, "skip_next", entity_id=ENTITY)

    await travel(hass, clock, at(12, 0, 1))
    await travel(hass, clock, at(13, 0, 1))
    assert pending(scheduler, sid) is not None
    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    assert pending(scheduler, sid) is None
    await travel(hass, clock, at(16, 2))
    await travel(hass, clock, at(17, 0, 1))

    await set_guard(hass, "on")
    await travel(hass, clock, at(12, 0, 1, day=11))
    assert [c.data["brightness"] for c in calls] == [10]


async def test_unconditional_next_timeslot_has_dated_skip(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [
            slot(world, "12:00:00", "13:00:00"),
            guarded(world, "16:00:00", "17:00:00"),
        ],
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    assert pending(scheduler, sid) is None
    assert attr(hass, "skip_when_conditions_met") is False
    assert attr(hass, "skipped_trigger") == at(12).isoformat()


async def test_cancel_pending_skip(hass, clock, scheduler, world, calls):
    await set_guard(hass, "on")
    sid = await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)
    await call(hass, "cancel_skip", entity_id=ENTITY)
    assert pending(scheduler, sid) is None
    assert attr(hass, "skip_when_conditions_met") is False
    with pytest.raises(ServiceValidationError):
        await call(hass, "cancel_skip", entity_id=ENTITY)

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 1


async def test_pending_skip_is_used_once(hass, clock, scheduler, world, calls):
    await set_guard(hass, "on")
    await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)
    await call(hass, "skip_next", entity_id=ENTITY)

    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    await travel(hass, clock, at(16, 2))
    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1


async def test_pending_skip_survives_restart(
    hass, hass_storage, clock, scheduler, world, calls
):
    sid = await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)
    for service in ["turn_off", "turn_on"]:
        await hass.services.async_call(
            "switch", service, {"entity_id": ENTITY}, blocking=True
        )
        await hass.async_block_till_done()

    await scheduler.store.async_save()
    stored = hass_storage["scheduler.storage"]["data"]["schedules"][0]
    assert stored["skip_when_met"] == {"except": None}
    await scheduler.store.async_load()
    async_dispatcher_send(hass, const.EVENT_ITEM_UPDATED, sid)
    await hass.async_block_till_done()
    assert attr(hass, "skip_when_conditions_met") is True

    await set_guard(hass, "on")
    await travel(hass, clock, at(16, 0, 1))
    assert len(calls) == 0
    assert pending(scheduler, sid) is None


async def test_run_action_keeps_pending_skip(
    hass, clock, scheduler, world, calls
):
    await set_guard(hass, "on")
    sid = await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)

    await call(hass, "run_action", entity_id=ENTITY, timeslot=0)
    assert len(calls) == 1
    assert pending(scheduler, sid) is not None


@pytest.mark.parametrize(
    "change", ["times", "weekdays", "no_conditions"]
)
async def test_edit_clears_pending_skip(
    hass, clock, scheduler, world, calls, change
):
    sid = await create(hass, scheduler, [guarded(world)])
    await call(hass, "skip_next", entity_id=ENTITY)
    changes = {
        "times": {"timeslots": [guarded(world, "17:00:00")]},
        "weekdays": {"weekdays": ["mon"]},
        "no_conditions": {"timeslots": [slot(world, "16:00:00")]},
    }[change]

    await call(hass, "edit", entity_id=ENTITY, **changes)

    assert pending(scheduler, sid) is None
    assert scheduler.store.schedules[sid].skip is None
    assert attr(hass, "skip_when_conditions_met") is False


async def test_pending_skip_is_exposed(
    clock, hass, hass_ws_client, scheduler, world, calls
):
    sid = await create(hass, scheduler, [guarded(world)])
    client = await hass_ws_client(hass)

    result = await respond(hass, "get", entity_id=ENTITY)
    assert result["schedules"][0]["skip_when_conditions_met"] is False

    await call(hass, "skip_next", entity_id=ENTITY)
    result = await respond(hass, "get", entity_id=ENTITY)
    assert result["schedules"][0]["skip_when_conditions_met"] is True
    assert result["schedules"][0]["skipped_trigger"] is None
    assert "skip_when_met" not in result["schedules"][0]

    await client.send_json({"id": 1, "type": "scheduler/item", "schedule_id": sid})
    result = (await client.receive_json())["result"]
    assert result["skip_when_conditions_met"] is True
    assert result["skipped_trigger"] is None
    assert "skip_when_met" not in result


def kitchen(world, data):
    data["actions"][0]["target"] = {"area_id": [world["kitchen"].id]}
    return data


async def settle(hass, clock):
    """let the debounced registry listener run"""
    await hass.async_block_till_done()
    wait = timedelta(seconds=const.TARGET_REGISTRY_UPDATE_DEBOUNCE + 1)
    await travel(hass, clock, dt_util.now() + wait)


async def move_solo(hass, clock, area_id):
    er.async_get(hass).async_update_entity("light.solo", area_id=area_id)
    await settle(hass, clock)


def targets(calls):
    """entity IDs of the recorded service calls"""
    output = []
    for item in calls:
        ids = item.data["entity_id"]
        output.extend([ids] if isinstance(ids, str) else ids)
    return sorted(output)


@pytest.mark.parametrize("both", [True, False])
async def test_pending_skip_with_unavailable_entity(
    hass, clock, scheduler, world, calls, both
):
    await set_guard(hass, "on")
    late = world["other"] if both else world["lamp"]
    data = guarded(world, "16:00:00", "17:00:00")
    if both:
        data["actions"][0]["target"] = {"entity_id": [world["lamp"], late]}
    sid = await create(hass, scheduler, [data])
    await call(hass, "skip_next", entity_id=ENTITY)

    hass.states.async_set(late, "unavailable")
    await travel(hass, clock, at(16, 0, 1))
    await travel(hass, clock, at(16, 2))
    assert (pending(scheduler, sid) is None) is both

    hass.states.async_set(late, "off")
    await hass.async_block_till_done()
    assert len(calls) == 0
    assert pending(scheduler, sid) is None
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-10", "start": "16:00:00"}
    ]
    assert attr(hass, "current_slot") is None


async def test_no_run_for_joined_entity_after_used_up_skip(
    hass, clock, scheduler, world, calls
):
    await set_guard(hass, "on")
    await create(
        hass, scheduler, [kitchen(world, guarded(world, "16:00:00", "17:00:00"))]
    )
    await settle(hass, clock)
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(16, 0, 1))
    await travel(hass, clock, at(16, 2))

    await move_solo(hass, clock, world["kitchen"].id)
    assert len(calls) == 0


async def test_joined_entity_runs_in_the_excepted_run(
    hass, clock, scheduler, world, calls
):
    await set_guard(hass, "on")
    sid = await create(
        hass, scheduler, [kitchen(world, guarded(world, "09:00:00", "17:00:00"))]
    )
    await settle(hass, clock)
    await call(hass, "skip_next", entity_id=ENTITY)
    calls.clear()

    await move_solo(hass, clock, world["kitchen"].id)
    assert targets(calls) == [world["solo"]]
    assert pending(scheduler, sid) is not None


async def test_joined_entity_in_timeslot_which_was_never_queued(
    hass, clock, scheduler, world, calls
):
    await create(
        hass, scheduler, [kitchen(world, slot(world, "16:00:00", "17:00:00"))]
    )
    await settle(hass, clock)
    # the timeslot becomes active without its timer having fired
    clock.move_to(at(16, 30))
    await call(hass, "skip_next", entity_id=ENTITY)
    assert attr(hass, "current_slot") == 0

    # the first update only records the targeted entities
    await move_solo(hass, clock, world["kitchen"].id)
    assert len(calls) == 0
    await move_solo(hass, clock, None)
    await move_solo(hass, clock, world["kitchen"].id)
    assert targets(calls) == [world["solo"]]


async def test_pending_skip_after_restart_in_timeslot(
    hass, clock, scheduler, world, calls
):
    """the timeslot started while Home Assistant was down"""
    await set_guard(hass, "on")
    sid = await create(hass, scheduler, [guarded(world, "16:00:00", "17:00:00")])
    await call(hass, "skip_next", entity_id=ENTITY)

    clock.move_to(at(16, 30))
    scheduler.state = const.STATE_INIT
    scheduler.time_shutdown = at(15)
    async_dispatcher_send(hass, const.EVENT_ITEM_UPDATED, sid)
    await hass.async_block_till_done()
    scheduler.state = const.STATE_READY

    assert len(calls) == 0
    assert pending(scheduler, sid) is None
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-10", "start": "16:00:00"}
    ]
    assert attr(hass, "current_slot") is None

    await travel(hass, clock, at(16, 0, 1, day=11))
    assert len(calls) == 1


async def test_pending_skip_used_up_after_midnight(
    hass, clock, scheduler, world, calls
):
    sid = await create(
        hass,
        scheduler,
        [guarded(world, "22:00:00", "06:00:00", track_conditions=True)],
    )
    await call(hass, "skip_next", entity_id=ENTITY)
    await travel(hass, clock, at(22, 0, 1))
    await travel(hass, clock, at(22, 2))
    await travel(hass, clock, at(1, day=11))
    assert pending(scheduler, sid) is not None

    await set_guard(hass, "on")
    assert pending(scheduler, sid) is None
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-10", "start": "22:00:00"}
    ]
    assert attr(hass, "current_slot") is None
    await set_guard(hass, "off")
    await set_guard(hass, "on")
    assert len(calls) == 0

    await travel(hass, clock, at(22, 0, 1, day=11))
    assert len(calls) == 1


async def test_pending_skip_of_sunset_timeslot(
    hass, clock, scheduler, world, calls
):
    def set_sun(day):
        hass.states.async_set(
            const.SUN_ENTITY,
            "above_horizon",
            {
                "next_rising": at(5, 45, day=day + 1).isoformat(),
                "next_setting": at(20, 30, day=day).isoformat(),
            },
        )

    set_sun(10)
    await set_guard(hass, "on")
    sid = await create(hass, scheduler, [guarded(world, "sunset-00:30:00")])
    await call(hass, "skip_next", entity_id=ENTITY)

    await travel(hass, clock, at(20, 0, 1))
    assert len(calls) == 0
    assert scheduler.store.schedules[sid].skip == [
        {"date": "2026-06-10", "start": "sunset-00:30:00"}
    ]
    await travel(hass, clock, at(20, 2))
    set_sun(11)
    await hass.async_block_till_done()

    await travel(hass, clock, at(20, 0, 1, day=11))
    assert len(calls) == 1


async def test_skip_while_actions_are_waiting(
    hass, clock, scheduler, world, calls
):
    """a climate action waits for the mode change before setting the
    temperature, which counts as part of the run which already started"""
    hass.states.async_set("climate.ac", "off", {"temperature": 18})
    set_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    await set_guard(hass, "on")
    data = guarded(world, "09:00:00", "17:00:00")
    data["actions"] = [
        {
            **action({"entity_id": ["climate.ac"]}, "climate.set_temperature"),
            "service_data": {"hvac_mode": "heat", "temperature": 22},
        }
    ]
    sid = await create(hass, scheduler, [data])
    assert (len(set_mode), len(set_temperature)) == (1, 0)

    await call(hass, "skip_next", entity_id=ENTITY)
    hass.states.async_set("climate.ac", "heat", {"temperature": 18})
    await hass.async_block_till_done()
    assert (len(set_mode), len(set_temperature)) == (1, 1)
    assert pending(scheduler, sid) == {
        "except": {"date": "2026-06-10", "start": "09:00:00"}
    }
