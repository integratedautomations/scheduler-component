"""Store constants."""
import voluptuous as vol
import re
import homeassistant.util.dt as dt_util
from homeassistant.helpers import config_validation as cv
from homeassistant.const import (
    WEEKDAYS,
    ATTR_ENTITY_ID,
    SUN_EVENT_SUNRISE,
    SUN_EVENT_SUNSET,
    ATTR_SERVICE,
    ATTR_SERVICE_DATA,
    CONF_CONDITIONS,
    CONF_ATTRIBUTE,
    ATTR_NAME,
)

VERSION = "3.3.8"

DOMAIN = "scheduler"

SUN_ENTITY = "sun.sun"

DAY_TYPE_DAILY = "daily"
DAY_TYPE_WORKDAY = "workday"
DAY_TYPE_WEEKEND = "weekend"

WORKDAY_ENTITY = "binary_sensor.workday_sensor"

ATTR_SKIP_CONDITIONS = "skip_conditions"
ATTR_CONDITION_TYPE = "condition_type"
CONDITION_TYPE_AND = "and"
CONDITION_TYPE_OR = "or"

ATTR_MATCH_TYPE = "match_type"
MATCH_TYPE_EQUAL = "is"
MATCH_TYPE_UNEQUAL = "not"
MATCH_TYPE_BELOW = "below"
MATCH_TYPE_ABOVE = "above"

ATTR_TRACK_CONDITIONS = "track_conditions"

ATTR_REPEAT_TYPE = "repeat_type"
REPEAT_TYPE_REPEAT = "repeat"
REPEAT_TYPE_SINGLE = "single"
REPEAT_TYPE_PAUSE = "pause"

EVENT = "scheduler_updated"

SERVICE_REMOVE = "remove"
SERVICE_EDIT = "edit"
SERVICE_ADD = "add"
SERVICE_COPY = "copy"
SERVICE_DISABLE_ALL = "disable_all"
SERVICE_ENABLE_ALL = "enable_all"
SERVICE_RELOAD_STORAGE = "reload_storage"
SERVICE_GET = "get"
SERVICE_SKIP_NEXT = "skip_next"
SERVICE_CANCEL_SKIP = "cancel_skip"

OffsetTimePattern = re.compile(r"^([a-z]+)([-|\+]{1})([0-9:]+)$")
DatePattern = re.compile(r"^[0-9]+\-[0-9]+\-[0-9]+$")

ATTR_START = "start"
ATTR_STOP = "stop"
ATTR_TIMESLOTS = "timeslots"
ATTR_WEEKDAYS = "weekdays"
ATTR_ENABLED = "enabled"
ATTR_SCHEDULE_ID = "schedule_id"
ATTR_ACTIONS = "actions"
ATTR_VALUE = "value"
ATTR_TAGS = "tags"
ATTR_SCHEDULES = "schedules"
ATTR_START_DATE = "start_date"
ATTR_END_DATE = "end_date"
# skipped occurrences of a schedule: [{"date": ..., "start": ...}], of which at
# most one is still in the future; past ones keep a running timeslot skipped
ATTR_SKIP = "skip"
ATTR_SKIPPED_TRIGGER = "skipped_trigger"
# pending skip of a schedule with conditions, used up by the first run whose
# conditions are met: {"except": {"date": ..., "start": ...} or None}, where
# "except" is a run which already happened and doesn't count
ATTR_SKIP_WHEN_MET = "skip_when_met"
ATTR_SKIP_EXCEPT = "except"
ATTR_SKIP_WHEN_CONDITIONS_MET = "skip_when_conditions_met"
ATTR_TIMESLOT = "timeslot"

EVENT_TIMER_FINISHED = "scheduler_timer_finished"
EVENT_TIMER_UPDATED = "scheduler_timer_updated"
EVENT_ITEM_UPDATED = "scheduler_item_updated"
EVENT_ITEM_CREATED = "scheduler_item_created"
EVENT_ITEM_REMOVED = "scheduler_item_removed"
EVENT_STARTED = "scheduler_started"
EVENT_WORKDAY_SENSOR_UPDATED = "workday_sensor_updated"

STATE_INIT = "init"
STATE_READY = "ready"
STATE_COMPLETED = "completed"


