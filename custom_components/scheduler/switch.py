"""Initialization of Scheduler switch platform."""
import asyncio
import copy
import datetime
import logging
import voluptuous as vol


import homeassistant.util.dt as dt_util
from homeassistant.components.switch import DOMAIN as PLATFORM
from homeassistant.helpers import entity_platform, config_validation as cv
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    ATTR_ENTITY_ID,
    ATTR_NAME,
    ATTR_TIME,
    CONF_SERVICE,
    ATTR_SERVICE_DATA,
    CONF_SERVICE_DATA,
    CONF_CONDITIONS,
)
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import ToggleEntity, EntityCategory
from homeassistant.helpers.event import (
    async_call_later,
)
from homeassistant.util import slugify
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from . import const
from .store import ScheduleEntry, async_get_registry
from .timer import TimerHandler
from .actions import ActionHandler, conditions_met, resolve_target, target_is_dynamic

_LOGGER = logging.getLogger(__name__)


SERVICE_RUN_ACTION = "run_action"
RUN_ACTION_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_ids,
        vol.Optional(ATTR_TIME): cv.time,
        vol.Optional(const.ATTR_SKIP_CONDITIONS): cv.boolean,
        vol.Optional(const.ATTR_TIMESLOT): cv.positive_int,
    }
)


def entity_exists_in_hass(hass, entity_id):
    """Check that an entity exists."""
    return hass.states.get(entity_id) is not None


def date_in_future(date_string: str):
    now = dt_util.as_local(dt_util.utcnow())
    date = dt_util.parse_date(date_string)
    diff = date - now.date()
    return diff.days > 0


def format_action(action: dict, include_filter: bool) -> dict:
    """a stored action as exposed to users"""
    output = {
        CONF_SERVICE: action.get(CONF_SERVICE),
        ATTR_SERVICE_DATA: action.get(ATTR_SERVICE_DATA),
        const.ATTR_TARGET: action.get(const.ATTR_TARGET),
    }
    if action.get(ATTR_ENTITY_ID):
        output[ATTR_ENTITY_ID] = action[ATTR_ENTITY_ID]
    if include_filter:
        output[const.ATTR_TARGET_FILTER] = action.get(const.ATTR_TARGET_FILTER)
    return output


def format_timeslot(timeslot: dict, include_filter: bool = False) -> dict:
    """a stored timeslot as exposed to users"""
    return {
        const.ATTR_START: timeslot[const.ATTR_START],
        const.ATTR_STOP: timeslot[const.ATTR_STOP],
        const.ATTR_ACTIONS: [
            format_action(action, include_filter)
            for action in timeslot[const.ATTR_ACTIONS]
        ],
        CONF_CONDITIONS: timeslot[CONF_CONDITIONS],
        const.ATTR_CONDITION_TYPE: timeslot[const.ATTR_CONDITION_TYPE],
        const.ATTR_TRACK_CONDITIONS: timeslot[const.ATTR_TRACK_CONDITIONS],
    }


async def async_setup(hass, config):
    """Track states and offer events for binary sensors."""
    return True


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Set up the platform from config."""
    return True


async def async_setup_entry(hass, _config_entry, async_add_entities):
    """Set up the Scheduler switch devices."""

    coordinator = hass.data[const.DOMAIN]["coordinator"]

    @callback
    def async_add_entity(schedule: ScheduleEntry):
        """Add switch for Scheduler."""

        schedule_id = schedule.schedule_id
        name = schedule.name

        # Check if entity already exists to prevent duplicates
        if schedule_id in hass.data[const.DOMAIN]["schedules"]:
            _LOGGER.debug(f"Schedule entity {schedule_id} already exists, skipping creation")
            return

        if name and len(slugify(name)):
            entity_id = "{}.schedule_{}".format(PLATFORM, slugify(name))
        else:
            entity_id = "{}.schedule_{}".format(PLATFORM, schedule_id)

        entity = ScheduleEntity(coordinator, hass, schedule_id, entity_id)
        hass.data[const.DOMAIN]["schedules"][schedule_id] = entity
        async_add_entities([entity])

    for entry in coordinator.store.schedules.values():
        async_add_entity(entry)

    async_dispatcher_connect(hass, const.EVENT_ITEM_CREATED, async_add_entity)

    platform = entity_platform.current_platform.get()

    platform.async_register_entity_service(
        SERVICE_RUN_ACTION, RUN_ACTION_SCHEMA, "async_service_run_action"
    )
    platform.async_register_entity_service(
        const.SERVICE_SKIP_NEXT, {}, "async_service_skip_next"
    )
    platform.async_register_entity_service(
        const.SERVICE_CANCEL_SKIP, {}, "async_service_cancel_skip"
    )


class ScheduleEntity(ToggleEntity):
    """Defines a base schedule entity."""

    # every timeslot with all its actions, too large for the database
    _unrecorded_attributes = frozenset({"schedule"})

    def __init__(self, coordinator, hass, schedule_id: str, entity_id: str) -> None:
        """Initialize the schedule entity."""
        self.coordinator = coordinator
        self.hass = hass
        self.schedule_id = schedule_id
        self.entity_id = entity_id
        self.schedule = None

        self._state = None
        self._timer = None
        self._timestamps = []
        self._next_entries = []
        self._current_slot = None
        self._init = True
        self._tags = []
        self._timer_handler = None
        # set when the run being queued used up a pending skip
        self._skip_used = False
        # set once the entity is added, and so has its final entity_id
        self.added_event = asyncio.Event()

        self._listeners = [
            async_dispatcher_connect(
                self.hass, const.EVENT_ITEM_UPDATED, self.async_item_updated
            ),
            async_dispatcher_connect(
                self.hass, const.EVENT_TIMER_UPDATED, self.async_timer_updated
            ),
            async_dispatcher_connect(
                self.hass, const.EVENT_TIMER_FINISHED, self.async_timer_finished
            ),
            async_dispatcher_connect(
                self.hass,
                const.EVENT_TARGET_REGISTRY_UPDATED,
                self.async_target_registry_updated,
            ),
        ]

    @callback
    def _has_dynamic_target(self) -> bool:
        """return True if any action targets devices/areas/floors/labels"""
        if not self.schedule:
            return False
        return any(
            target_is_dynamic(action.get(const.ATTR_TARGET))
            for timeslot in self.schedule[const.ATTR_TIMESLOTS]
            for action in timeslot[const.ATTR_ACTIONS]
        )

    @callback
    async def async_target_registry_updated(self):
        """re-resolve dynamic targets after registry changes (debounced).

        Updates the resolved `entities` state attribute, and runs the actions
        of the currently active timeslot for entities that newly joined a
        targeted area/floor/label/device, so they are brought into the
        scheduled state. Entities that were already targeted are left alone."""
        if not self._has_dynamic_target():
            return

        if (
            self._current_slot is not None
            and self._state not in [STATE_OFF, STATE_UNAVAILABLE, const.STATE_COMPLETED]
        ):
            _LOGGER.debug(
                "Schedule {} re-evaluating targets after registry change".format(
                    self.schedule_id
                )
            )
            await self._action_handler.async_update_targets(
                self.schedule[const.ATTR_TIMESLOTS][self._current_slot]
            )

        if self.hass is None:
            return
        self.async_write_ha_state()

    @callback
    async def async_item_updated(self, id: str):
        """update internal properties when schedule config was changed"""
        if id != self.schedule_id:
            return

        store = await async_get_registry(self.hass)
        self.schedule = store.async_get_schedule(self.schedule_id)
        self._tags = self.coordinator.async_get_tags_for_schedule(self.schedule_id)

        if self.schedule[const.ATTR_ENABLED] and self._state in [
            STATE_OFF,
            const.STATE_COMPLETED,
        ]:
            self._state = STATE_ON
        elif not self.schedule[const.ATTR_ENABLED] and self._state not in [
            STATE_OFF,
            const.STATE_COMPLETED,
        ]:
            self._state = STATE_OFF

        self._init = True  # trigger actions of starting timeslot

        if self.hass is None:
            return

        self.async_write_ha_state()
        self.hass.bus.async_fire(const.EVENT)

    @callback
    async def async_timer_updated(self, id: str):
        """update internal properties when schedule timer was changed"""
        if id != self.schedule_id:
            return

        self._next_entries = self._timer_handler.slot_queue
        self._timestamps = [
            x.isoformat() if x is not None else None
            for x in self._timer_handler.timestamps
        ]
        if self._current_slot is not None and self._timer_handler.current_slot is None:
            # we are leaving a timeslot, stop execution of actions
            if (
                len(self.schedule[const.ATTR_TIMESLOTS]) == 1
                and self.schedule[const.ATTR_REPEAT_TYPE] == const.REPEAT_TYPE_REPEAT
            ):
                # allow unavailable entities to restore within 9 mins (+1 minute of triggered duration)
                await self._action_handler.async_empty_queue(restore_time=9)
            else:
                await self._action_handler.async_empty_queue()

            if (
                self._current_slot == (len(self.schedule[const.ATTR_TIMESLOTS]) - 1)
                and (
                    not self.schedule[const.ATTR_END_DATE]
                    or not date_in_future(self.schedule[const.ATTR_END_DATE])
                )
                # not when this is only because the following timeslot is
                # skipped: that must not complete or delete the schedule
                and (
                    not self._timer_handler.skip
                    or self._timer_handler.current_timeslot(apply_skip=False)[0] is None
                )
            ):
                # last timeslot has ended
                # in case period is assigned, the end date must have been reached as well

                if self.schedule[const.ATTR_REPEAT_TYPE] == const.REPEAT_TYPE_PAUSE:
                    _LOGGER.debug(
                        "Scheduler {} has finished the last timeslot, turning off".format(
                            self.schedule_id
                        )
                    )
                    await self.async_turn_off()
                    self._state = const.STATE_COMPLETED

                elif self.schedule[const.ATTR_REPEAT_TYPE] == const.REPEAT_TYPE_SINGLE:
                    _LOGGER.debug(
                        "Scheduler {} has finished the last timeslot, removing".format(
                            self.schedule_id
                        )
                    )
                    self.coordinator.async_delete_schedule(self.schedule_id)
                    # the entity and its timer are gone
                    return

        self._current_slot = self._timer_handler.current_slot

        if self._state not in [STATE_OFF, AlarmControlPanelState.TRIGGERED]:
            if self._timer_handler.skipped_trigger() is not None:
                # even without a later occurrence, the schedule is not finished
                # before the skipped time has passed
                self._state = STATE_ON if self.schedule[const.ATTR_ENABLED] else STATE_OFF
            elif len(self._next_entries) < 1:
                self._state = STATE_UNAVAILABLE
            else:
                now = dt_util.as_local(dt_util.utcnow())
                if (self._timer_handler._next_trigger - now).total_seconds() < 0:
                    self._state = const.STATE_COMPLETED
                else:
                    self._state = (
                        STATE_ON if self.schedule[const.ATTR_ENABLED] else STATE_OFF
                    )

        if self._init:
            # initial startpoint for timer calculated, fire actions if currently overlapping with timeslot
            # (cleared first: queueing may use up a skip, which updates the timer)
            self._init = False
            if self._current_slot is not None and self._state != STATE_OFF:
                skip_initial_execution = False
                if self.coordinator.state == const.STATE_INIT and self.coordinator.time_shutdown:
                    # if the date+time of prior shutdown is known, determine which timeslots are already triggered before
                    # calculate the next start of timeslot since the time of shutdown, execute only if this is in the past
                    ts_shutdown = self.coordinator.time_shutdown
                    now = dt_util.as_local(dt_util.utcnow())
                    start_time = self.schedule[const.ATTR_TIMESLOTS][self._current_slot][const.ATTR_START]
                    start_of_timeslot = self._timer_handler.calculate_timestamp(start_time, ts_shutdown)
                    if start_of_timeslot > now:
                        skip_initial_execution = True

                if skip_initial_execution:
                    _LOGGER.debug(
                        "Schedule {} was already executed before shutdown, initial timeslot is skipped.".format(
                            self.schedule_id
                        )
                    )
                else:
                    _LOGGER.debug(
                        "Schedule {} is starting in a timeslot, proceed with actions".format(
                            self.schedule_id
                        )
                    )
                await self._action_handler.async_queue_actions(
                    self.schedule[const.ATTR_TIMESLOTS][self._current_slot],
                    skip_initial_execution
                )

        if self.hass is None:
            return

        self.async_write_ha_state()
        self.hass.bus.async_fire(const.EVENT)

    @callback
    async def async_timer_finished(self, id: str):
        """fire actions when timer is finished"""
        if id != self.schedule_id:
            return

        self._skip_used = False
        if self._state not in [STATE_OFF, const.STATE_COMPLETED]:

            self._current_slot = self._timer_handler.current_slot
            if self._current_slot is not None:
                _LOGGER.debug(
                    "Schedule {} is triggered, proceed with actions".format(
                        self.schedule_id
                    )
                )
                await self._action_handler.async_queue_actions(
                    self.schedule[const.ATTR_TIMESLOTS][self._current_slot]
                )

        @callback
        async def async_trigger_finished(_now):
            """internal timer is finished, reset the schedule"""
            if self._state == AlarmControlPanelState.TRIGGERED:
                self._state = STATE_ON
            await self._timer_handler.async_start_timer()

        # keep the entity in triggered state for 1 minute, then restart the timer
        self._timer = async_call_later(self.hass, 60, async_trigger_finished)
        if self._state == STATE_ON and not self._skip_used:
            self._state = AlarmControlPanelState.TRIGGERED

        self.async_write_ha_state()
        self.hass.bus.async_fire(const.EVENT)

    async def async_cancel_timer(self):
        """cancel timer"""
        if self._timer:
            self._timer()
            self._timer = None

    @property
    def device_info(self) -> dict:
        """Return info for device registry."""
        device = self.coordinator.id
        return {
            "identifiers": {(const.DOMAIN, device)},
            "name": "Scheduler",
            "model": "Scheduler",
            "sw_version": const.VERSION,
            "manufacturer": "@nielsfaber",
        }

    @property
    def name(self) -> str:
        """Return the name of the entity."""
        if self.schedule and self.schedule[ATTR_NAME]:
            return self.schedule[ATTR_NAME]
        else:
            return "Schedule #{}".format(self.schedule_id)

    @property
    def should_poll(self) -> bool:
        """Return the polling requirement of the entity."""
        return False

    @property
    def state(self):
        """Return the state of the entity."""
        return self._state

    @property
    def icon(self):
        """Return icon."""
        return "mdi:calendar-clock"

    @property
    def entity_category(self):
        """Return EntityCategory."""
        return EntityCategory.CONFIG

    @property
    def weekdays(self):
        return self.schedule[const.ATTR_WEEKDAYS] if self.schedule else None

    @property
    def entities(self):
        """resolved entity IDs targeted by this schedule (dynamic targets
        are expanded via resolve_target at read time)"""
        entities = []
        if not self.schedule:
            return
        for timeslot in self.schedule[const.ATTR_TIMESLOTS]:
            for action in timeslot[const.ATTR_ACTIONS]:
                service = action.get(CONF_SERVICE) or ""
                domain = service.split(".")[0] if service else None
                if action.get(const.ATTR_TARGET):
                    for entity in resolve_target(
                        self.hass, action[const.ATTR_TARGET], domain,
                        action.get(const.ATTR_TARGET_FILTER)
                    ):
                        if entity not in entities:
                            entities.append(entity)
                # legacy flat entity_id (pre-v5 data not yet normalized)
                elif action.get(ATTR_ENTITY_ID) and action[ATTR_ENTITY_ID] not in entities:
                    entities.append(action[ATTR_ENTITY_ID])

        return entities

    @property
    def targets(self):
        """raw (unresolved) target objects of this schedule's actions"""
        targets = []
        if not self.schedule:
            return
        for timeslot in self.schedule[const.ATTR_TIMESLOTS]:
            for action in timeslot[const.ATTR_ACTIONS]:
                target = action.get(const.ATTR_TARGET)
                if target and target not in targets:
                    targets.append(target)
        return targets

    @property
    def actions(self):
        if not self.schedule:
            return
        return [
            {
                CONF_SERVICE: timeslot["actions"][0][CONF_SERVICE],
            }
            if not timeslot["actions"][0][ATTR_SERVICE_DATA]
            else {
                CONF_SERVICE: timeslot["actions"][0][CONF_SERVICE],
                CONF_SERVICE_DATA: timeslot["actions"][0][ATTR_SERVICE_DATA],
            }
            for timeslot in self.schedule[const.ATTR_TIMESLOTS]
        ]

    @property
    def timeslots(self):
        timeslots = []
        if not self.schedule:
            return
        for timeslot in self.schedule[const.ATTR_TIMESLOTS]:
            if timeslot[const.ATTR_STOP]:
                timeslots.append(
                    "{} - {}".format(
                        timeslot[const.ATTR_START], timeslot[const.ATTR_STOP]
                    )
                )
            else:
                timeslots.append(timeslot[const.ATTR_START])
        return timeslots

    @property
    def tags(self):
        return self._tags

    @property
    def next_slot(self):
        return self._next_entries[0] if len(self._next_entries) else None

    @property
    def next_trigger(self):
        return (
            self._timestamps[self._next_entries[0]]
            if len(self._next_entries)
            else None
        )

    @property
    def skipped_trigger(self):
        """timestamp of the skipped start, while it is still in the future"""
        if not self._timer_handler:
            return None
        skipped = self._timer_handler.skipped_trigger()
        return skipped.isoformat() if skipped else None

    @property
    def skip_when_conditions_met(self) -> bool:
        """whether the next run whose conditions are met will be skipped"""
        return bool(self.schedule and self.schedule.get(const.ATTR_SKIP_WHEN_MET))

    @property
    def state_attributes(self):
        """Return the data of the entity."""
        schedule = self.schedule or {}
        output = {
            "weekdays": self.weekdays,
            "timeslots": self.timeslots,
            "entities": self.entities,
            "targets": self.targets,
            "actions": self.actions,
            "current_slot": self._current_slot,
            "next_slot": self.next_slot,
            "next_trigger": self.next_trigger,
            "tags": self.tags,
            const.ATTR_REPEAT_TYPE: schedule.get(const.ATTR_REPEAT_TYPE),
            const.ATTR_START_DATE: schedule.get(const.ATTR_START_DATE),
            const.ATTR_END_DATE: schedule.get(const.ATTR_END_DATE),
            const.ATTR_ENABLED: schedule.get(const.ATTR_ENABLED),
            const.ATTR_SKIPPED_TRIGGER: self.skipped_trigger,
            const.ATTR_SKIP_WHEN_CONDITIONS_MET: self.skip_when_conditions_met,
            "schedule": [
                format_timeslot(timeslot)
                for timeslot in schedule.get(const.ATTR_TIMESLOTS, [])
            ],
        }

        return output

    @property
    def available(self):
        """Return True if entity is available."""
        return True

    @property
    def unique_id(self):
        """Return a unique ID to use for this entity."""
        return f"{self.schedule_id}"

    @property
    def is_on(self):
        """Return true if entity is on."""
        return self._state not in [STATE_OFF, const.STATE_COMPLETED]

    @callback
    def async_get_entity_state(self):
        """fetch schedule data for websocket API"""
        data = copy.copy(self.schedule)
        if not data:
            data = {}
        # internal, the frontend gets skipped_trigger instead
        data.pop(const.ATTR_SKIP, None)
        data.pop(const.ATTR_SKIP_WHEN_MET, None)
        data.update(
            {
                "next_entries": self._next_entries,
                "timestamps": self._timestamps,
                "name": self.schedule[ATTR_NAME] if self.schedule else "",
                "entity_id": self.entity_id,
                "tags": self.tags,
                const.ATTR_SKIPPED_TRIGGER: self.skipped_trigger,
                const.ATTR_SKIP_WHEN_CONDITIONS_MET: self.skip_when_conditions_met,
            }
        )
        return data

    @callback
    def async_get_details(self) -> dict:
        """everything about this schedule, for the scheduler.get service"""
        schedule = self.coordinator.store.async_get_schedule(self.schedule_id)

        def met(timeslot):
            try:
                return conditions_met(
                    self.hass,
                    timeslot[CONF_CONDITIONS],
                    timeslot[const.ATTR_CONDITION_TYPE],
                )
            except (ValueError, TypeError):
                # e.g. "below" with a value which is not a number
                return False

        return {
            const.ATTR_SCHEDULE_ID: self.schedule_id,
            ATTR_ENTITY_ID: self.entity_id,
            ATTR_NAME: schedule[ATTR_NAME],
            const.ATTR_ENABLED: schedule[const.ATTR_ENABLED],
            "state": self._state,
            const.ATTR_WEEKDAYS: schedule[const.ATTR_WEEKDAYS],
            const.ATTR_START_DATE: schedule[const.ATTR_START_DATE],
            const.ATTR_END_DATE: schedule[const.ATTR_END_DATE],
            const.ATTR_REPEAT_TYPE: schedule[const.ATTR_REPEAT_TYPE],
            const.ATTR_TAGS: self.coordinator.async_get_tags_for_schedule(
                self.schedule_id
            ),
            "current_slot": self._current_slot,
            "next_slot": self.next_slot,
            "next_trigger": self.next_trigger,
            const.ATTR_SKIPPED_TRIGGER: self.skipped_trigger,
            const.ATTR_SKIP_WHEN_CONDITIONS_MET: self.skip_when_conditions_met,
            const.ATTR_TIMESLOTS: [
                {
                    **format_timeslot(timeslot, include_filter=True),
                    "conditions_met": met(timeslot),
                }
                for timeslot in schedule[const.ATTR_TIMESLOTS]
            ],
        }

    async def async_added_to_hass(self):
        """Connect to dispatcher listening for entity data notifications."""
        store = await async_get_registry(self.hass)
        self.schedule = store.async_get_schedule(self.schedule_id)
        self._tags = self.coordinator.async_get_tags_for_schedule(self.schedule_id)

        self._timer_handler = TimerHandler(self.hass, self.schedule_id)
        self._action_handler = ActionHandler(
            self.hass,
            self.schedule_id,
            self.async_use_up_skip,
            self.async_skip_used,
        )
        _LOGGER.debug("added to hass")
        self.added_event.set()

    async def async_turn_off(self):
        """turn off a schedule"""
        if self.schedule[const.ATTR_ENABLED]:
            await self._action_handler.async_empty_queue()
            self.coordinator.async_edit_schedule(
                self.schedule_id, {const.ATTR_ENABLED: False}
            )

    async def async_turn_on(self):
        """turn on a schedule"""
        if not self.schedule[const.ATTR_ENABLED]:
            self.coordinator.async_edit_schedule(
                self.schedule_id, {const.ATTR_ENABLED: True}
            )

    async def async_will_remove_from_hass(self):
        """remove entity from hass."""
        _LOGGER.debug("Schedule {} is removed from hass".format(self.schedule_id))

        await self.async_cancel_timer()
        await self._action_handler.async_empty_queue()
        await self._timer_handler.async_unload()

        while len(self._listeners):
            self._listeners.pop()()

        await super().async_will_remove_from_hass()

    async def async_service_remove(self):
        """remove a schedule"""
        self._state = STATE_OFF

        await self.async_remove()

    async def async_service_edit(
        self, entries, actions, conditions=None, options=None, name=None
    ):
        """edit a schedule"""
        if self._timer:
            old_state = self._state
            self._state = STATE_OFF
            self._timer()
            self._timer = None
            self._state = old_state

        await self.async_cancel_timer()
        await self._action_handler.async_empty_queue()
        await self._timer_handler.async_unload()

        self.async_write_ha_state()

    def _check_skippable(self):
        """raise if the schedule is not running, so skipping has no meaning"""
        if not self.schedule[const.ATTR_ENABLED] or self._state in [
            STATE_OFF,
            const.STATE_COMPLETED,
        ]:
            raise ServiceValidationError(
                "{} is turned off or completed".format(self.entity_id)
            )

    async def _async_set_skip(self, skip):
        """store the skipped occurrences and recalculate the timer.

        Deliberately not an edit of the schedule: that would run the actions of
        the active timeslot again."""
        store = await async_get_registry(self.hass)
        store.async_update_schedule(self.schedule_id, {const.ATTR_SKIP: skip})
        self.schedule = store.async_get_schedule(self.schedule_id)
        self._timer_handler.skip = skip
        await self._timer_handler.async_start_timer()

    def _skips_with(self, occurrence: dict) -> list:
        """the skipped occurrences with one added"""
        # keep recent ones: a skipped timeslot may still be running (also one
        # which started yesterday) and must not become active again
        yesterday = (
            dt_util.as_local(dt_util.utcnow()).date() - datetime.timedelta(days=1)
        ).isoformat()
        skips = [
            item
            for item in self._timer_handler.skip or []
            if item["date"] >= yesterday
        ]
        skips.append(occurrence)
        return skips

    @callback
    def _async_set_skip_when_met(self, pending):
        """store the pending skip, which doesn't affect the timers"""
        store = self.coordinator.store
        store.async_update_schedule(
            self.schedule_id, {const.ATTR_SKIP_WHEN_MET: pending}
        )
        self.schedule = store.async_get_schedule(self.schedule_id)
        # updates the state, and tells the frontend to fetch the schedule again
        async_dispatcher_send(self.hass, const.EVENT_TIMER_UPDATED, self.schedule_id)

    @callback
    def async_use_up_skip(self, start: str) -> bool:
        """a run of the timeslot starting at `start` is about to execute. If a
        skip is pending, turn it into a skip of this run and return True."""
        pending = self.schedule.get(const.ATTR_SKIP_WHEN_MET)
        if not pending:
            return False
        occurrence = self._timer_handler.started_occurrence(start)
        if occurrence is None:
            return False
        ran_before = pending.get(const.ATTR_SKIP_EXCEPT)
        if ran_before and self._timer_handler.same_occurrence(occurrence, ran_before):
            return False

        _LOGGER.debug(
            "Schedule {} skips the run of {}".format(self.schedule_id, start)
        )
        skips = self._skips_with(occurrence)
        store = self.coordinator.store
        store.async_update_schedule(
            self.schedule_id,
            {const.ATTR_SKIP: skips, const.ATTR_SKIP_WHEN_MET: None},
        )
        self.schedule = store.async_get_schedule(self.schedule_id)
        self._timer_handler.skip = skips
        # leave the timeslot here, so this isn't seen as the end of it, which
        # could complete or delete the schedule
        self._current_slot = None
        self._skip_used = True
        if self._state == AlarmControlPanelState.TRIGGERED:
            self._state = STATE_ON
        return True

    async def async_skip_used(self):
        """recalculate the timer after a pending skip was used up"""
        await self._timer_handler.async_start_timer()

    async def async_service_skip_next(self):
        """skip the next run of a timeslot which would really happen"""
        self._check_skippable()
        if (
            self.skip_when_conditions_met
            or self._timer_handler.skipped_trigger() is not None
        ):
            # already skipping, don't skip a second one
            return

        timeslots = self.schedule[const.ATTR_TIMESLOTS]
        active = None
        if self._current_slot is not None:
            slot = timeslots[self._current_slot]
            if (
                slot[CONF_CONDITIONS]
                and slot[const.ATTR_TRACK_CONDITIONS]
                and self._action_handler.is_waiting()
            ):
                # the active timeslot is still to run
                self._async_set_skip_when_met({const.ATTR_SKIP_EXCEPT: None})
                return
            active = self._timer_handler.started_occurrence(slot[const.ATTR_START])

        upcoming = self._timer_handler.upcoming_start()
        if upcoming is None:
            raise ServiceValidationError(
                "{} has no upcoming run to skip".format(self.entity_id)
            )
        (index, start, timestamp) = upcoming
        if timeslots[index][CONF_CONDITIONS]:
            # it is unknown which run will be the next one to happen
            self._async_set_skip_when_met({const.ATTR_SKIP_EXCEPT: active})
            return
        await self._async_set_skip(
            self._skips_with({"date": timestamp.date().isoformat(), "start": start})
        )

    async def async_service_cancel_skip(self):
        """undo skip_next"""
        self._check_skippable()
        if self.skip_when_conditions_met:
            self._async_set_skip_when_met(None)
            return
        if self._timer_handler.skipped_trigger() is None:
            raise ServiceValidationError(
                "{} has no skipped run to restore".format(self.entity_id)
            )
        await self._async_set_skip(self._timer_handler.skip_without_pending())

    async def async_service_run_action(
        self, time=None, skip_conditions=False, timeslot=None
    ):
        """Manually trigger the execution of the actions of a timeslot"""

        if timeslot is not None:
            if timeslot >= len(self.schedule[const.ATTR_TIMESLOTS]):
                raise ServiceValidationError(
                    "{} has no timeslot {}".format(self.entity_id, timeslot)
                )
            slot = timeslot
        else:
            now = dt_util.as_local(dt_util.utcnow())
            if time is not None:
                now = now.replace(hour=time.hour, minute=time.minute, second=time.second)

            # running manually also works in a skipped timeslot
            (slot, ts) = self._timer_handler.current_timeslot(now, apply_skip=False)

            if (
                slot is None
                and time is None
                and len(self.schedule[const.ATTR_TIMESLOTS]) == 1
            ):
                slot = 0

            if slot is None:
                _LOGGER.info(
                    "Schedule {} has no active timeslot at {}".format(
                        self.entity_id, now.strftime("%H:%M:%S")
                    )
                )
                return

        schedule = dict(self.schedule[const.ATTR_TIMESLOTS][slot])
        if skip_conditions:
            schedule[CONF_CONDITIONS] = []

        _LOGGER.debug(
            "Executing actions for {}, timeslot {}, skip_conditions {}".format(self.entity_id, slot, skip_conditions)
        )

        await self._action_handler.async_queue_actions(
            schedule, manual=True
        )