def validate_time(time):
    res = OffsetTimePattern.match(time)
    if not res:
        if dt_util.parse_time(time):
            return time
        else:
            raise vol.Invalid("Invalid time entered: {}".format(time))
    else:
        if res.group(1) not in [SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET]:
            raise vol.Invalid("Invalid time entered: {}".format(time))
        elif res.group(2) not in ["+", "-"]:
            raise vol.Invalid("Invalid time entered: {}".format(time))
        elif not dt_util.parse_time(res.group(3)):
            raise vol.Invalid("Invalid time entered: {}".format(time))
        else:
            return time


def validate_date(value: str) -> str:
    """Input must be either none or a valid date."""
    if value is None:
        return None
    date = dt_util.parse_date(value)
    if date is None:
        raise vol.Invalid("Invalid date entered: {}".format(value))
    else:
        return date.strftime("%Y-%m-%d")


CONDITION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_VALUE): vol.Any(int, float, str),
        vol.Optional(CONF_ATTRIBUTE): cv.string,
        vol.Required(ATTR_MATCH_TYPE): vol.In(
            [MATCH_TYPE_EQUAL, MATCH_TYPE_UNEQUAL, MATCH_TYPE_BELOW, MATCH_TYPE_ABOVE]
        ),
    }
)

ATTR_TARGET = "target"
ATTR_AREA_ID = "area_id"
ATTR_DEVICE_ID = "device_id"
ATTR_FLOOR_ID = "floor_id"
ATTR_LABEL_ID = "label_id"

# all keys allowed inside an action's target object (HA target selector semantics)
TARGET_KEYS = [ATTR_ENTITY_ID, ATTR_DEVICE_ID, ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID]
# target keys whose entity membership is resolved at execution time
DYNAMIC_TARGET_KEYS = [ATTR_DEVICE_ID, ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID]

# dispatcher signal fired (debounced) when entity/device/area/floor/label
# registries change in a way that can affect target resolution
EVENT_TARGET_REGISTRY_UPDATED = "scheduler_target_registry_updated"
# debounce window (seconds) for registry change bursts
TARGET_REGISTRY_UPDATE_DEBOUNCE = 5.0

# optional include/exclude entity patterns stamped into a schedule by the
# card that created it; applied to indirectly resolved entities (from
# device/area/floor/label expansion) at execution time, so schedules never
# control entities the card's configuration excludes
ATTR_TARGET_FILTER = "target_filter"
ATTR_INCLUDE = "include"
ATTR_EXCLUDE = "exclude"

TARGET_FILTER_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_INCLUDE): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional(ATTR_EXCLUDE): vol.All(cv.ensure_list, [cv.string]),
    }
)

TARGET_ID_FIELDS = {
    vol.Optional(ATTR_ENTITY_ID): vol.All(cv.ensure_list, [cv.entity_id]),
    vol.Optional(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional(ATTR_AREA_ID): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional(ATTR_FLOOR_ID): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional(ATTR_LABEL_ID): vol.All(cv.ensure_list, [cv.string]),
}

# a target may leave things out again (HA 2026.11 "Exclude target"): an
# `exclude` block with the same keys, which can't itself hold an exclude.
# Resolved by actions.resolve_target, so it works on any HA version.
ATTR_TARGET_EXCLUDE = "exclude"
TARGET_EXCLUDE_SCHEMA = vol.Schema(TARGET_ID_FIELDS)
TARGET_SCHEMA = vol.Schema(
    {
        **TARGET_ID_FIELDS,
        vol.Optional(ATTR_TARGET_EXCLUDE): TARGET_EXCLUDE_SCHEMA,
    }
)

ACTION_SCHEMA = vol.Schema(
    {
        # legacy single-entity target, kept for backwards compatibility with
        # scheduler.add/copy service calls and pre-v5 card versions
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        # HA-style target object: entities + devices + areas + floors + labels
        vol.Optional(ATTR_TARGET): TARGET_SCHEMA,
        vol.Optional(ATTR_TARGET_FILTER): TARGET_FILTER_SCHEMA,
        vol.Required(ATTR_SERVICE): cv.entity_id,
        vol.Optional(ATTR_SERVICE_DATA): dict,
    }
)

def drop_empty_timeslot_values(timeslot):
    """allow a timeslot to be passed back the way it is returned.

    Stored schedules (scheduler.get, the websocket commands) hold None for
    what was left out, and [] for no conditions; drop those, as well as the
    conditions_met which scheduler.get adds. A required value which is None
    is thereby reported as missing. The input is not modified."""

    def without_none(item):
        if not isinstance(item, dict):
            # left for the schema to reject
            return item
        return {key: value for (key, value) in item.items() if value is not None}

    if not isinstance(timeslot, dict):
        return timeslot
    output = without_none(timeslot)
    output.pop("conditions_met", None)
    if output.get(CONF_CONDITIONS) == []:
        del output[CONF_CONDITIONS]
    for key in [CONF_CONDITIONS, ATTR_ACTIONS]:
        if key in output:
            items = output[key]
            output[key] = (
                [without_none(item) for item in items]
                if isinstance(items, list)
                else without_none(items)
            )
    return output


TIMESLOT_FIELDS = vol.Schema(
    {
        vol.Required(ATTR_START): validate_time,
        vol.Optional(ATTR_STOP): validate_time,
        vol.Optional(CONF_CONDITIONS): vol.All(
            cv.ensure_list, vol.Length(min=1), [CONDITION_SCHEMA]
        ),
        vol.Optional(ATTR_CONDITION_TYPE): vol.In(
            [
                CONDITION_TYPE_AND,
                CONDITION_TYPE_OR,
            ]
        ),
        vol.Optional(ATTR_TRACK_CONDITIONS): cv.boolean,
        vol.Required(ATTR_ACTIONS): vol.All(
            cv.ensure_list, vol.Length(min=1), [ACTION_SCHEMA]
        ),
    }
)

TIMESLOT_SCHEMA = vol.All(drop_empty_timeslot_values, TIMESLOT_FIELDS)

ADD_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_WEEKDAYS, default=[DAY_TYPE_DAILY]): vol.All(
            cv.ensure_list,
            vol.Unique(),
            vol.Length(min=1),
            [
                vol.In(
                    WEEKDAYS
                    + [
                        DAY_TYPE_WORKDAY,
                        DAY_TYPE_WEEKEND,
                        DAY_TYPE_DAILY,
                    ]
                )
            ],
        ),
        vol.Optional(ATTR_START_DATE, default=None): validate_date,
        vol.Optional(ATTR_END_DATE, default=None): validate_date,
        vol.Required(ATTR_TIMESLOTS): vol.All(
            cv.ensure_list, vol.Length(min=1), [TIMESLOT_SCHEMA]
        ),
        vol.Required(ATTR_REPEAT_TYPE): vol.In(
            [
                REPEAT_TYPE_REPEAT,
                REPEAT_TYPE_SINGLE,
                REPEAT_TYPE_PAUSE,
            ]
        ),
        vol.Optional(ATTR_NAME): vol.Any(cv.string, None),
        vol.Optional(ATTR_TAGS): vol.All(cv.ensure_list, vol.Unique(), [cv.string]),
    }
)

EDIT_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_WEEKDAYS): vol.All(
            cv.ensure_list,
            vol.Unique(),
            vol.Length(min=1),
            [
                vol.In(
                    WEEKDAYS
                    + [
                        DAY_TYPE_WORKDAY,
                        DAY_TYPE_WEEKEND,
                        DAY_TYPE_DAILY,
                    ]
                )
            ],
        ),
        vol.Optional(ATTR_START_DATE, default=None): validate_date,
        vol.Optional(ATTR_END_DATE, default=None): validate_date,
        vol.Optional(ATTR_TIMESLOTS): vol.All(
            cv.ensure_list, vol.Length(min=1), [TIMESLOT_SCHEMA]
        ),
        vol.Optional(ATTR_REPEAT_TYPE): vol.In(
            [
                REPEAT_TYPE_REPEAT,
                REPEAT_TYPE_SINGLE,
                REPEAT_TYPE_PAUSE,
            ]
        ),
        vol.Optional(ATTR_NAME): vol.Any(cv.string, None),
        vol.Optional(ATTR_TAGS): vol.All(cv.ensure_list, vol.Unique(), [cv.string]),
    }
)
