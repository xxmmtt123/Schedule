"""Run with python3 time_planner.py. Requires only the Python standard library."""

import argparse
from copy import deepcopy
import html
import json
import os
import re
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5
import webbrowser

DATA = Path(os.environ.get("TIME_PLANNER_DATA", Path(__file__).with_name("time_planner_data.json")))
CATEGORIES = {
    "basketball": "Exercise", "study": "Gen AI Study", "growth": "Personal Growth",
    "sports_study": "Sports Study", "overtime": "Overtime", "other": "Other",
}
CATEGORY_COLORS = {
    "basketball": "#25816e", "study": "#3476b5", "growth": "#8154a6",
    "sports_study": "#ae792e", "overtime": "#626a7d", "other": "#737a89",
}
DATA_LOCK = Lock()
HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
PERIOD_STARTS = {"Morning": 0, "Afternoon": 720, "Evening": 1080}
PERIODS = (*PERIOD_STARTS, "Unscheduled")
WORKDAY_EVENING = (20 * 60 + 30, 22 * 60 + 30)
TEMPLATE_ACTIONS = {"add", "edit_time", "drop", "reorder", "remove"}
CALENDAR_ACTIONS = TEMPLATE_ACTIONS | {"hours", "sample", "edit", "finish", "undo", "toggle_complete", "move", "up", "down"}
STARTER_WEEK = (
    (("Basketball", "basketball", 90, 8), ("Overtime", "overtime", 120, 19)),
    (("Rest", "other", 60, 8), ("Upper-body workout", "basketball", 90, 19),
     ("Reading", "growth", 15, 22)),
    (("Basketball", "basketball", 90, 8), ("Overtime", "overtime", 120, 19)),
    (("Extra sleep", "other", 60, 8), ("Overtime", "overtime", 120, 19)),
    (("Extra sleep", "other", 60, 8), ("Lower-body workout", "basketball", 90, 19),
     ("Reading", "growth", 15, 22)),
)
WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


# Each row contains the activity name, its default weekly target in minutes, and aliases.
WEEKLY_GOALS = (
    ("Basketball", 450, ("basketball",)),
    ("Strength Training", 360, ("workout", "strength workout")),
    ("Upper-body workout", None, ("upper body workout", "upper body", "upper-body training")),
    ("Lower-body workout", None, ("lower body workout", "lower body", "lower-body training")),
    ("Sports Video Study", 60, ("sports study", "sports video")),
    ("Gen AI", 120, ("genai", "gen ai course", "gen ai study")),
    ("Data Structures", 60, ("data structure",)),
    ("Power BI", 60, ()),
    ("Reading", 180, ()),
    ("English & Communication", 60, ("english", "english and communication")),
    ("Reflection & Review", 60, ("reflection", "review", "reflection and review")),
    ("Investing / PM", None, ("investing", "pm", "project management")),
)

GOAL_PARENTS = {"Upper-body workout": "Strength Training", "Lower-body workout": "Strength Training"}
GOAL_GROUPS = set(GOAL_PARENTS.values())


def goal_groups(state):
    return GOAL_GROUPS.union(state.get("goal_groups", [])) - set(state.get("removed_groups", []))


def group_title(state, name):
    return state.get("group_titles", {}).get(name, name)


def goal_rows(state, *, include_archived=False):
    removed = set(state.get("removed_goals", []))
    removed_groups = set(state.get("removed_groups", []))
    candidates = [row for row in WEEKLY_GOALS if row[0] not in removed and row[0] not in removed_groups]
    candidates.extend((name, None, ()) for name in state.get("extra_goals", {}))
    candidates.extend((name, None, ()) for name in state.get("goal_groups", []) if name not in removed_groups)
    siblings = {}
    for row in candidates:
        siblings.setdefault(goal_parent(state, row[0]) or "", []).append(row)
    for parent, order in state.get("goal_order", {}).items():
        ranks = {name: index for index, name in enumerate(order)}
        siblings.get(parent, []).sort(key=lambda row: ranks.get(row[0], len(ranks)))
    rows = []
    for row in siblings.get("", []):
        rows.append(row)
        rows.extend(siblings.get(row[0], []))
    if include_archived:
        return rows
    archived = set(state.get("archived_goals", []))
    return [row for row in rows if row[0] not in archived]


def goal_parent(state, name):
    existing = state.get("weekly_goals", {}).get(name, {})
    return existing.get("group", GOAL_PARENTS.get(name) or state.get("extra_goals", {}).get(name))


class ValidationError(ValueError):
    """An input error with a user-facing message."""


def esc(value):
    return html.escape(str(value), quote=True)


def clock(minutes):
    return f"{minutes // 60:02}:{minutes % 60:02}"


def duration_text(minutes):
    if minutes < 60:
        return f"{minutes} min"
    hours, remainder = divmod(minutes, 60)
    if remainder:
        return f"{hours} h {remainder} min"
    return f"{hours} h"


def minute(value):
    hour, minutes = map(int, value.split(":"))
    if not (0 <= hour < 24 and 0 <= minutes < 60):
        raise ValidationError("Enter a valid time.")
    return hour * 60 + minutes


def number(value, low, high):
    result = int(value)
    if not low <= result <= high:
        raise ValidationError(f"Enter a number between {low} and {high}.")
    return result


def activity(name, category, duration, transition="", fixed=None):
    return dict(id=uuid4().hex, name=name, category=category, duration=duration,
                transition=transition, fixed=fixed, actual=None)


def recorded_duration(row):
    if row["actual"] is not None:
        return row["actual"][1]
    return row.get("actual_minutes")


def is_complete(row):
    return recorded_duration(row) is not None or row.get("checked_off", False)


def new_day():
    return dict(start=8 * 60, end=23 * 60, activities=[])


def load():
    if DATA.exists():
        return json.loads(DATA.read_text(encoding="utf-8"))
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    days = {}
    for offset, entries in enumerate(STARTER_WEEK):
        day_key = (monday + timedelta(days=offset)).isoformat()
        plan = new_day()
        for index, (name, category, duration, hour) in enumerate(entries):
            row = activity(name, category, duration, fixed=hour * 60)
            row["id"] = f"starter-{day_key}-{index}"
            plan["activities"].append(row)
        days[day_key] = plan
    return {"days": days, "budgets": {"study": 120}}


def start_of_week(day):
    return day - timedelta(days=day.weekday())


def default_goal_start_date():
    return (start_of_week(date.today()) - timedelta(days=7)).isoformat()


def ensure_goal_start_dates(state):
    changed = False
    default = state.get("goal_start_date_default")
    if default is None:
        default = default_goal_start_date()
        state["goal_start_date_default"] = default
        changed = True
    validate_goal_start_date(default)
    for goal in state.setdefault("weekly_goals", {}).values():
        if "start_date" not in goal:
            goal["start_date"] = default
            changed = True
    return changed


def validate_goal_start_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError("Choose a valid goal start date.") from None
    if not 1900 <= parsed.year <= 9998:
        raise ValidationError("Choose a valid goal start date.")
    return parsed.isoformat()


def project_week(state, day):
    monday = start_of_week(day)
    key = monday.isoformat()
    if key in state.get("template_weeks", ()):
        return
    versions = state.get("template_versions", {})
    version = max((effective for effective in versions if effective <= key), default=None)
    if version is None:
        return
    for weekday, source in versions[version].items():
        scheduled_date = monday + timedelta(days=int(weekday))
        scheduled_day = scheduled_date.isoformat()
        if scheduled_day in state["days"]:
            continue
        plan = deepcopy(source)
        allocation = template_allocation(source, scheduled_date)
        evening_ids = {row["id"] for row in allocation["cells"]["Evening"]}
        ids = {}
        plan["activities"] = [
            row for row in plan["activities"] if row["id"] not in allocation["overflow"]
        ]
        for row in plan["activities"]:
            old_id = row["id"]
            row["id"] = uuid5(NAMESPACE_URL, f"time-planner:{key}:{old_id}").hex
            ids[old_id] = row["id"]
            row["actual"] = None
            row.pop("actual_minutes", None)
            row.pop("checked_off", None)
            if scheduled_date.weekday() < 5 and old_id in evening_ids:
                row["fixed"] = allocation["starts"][old_id]
        plan["week_order"] = {
            period: [ids[row_id] for row_id in order if row_id in ids]
            for period, order in plan.get("week_order", {}).items()
        }
        state["days"][scheduled_day] = plan
    state.setdefault("template_weeks", []).append(key)


def template_view(state, day):
    monday = start_of_week(day)
    days = {(monday + timedelta(days=int(weekday))).isoformat(): plan
            for weekday, plan in state.get("week_template", {}).items()}
    return {**state, "days": days}


def apply_template_change(state, day, fields):
    action = fields.get("action", [""])[0]
    if action not in TEMPLATE_ACTIONS and action not in {"split_goal", "merge_goal"}:
        raise ValidationError("Choose a valid template action.")
    target = date.fromisoformat(fields.get("target_day", [day.isoformat()])[0])
    if start_of_week(target) != start_of_week(day):
        raise ValidationError("Keep template activities within the same week.")
    if action in {"split_goal", "merge_goal"}:
        return apply_change(state, day, fields, template=True)
    working = template_view(state, day)
    working["days"] = deepcopy(working["days"])
    working["activity_choices"] = dict(state.get("activity_choices", {}))
    apply_change(working, day, fields, template=True)
    template = {str(date.fromisoformat(key).weekday()): plan
                for key, plan in working["days"].items() if plan["activities"]}
    state["week_template"] = template
    state["activity_choices"] = working["activity_choices"]
    effective = start_of_week(date.today()) + timedelta(days=7)
    state.setdefault("template_versions", {})[effective.isoformat()] = deepcopy(template)
    return day


def save(state):
    DATA.parent.mkdir(parents=True, exist_ok=True)
    draft = DATA.with_suffix(".tmp")
    draft.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    draft.replace(DATA)


def schedule(plan):
    """Fit flexible activities in order around fixed events and completed work."""
    rows = plan["activities"]
    slots = {}
    occupied = []

    for row in rows:
        if row["actual"] is not None:
            start, length = row["actual"]
            occupied.append((start, start + length, row["id"]))
            slots[row["id"]] = (start, start + length, "Completed")
        elif row["fixed"] is not None:
            start = row["fixed"]
            occupied.append((start, start + row["duration"], row["id"]))
            slots[row["id"]] = (start, start + row["duration"], "Fixed")

    cursor = max([plan["start"]] + [
        end for _, end, key in occupied if slots[key][2] == "Completed"
    ])
    scheduled = list(occupied)
    flexible = sorted(rows, key=lambda row: not row.get("period"))
    for row in flexible:
        key = row["id"]
        if key in slots:
            continue
        period = row.get("period")
        if period == "Before bed":
            period = "Evening"
        start = max(cursor, PERIOD_STARTS.get(period, 0))
        limit = plan["end"]
        if period:
            limit = min(limit, next((value for value in PERIOD_STARTS.values()
                                     if value > PERIOD_STARTS[period]), 1440))
        for blocked_start, blocked_end, _ in sorted(scheduled):
            if start + row["duration"] <= blocked_start:
                break
            if start < blocked_end:
                start = blocked_end
        end = start + row["duration"]
        if end > limit:
            slots[key] = (None, None, "Needs rescheduling")
        else:
            slots[key] = (start, end, "Upcoming")
            scheduled.append((start, end, key))
            if not period:
                cursor = end

    # A fixed event can conflict with another fixed event or with actual work.
    warnings = []
    fixed_and_actual = sorted(occupied)
    names = {row["id"]: row["name"] for row in rows}
    for index, (start, end, key) in enumerate(fixed_and_actual):
        if slots[key][2] == "Fixed" and (start < plan["start"] or end > plan["end"]):
            warnings.append(f"{names[key]} falls outside the available hours.")
        for other_start, _, other_key in fixed_and_actual[index + 1:]:
            if other_start >= end:
                break
            warnings.append(f"{names[key]} overlaps with {names[other_key]}.")
    return slots, warnings


def weekly_totals(state, day):
    monday = day - timedelta(days=day.weekday())
    totals = dict.fromkeys(CATEGORIES, 0)
    for offset in range(7):
        key = (monday + timedelta(days=offset)).isoformat()
        for row in state["days"].get(key, {}).get("activities", []):
            if row["actual"] is not None:
                totals[row["category"]] += row["actual"][1]
    return monday, totals


def apply_change(state, day, fields, *, template=False):
    def field(key, default=""):
        return fields.get(key, [default])[0]

    action = field("action")
    key = day.isoformat()
    plan = state["days"].get(key, new_day())
    if action in CALENDAR_ACTIONS:
        state["days"].setdefault(key, plan)
    rows = plan["activities"]
    selected = next((row for row in rows if row["id"] == field("id")), None)
    color = field("color").lower()
    if color and not HEX_COLOR.fullmatch(color):
        raise ValidationError("Choose a valid activity color.")
    if action == "split_goal":
        scope = field("split_scope")
        if scope not in {"template", "schedule"} or template != (scope == "template"):
            raise ValidationError("Choose a valid task list.")
        if scope == "template":
            activities = [row for plan in state.get("week_template", {}).values()
                          for row in plan["activities"]]
        else:
            monday = start_of_week(day)
            activities = [
                row for offset in range(7)
                for row in state.get("days", {}).get(
                    (monday + timedelta(days=offset)).isoformat(), new_day()
                )["activities"]
            ]
        goal_name = field("split_goal")
        monday = start_of_week(day)
        cards, _ = template_goal_backlog(
            state, activities, split_scope=scope, week=monday
        )
        parent_id = field("split_parent_id")
        parent_part = field("split_parent_part")
        card = next((item for item in cards
                     if item["goal"] == goal_name and item["unit"] == "time"
                     and ((parent_id and item.get("split_id") == parent_id
                           and str(item.get("split_part")) == parent_part)
                          or (not parent_id and "split_id" not in item))), None)
        if card is None:
            raise ValidationError("This task has changed. Refresh the page and try again.")
        count = number(field("split_count"), 2, 20)
        if count > card["duration"]:
            raise ValidationError("Choose no more parts than the remaining minutes.")
        base, remainder = divmod(card["duration"], count)
        parts = [base + (index < remainder) for index in range(count)]
        new_split = {"id": uuid4().hex, "total": card["duration"], "parts": parts}
        split_state = state.setdefault("goal_splits", {}).setdefault(
            scope, {}).setdefault(monday.isoformat(), {})
        if parent_id:
            root = split_state.get(goal_name)
            parent = find_goal_split(root, parent_id)
            part = number(parent_part, 1, len(parent["parts"])) if parent else None
            if (not parent or parent["parts"][part - 1] != card["duration"]
                    or str(part) in parent.get("children", {})):
                raise ValidationError("This task has changed. Refresh the page and try again.")
            parent.setdefault("children", {})[str(part)] = new_split
        else:
            split_state[goal_name] = new_split
    elif action == "merge_goal":
        scope = field("split_scope")
        if scope not in {"template", "schedule"} or template != (scope == "template"):
            raise ValidationError("Choose a valid task list.")
        goal_name = field("split_goal")
        split_id = field("split_id")
        monday = start_of_week(day)
        split_state = (state.get("goal_splits", {}).get(scope, {})
                       .get(monday.isoformat(), {}))
        root = split_state.get(goal_name)
        node = find_goal_split(root, split_id)
        if not node:
            raise ValidationError("This split task has changed. Refresh the page and try again.")
        if scope == "template":
            activities = [row for item in state.get("week_template", {}).values()
                          for row in item["activities"]]
        else:
            activities = [
                row for offset in range(7)
                for row in state.get("days", {}).get(
                    (monday + timedelta(days=offset)).isoformat(), new_day()
                )["activities"]
            ]
        if any(row.get("goal_split_id") in goal_split_ids(node) for row in activities):
            raise ValidationError("Move the scheduled parts back to Tasks still needed before merging.")
        if root.get("id") == split_id:
            del split_state[goal_name]
        else:
            parent = find_goal_split_parent(root, split_id)
            if not parent:
                raise ValidationError("This split task has changed. Refresh the page and try again.")
            parent_node, child_key = parent
            del parent_node["children"][child_key]
    elif action == "hours":
        start, end = minute(field("start")), minute(field("end"))
        if end <= start:
            raise ValidationError("The end time must be later than the start time.")
        plan.update(start=start, end=end)
    elif action == "sample":
        if rows:
            raise ValidationError("Choose a date with no activities to load the example.")
        rows.extend([
            activity("Breakfast and Getting Ready", "other", 60, "Put on your basketball shoes and grab your water and ball."),
            activity("Basketball", "basketball", 90, "Shower when you get home, then get lunch ready."),
            activity("Lunch and Rest", "other", 60, "Open your Gen AI course after lunch."),
            activity("Gen AI Course", "study", 60, "Pick up where you left off with the lecture or assignment."),
        ])
    elif action == "reorder_goal":
        name, anchor, position = field("goal_key"), field("anchor"), field("position")
        active = {key for key, _, _ in goal_rows(state)}
        parent = goal_parent(state, name) or ""
        if (name == anchor or name not in active or anchor not in active
                or (goal_parent(state, anchor) or "") != parent
                or position not in {"before", "after"}):
            raise ValidationError("Reorder goals within the same group or move a whole group.")
        order = [key for key, _, _ in goal_rows(state, include_archived=True)
                 if (goal_parent(state, key) or "") == parent]
        order.remove(name)
        order.insert(order.index(anchor) + (position == "after"), name)
        state.setdefault("goal_order", {})[parent] = order
    elif action in {"set_goal_target", "set_week_goal_target"}:
        name = field("goal_key")
        defaults = {key: default for key, default, _ in goal_rows(state) if key not in goal_groups(state)}
        if name not in defaults:
            raise ValidationError("Choose an active goal.")
        goal = goal_settings(state, name, defaults[name])
        value = field("goal_target")
        maximum = 10080 if goal["unit"] == "time" else 1000
        target = number(value, 0, maximum) if value else None
        if action == "set_goal_target":
            state.setdefault("weekly_goals", {})[name] = {**goal, "target": target}
        else:
            week = start_of_week(day).isoformat()
            overrides = state.setdefault("week_goal_targets", {})
            targets = overrides.setdefault(week, {})
            if field("target_operation") == "reset":
                targets.pop(name, None)
                if not targets:
                    overrides.pop(week)
            else:
                targets[name] = {"unit": goal["unit"], "target": target}
    elif action == "edit_goals":
        operation = field("goal_operation", "save")
        archived = state.setdefault("archived_goals", [])
        goals = dict(state.get("weekly_goals", {}))
        rows_to_edit = goal_rows(state)
        extras = state.setdefault("extra_goals", {})
        removed = state.setdefault("removed_goals", [])
        for index, (name, default, _) in enumerate(rows_to_edit):
            if name in goal_groups(state):
                continue
            existing = goal_settings(state, name, default)
            if f"unit_{index}" in fields:
                previous = existing.get("title", name)
                existing = update_goal(name, existing, field(f"title_{index}", previous),
                                       field(f"unit_{index}"), field(f"target_{index}"))
            goals[name] = existing
        if operation == "add":
            name = " ".join(field("new_goal_name").split())
            if not name or len(name) > 80:
                raise ValidationError("Enter a goal name up to 80 characters.")
            taken = {label.casefold() for key, _, aliases in goal_rows(state, include_archived=True)
                     for label in (key, group_title(state, key), *aliases, *goal_names(key, goals.get(key, {})))}
            if name.casefold() in taken:
                raise ValidationError("A goal with that name already exists.")
            unit = field("new_goal_unit")
            group = field("new_goal_group")
            if unit not in {"time", "count"} or group and group not in goal_groups(state):
                raise ValidationError("Choose a valid unit and group.")
            value = field("new_goal_target")
            maximum = 10080 if unit == "time" else 1000
            restored = next((old for old in removed if old.casefold() == name.casefold()), None)
            if restored:
                removed.remove(restored)
                name = restored
            else:
                extras[name] = group
            goals[name] = {"unit": unit, "target": number(value, 0, maximum) if value else None,
                           "start_date": state.get("goal_start_date_default", default_goal_start_date())}
            if field("use_color") and color:
                goals[name]["color"] = color
        elif operation == "add_group":
            name = " ".join(field("new_group_name").split())
            if not name or len(name) > 80:
                raise ValidationError("Enter a group name up to 80 characters.")
            reserved = {label.casefold() for key, _, aliases in goal_rows(state, include_archived=True)
                        for label in (key, group_title(state, key), *aliases, *goal_names(key, goals.get(key, {})))}
            if name.casefold() in reserved or name.casefold() in {key.casefold() for key in removed}:
                raise ValidationError("That name is reserved by an existing goal.")
            deleted = state.setdefault("removed_groups", [])
            existing_group = next((old for old in deleted if old.casefold() == name.casefold()), None)
            if existing_group:
                deleted.remove(existing_group)
                state.setdefault("group_titles", {})[existing_group] = name
            else:
                state.setdefault("goal_groups", []).append(name)
        elif operation == "rename_group":
            name = field("group_key")
            if name not in goal_groups(state):
                raise ValidationError("Choose an existing group.")
            title = " ".join(field("group_title").split())
            if not title or len(title) > 80:
                raise ValidationError("Enter a group name up to 80 characters.")
            state.setdefault("group_titles", {})[name] = title
        elif operation.startswith("delete_group:"):
            name = operation.removeprefix("delete_group:")
            if name not in goal_groups(state):
                raise ValidationError("Choose an existing group.")
            for key, goal in goals.items():
                if goal_parent(state, key) == name:
                    goal["group"] = ""
            state.setdefault("removed_groups", []).append(name)
            state.setdefault("group_titles", {}).pop(name, None)
        elif operation == "edit":
            name = field("edit_goal_key")
            if name not in goals or name in archived:
                raise ValidationError("Choose an active goal to edit.")
            group = field("edit_goal_group")
            if group and group not in goal_groups(state):
                raise ValidationError("Choose a valid group.")
            goals[name] = update_goal(name, goals[name], field("edit_goal_title"),
                                      field("edit_goal_unit"), field("edit_goal_target"))
            goals[name]["start_date"] = validate_goal_start_date(
                field("edit_goal_start_date", goals[name].get(
                    "start_date", state.get("goal_start_date_default", default_goal_start_date())
                ))
            )
            goals[name]["group"] = group
            if field("use_color") or field("color_changed"):
                goals[name]["color"] = color if field("use_color") else ""
        elif operation == "activity_color":
            name = field("color_activity")
            if name not in standalone_activities(state):
                raise ValidationError("Choose an activity from the color list.")
            state.setdefault("activity_colors", {})[" ".join(name.split()).casefold()] = color if field("use_color") else ""
        elif operation.startswith("archive:"):
            name = operation.removeprefix("archive:")
            if name not in goals or name in archived:
                raise ValidationError("Refresh the page and choose an active goal to archive.")
            archived.append(name)
        elif operation.startswith("restore:"):
            name = operation.removeprefix("restore:")
            if name not in archived:
                raise ValidationError("Refresh the page and choose an archived goal to restore.")
            archived.remove(name)
        elif operation.startswith("remove:"):
            name = operation.removeprefix("remove:")
            if name not in goals or name in archived:
                raise ValidationError("Refresh the page and choose an active goal to remove.")
            del goals[name]
            for targets in state.get("week_goal_targets", {}).values():
                targets.pop(name, None)
            if name in extras:
                del extras[name]
            else:
                removed.append(name)
        elif operation != "save":
            raise ValidationError("Choose a valid goal action.")
        seen = {}
        for name, _, aliases in goal_rows(state, include_archived=True):
            for label in (name, group_title(state, name), *aliases, *goal_names(name, goals.get(name, {}))):
                folded = label.casefold()
                if folded in seen and seen[folded] != name:
                    raise ValidationError(f"The name {label} is already used by another goal.")
                seen[folded] = name
        state["weekly_goals"] = goals
    elif action == "budget":
        for category in CATEGORIES:
            value = field(category)
            if value:
                state["budgets"][category] = number(value, 0, 10080)
            else:
                state["budgets"].pop(category, None)
    elif action in {"add", "edit"} and (action == "add" or selected):
        name, category = field("name").strip(), field("category")
        if not name or len(name) > 80 or category not in CATEGORIES:
            raise ValidationError("Enter an activity name and select a category.")
        duration = number(field("duration"), 1, 1440)
        fixed = minute(field("fixed")) if field("fixed") else None
        if fixed is not None and fixed + duration > 1440:
            raise ValidationError("Fixed activities must end on the same day.")
        updated = activity(name, category, duration, field("transition").strip()[:200], fixed)
        if "color" in fields:
            updated["color"] = color
        split_fields = {
            "goal_split_id", "goal_split_part", "goal_split_count",
            "goal_split_total", "goal_split_goal", "goal_split_scope",
        }
        if split_fields.intersection(fields):
            scope = field("goal_split_scope")
            split_goal = field("goal_split_goal")
            if scope not in {"template", "schedule"} or template != (scope == "template"):
                raise ValidationError("Choose a valid split task.")
            split_week = start_of_week(day).isoformat()
            split_root = (state.get("goal_splits", {}).get(scope, {})
                          .get(split_week, {}).get(split_goal))
            split = find_goal_split(split_root, field("goal_split_id"))
            if (not split
                    or field("goal_split_count") != str(len(split["parts"]))
                    or field("goal_split_total") != str(split["total"])):
                raise ValidationError("This split task has changed. Refresh the page and try again.")
            part = number(field("goal_split_part"), 1, len(split["parts"]))
            if duration != split["parts"][part - 1]:
                raise ValidationError("This split task has changed. Refresh the page and try again.")
            settings = {key: goal_settings(state, key, default)
                        for key, default, _ in goal_rows(state) if key not in goal_groups(state)}
            if split_goal not in settings or name != settings[split_goal].get("title", split_goal):
                raise ValidationError("This split task has changed. Refresh the page and try again.")
            if scope == "template":
                existing_activities = [row for item in state.get("week_template", {}).values()
                                       for row in item["activities"]]
            else:
                monday = start_of_week(day)
                existing_activities = [
                    row for offset in range(7)
                    for row in state.get("days", {}).get(
                        (monday + timedelta(days=offset)).isoformat(), new_day()
                    )["activities"]
                ]
            if any(row.get("goal_split_id") == split["id"]
                   and row.get("goal_split_part") == part for row in existing_activities):
                raise ValidationError("This split part is already scheduled.")
            updated.update(goal_split_id=split["id"], goal_split_part=part)
        if selected:
            updated.update(id=selected["id"], actual=selected["actual"])
            selected.update(updated)
        else:
            period = field("period")
            if period:
                if period not in PERIOD_STARTS:
                    raise ValidationError("Choose a valid time of day.")
                updated["period"] = period
                if template and period == "Evening" and day.weekday() < 5 and fixed is None:
                    fixed = next_template_evening_slot(plan, day, duration)
                    updated["fixed"] = fixed
            rows.append(updated)
        state.setdefault("activity_choices", {})[name] = [category, duration]
    elif selected and action == "edit_time":
        duration = number(field("duration"), 1, 1440)
        fixed = selected["fixed"]
        if fixed is not None and fixed + duration > 1440:
            raise ValidationError("Fixed activities must end on the same day.")
        selected["duration"] = duration
        if "color" in fields:
            selected["color"] = color
        state.setdefault("activity_choices", {})[selected["name"]] = [selected["category"], duration]
    elif selected and action == "finish":
        start = minute(field("actual_start"))
        length = number(field("actual_length"), 1, 1440)
        if start + length > 1440:
            raise ValidationError("Split activities that cross midnight into two entries.")
        selected["actual"] = [start, length]
    elif selected and action == "toggle_complete":
        if recorded_duration(selected) is not None:
            raise ValidationError("This activity is complete because it has logged time.")
        selected["checked_off"] = not is_complete(selected)
    elif selected and action == "undo":
        selected["actual"] = None
        selected.pop("actual_minutes", None)
    elif selected and action == "reorder":
        period = field("period")
        position = field("position")
        if period not in PERIODS or position not in {"before", "after"}:
            raise ValidationError("Choose a valid activity position.")
        order = [row["id"] for row in week_cell_rows(plan)[period]]
        source = selected["id"]
        anchor = field("anchor")
        if source == anchor or source not in order or anchor not in order:
            raise ValidationError("Choose two activities in the same time slot.")
        order.remove(source)
        order.insert(order.index(anchor) + (position == "after"), source)
        plan.setdefault("week_order", {})[period] = order
    elif selected and action in {"move", "drop"}:
        if is_complete(selected):
            raise ValidationError("Undo completion before moving this activity.")
        target_day = date.fromisoformat(field("target_day"))
        if not 1900 <= target_day.year <= 9998:
            raise ValidationError("Choose a valid date.")
        if action == "move" and target_day == day:
            raise ValidationError("Choose a different date.")
        target = state["days"].setdefault(target_day.isoformat(), new_day())
        if action == "drop":
            period = field("period")
            if period not in PERIOD_STARTS:
                raise ValidationError("Choose a scheduled time of day.")
            lower, upper = period_bounds(target, target_day, period, template=template)
            start = max(lower, target["start"])
            end = upper
            other_slots, _ = schedule({
                **target, "activities": [row for row in target["activities"] if row is not selected]
            })
            for busy_start, busy_end in sorted(
                    (first, last) for first, last, _ in other_slots.values() if first is not None):
                if start + selected["duration"] <= busy_start:
                    break
                if start < busy_end:
                    start = busy_end
            if start + selected["duration"] > end:
                raise ValidationError(f"No room for this activity during {period.lower()} on {target_day:%A}.")
            selected["fixed"] = start
            selected.pop("period", None)
        rows.remove(selected)
        target["activities"].append(selected)
        return target_day
    elif selected and action == "remove":
        rows.remove(selected)
    elif selected and action in {"up", "down"}:
        index = rows.index(selected)
        target = index + (-1 if action == "up" else 1)
        if 0 <= target < len(rows):
            rows[index], rows[target] = rows[target], rows[index]
    else:
        raise ValidationError("Refresh the page and try again.")
    return day


def form(day, action, contents, key=""):
    return (f'<form method="post" autocomplete="off"><input type="hidden" name="day" value="{day}">'
            f'<input type="hidden" name="action" value="{action}">'
            f'<input type="hidden" name="id" value="{key}">{contents}</form>')


def input_field(label, name, value="", kind="text", extra=""):
    return (f'<label>{label}<input type="{kind}" name="{name}" '
            f'value="{esc(value)}" autocomplete="off" {extra}></label>')


def original_slots(plan):
    return schedule({
        **plan, "activities": [{**row, "actual": None} for row in plan["activities"]]
    })[0]


def week_cell_rows(plan):
    planned = original_slots(plan)
    cells = {period: [] for period in PERIODS}
    for row in sorted(plan["activities"], key=lambda item: (
            planned[item["id"]][0] is None, planned[item["id"]][0] or 0)):
        start = planned[row["id"]][0]
        period = "Unscheduled"
        if start is not None:
            period = max((name for name, first in PERIOD_STARTS.items() if first <= start),
                         key=PERIOD_STARTS.get)
        period = row.get("period", period)
        cells["Evening" if period == "Before bed" else period].append(row)
    for period, activities in cells.items():
        order = plan.get("week_order", {}).get(period, [])
        ranks = {key: index for index, key in enumerate(order)}
        activities.sort(key=lambda row: ranks.get(row["id"], len(ranks)))
    return cells


def period_bounds(plan, day, period, *, template=False):
    if period not in PERIOD_STARTS:
        return plan["start"], plan["start"]
    lower = max(plan["start"], PERIOD_STARTS[period])
    upper = min(plan["end"], next(
        (start for start in PERIOD_STARTS.values() if start > PERIOD_STARTS[period]), 1440
    ))
    if template and day.weekday() < 5 and period == "Evening":
        lower = max(lower, WORKDAY_EVENING[0])
        upper = min(upper, WORKDAY_EVENING[1])
    return lower, max(lower, upper)


def available_start(occupied, duration, lower, upper, preferred):
    preferred = min(max(preferred, lower), upper)
    for window_start, window_end in ((preferred, upper), (lower, preferred)):
        start = window_start
        for busy_start, busy_end in sorted(occupied):
            if busy_end <= window_start or busy_start >= window_end:
                continue
            if start + duration <= busy_start:
                break
            if start < busy_end:
                start = busy_end
        if start + duration <= window_end:
            return start
    return None


def template_allocation(plan, day):
    overflow = set()
    starts = {}
    cells = week_cell_rows(plan)
    for period, rows in cells.items():
        if period == "Unscheduled":
            overflow.update(row["id"] for row in rows)
            continue
        lower, upper = period_bounds(plan, day, period, template=True)
        occupied = []
        for row in rows:
            preferred = row.get("fixed")
            start = available_start(
                occupied, row["duration"], lower, upper,
                lower if preferred is None else preferred
            )
            if start is None:
                overflow.add(row["id"])
                continue
            end = start + row["duration"]
            starts[row["id"]] = start
            occupied.append((start, end))
    return {"overflow": overflow, "starts": starts, "cells": cells}


def next_template_evening_slot(plan, day, duration):
    allocation = template_allocation(plan, day)
    lower, upper = period_bounds(plan, day, "Evening", template=True)
    occupied = [
        (allocation["starts"][row["id"]],
         allocation["starts"][row["id"]] + row["duration"])
        for row in allocation["cells"]["Evening"]
        if row["id"] in allocation["starts"]
    ]
    return available_start(occupied, duration, lower, upper, lower)


def find_goal_split(node, split_id):
    if not isinstance(node, dict):
        return None
    if node.get("id") == split_id:
        return node
    children = node.get("children", {})
    if isinstance(children, dict):
        for child in children.values():
            found = find_goal_split(child, split_id)
            if found:
                return found
    return None


def find_goal_split_parent(node, split_id):
    if not isinstance(node, dict):
        return None
    children = node.get("children", {})
    if isinstance(children, dict):
        for key, child in children.items():
            if isinstance(child, dict) and child.get("id") == split_id:
                return node, key
            found = find_goal_split_parent(child, split_id)
            if found:
                return found
    return None


def goal_split_ids(node):
    if not isinstance(node, dict):
        return set()
    result = {node["id"]} if isinstance(node.get("id"), str) else set()
    children = node.get("children", {})
    if isinstance(children, dict):
        for child in children.values():
            result.update(goal_split_ids(child))
    return result


def template_goal_backlog(state, activities=None, *, split_scope=None, week=None):
    if activities is None:
        activities = [row for plan in state.get("week_template", {}).values()
                      for row in plan["activities"]]
    choices = activity_presets(state)
    cards = []
    overages = []

    def normalize(value):
        return " ".join(str(value).split()).casefold()

    for name, default, aliases in goal_rows(state):
        if name in goal_groups(state):
            continue
        goal = goal_settings(state, name, default)
        target = goal.get("target")
        if split_scope == "schedule" and week is not None:
            target = goal_target_for_week(state, name, goal, week)
        if target is None:
            continue
        title = goal.get("title", name)
        labels = {normalize(label) for label in
                  (name, title, *aliases, *goal.get("aliases", []))}
        matching = [row for row in activities if normalize(row["name"]) in labels]
        category, preset_duration = choices.get(title, choices.get(name, ("other", 30)))
        category = matching[0]["category"] if matching else category

        if goal["unit"] == "time":
            planned = sum(row["duration"] for row in matching)
            missing = target - planned
            if missing < 0:
                overages.append((title, duration_text(-missing)))
            elif missing:
                split = None
                if split_scope and week:
                    split = (state.get("goal_splits", {}).get(split_scope, {})
                             .get(week.isoformat(), {}).get(name))
                parts = split.get("parts") if split else None
                if (isinstance(parts, list) and parts
                        and all(type(part) is int and part > 0 for part in parts)):
                    scheduled = {
                        (row.get("goal_split_id"), row.get("goal_split_part"))
                        for row in activities
                    }
                    pending = []

                    def collect_pending(node):
                        children = node.get("children", {})
                        for index, part in enumerate(node["parts"], 1):
                            child = children.get(str(index)) if isinstance(children, dict) else None
                            if child:
                                collect_pending(child)
                            elif (node["id"], index) not in scheduled:
                                pending.append((node, index, part))

                    collect_pending(split)
                    if sum(part for _, _, part in pending) == missing:
                        cards.extend({
                            "goal": name, "name": title, "category": category,
                            "duration": part, "unit": "time", "remaining": missing,
                            "split_id": node["id"], "split_part": index,
                            "split_count": len(node["parts"]), "split_total": node["total"],
                        } for node, index, part in pending)
                        continue
                cards.append({
                    "goal": name, "name": title, "category": category,
                    "duration": missing, "unit": "time", "remaining": missing,
                })
        else:
            planned = len(matching)
            missing = target - planned
            if missing < 0:
                overages.append((title, f'{-missing} extra session{"s" if missing != -1 else ""}'))
            else:
                durations = sorted(row["duration"] for row in matching)
                duration = durations[len(durations) // 2] if durations else preset_duration
                cards.extend({
                    "goal": name, "name": title, "category": category,
                    "duration": duration, "unit": "count", "remaining": missing,
                } for _ in range(missing))
    return cards, overages


def template_backlog_markup(state, monday, *, template=True):
    if template:
        plans = template_view(state, monday)["days"]
        activities = [row for plan in state.get("week_template", {}).values()
                      for row in plan["activities"]]
        backlog_id = "template-backlog"
    else:
        plans = {
            (monday + timedelta(days=offset)).isoformat():
                state.get("days", {}).get((monday + timedelta(days=offset)).isoformat(), new_day())
            for offset in range(7)
        }
        activities = [row for plan in plans.values() for row in plan["activities"]]
        backlog_id = "schedule-backlog"
    split_scope = "template" if template else "schedule"
    goals, overages = template_goal_backlog(
        state, activities, split_scope=split_scope, week=monday
    )
    goal_items = []
    overflow_items = []
    titles = renamed_activities(state)
    colors = dict(state.get("activity_colors", {}))
    for label, goal in named_goals(state).items():
        if "color" in goal:
            colors[label] = goal["color"]
    week_key = monday.isoformat()
    for index, card in enumerate(goals):
        task_id = (uuid5(NAMESPACE_URL, f"{card['split_id']}:{card['split_part']}").hex
                   if "split_id" in card else uuid5(
                       NAMESPACE_URL,
                       f"time-planner:goal-gap:{week_key}:{card['goal']}:{index}"
                   ).hex)
        color = colors.get(" ".join(card["name"].split()).casefold(), "")
        color = color if HEX_COLOR.fullmatch(color) else ""
        style = f' style="--activity-color: {color}"' if color else ""
        split_data = ""
        card_actions = ""
        if "split_id" in card:
            split_data = (
                f' data-goal-split-id="{card["split_id"]}"'
                f' data-goal-split-part="{card["split_part"]}"'
                f' data-goal-split-count="{card["split_count"]}"'
                f' data-goal-split-total="{card["split_total"]}"'
                f' data-goal-split-scope="{split_scope}"'
                f' data-goal-split-goal="{esc(card["goal"])}"'
            )
        if card["unit"] == "time":
            split_button = (
                f'<button type="button" class="goal-split" draggable="false" '
                f'data-goal="{esc(card["goal"])}" data-scope="{split_scope}" '
                f'aria-expanded="false" aria-label="Split {esc(card["name"])} task">Split</button>'
                if card["duration"] >= 2 else ""
            )
            split_form = (
                f'<span class="goal-split-form" hidden>'
                f'<label>Parts <input class="goal-split-count" type="number" min="2" '
                f'max="{min(20, card["duration"])}" value="2" step="1" required></label>'
                f'<button type="button" class="goal-split-confirm">Apply</button>'
                f'<button type="button" class="goal-split-cancel">Cancel</button></span>'
                if split_button else ""
            )
            merge_button = ""
            if "split_id" in card:
                root = (state.get("goal_splits", {}).get(split_scope, {})
                        .get(week_key, {}).get(card["goal"]))
                node = find_goal_split(root, card["split_id"])
                split_ids = goal_split_ids(node)
                scheduled = any(row.get("goal_split_id") in split_ids for row in activities)
                if node and not scheduled:
                    merge_button = (
                        f'<button type="button" class="goal-merge" draggable="false" '
                        f'data-goal="{esc(card["goal"])}" data-scope="{split_scope}" '
                        f'data-split-id="{card["split_id"]}" '
                        f'aria-label="Merge this split group for {esc(card["name"])}">Merge</button>'
                    )
            if split_button or merge_button:
                card_actions = (
                    f'<div class="goal-card-actions">{split_button}{split_form}{merge_button}</div>'
                )
        detail = (f'{card["remaining"]} more session{"s" if card["remaining"] != 1 else ""}'
                  if card["unit"] == "count" else
                  ("" if "split_id" in card
                   else f'{duration_text(card["remaining"])} still needed'))
        detail_markup = f'<small class="backlog-detail">{detail}</small>' if detail else ""
        goal_items.append(
            f'<li class="week-activity goal-task-card category-{card["category"]}"{style} draggable="true" '
            f'data-id="{task_id}" data-goal-task="true" data-name="{esc(card["name"])}" '
            f'data-category="{esc(card["category"])}" data-duration="{card["duration"]}" '
            f'data-complete="false"{split_data}><strong>{esc(card["name"])}</strong>'
            f'{detail_markup}'
            f'<small class="backlog-duration">{duration_text(card["duration"])}</small>'
            f'{card_actions}</li>'
        )
    if template:
        for offset, weekday in enumerate(WEEKDAYS):
            day = monday + timedelta(days=offset)
            plan = plans.get(day.isoformat(), new_day())
            allocation = template_allocation(plan, day)
            for period, rows in allocation["cells"].items():
                for row in rows:
                    if row["id"] not in allocation["overflow"]:
                        continue
                    label = " ".join(row["name"].split()).casefold()
                    display_name = titles.get(label, row["name"])
                    color = colors.get(label, row.get("color", ""))
                    color = color if HEX_COLOR.fullmatch(color) else ""
                    style = f' style="--activity-color: {color}"' if color else ""
                    overflow_items.append(
                        f'<li class="week-activity category-{row["category"]}"{style} draggable="true" '
                        f'data-id="{esc(row["id"])}" data-source="{day}" data-complete="false">'
                        f'<small class="overflow-origin">{weekday} · {esc(period)}</small>'
                        f'<button type="button" class="week-delete" data-id="{esc(row["id"])}" '
                        f'data-source="{day}" aria-label="Delete {esc(display_name)}" '
                        f'title="Delete activity" draggable="false"><span aria-hidden="true">×</span></button>'
                        f'<strong>{esc(display_name)}</strong>'
                        f'<button type="button" class="week-time" data-id="{esc(row["id"])}" '
                        f'data-source="{day}" data-name="{esc(display_name)}" '
                        f'data-duration="{row["duration"]}" aria-label="Edit duration for {esc(display_name)}">'
                        f'{duration_text(row["duration"])}</button></li>'
                    )
    goal_content = (f'<ul class="template-backlog-list">{"".join(goal_items)}</ul>'
                    if goal_items else '<p class="template-backlog-empty">All goal targets are scheduled.</p>')
    overflow_content = ""
    if overflow_items:
        overflow_content = (
            '<h3>Needs another time slot</h3>'
            f'<ul class="template-backlog-list">{"".join(overflow_items)}</ul>'
        )
    overage_content = ""
    if overages:
        overage_content = '<p class="template-overage">Over target: ' + "; ".join(
            f'{esc(name)} by {esc(amount)}' for name, amount in overages
        ) + '.</p>'
    return (f'<section class="template-backlog" id="{backlog_id}" '
            f'aria-labelledby="{backlog_id}-heading">'
            f'<h2 id="{backlog_id}-heading">Tasks still needed</h2>'
            '<p class="template-backlog-message">Drag a goal card into a day and time slot. '
            'It disappears when the goal is scheduled.</p>'
            f'{goal_content}{overflow_content}{overage_content}</section>')


def week_overview(state, monday, selected_day, *, template=False):
    titles = renamed_activities(state)
    colors = dict(state.get("activity_colors", {}))
    for label, goal in named_goals(state).items():
        if "color" in goal:
            colors[label] = goal["color"]
    headers = []
    cells = {period: [] for period in PERIODS}
    today = date.today()
    for offset, weekday in enumerate(WEEKDAYS):
        day = monday + timedelta(days=offset)
        plan = state["days"].get(day.isoformat(), new_day())
        slots, _ = schedule(plan)
        allocation = template_allocation(plan, day) if template else None
        entries = {period: [] for period in PERIODS}
        ordered = ((period, row) for period, activities in week_cell_rows(plan).items()
                   for row in activities)
        for period, row in ordered:
            if template and row["id"] in allocation["overflow"]:
                continue
            complete = is_complete(row)
            drag = (f' draggable="true" data-id="{esc(row["id"])}" data-source="{day}"'
                    f' data-complete="{str(complete).lower()}"')
            status = ""
            if not complete and slots[row["id"]][2] == "Needs rescheduling":
                status = '<small class="week-status">Needs rescheduling</small>'
            check_label = "Undo completion" if complete else "Mark complete"
            locked = ' disabled title="Actual time logged"' if recorded_duration(row) is not None else ""
            label = " ".join(row["name"].split()).casefold()
            display_name = titles.get(label, row["name"])
            color = colors.get(label, row.get("color", ""))
            color = color if HEX_COLOR.fullmatch(color) else ""
            style = f' style="--activity-color: {color}"' if color else ""
            check = ""
            if not template:
                check = (f'<button type="button" class="week-check" data-id="{esc(row["id"])}" '
                         f'data-source="{day}" aria-pressed="{str(complete).lower()}" '
                         f'aria-label="{check_label}: {esc(display_name)}"{locked}>'
                         f'<span aria-hidden="true">✓</span></button>')
            entries[period].append(
                f'<li class="week-activity category-{row["category"]}"{style}{drag}>'
                f'<button type="button" class="week-delete" data-id="{esc(row["id"])}" '
                f'data-source="{day}" aria-label="Delete {esc(display_name)}" '
                f'title="Delete activity" draggable="false"><span aria-hidden="true">×</span></button>'
                f'{check}'
                f'<strong>{esc(display_name)}</strong>'
                f'<button type="button" class="week-time" data-id="{esc(row["id"])}" '
                f'data-source="{day}" data-name="{esc(display_name)}" '
                f'data-duration="{row["duration"]}" aria-label="Edit duration for {esc(display_name)}">'
                f'{duration_text(row["duration"])}</button>'
                f'{status}</li>'
            )
        current = ' aria-current="date"' if day == selected_day else ""
        date_class = ' class="today"' if day == today else ' class="past"' if day < today else ""
        if template:
            headers.append(f'<th scope="col">{weekday}</th>')
        else:
            headers.append(f'<th scope="col"><a href="/?day={day}#weekly"{current}{date_class}>'
                           f'{weekday}<small>{day:%b} {day.day}</small></a>'
                           f'<span class="day-available">Available'
                           f'<span data-day-available="{offset}"></span></span></th>')
        for period, activities in entries.items():
            content = f'<ul>{"".join(activities)}</ul>' if activities else '<span aria-label="Nothing planned">–</span>'
            target = f' data-date="{day}" data-period="{period}"'
            add = ""
            if period in PERIOD_STARTS:
                add = ('<button type="button" class="week-add" '
                       f'aria-label="Add activity on {weekday}, {period.lower()}" '
                       f'title="Add activity"><span aria-hidden="true">+</span></button>')
            cells[period].append(f"<td{target}>{add}{content}</td>")
    rows = "".join(f'<tr><th scope="row">{period}</th>{"".join(day_cells)}</tr>'
                   for period, day_cells in cells.items() if period != "Unscheduled"
                   or any("<ul>" in cell for cell in day_cells))
    return (f'<table aria-label="Weekly activities by day and time of day"><thead>'
            f'<tr><th scope="col">Time of day</th>{"".join(headers)}</tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def update_goal(name, existing, title, unit, value):
    title = " ".join(title.split())
    if not title or len(title) > 80:
        raise ValidationError("Enter a goal name up to 80 characters.")
    if unit not in {"time", "count"}:
        raise ValidationError("Choose a unit for this goal.")
    previous = existing.get("title", name)
    aliases = sorted((set(existing.get("aliases", [])) | {previous}) - {name, title})
    maximum = 10080 if unit == "time" else 1000
    return {**existing, "unit": unit, "target": number(value, 0, maximum) if value else None,
            "title": title, "aliases": aliases}


def goal_names(name, goal):
    return (goal.get("title", name), *goal.get("aliases", []))


def renamed_activities(state):
    """Map former goal titles without changing unrelated activity aliases."""
    titles = {}
    for key, goal in state.get("weekly_goals", {}).items():
        title = goal.get("title", key)
        for old in (key, *goal.get("aliases", [])):
            if old != title:
                titles[" ".join(old.split()).casefold()] = title
    return titles


def named_goals(state):
    names = {}
    for name, default, aliases in goal_rows(state, include_archived=True):
        if name in goal_groups(state):
            continue
        goal = goal_settings(state, name, default)
        for label in (name, *aliases, *goal_names(name, goal)):
            names[label.casefold()] = goal
    return names


def standalone_activities(state):
    known = named_goals(state)
    choices = {name: (values[0], "") for name, values in state.get("activity_choices", {}).items()}
    for plan in state["days"].values():
        for row in plan["activities"]:
            choices[row["name"]] = (row["category"], row.get("color", ""))
    return {name: value for name, value in choices.items()
            if " ".join(name.split()).casefold() not in known}


def color_fields():
    presets = """
#2a1a4c #43236a #733a96 #8b51a0 #7c0f1b #b91729 #f71e37 #f94b5e
#132749 #204a7b #3e7cb7 #5aa1cc #7c4a0f #b96e17 #f7931e #f9a94b
#082006 #0a450b #2f713b #39a94f #000000 #686868 #8a8a8a #a2a2a2
#892676 #b466a4 #a589b1 #cbc1dc #f69522 #deb825 #ffc911 #fce45c
#bc1e59 #c83667 #e8098a #f7a4c0 #46b96b #7bc353 #96c895 #cee5af
#bc2035 #e31e27 #f15f23 #f9a36a #0094b8 #3aa9bc #9bd8db #b2d5ce
#6c4d55 #965455 #a57873 #a57c82 #e5ccd2 #eeced9 #e2d5dc #d9d2d4
#857c6d #9e9b8c #bd9b77 #bc9a75 #c7b9a9 #c9b9ad #cdc3b9 #dbcab6
#797681 #8c94a9 #a0a5bb #c0cad3 #bcc1bd #c2bcb7 #c0bebf #dad9d7
#828773 #829589 #97a291 #bac2bd #faeadc #faead0 #fefaee #f0eee9
#666563 #959396 #aca7ae #b0afb4 #cfbdd4 #ede7f9 #edebee #f1eff2
    """.split()
    swatches = "".join(
        f'<button type="button" class="color-swatch" data-swatch="{color}" '
        f'style="--swatch: {color}" aria-pressed="false" aria-label="Select {color}" title="{color}"></button>'
        for color in presets
    )
    return f"""<fieldset class="activity-palette">
<legend>Activity color</legend>
<label class="color-choice"><input type="checkbox" name="use_color">Use custom color</label>
<div class="color-swatches" aria-label="Preset colors">{swatches}</div>
<div class="color-sample"><input name="color" type="color" value="{CATEGORY_COLORS["other"]}"
 aria-label="Open color picker"><output data-color-code>{CATEGORY_COLORS["other"]}</output></div>
</fieldset>"""


def activity_presets(state):
    choices = {
        name: (category, duration)
        for entries in STARTER_WEEK for name, category, duration, _ in entries
    }
    choices.update({"Gen AI Course": ("study", 60), "Sports Study": ("sports_study", 30)})
    for name, targets, _ in goal_rows(state):
        if name in goal_groups(state):
            continue
        category = {"Basketball": "basketball", "Strength Training": "basketball",
                    "Sports Video Study": "sports_study", "Gen AI": "study",
                    "Reading": "growth", "English & Communication": "growth",
                    "Reflection & Review": "growth"}.get(name, "other")
        preset = choices.get(name, (category, 30 if targets is None else 60))
        title = goal_settings(state, name, targets).get("title", name)
        choices.setdefault(title, preset)
    for plan in state["days"].values():
        for row in plan["activities"]:
            choices[row["name"]] = (row["category"], row["duration"])
    choices.update(state.get("activity_choices", {}))
    return choices


def activity_options(state):
    choices = activity_presets(state)
    renamed = renamed_activities(state)
    for old_name in list(choices):
        title = renamed.get(" ".join(old_name.split()).casefold())
        if title and title != old_name:
            choices.setdefault(title, choices.pop(old_name))
    options = ['<option value="">Choose an activity</option>']
    for index, name in enumerate(sorted(choices, key=str.casefold)):
        category, duration = choices[name]
        options.append(f'<option value="{index}" data-name="{esc(name)}" '
                       f'data-category="{category}" data-duration="{duration}">{esc(name)}</option>')
    options.append('<option value="custom">Custom activity…</option>')
    return "".join(options)


def goal_settings(state, name, default):
    saved = state.get("weekly_goals", {}).get(name)
    start_date = state.get("goal_start_date_default", default_goal_start_date())
    if saved is None:
        parent = goal_parent(state, name)
        parent_config = state.get("weekly_goals", {}).get(parent, {})
        return {"unit": parent_config.get("unit", "time"), "target": default,
                "start_date": start_date}
    if "target" in saved:
        return {**saved, "start_date": saved.get("start_date", start_date)}
    unit = saved["unit"]
    old_targets = saved[unit]
    target = next((old_targets[index] for index in (1, 0, 2)
                   if old_targets[index] is not None), None)
    return {"unit": unit, "target": target, "start_date": saved.get("start_date", start_date)}


def goal_target_for_week(state, name, goal, week):
    override = state.get("week_goal_targets", {}).get(week.isoformat(), {}).get(name)
    if override is not None and override["unit"] == goal["unit"]:
        return override["target"]
    return goal["target"]


def goal_value(unit, value):
    return duration_text(value) if unit == "time" else f"{value} {'time' if value == 1 else 'times'}"


def week_navigation(day, fragment=""):
    picker_id = {"#weekly-goals": "goals-week-date", "#analytics": "analytics-week-date",
                 "#time-budget": "budget-week-date"}.get(
        fragment, "week-date"
    )
    return f"""<nav aria-label="Change week">
<a class="week-nav-button week-nav-arrow" href="/?day={day - timedelta(days=7)}{fragment}"
 aria-label="Previous week" title="Previous week"><span aria-hidden="true">←</span></a>
<a class="week-nav-button" href="/{fragment}">Today</a>
<a class="week-nav-button week-nav-arrow" href="/?day={day + timedelta(days=7)}{fragment}"
 aria-label="Next week" title="Next week"><span aria-hidden="true">→</span></a>
<form action="/{fragment}" method="get" class="week-date-picker">
<label for="{picker_id}">Jump to week<input id="{picker_id}" type="date" name="day" value="{day}" required></label>
<button type="submit">Go</button>
</form>
</nav>"""


def active_goal_catalogue(state):
    rows = goal_rows(state)
    settings = {name: goal_settings(state, name, defaults) for name, defaults, _ in rows
                if name not in goal_groups(state)}
    names = {label.casefold(): name for name, _, aliases in rows if name in settings
             for label in (name, *aliases, *goal_names(name, settings[name]))}
    return settings, names


def weekly_goal_minutes(state, settings, names):
    presets = activity_presets(state)
    template_durations = {}
    for plan in state.get("week_template", {}).values():
        for row in plan["activities"]:
            key = names.get(" ".join(row["name"].split()).casefold())
            if key is not None:
                template_durations.setdefault(key, []).append(row["duration"])

    minutes = 0
    for key, goal in settings.items():
        target = goal["target"] or 0
        if goal["unit"] == "time":
            minutes += target
        elif target:
            durations = sorted(template_durations.get(key, ()))
            title = goal.get("title", key)
            _, preset = presets.get(title, presets.get(key, ("other", 30)))
            minutes += target * (durations[len(durations) // 2] if durations else preset)
    return minutes


def budget_work_timeline(key, label, end, *, start=9, sleep=False, commitment=False):
    start_label, end_label = ("Bedtime", "Wake up") if sleep else ("Start", "End")
    kind = "sleep" if sleep else "commitment" if commitment else "work"
    return f"""<div class="budget-clock-labels">
<label for="budget-start-{key}">{start_label} <output data-start-value for="budget-start-{key}"></output></label>
<label for="budget-end-{key}">{end_label} <output data-end-value for="budget-end-{key}"></output></label>
</div><div class="budget-clock-range budget-{kind}-range">
<input id="budget-start-{key}" data-{kind}-start type="range" min="0" max="24" step="0.25"
 value="{23 if sleep else start}" aria-label="{label} {start_label.lower()} time">
<input id="budget-end-{key}" data-{kind}-end type="range" min="0" max="24" step="0.25"
 value="{end}" aria-label="{label} {end_label.lower()} time">
</div>"""


def time_budget_panel(monday, day):
    sunday = monday + timedelta(days=6)
    profiles = ("Weekday", "Overtime", "Weekend")
    commitments = (
        ("Meals, commute, and personal care", (3.5, 3.5, 4.5)),
        ("Nap and recovery", (0, 0, 1.5)),
        ("Entertainment", (0.5, 0.5, 2)),
    )
    segments = ("Sleep", "Work & lunch", "Meals, commute & personal care",
                "Nap & recovery", "Entertainment", "Available", "Overlap")
    legend = "".join(
        f'<li data-budget-color="{i}">{esc(name)}</li>' for i, name in enumerate(segments)
    )
    default_end = (19 * 60, 22 * 60 + 30, 9 * 60)
    def timelines(key, label, profile):
        extras = []
        for i, ((name, hours), anchor) in enumerate(zip(commitments, (7, 13, 20))):
            timeline = budget_work_timeline(
                f"extra-{key}-{i}", f"{label} {name}", (anchor + hours[profile]) % 24,
                start=anchor, commitment=True,
            )
            add_slot = (
                '<button type="button" class="budget-add-slot" data-add-slot '
                'aria-label="Add time slot" title="Add time slot">+</button>'
                if i in (0, 2) else ""
            )
            extras.append(
                f'<div class="budget-commitment-timeline" data-budget-color="{i + 2}" data-commitment-timeline="{i}">'
                f'<div class="budget-commitment-heading"><strong>{name}</strong>'
                f'<output data-commitment-duration></output>{add_slot}</div>{timeline}</div>'
            )
            if add_slot:
                extras.append(f'<div data-slot-group="{i}"></div>')
        return (
            '<strong>Work &amp; lunch <output data-work-value></output></strong>'
            + budget_work_timeline(key, label, default_end[profile] / 60)
            + '<strong>Sleep <output data-day-sleep></output></strong>'
            + budget_work_timeline(f"sleep-{key}", label, 6, sleep=True)
            + "".join(extras)
        )

    day_buttons = "".join(
        f'<button type="button" aria-controls="budget-row-{i}" aria-label="Jump to {name}">{name[:3]}</button>'
        for i, name in enumerate(WEEKDAYS)
    )
    days = []
    for index, weekday in enumerate(WEEKDAYS):
        date_label = (monday + timedelta(days=index)).strftime("%b %-d")
        default = 2 if index >= 5 else 1 if index in (0, 2, 3) else 0
        options = "".join(
            f'<label><input type="radio" name="budget-day-{index}" value="{i}"'
            f'{" checked" if i == default else ""}> {name}</label>'
            for i, name in enumerate(profiles)
        )
        days.append(
            f'<li id="budget-row-{index}" tabindex="-1"><div><label for="budget-start-{index}">{weekday} <small>{date_label}</small></label>'
            f'<div class="budget-routine" id="budget-day-{index}" data-profile role="radiogroup" aria-label="{weekday} routine">{options}</div>'
            f'<input type="checkbox" id="budget-default-{index}" data-use-default checked hidden></div>'
            f'<div class="budget-day-work"><div class="budget-shared-slider" role="group" aria-label="{weekday} time controls">'
            f'{timelines(index, weekday, default)}'
            f'<div class="budget-breakdown" role="img" aria-label="{weekday} time breakdown"></div></div>'
            '<small class="budget-overbooked" hidden></small></div>'
            '<div class="budget-available"><span>Available</span><output data-available></output></div></li>'
        )

    breakdown = ('<div class="budget-breakdown" role="img"></div>'
                 '<small class="budget-overbooked" hidden></small>')
    slot_timeline = budget_work_timeline("extra-slot-placeholder", "Additional meals or commute", 12,
                                         start=12, commitment=True)
    default_rows = "".join(
        f'<details class="budget-template" data-budget-template="{index}"><summary>{profiles[index]}'
        '<span class="budget-template-available">Available <output data-template-available></output></span></summary>'
        f'<div class="budget-day-work budget-shared-slider">{timelines(f"preset-{index}", profiles[index], index)}{breakdown}</div>'
        '</details>'
        for index in range(len(profiles))
    )
    return f"""<section id="time-budget-panel" hidden aria-labelledby="time-budget-heading" data-week="{monday}">
<div class="week-heading"><div><h1 id="time-budget-heading">Time budget</h1>
<p>{monday:%b} {monday.day}–{sunday:%b} {sunday.day}, {sunday.year}</p></div>
{week_navigation(day, "#time-budget")}</div>
<details class="budget-card budget-defaults">
<summary>Defaults</summary>
<template id="budget-extra-slot-template">
<div class="budget-commitment-timeline budget-extra-slot" data-budget-color="2">
<div class="budget-slot-heading"><strong>Additional meals or commute</strong>
<output data-slot-duration></output><button type="button" class="secondary budget-slot-button" data-remove-slot>Remove</button></div>
{slot_timeline}</div>
</template>
{default_rows}
</details>
<section class="budget-card" aria-labelledby="budget-summary-heading">
<h2 id="budget-summary-heading">Weekly summary</h2>
<dl class="budget-totals" aria-live="polite">
<div><dt>Time you can commit</dt><dd id="budget-available"></dd></div>
<div><dt>Scheduled activity time</dt><dd id="budget-planned"></dd></div>
<div class="budget-balance"><dt>Available after scheduled activities</dt><dd id="budget-balance"></dd></div>
</dl>
<p>Estimated time for weekly goals <strong id="budget-goals"></strong></p>
<small>Scheduled activity time excludes overtime, which is included in the work sliders. Count-based goals use the typical session length in your weekly template, or the activity preset if none is scheduled.</small>
</section>
<div class="budget-card">
<h2>Daily available time</h2>
<nav class="budget-day-nav" aria-label="Jump to day">{day_buttons}</nav>
<p>Drag the two handles on each colored timeline to set its start and end times. Striped sections show overlapping activities.</p>
<ul class="budget-legend" aria-label="Time breakdown legend">{legend}</ul>
<ul class="budget-days">{"".join(days)}</ul>
</div>
</section>"""


def weekly_goals_panel(state, monday, day, error=""):
    settings, names = active_goal_catalogue(state)
    options = []
    for name, goal in settings.items():
        target = goal_target_for_week(state, name, goal, monday)
        value = "" if target is None else target
        options.append(f'<option value="{esc(name)}" data-target="{value}" data-unit="{goal["unit"]}">'
                       f'{esc(goal.get("title", name))}</option>')
        goal["target"] = target
    editor = ""
    if options:
        editor = f"""<details class="weekly-target-editor">
<summary>Edit targets for this week</summary>
<form method="post" autocomplete="off">
<input type="hidden" name="action" value="set_week_goal_target">
<input type="hidden" name="day" value="{day}">
<label>Activity<select name="goal_key">{"".join(options)}</select></label>
<label><span data-week-target-label>Weekly target</span>
<input type="number" min="0" max="10080" name="goal_target" step="1"></label>
<button type="submit" name="target_operation" value="save">Save target</button>
<button type="submit" class="quiet" name="target_operation" value="reset" formnovalidate>Use default</button>
</form>
</details>"""
    totals = dict.fromkeys(settings, 0)
    count = 0
    scheduled_minutes = 0
    for offset in range(7):
        key = (monday + timedelta(days=offset)).isoformat()
        for row in state["days"].get(key, {}).get("activities", []):
            if row.get("category") != "overtime":
                scheduled_minutes += row["duration"]
            if not is_complete(row):
                continue
            name = names.get(" ".join(row["name"].split()).casefold())
            if not name:
                continue
            count += 1
            totals[name] += 1 if settings[name]["unit"] == "count" else row["duration"]
    lines = []
    target_totals = {"time": 0, "count": 0}
    progress_totals = {"time": 0, "count": 0}
    for name, _, _ in goal_rows(state):
        if name in goal_groups(state):
            lines.append(f'<tr class="goal-group"><th colspan="3"><span class="goal-group-label">{esc(group_title(state, name))}</span></th></tr>')
            continue
        goal = settings[name]
        unit = goal["unit"]
        target = goal["target"]
        child = bool(goal_parent(state, name))
        if target is not None:
            target_totals[unit] += target
        progress_totals[unit] += totals[name]
        target_text = goal_value(unit, target) if target is not None else "–"
        row_class = ' class="goal-child"' if child else ""
        title = goal.get("title", name)
        reached = totals[name] >= target if target is not None else totals[name] > 0
        progress_class = "goal-progress" if reached else "goal-progress pending"
        lines.append(f'<tr{row_class}><th scope="row">{esc(title)}</th><td>{target_text}</td>'
                     f'<td class="{progress_class}">{goal_value(unit, totals[name])}</td></tr>')
    units = [unit for unit in ("time", "count")
             if any(goal["unit"] == unit for goal in settings.values())]
    target_total = " + ".join(goal_value(unit, target_totals[unit]) for unit in units)
    progress = " + ".join(goal_value(unit, progress_totals[unit]) for unit in units)
    targets = {name: goal["target"] for name, goal in settings.items() if goal["target"] is not None}
    reached_all = all(totals[name] >= target for name, target in targets.items()) if targets else count > 0
    total_class = "goal-progress" if reached_all else "goal-progress pending"
    sunday = monday + timedelta(days=6)
    return f"""<section id="weekly-goals-panel" hidden aria-labelledby="weekly-goals-heading" data-goal-minutes="{weekly_goal_minutes(state, settings, names)}"
 data-scheduled-minutes="{scheduled_minutes}">
<div class="week-heading">
<div><h1 id="weekly-goals-heading">Weekly goals</h1>
<p>{monday:%b} {monday.day}–{sunday:%b} {sunday.day}, {sunday.year} · {count} goal activities checked</p></div>
{week_navigation(day, "#weekly-goals")}</div>
{f'<p class="warning">{esc(error)}</p>' if error else ""}
{editor}
<div class="goals-table"><table>
<thead><tr><th scope="col">Activity</th><th scope="col">Weekly target</th><th scope="col">✓ This week</th></tr></thead>
<tbody>{"".join(lines)}</tbody>
<tfoot><tr><th scope="row">Total</th><td>{target_total}</td>
<td class="{total_class}">{progress}</td></tr></tfoot>
</table></div></section>"""


def analytics_point(week, entries, *, planned_count=None, planned_minutes=None,
                    time_entries=None):
    completed = sum(row["duration"] for _, row in
                    (entries if time_entries is None else time_entries)
                    if is_complete(row))
    end = week + timedelta(days=6)
    return {
        "key": week.isoformat(),
        "date": f"{week:%b} {week.day}",
        "range": f"{week:%b} {week.day}–{end:%b} {end.day}, {end.year}",
        "planned_count": planned_count,
        "completed_count": sum(is_complete(row) for _, row in entries),
        "planned_minutes": planned_minutes,
        "planned_time": duration_text(planned_minutes) if planned_minutes is not None else "–",
        "completed_minutes": completed,
        "completed_time": duration_text(completed),
    }


def analytics_chart(series, label, *, overall=False, unit="time"):
    chart_id = ' id="analytics-chart"' if overall else ""
    chart_type = "overall" if overall else "activity"
    return f"""<figure class="analytics-figure">
<div class="analytics-chart-scroll">
<canvas{chart_id} height="330" tabindex="0" data-analytics-chart="{chart_type}" data-analytics-unit="{unit}" data-series="{esc(json.dumps(series))}"
 aria-label="{esc(label)}. Use left and right arrows to select a week, and Enter for details."></canvas>
<div class="analytics-tooltip" role="tooltip" aria-live="polite" hidden><strong></strong><span></span></div>
</div></figure>"""


def analytics_progress(ratio, label):
    if ratio is None:
        return '<span class="analytics-no-progress" aria-label="No positive target">–</span>'
    percentage = round(ratio * 100)
    return (f'<span class="analytics-progress"><progress max="100" value="{min(percentage, 100)}" '
            f'aria-label="{esc(label)}" aria-valuetext="{percentage}%"></progress>'
            f'<span aria-hidden="true">{percentage}%</span></span>')


def analytics_panel(state, monday, day):
    settings, goal_names_by_label = active_goal_catalogue(state)
    default_start = date.fromisoformat(
        validate_goal_start_date(state.get("goal_start_date_default", default_goal_start_date()))
    )
    start_dates = {key: date.fromisoformat(goal["start_date"]) for key, goal in settings.items()}
    first_date = min([default_start, *start_dates.values()])
    first_week = min(start_of_week(first_date), monday)
    weeks = []
    current_week = first_week
    while current_week <= monday:
        weeks.append(current_week)
        current_week += timedelta(weeks=1)

    records = {}
    used_minutes = {}
    for key, plan in sorted(state["days"].items()):
        scheduled_day = date.fromisoformat(key)
        week = start_of_week(scheduled_day)
        if week > monday:
            continue
        for row in plan["activities"]:
            if is_complete(row) and row.get("category") != "overtime":
                used_minutes[week] = used_minutes.get(week, 0) + row["duration"]
            label = " ".join(row["name"].split()).casefold()
            goal_key = goal_names_by_label.get(label)
            starts = start_dates.get(goal_key, default_start)
            if scheduled_day >= starts:
                records.setdefault(week, []).append((scheduled_day, row))

    def time_entries(entries):
        matching = []
        for entry in entries:
            label = " ".join(entry[1]["name"].split()).casefold()
            goal_key = goal_names_by_label.get(label)
            if goal_key is None or settings[goal_key]["unit"] == "time":
                matching.append(entry)
        return matching

    weekly_planned = {}
    for week in weeks:
        planned = {"count": 0, "time": 0}
        week_end = week + timedelta(days=6)
        for key, goal in settings.items():
            target = goal_target_for_week(state, key, goal, week)
            if target is not None and start_dates[key] <= week_end:
                planned[goal["unit"]] += target
        weekly_planned[week] = planned

    units = [unit for unit in ("count", "time") if any(goal["unit"] == unit for goal in settings.values())]
    overview = {
        week: analytics_point(week, records.get(week, []),
                              planned_count=weekly_planned[week]["count"] or None,
                              planned_minutes=weekly_planned[week]["time"] or None,
                              time_entries=time_entries(records.get(week, [])))
        for week in weeks
    }
    series = [overview[week] for week in weeks]

    activity_names = {key: goal.get("title", key) for key, goal in settings.items()
                      if any(goal_target_for_week(state, key, goal, week) is not None for week in weeks)}
    activity_history = {}
    completed_by_week = {}
    for week, entries in records.items():
        goal_progress = {}
        for entry in entries:
            row = entry[1]
            name = row["name"]
            label = " ".join(name.split()).casefold()
            goal_key = goal_names_by_label.get(label)
            if goal_key and is_complete(row):
                goal = settings[goal_key]
                delta = 1 if goal["unit"] == "count" else row["duration"]
                goal_progress[goal_key] = goal_progress.get(goal_key, 0) + delta
            if week in weeks:
                key = goal_key or label
                title = settings[goal_key].get("title", goal_key) if goal_key else name
                activity_names.setdefault(key, title)
                activity_history.setdefault(key, {}).setdefault(week, []).append(entry)
        completed_by_week[week] = goal_progress

    activity_order = [key for key in settings if key in activity_names]
    activity_order.extend(sorted(
        activity_names.keys() - settings.keys(),
        key=lambda key: (activity_names[key].casefold(), key),
    ))
    trend_rows = []
    for key in activity_order:
        name = activity_names[key]
        history = activity_history.get(key, {})
        goal = settings.get(key, {})
        unit = goal.get("unit", "time")
        target = goal.get("target")
        goal_start = start_dates.get(key, default_start)
        points = []
        for week in weeks:
            week_end = week + timedelta(days=6)
            active = goal_start <= week_end
            entries = history.get(week, [])
            point = analytics_point(
                week, entries, time_entries=entries if unit == "time" else []
            )
            target = goal_target_for_week(state, key, goal, week) if goal else None
            points.append({
                **point,
                "planned_count": target if active and target is not None and unit == "count" else None,
                "planned_minutes": target if active and target is not None and unit == "time" else None,
                "planned_time": duration_text(target)
                if active and target is not None and unit == "time" else "–",
            })
        trend_rows.append(
            f'<details class="analytics-task-chart" data-activity-key="{esc(key.casefold())}">'
            f'<summary>{esc(name)}</summary>'
            f'{analytics_chart(points, name + " weekly completions and target", unit=unit)}</details>'
        )
    trends = "".join(trend_rows) or '<p>No scheduled activities in this range.</p>'

    weekly_rows = []
    for week, info in reversed(overview.items()):
        expanded = " open" if week == monday else ""
        progress = completed_by_week.get(week, {})
        completed = dict.fromkeys(units, 0)
        goal_details = []
        goal_ratios = []
        for key, goal in settings.items():
            if start_dates[key] > week + timedelta(days=6):
                continue
            unit = goal["unit"]
            target = goal_target_for_week(state, key, goal, week)
            amount = progress.get(key, 0)
            completed[unit] += amount
            if target is None and not amount:
                continue
            target_text = goal_value(unit, target) if target is not None else "–"
            title = goal.get("title", key)
            ratio = amount / target if target else None
            if ratio is not None:
                goal_ratios.append(min(ratio, 1))
            goal_details.append(f'<tr><th scope="row">{esc(title)}</th><td>{target_text}</td>'
                                f'<td>{goal_value(unit, amount)}</td>'
                                f'<td>{analytics_progress(ratio, title + " progress")}</td></tr>')
        week_ratio = sum(goal_ratios) / len(goal_ratios) if goal_ratios else None
        completed_label = (" · ".join(goal_value(unit, completed[unit]) for unit in units)
                           if goal_details else "–")
        planned_label = " · ".join(
            goal_value(unit, weekly_planned[week][unit]) for unit in units
            if weekly_planned[week][unit]
        ) or "–"
        comparison = '<p class="analytics-empty">No weekly goals to compare.</p>'
        if goal_details:
            comparison = ('<div class="analytics-activities"><table aria-label="Progress against weekly goals">'
                          '<thead><tr><th scope="col">Goal</th><th scope="col">Planned</th>'
                          '<th scope="col">Completed</th><th scope="col">Progress</th></tr></thead>'
                          f'<tbody>{"".join(goal_details)}</tbody></table></div>')
        available_week = f' data-budget-available-week="{week}"' if week >= date(2026, 12, 14) else ""
        weekly_rows.append(
            f'<li><details id="analytics-week-{week}" class="analytics-week"{expanded}>'
            f'<summary><span class="analytics-week-name">{info["range"]}</span>'
            f'<span>{planned_label}</span>'
            f'<strong>{completed_label}</strong>'
            f'<span class="analytics-available" data-label="Available time"{available_week}>–</span>'
            f'<span data-label="Used time">{goal_value("time", used_minutes.get(week, 0))}</span>'
            f'{analytics_progress(week_ratio, info["range"] + " progress")}'
            f'</summary>{comparison}'
            f'</details></li>'
        )
    detail_controls = """<div class="analytics-detail-controls">
<button type="button" class="quiet" data-analytics-details="expand" aria-controls="{target}">Expand all details</button>
<button type="button" class="quiet" data-analytics-details="collapse" aria-controls="{target}">Collapse all details</button>
</div>"""
    week_controls = detail_controls.format(target="analytics-weeks")
    trend_controls = detail_controls.format(target="analytics-task-charts")
    return f"""<section id="analytics-panel" hidden aria-labelledby="analytics-heading" data-default-week="analytics-week-{monday}">
<div class="week-heading"><div><h1 id="analytics-heading">Analytics</h1>
<p>{series[0]["date"]}–{monday + timedelta(days=6):%b %d, %Y}</p></div>
{week_navigation(day, "#analytics")}</div>
<div class="analytics-legend">
<span class="analytics-actual">Times completed this week</span>
<span class="analytics-count-target">Times target</span>
<span class="analytics-hours">Hours completed this week</span>
<span class="analytics-time-target">Hours target</span>
</div>
{analytics_chart(series, "Weekly completed activities and hours", overall=True)}
<small>Charts show each week separately; goal targets apply per week from each goal’s start date.</small>
<section class="analytics-overview" aria-labelledby="analytics-overview-heading">
<div class="week-heading"><h2 id="analytics-overview-heading">Weekly overview</h2>
{week_controls}</div>
<small>Weekly progress averages individual goal percentages, capped at 100% per goal.</small>
<div class="analytics-overview-head"><span>Week</span><span>Planned</span><span>Completed</span><span>Available time</span><span>Used time</span><span>Progress</span></div>
<ul class="analytics-weeks" id="analytics-weeks">{"".join(weekly_rows)}</ul>
{week_controls}
</section>
<div class="analytics-trends" aria-labelledby="analytics-trends-heading">
<div class="week-heading"><h2 id="analytics-trends-heading">Activity trends</h2>
{trend_controls}</div>
<div class="analytics-legend">
<span class="analytics-plan">Planned</span>
<span class="analytics-actual">Completed</span>
</div>
<div id="analytics-task-charts">{trends}</div>
{trend_controls}
</section>
</div>
</section>"""


def goal_drag_handle(title):
    return (f'<button type="button" class="goal-drag-handle" draggable="true" '
            f'aria-label="Move {esc(title)}" title="Drag to reorder, or use the arrow keys">'
            f'<span aria-hidden="true">⠿</span></button>')


def edit_goals_panel(state, day, error):
    rows = []
    presets = activity_presets(state)
    for name, default, _ in goal_rows(state):
        group = goal_parent(state, name) or ""
        if name in goal_groups(state):
            title = group_title(state, name)
            rows.append(
                f'<tr class="goal-group" data-order-key="{esc(name)}" data-order-parent="">'
                f'<th colspan="4">{goal_drag_handle(title)}'
                f'<span class="goal-group-label">{esc(title)}</span></th></tr>'
            )
            continue
        goal = goal_settings(state, name, default)
        unit = goal["unit"]
        target = goal["target"]
        value = "" if target is None else target
        row_class = ' class="goal-child"' if group else ""
        title = goal.get("title", name)
        category, _ = presets.get(title, ("other", 60))
        base_color = CATEGORY_COLORS[category]
        custom_color = goal.get("color", "")
        color = custom_color if HEX_COLOR.fullmatch(custom_color) else base_color
        unit_label = "Time" if unit == "time" else "Count"
        suffix = "min" if unit == "time" else "times"
        maximum = 10080 if unit == "time" else 1000
        rows.append(
            f'<tr{row_class} data-order-key="{esc(name)}" data-order-parent="{esc(group)}">'
            f'<th scope="row">{goal_drag_handle(title)}<span class="goal-color-dot" aria-hidden="true" '
            f'style="--goal-dot: {color}" title="{color}"></span>{esc(title)}</th><td>{unit_label}</td>'
            f'<td><div class="inline-goal-target"><input type="number" min="0" max="{maximum}" '
            f'data-inline-goal="{esc(name)}" data-saved="{value}" value="{value}" placeholder="–" '
            f'aria-label="{esc(title)} weekly target in {suffix}"><span>{suffix}</span></div></td><td>'
            f'<div class="goal-actions"><button type="button" class="quiet goal-edit" '
            f'data-key="{esc(name)}" data-title="{esc(title)}" data-group="{esc(group)}" '
            f'data-unit="{unit}" data-target="{value}" data-base-color="{base_color}" '
            f'data-start-date="{goal["start_date"]}" '
            f'data-color="{esc(custom_color)}">Edit</button>'
            f'<button class="quiet" name="goal_operation" value="archive:{esc(name)}" '
            f'aria-label="Archive goal: {esc(title)}">Archive</button>'
            f'<button class="quiet" name="goal_operation" value="remove:{esc(name)}" '
            f'aria-label="Remove goal: {esc(title)}">Remove</button></div></td></tr>'
        )
    message = f'<p class="warning" role="alert">{esc(error)}</p>' if error else ""
    group_names = sorted(goal_groups(state), key=lambda name: group_title(state, name).casefold())
    groups = "".join(f'<option value="{esc(group)}">{esc(group_title(state, group))}</option>'
                     for group in group_names)
    group_tools = []
    for name in group_names:
        title = group_title(state, name)
        group_tools.append(
            f'<li><span class="goal-group-label">{esc(title)}</span><div class="goal-actions">'
            f'<button type="button" class="quiet group-edit" data-key="{esc(name)}" '
            f'data-title="{esc(title)}">Rename group</button>'
            f'<button class="quiet" name="goal_operation" value="delete_group:{esc(name)}" '
            f'aria-label="Delete group: {esc(title)}">Delete group</button></div></li>'
        )
    manage_groups = ""
    if group_tools:
        manage_form = form(day, "edit_goals", f'<ul>{"".join(group_tools)}</ul>').replace(
            'method="post"', 'method="post" action="/#edit-goals"', 1)
        manage_groups = f'<div class="manage-groups"><h2>Manage groups</h2>{manage_form}</div>'
    archived = set(state.get("archived_goals", []))
    archive_rows = []
    for name, default, _ in goal_rows(state, include_archived=True):
        if name not in archived:
            continue
        goal = goal_settings(state, name, default)
        title = goal.get("title", name)
        archive_rows.append(f'<li><span>{esc(title)}</span><button class="quiet" '
                            f'name="goal_operation" value="restore:{esc(name)}" '
                            f'aria-label="Restore goal: {esc(title)}">Restore</button></li>')
    archive = ""
    if archive_rows:
        archive_form = form(day, "edit_goals", f'<ul>{"".join(archive_rows)}</ul>').replace(
            'method="post"', 'method="post" action="/#edit-goals"', 1)
        archive = (f'<details class="archived-goals"><summary>Archived goals ({len(archive_rows)})</summary>'
                   f'{archive_form}</details>')
    contents = f"""<div class="goals-table"><table>
<thead><tr><th scope="col">Activity</th><th scope="col">Unit</th><th scope="col">Weekly target</th><th scope="col">Actions</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>"""
    add_fields = f"""<input type="hidden" name="goal_operation" value="add">
<div class="actions" data-goal-row>
{input_field("Activity", "new_goal_name", extra="required maxlength=80")}
<label>Group<select name="new_goal_group"><option value="">No group</option>{groups}</select></label>
<label>Unit<select name="new_goal_unit" data-goal-unit><option value="time">Time (min)</option>
<option value="count">Count (times)</option></select></label>
{input_field("Weekly target", "new_goal_target", kind="number", extra="min=0 max=10080 data-goal-target")}
<button>Add goal</button>
</div><details class="new-goal-color"><summary>Activity color</summary>{color_fields()}</details>"""
    dialog_fields = f"""<input type="hidden" name="goal_operation" value="edit">
<input type="hidden" name="edit_goal_key">
<input type="hidden" name="color_changed">
    <div class="goal-editor-fields">
{input_field("Activity", "edit_goal_title", extra="required maxlength=80")}
    <div class="goal-editor-pair">
<label>Group<select name="edit_goal_group"><option value="">No group</option>{groups}</select></label>
<label>Unit<select name="edit_goal_unit" data-goal-unit><option value="time">Time (min)</option>
<option value="count">Count (times)</option></select></label>
    </div><div class="goal-editor-pair">
    {input_field("Weekly target", "edit_goal_target", kind="number", extra="min=0 max=10080 data-goal-target")}
    {input_field("Start date", "edit_goal_start_date", kind="date", extra="required")}
    </div>
    <details class="goal-editor-color"><summary>Activity color</summary>{color_fields()}</details>
    <div class="actions"><button>Save goal</button><button type="button" class="quiet" id="goal-editor-cancel">Cancel</button></div>
    </div>"""
    dialog = form(day, "edit_goals", dialog_fields).replace(
        'method="post"', 'method="post" action="/#edit-goals" data-goal-row', 1)
    group_fields = f"""<input type="hidden" name="goal_operation" value="add_group">
{input_field("Group name", "new_group_name", extra="required maxlength=80")}
<button>Add group</button>"""
    group_form = form(day, "edit_goals", group_fields).replace(
        'method="post"', 'method="post" action="/#edit-goals"', 1)
    rename_fields = f"""<input type="hidden" name="goal_operation" value="rename_group">
<input type="hidden" name="group_key">
{input_field("Group name", "group_title", extra="required maxlength=80")}
<div class="actions"><button>Save name</button><button type="button" class="quiet" id="group-editor-cancel">Cancel</button></div>"""
    rename_form = form(day, "edit_goals", rename_fields).replace(
        'method="post"', 'method="post" action="/#edit-goals"', 1)
    add_form = form(day, "edit_goals", add_fields).replace('method="post"', 'method="post" action="/#edit-goals"', 1)
    activity_colors = state.get("activity_colors", {})
    options = "".join(
        f'<option value="{esc(name)}" data-color="{esc(activity_colors.get(" ".join(name.split()).casefold(), color))}" '
        f'data-default="{CATEGORY_COLORS[category]}">{esc(name)}</option>'
        for name, (category, color) in sorted(standalone_activities(state).items())
    )
    other_colors = ""
    if options:
        color_form = form(day, "edit_goals", f'<input type="hidden" name="goal_operation" value="activity_color">'
                          f'<label>Activity<select name="color_activity">{options}</select></label>'
                          f'{color_fields()}<button>Save color</button>').replace(
                              'method="post"', 'method="post" action="/#edit-goals" id="activity-colors"', 1)
        other_colors = f'<details><summary>Other activity colors</summary>{color_form}</details>'
    editor = form(day, "edit_goals", contents).replace('method="post"', 'method="post" action="/#edit-goals"', 1)
    return f"""<section id="edit-goals-panel" hidden aria-labelledby="edit-goals-heading">
<h1 id="edit-goals-heading">Edit goals</h1>
<small>Drag the handles to reorder groups and goals.</small>
<div id="goal-save-feedback" role="status">{message}</div>{editor}
<details class="new-goal" open><summary>Add goal</summary>{add_form}</details>
<details class="new-group" open><summary>Add group</summary>{group_form}</details>
{manage_groups}
{other_colors}
{archive}
<dialog id="goal-editor" aria-labelledby="goal-editor-title">
<h2 id="goal-editor-title">Edit goal</h2>{dialog}</dialog>
<dialog id="group-editor" aria-labelledby="group-editor-title">
<h2 id="group-editor-title">Rename group</h2>{rename_form}</dialog></section>"""


def render(state, day, error=""):
    monday = start_of_week(day)
    sunday = monday + timedelta(days=6)
    project_week(state, day)
    template_state = template_view(state, day)
    template_table = week_overview(template_state, monday, day, template=True)
    template_backlog = template_backlog_markup(state, monday)
    week_table = week_overview(state, monday, day)
    schedule_backlog = template_backlog_markup(state, monday, template=False)
    category_styles = "\n".join(f".category-{key} {{ --category: {color}; }}"
                                for key, color in CATEGORY_COLORS.items())
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Personal Time Planner</title><style>
* {{ box-sizing: border-box; }}
:root {{
    --navy: #142542;
    --ink: #172a46;
    --muted: #4e5d73;
    --blue: #2054b4;
    --border: #dce3ed;
    --surface: #f5f7fc;
}}
body {{ margin: 0; background: var(--surface); color: var(--ink); font: 16px/1.5 system-ui, sans-serif; }}
header {{ background: var(--navy); color: white; }}
header div {{ max-width: 1100px; margin: auto; padding: 16px 24px; }}
header a {{ color: inherit; font-size: 16px; font-weight: 700; text-decoration: none; }}
main {{ max-width: 1100px; margin: auto; padding: 28px 24px 60px; }}
h1 {{ margin: 0 0 14px; font-size: clamp(29px, 5vw, 43px); line-height: 1.15; letter-spacing: -.03em; }}
h2 {{ font-size: 20px; margin: 0 0 12px; }}
p {{ margin: 6px 0; }}
.actions, form {{ display: flex; gap: 10px; align-items: end; flex-wrap: wrap; }}
section {{ background: white; border: 1px solid var(--border); border-radius: 12px; padding: 22px; }}
small, label {{ display: block; color: var(--muted); font-size: 13px; }}
.planner-tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 20px; border-bottom: 1px solid var(--border); }}
.planner-tabs a {{ padding: 9px 13px; font-weight: 600; text-decoration: none; }}
.planner-tabs a[aria-current] {{ color: var(--ink); border-bottom: 3px solid var(--blue); }}
.budget-card {{ background: white; border: 1px solid var(--border); border-radius: 12px;
    margin: 0 0 18px; padding: clamp(14px, 3vw, 24px); }}
.budget-day-nav {{ position: sticky; top: 0; z-index: 10; background: white; padding: 8px 0;
    display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: clamp(3px, 1vw, 8px); }}
.budget-day-nav button {{ padding: 8px 0; font-size: clamp(11px, 3vw, 14px);
    color: var(--blue); background: var(--surface); border-color: var(--border); }}
.budget-day-nav button:hover, .budget-day-nav button[aria-current] {{ background: var(--blue); color: white; }}
.budget-days > li {{ scroll-margin-top: 64px; }}
.budget-days {{ list-style: none; margin: 0; padding: 0; }}
.budget-days li {{ display: grid; grid-template-columns: minmax(96px, 8.5rem) minmax(0, 1fr) minmax(60px, auto);
    align-items: center; gap: clamp(7px, 2vw, 16px); margin: 12px 0; }}
.budget-days label {{ display: block; font-weight: 600; }}
.budget-routine {{ display: grid; gap: 2px; margin-top: 4px; }}
.budget-days .budget-routine label {{ display: flex; align-items: center; gap: 5px;
    font-size: 13px; font-weight: 500; cursor: pointer; }}
.budget-routine input {{ margin: 0; accent-color: var(--blue); }}
.budget-routine.is-custom input:checked {{ appearance: none; width: 13px; height: 13px;
    padding: 0; border: 1px solid #767676; border-radius: 50%; background: white; }}
.budget-days [data-use-default][hidden] {{ display: none; }}
.budget-defaults > summary {{ font-size: 19px; font-weight: 700; cursor: pointer; }}
.budget-template {{ border-top: 1px solid var(--border); margin-top: 12px; padding-top: 10px; }}
.budget-template > summary {{ cursor: pointer; font-weight: 650; }}
.budget-template-available {{ margin-inline-start: 12px; color: #176649; font-size: 13px; white-space: nowrap; }}
.budget-template .budget-day-work {{ padding: 10px 0; }}
.budget-day-work {{ display: grid; gap: 4px; }}
.budget-clock-labels {{ display: flex; justify-content: space-between; flex-wrap: wrap; gap: 2px 10px; }}
.budget-clock-range {{ --clock-color: var(--blue); position: relative; height: 28px; }}
.budget-sleep-range {{ --clock-color: #7760a9; }}
.budget-clock-range.wraps::before {{ background: linear-gradient(to right,
    var(--clock-color) var(--work-end), #dce3ed var(--work-end) var(--work-start),
    var(--clock-color) var(--work-start)); }}
.budget-commitment-range {{ --clock-color: var(--segment); }}
.budget-commitment-timeline {{ margin-top: 6px; font-size: 13px; }}
.budget-clock-range::before {{ content: ""; position: absolute; left: 10px; right: 10px;
    top: 11px; height: 6px; border-radius: 6px;
    background: linear-gradient(to right, #dce3ed var(--work-start, 0%),
        var(--clock-color) var(--work-start, 0%) var(--work-end, 0%), #dce3ed var(--work-end, 0%)); }}
.budget-clock-range input {{ appearance: none; position: absolute; inset: 0; width: 100%; height: 100%;
    margin: 0; padding: 0; border: 0; background: transparent; pointer-events: none; }}
.budget-clock-range input:focus-visible,
.budget-clock-range.at-end :is([data-work-start], [data-sleep-start], [data-commitment-start]) {{ z-index: 1; }}
.budget-clock-range input::-webkit-slider-runnable-track {{ background: transparent; }}
.budget-clock-range input::-moz-range-track {{ background: transparent; }}
.budget-clock-range input::-webkit-slider-thumb {{ appearance: none; border: 2px solid white;
    width: 20px; height: 20px; border-radius: 50%; background: var(--clock-color);
    box-shadow: 0 0 0 1px var(--clock-color); pointer-events: auto; cursor: grab; }}
.budget-clock-range input::-moz-range-thumb {{ box-sizing: border-box; border: 2px solid white;
    width: 20px; height: 20px; border-radius: 50%; background: var(--clock-color);
    box-shadow: 0 0 0 1px var(--clock-color); pointer-events: auto; cursor: grab; }}
.budget-day-work label {{ font-size: 13px; }}
.budget-day-work output {{ color: var(--blue); margin-left: 4px; }}
.budget-shared-slider {{ display: grid; gap: 5px; }}
.budget-slot-button {{ justify-self: start; font-size: 13px; padding: 4px 8px; }}
.budget-commitment-heading, .budget-slot-heading {{ display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }}
.budget-slot-heading button, .budget-commitment-heading .budget-add-slot {{ margin-left: auto; }}
.budget-slot-heading [data-remove-slot] {{ background: white; color: var(--blue); border: 1px solid var(--border); }}
.budget-slot-heading [data-remove-slot]:hover {{ background: var(--surface); border-color: var(--blue); }}
.budget-commitment-heading .budget-add-slot {{ display: inline-grid; place-items: center;
    width: 30px; height: 30px; padding: 0; border: 1px solid var(--border); border-radius: 6px;
    background: white; color: var(--blue); font-size: 20px; line-height: 1; }}
.budget-commitment-heading .budget-add-slot:hover {{ background: var(--surface); border-color: var(--blue); }}
[data-slot-group]:empty {{ display: none; }}
.budget-days li {{ padding-bottom: 12px; border-bottom: 1px solid var(--border); }}
.budget-available {{ display: grid; gap: 2px; text-align: right; color: #176649; }}
.budget-available span {{ font-size: 13px; }}
.budget-available output {{ font-weight: 650; font-variant-numeric: tabular-nums; }}
.budget-legend {{ display: flex; flex-wrap: wrap; gap: 5px 15px; padding: 0; list-style: none; }}
.budget-legend li {{ display: inline-flex; align-items: center; gap: 6px; font-size: 13px; }}
.budget-legend li::before {{ content: ""; width: 10px; height: 10px; border-radius: 3px; background: var(--segment); }}
.budget-breakdown {{ display: flex; align-items: center; min-height: 34px; padding-block: 8px; }}
.budget-breakdown span:first-child {{ border-radius: 5px 0 0 5px; }}
.budget-breakdown span:last-child {{ border-radius: 0 5px 5px 0; }}
.budget-hover-tooltip {{ position: fixed; z-index: 10; pointer-events: none; max-width: min(320px, 90vw);
    padding: 8px 12px; border-radius: 7px; background: var(--navy); color: white;
    box-shadow: 0 4px 14px #14254240; font-size: 14px; line-height: 1.4; }}
.budget-hover-tooltip strong {{ display: block; }}
.budget-breakdown span {{ flex: 0 0 auto; height: 18px; background: var(--segment); }}
.budget-breakdown [data-budget-color="6"] {{ background: repeating-linear-gradient(
    135deg, #a12b39 0 4px, #f7cbd0 4px 8px); }}
.budget-overbooked {{ color: #a12b39; }}
[data-budget-color="0"] {{ --segment: #7772a9; }}
[data-budget-color="1"] {{ --segment: #2054b4; }}
[data-budget-color="2"] {{ --segment: #eb762d; }}
[data-budget-color="3"] {{ --segment: #a6c65b; }}
[data-budget-color="4"] {{ --segment: #24abe3; }}
[data-budget-color="5"] {{ --segment: #27816b; }}
[data-budget-color="6"] {{ --segment: #a12b39; }}
.budget-totals {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }}
.budget-totals dt {{ color: var(--muted); font-size: 14px; }}
.budget-totals dd {{ margin: 4px 0 0; font-size: clamp(19px, 3.5vw, 29px); font-weight: 700; }}
.budget-balance {{ grid-column: 1 / -1; display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }}
#budget-balance[data-balance="positive"] {{ color: #176649; }}
#budget-balance[data-balance="negative"] {{ color: #a12b39; }}
.weekly-target-editor {{ margin-top: 12px; }}
.weekly-target-editor summary {{ cursor: pointer; color: var(--blue); font-weight: 650; }}
.weekly-target-editor form {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: end; margin-top: 8px; }}
.goals-table {{ margin-top: 14px; overflow-x: auto; }}
.goals-table table {{ width: 100%; min-width: 620px; border-collapse: separate; border-spacing: 0; }}
.goals-table th, .goals-table td {{ padding: 9px 12px; border-bottom: 1px solid var(--border); text-align: right; }}
.goals-table th:first-child {{ text-align: left; }}
.goals-table thead, .goals-table tfoot {{ background: var(--surface); font-weight: 700; }}
#edit-goals-panel form {{ display: block; }}
#edit-goals-panel form > button {{ margin-top: 14px; }}
#edit-goals-panel .goals-table table {{ min-width: 550px; }}
#edit-goals-panel :is(.new-goal, .new-group) {{ margin-top: 20px; }}
#edit-goals-panel .new-group form {{ display: flex; }}
#edit-goals-panel .new-goal .actions {{ margin-top: 10px; }}
.inline-goal-target {{ display: flex; align-items: center; gap: 6px; }}
.inline-goal-target input {{ width: 78px; }}
.inline-goal-target span {{ color: var(--muted); font-size: 13px; }}
.goal-actions {{ display: flex; flex-wrap: wrap; gap: 5px; }}
.goal-actions button {{ font-size: 13px; }}
.goal-drag-handle {{ padding: 0 3px; margin-inline-end: 6px; border: 0; line-height: 1;
    background: transparent; color: var(--muted); cursor: grab; }}
.goal-drag-handle:hover {{ color: var(--blue); background: transparent; }}
.goal-drag-handle:active {{ cursor: grabbing; }}
#edit-goals-panel tr.goal-drop-before > * {{ box-shadow: inset 0 2px var(--blue); }}
#edit-goals-panel tr.goal-drop-after > * {{ box-shadow: inset 0 -2px var(--blue); }}
.manage-groups {{ margin: 18px 0; }}
.manage-groups h2 {{ font-size: 16px; }}
.manage-groups ul {{ list-style: none; margin: 0; padding: 0; }}
.manage-groups li {{ display: flex; flex-wrap: wrap; justify-content: space-between;
    align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--border); }}
.archived-goals li {{ display: flex; align-items: center; gap: 12px; margin: 8px 0; }}
.archived-goals ul {{ padding-inline-start: 0; }}
#edit-goals-panel .goals-table :is(th, td) {{ text-align: left; }}
#edit-goals-panel .goals-table :is(input, select) {{ margin: 0; }}
#edit-goals-panel .goals-table input[type=text] {{ width: min(100%, 230px); }}
#weekly-goals-panel .goals-table thead,
#weekly-goals-panel .goals-table tfoot {{ background: transparent; }}
#weekly-goals-panel .goals-table thead th {{ color: var(--muted); font-size: 13px; }}
#weekly-goals-panel .goals-table td {{ font-variant-numeric: tabular-nums; }}
#weekly-goals-panel .goals-table tfoot > tr > * {{ border-bottom: 0; padding-top: 15px; }}
.goals-table .goal-group th:first-child {{ border-bottom: 0; padding-block: 14px 6px; }}
.goals-table :is(.goal-group, .goal-child):not(:has(+ .goal-child)) > :is(th, td) {{
    border-bottom: 2px solid var(--blue);
}}
.goal-color-dot {{ display: inline-block; width: 11px; height: 11px; margin-inline-end: 8px;
    vertical-align: baseline; border-radius: 50%; border: 1px solid #172a4633; background: var(--goal-dot); }}
.goal-group-label {{ color: #294d8b; font-size: 13px; font-weight: 650; }}
.goals-table tbody th[scope="row"] {{ font-weight: 600; }}
.goal-progress {{ color: #176649; font-weight: 700; }}
.goal-progress.pending {{ color: #626c7c; }}
.analytics-legend {{ display: flex; flex-wrap: wrap; gap: 12px 22px; margin: 18px 0 11px; }}
.analytics-legend span {{ display: inline-flex; align-items: center; gap: 7px; font-size: 14px; font-weight: 600; }}
.analytics-legend span::before {{ content: ""; width: 20px; border-top: 3px solid currentColor; }}
.analytics-hours, .analytics-plan, .analytics-time-target {{ color: var(--blue); }}
.analytics-actual, .analytics-count-target {{ color: #176649; }}
.analytics-legend .analytics-plan::before, .analytics-count-target::before, .analytics-time-target::before {{
    border-top-style: dashed; }}
.analytics-chart-scroll {{ position: relative; overflow-x: auto; }}
.analytics-tooltip {{ position: absolute; z-index: 1; pointer-events: none; padding: 8px 11px;
    border: 1px solid var(--border); border-radius: 7px; background: white; color: var(--ink);
    box-shadow: 0 4px 14px #14254222; font-size: 13px; white-space: nowrap; }}
.analytics-tooltip span {{ display: block; color: var(--muted); }}
.analytics-figure {{ margin: 0; }}
[data-analytics-chart] {{ display: block; width: 100%; min-width: 510px; height: 330px; }}
.analytics-trends {{ margin-top: 22px; }}
.analytics-task-chart {{ border-top: 1px solid var(--border); margin-top: 0; }}
.analytics-task-chart > summary {{ padding: 10px 5px; }}
.analytics-task-chart .analytics-figure {{ padding-bottom: 10px; }}
.analytics-task-chart [data-analytics-chart] {{ height: 240px; }}
.analytics-overview {{ margin-top: 22px; }}
.analytics-detail-controls {{ display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }}
:is(.analytics-weeks, #analytics-task-charts) + .analytics-detail-controls {{ margin-top: 12px; }}
.analytics-detail-controls button:disabled {{ opacity: .5; cursor: default; }}
.analytics-weeks, .analytics-activities {{ list-style: none; margin: 0; padding: 0; }}
.analytics-week {{ margin: 0; border-top: 1px solid var(--border); }}
#schedule-stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(155px, 100%), 1fr));
    gap: 12px; margin: 12px 0; padding: 12px 5px; border-block: 1px solid #dce3ed; }}
#schedule-stats dt {{ color: var(--muted); font-size: 13px; font-weight: 700; }}
#schedule-stats dd {{ margin: 5px 0 0; color: var(--blue); font-weight: 600; font-variant-numeric: tabular-nums; }}
#schedule-stats strong {{ color: var(--ink); }}
.analytics-overview-head, .analytics-week > summary {{
    display: grid; grid-template-columns: minmax(130px, 1fr) repeat(2, minmax(95px, .7fr)) repeat(2, minmax(68px, .45fr)) minmax(82px, .5fr);
    gap: 8px; align-items: center; padding: 10px 5px; list-style: none; }}
.analytics-overview-head {{ color: var(--muted); font-size: 13px; font-weight: 700; }}
.analytics-overview-head > :not(:first-child), .analytics-week > summary > :not(:first-child) {{ text-align: right; }}
.analytics-week > summary::-webkit-details-marker {{ display: none; }}
.analytics-week-name::before {{ content: "▸"; display: inline-block; margin-inline-end: 7px; }}
.analytics-week[open] .analytics-week-name::before {{ transform: rotate(90deg); }}
.analytics-progress {{ display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;
    color: var(--ink); font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; }}
.analytics-progress progress {{ appearance: none; -webkit-appearance: none; width: clamp(35px, 6vw, 72px);
    height: 6px; border: 0; border-radius: 5px; background: #dce3ed; }}
.analytics-progress progress::-webkit-progress-bar {{ background: #dce3ed; border-radius: 5px; }}
.analytics-progress progress::-webkit-progress-value {{ background: #25816e; border-radius: 5px; }}
.analytics-progress progress::-moz-progress-bar {{ background: #25816e; border-radius: 5px; }}
.analytics-no-progress {{ color: var(--muted); }}
.analytics-week > summary > .analytics-progress {{ justify-self: end; }}
.analytics-available {{ color: #176649; font-weight: 650; }}
@media (max-width: 680px) {{
    .analytics-overview-head {{ display: none; }}
    .analytics-week > summary {{ grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; font-size: 13px; }}
    .analytics-week > summary > :not(:first-child) {{ text-align: left; }}
    .analytics-week-name {{ grid-column: 1 / -1; }}
    .analytics-week > summary > :is(:nth-child(2), :nth-child(3), [data-label])::before {{
        display: block; content: attr(data-label); color: var(--muted); font-size: 12px; }}
    .analytics-week > summary > :nth-child(2)::before {{ content: "Planned"; }}
    .analytics-week > summary > :nth-child(3)::before {{ content: "Completed"; }}
    .analytics-week > summary > .analytics-progress {{ justify-self: start; }}
}}
.analytics-week > summary strong {{ color: var(--ink); font-variant-numeric: tabular-nums; }}
.analytics-activities, .analytics-empty {{ margin: 0 0 12px; padding: 4px 10px; border-radius: 6px; background: var(--surface); }}
.analytics-activities {{ overflow-x: auto; }}
.analytics-activities table {{ width: 100%; min-width: 440px; border-collapse: collapse; }}
.analytics-activities :is(th, td) {{ padding: 7px 8px; text-align: left; border-bottom: 1px solid var(--border); }}
.analytics-activities thead {{ color: var(--muted); font-size: 13px; }}
.week {{ margin-bottom: 24px; }}
.week-heading {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px; }}
.week-heading nav {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }}
.week-nav-button {{ display: inline-flex; align-items: center; justify-content: center;
    min-height: 36px; padding: 6px 12px; border: 1px solid #b9c8df; border-radius: 6px;
    background: white; color: var(--blue); font-weight: 600; text-decoration: none; }}
.week-nav-button:hover {{ background: #eaf1ff; }}
.week-nav-arrow {{ width: 38px; padding: 0; font-size: 22px; line-height: 1; }}
.week-date-picker {{ display: flex; align-items: center; gap: 6px; margin: 0; }}
.week-date-picker label {{ display: flex; align-items: center; gap: 6px; margin: 0; white-space: nowrap; }}
.week-date-picker input {{ width: 150px; margin: 0; padding: 6px; }}
.week-date-picker button {{ padding: 6px 10px; white-space: nowrap; }}
.week-grid {{ overflow-x: auto; margin-top: 12px; }}
.week-export-actions {{ display: flex; justify-content: flex-end; margin-top: 12px; }}
.week-grid table {{ border-collapse: collapse; table-layout: fixed; width: 100%; min-width: 790px; }}
.week-grid th, .week-grid td {{ border: 1px solid var(--border); padding: 8px; text-align: left; vertical-align: top; }}
.week-grid th {{ background: var(--surface); font-size: 13px; }}
.week-grid th:first-child {{ width: 102px; }}
.week-grid th a {{ display: block; color: var(--ink); }}
.day-available {{ display: block; margin-top: 4px; color: #176649; font-size: 11px; font-weight: 500; }}
.day-available span {{ display: block; font-size: 13px; font-weight: 650; }}
.week-grid th a small {{ color: inherit; }}
.week-grid th a.past {{ color: #626c7c; }}
.week-grid th:has(a.today) {{ background: #e6efff; }}
.week-grid th a.today {{ color: var(--blue); font-weight: 700; }}
.week-grid td:has(.week-add) {{ position: relative; padding-top: 30px; }}
.week-add {{ position: absolute; inset: 3px 5px auto auto; padding: 0; width: 24px; height: 24px;
    line-height: 1; font-size: 18px; opacity: 0; pointer-events: none; }}
.week-grid td:hover .week-add, .week-grid td:focus-within .week-add {{
    opacity: 1; pointer-events: auto; }}
.week-time {{ display: block; padding: 0; border: 0; background: transparent; color: var(--blue);
    font-size: 12px; text-align: left; text-decoration: underline; }}
.week-time:hover {{ background: transparent; color: var(--ink); }}
:is(#week-editor, #goal-editor, #group-editor) {{ width: min(440px, calc(100% - 32px)); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px; color: var(--ink); }}
:is(#week-editor, #goal-editor, #group-editor)::backdrop {{ background: rgb(20 37 66 / 40%); }}
:is(#week-editor, #goal-editor, #group-editor) form {{ display: block; }}
:is(#week-editor, #goal-editor, #group-editor) label {{ margin-bottom: 10px; }}
:is(#week-editor, #goal-editor, #group-editor) .actions {{ margin-top: 16px; }}
.week-grid td > span {{ color: var(--muted); }}
.week-grid ul {{ list-style: none; padding: 0; margin: 0; }}
.week-activity {{ --card-accent: var(--activity-color, var(--category));
    border-inline-start: 5px solid var(--card-accent); border-radius: 4px;
    position: relative; min-height: 58px; padding: 4px 32px 4px 6px; margin-bottom: 5px;
    background: var(--surface); background: color-mix(in srgb, var(--card-accent) 38%, white); font-size: 13px; }}
.template-backlog {{ margin-top: 14px; padding: 12px; border: 1px dashed #9aaac1;
    border-radius: 8px; background: white; }}
.template-backlog h2 {{ margin: 0; font-size: 16px; }}
.template-backlog h3 {{ margin: 10px 0 5px; font-size: 14px; }}
.template-backlog-message, .template-backlog-empty {{ margin: 3px 0 8px; color: var(--muted); font-size: 13px; }}
.template-backlog-list {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 8px; list-style: none; padding: 0; margin: 0; }}
.template-backlog-list .week-activity {{ margin: 0; }}
.backlog-detail, .backlog-duration {{ display: block; margin-top: 3px; color: var(--muted); font-size: 11px; }}
.goal-task-card {{ padding: 5px 8px 31px; }}
.goal-card-actions {{ position: absolute; inset: auto 4px 4px auto; display: flex; align-items: center;
    gap: 4px; opacity: 0; pointer-events: none; }}
.goal-split, .goal-merge, .goal-split-confirm, .goal-split-cancel {{
    min-height: 23px; padding: 1px 7px; font-size: 11px; white-space: nowrap; }}
.goal-split-form {{ display: flex; align-items: center; gap: 4px; }}
.goal-split-form[hidden] {{ display: none; }}
.goal-split-form label {{ display: flex; align-items: center; gap: 3px; margin: 0;
    color: var(--muted); font-size: 11px; }}
.goal-split-count {{ width: 48px; margin: 0; padding: 2px 3px; }}
.goal-task-card:hover .goal-card-actions, .goal-task-card:focus-within .goal-card-actions {{
    opacity: 1; pointer-events: auto; }}
@media (hover: none) {{ .goal-card-actions {{ opacity: 1; pointer-events: auto; }} }}
.template-overage {{ margin: 8px 0 0; color: var(--muted); font-size: 11px; }}
.overflow-origin {{ display: block; margin-bottom: 3px; color: var(--muted); font-size: 11px; }}
#edit-goals-panel .color-choice {{ display: flex; align-items: center; gap: 8px; }}
#edit-goals-panel .color-choice input {{ margin: 0; }}
#edit-goals-panel input[type=color] {{ width: 48px; height: 32px; padding: 3px; margin: 0; }}
#goal-editor .goal-editor-pair {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
#goal-editor .goal-editor-pair label {{ min-width: 0; margin-bottom: 8px; }}
#goal-editor .goal-editor-pair :is(input, select) {{ width: 100%; margin: 0; }}
#goal-editor .activity-palette {{ margin: 6px 0; }}
#goal-editor .goal-editor-color > summary {{ color: var(--blue); cursor: pointer; font-size: 13px; font-weight: 600; }}
.activity-palette {{ border: 1px solid var(--border); border-radius: 8px; margin: 12px 0; padding: 10px; min-width: 0; max-width: 400px; }}
.activity-palette legend {{ padding: 0 5px; font-size: 14px; font-weight: 650; }}
.color-swatches {{ display: grid; grid-template-columns: repeat(11, minmax(0, 1fr)); gap: 4px;
    max-width: 330px; margin: 8px 0; }}
.color-swatch {{ width: 100%; max-width: 26px; aspect-ratio: 1; padding: 0; border-radius: 7px;
    background: var(--swatch); border: 1px solid #172a4633; }}
.color-swatch:hover {{ background: var(--swatch); border-color: var(--ink); }}
.color-swatch[aria-pressed="true"] {{ outline: 2px solid var(--ink); outline-offset: 2px; }}
.color-swatch:focus-visible {{ outline-offset: 3px; }}
.color-sample {{ display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }}
.color-sample output {{ font: 13px ui-monospace, monospace; }}
.week-delete, .week-check {{ position: absolute; inset: 3px 3px auto auto; width: 25px; height: 25px;
    display: grid; place-items: center; padding: 0; opacity: 0; pointer-events: none;
    background: #fff; border-color: #dbabb0; color: #982b3e; font-size: 20px; line-height: 1; }}
.week-check {{ top: 29px; color: #176649; border-color: #a9cbbd; font-size: 16px; }}
.week-check:hover {{ background: #e1f4e9; }}
.week-check[aria-pressed="true"] {{ color: white; background: #176649; opacity: 1; pointer-events: auto; }}
.week-activity:hover :is(.week-delete, .week-check), .week-activity:focus-within :is(.week-delete, .week-check) {{
    opacity: 1; pointer-events: auto; }}
.week-delete:hover {{ background: #fbe5e8; }}
@media (hover: none) {{ .week-delete, .week-check, .week-add {{ opacity: 1; pointer-events: auto; }} }}
.week-activity[draggable] {{ cursor: grab; }}
.week-grid td.drop-target {{ background: #eaf1ff; outline: 2px solid var(--blue); outline-offset: -2px; }}
.week-activity:is(.drop-before, .drop-after)::after {{
    content: ""; position: absolute; inset-inline: 0; height: 3px;
    background: var(--blue); pointer-events: none;
}}
.week-activity.drop-before::after {{ top: -3px; }}
.week-activity.drop-after::after {{ bottom: -3px; }}
.week-status {{ font-weight: 600; }}
{category_styles}
#weekly {{ scroll-margin-top: 16px; }}
input, select, button {{ font: inherit; border: 1px solid #acb9cd; border-radius: 6px; padding: 7px 10px; }}
input, select {{ display: block; max-width: 100%; margin-top: 3px; color: var(--ink); background: white; }}
input[type=number] {{ width: 112px; }}
button {{ background: var(--blue); border-color: var(--blue); color: white; cursor: pointer; font-weight: 600; }}
button:hover {{ background: #19458f; }}
.quiet {{ background: white; color: var(--blue); border-color: #b9c8df; }}
.quiet:hover {{ background: #eaf1ff; }}
a, summary {{ color: var(--blue); }}
:focus-visible {{ outline: 3px solid #648af1; outline-offset: 3px; }}
details {{ margin-top: 13px; }}
summary {{ cursor: pointer; font-weight: 600; }}
form {{ margin: 8px 0; }}
.actions form {{ margin: 0; }}
.warning {{ background: #fff2d7; color: #704600; padding: 10px 14px; border-radius: 6px; margin-bottom: 12px; }}
@media (max-width: 740px) {{
    main, header div {{ padding-inline: 16px; }}
    section {{ padding: 16px; }}
}}
</style>
<header><div><a href="/">Personal Time Planner</a></div></header>
<main>
<nav class="planner-tabs" aria-label="Planner views">
<a id="schedule-tab" href="#schedule" aria-current="page">Schedule</a>
<a id="template-tab" href="#weekly-template">Weekly template</a>
<a id="goals-tab" href="#weekly-goals">Weekly goals</a>
<a id="time-budget-tab" href="#time-budget">Time budget</a>
<a id="analytics-tab" href="#analytics">Analytics</a>
<a id="edit-goals-tab" href="#edit-goals">Edit goals</a>
</nav>
<div id="schedule-panel">
<h1>Weekly plan</h1>
<section class="week" id="weekly" aria-label="Weekly plan">
<div class="week-heading"><h2>{monday:%b} {monday.day}–{sunday:%b} {sunday.day}, {sunday.year}</h2>
{week_navigation(day)}</div>
<dl id="schedule-stats" aria-label="Weekly overview"></dl>
<div id="week-feedback" role="status">{f'<p class="warning">{esc(error)}</p>' if error else ""}</div>
<small>Drag cards to reorder them or move them to another time slot. Hover over a time slot to add an activity.</small>
<div class="week-grid" id="schedule-grid" data-view-day="{day}" data-feedback="week-feedback" tabindex="0">{week_table}{schedule_backlog}</div>
<div class="week-export-actions"><button type="button" id="export-week-image">Export image</button></div>
</section>
</div>
<section id="template-panel" class="week" hidden aria-labelledby="template-heading">
<h1 id="template-heading">Weekly template</h1>
<p>Add or drag activities by weekday and time of day. Template changes apply from next week.</p>
<div id="template-feedback" role="status">{f'<p class="warning">{esc(error)}</p>' if error else ""}</div>
<div class="week-grid" id="template-grid" data-view-day="{day}" data-feedback="template-feedback"
 data-template="true" tabindex="0">{template_table}{template_backlog}</div>
</section>
{weekly_goals_panel(state, monday, day, error)}
{time_budget_panel(monday, day)}
{analytics_panel(state, monday, day)}
{edit_goals_panel(state, day, error)}
</main>
<dialog id="week-editor" aria-labelledby="week-editor-title">
<h2 id="week-editor-title"></h2>
<form autocomplete="off">
<div id="week-editor-new">
<label>Activity<select id="week-activity-choice" required>{activity_options(state)}</select></label>
<div id="week-custom-name" hidden>
{input_field("Activity name", "name", extra="maxlength=80")}
</div>
<input type="hidden" name="category" value="other">
</div>
{input_field("Planned minutes", "duration", 60, "number", "required min=1 max=1440")}
<p id="week-editor-error" role="alert"></p>
<div class="actions"><button>Save</button><button type="button" class="quiet" id="week-editor-cancel">Cancel</button></div>
</form></dialog>
{WEEK_DRAG_SCRIPT}</html>"""


WEEK_DRAG_SCRIPT = """<script>
const week = document.querySelector("#schedule-grid");
const grids = document.querySelectorAll(".week-grid");
let dragged = null;
let highlighted = null;
let saving = false;
const editor = document.querySelector("#week-editor");
const editorForm = editor.querySelector("form");
const editorError = editor.querySelector("#week-editor-error");
const activityChoice = editor.querySelector("#week-activity-choice");
const customName = editor.querySelector("#week-custom-name");
let editorContext;
let editorGrid;
const analyticsObservers = [];

function mountAnalyticsChart(canvas) {
    if (canvas.dataset.mounted) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    canvas.dataset.mounted = "true";
    const points = JSON.parse(canvas.dataset.series);
    const scrollArea = canvas.parentElement;
    const tooltip = scrollArea.querySelector(".analytics-tooltip");
    const overall = canvas.dataset.analyticsChart === "overall";
    const activityMetric = canvas.dataset.analyticsUnit === "count" ? "count" : "minutes";
    const series = overall ? [
        {key: "planned", metric: "count", color: "#176649", dash: [7, 4], radius: 3},
        {key: "completed", metric: "count", color: "#176649", dash: [], radius: 4.5},
        {key: "planned", metric: "minutes", color: "#2054b4", dash: [7, 4], radius: 3},
        {key: "completed", metric: "minutes", color: "#2054b4", dash: [], radius: 3}
    ] : [
        {key: "planned", metric: activityMetric, color: "#2054b4", dash: [7, 4], radius: 3},
        {key: "completed", metric: activityMetric, color: "#176649", dash: [], radius: 4.5}
    ];
    const field = line => line.key + "_" + line.metric;
    const constantPlans = new Set(series.filter(line => line.key === "planned")
        .filter(line => points[0][field(line)] !== null
            && points.every(point => point[field(line)] === points[0][field(line)]))
        .map(line => line.metric));
    const constantPlan = line => line.key === "planned" && constantPlans.has(line.metric);
    function pointLabel(value, unit) {
        if (unit === "count" || value === 0) return String(value);
        if (value < 60) return value + "m";
        const hours = Math.floor(value / 60);
        const minutes = value % 60;
        return hours + "h" + (minutes ? " " + minutes + "m" : "");
    }
    const tickSize = (values, unit) => {
        const maximum = Math.max(0, ...values.filter(value => value !== null));
        return unit === "minutes" ? Math.max(15, Math.ceil(maximum / 60) * 15)
            : Math.max(1, Math.ceil(maximum / 4));
    };
    const margin = 50;
    let active = points.length - 1;

    function draw() {
        const {width, height} = canvas.getBoundingClientRect();
        if (!width || !height) return;
        const scale = window.devicePixelRatio || 1;
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        ctx.setTransform(scale, 0, 0, scale, 0, 0);
        ctx.font = "12px system-ui, sans-serif";
        ctx.textBaseline = "middle";
        const top = 32;
        const bottom = height - 36;
        const right = width - margin;
        const stepX = (right - margin) / (points.length - 1);
        const x = index => margin + index * stepX;
        const sharedStep = overall ? null
            : tickSize(points.flatMap(point => series.map(line => point[field(line)])), activityMetric);
        const steps = overall ? {
            count: tickSize(points.flatMap(point => [point.planned_count, point.completed_count]), "count"),
            minutes: tickSize(points.flatMap(point => [point.planned_minutes, point.completed_minutes]), "minutes")
        } : null;
        const stepFor = line => overall ? steps[line.metric] : sharedStep;
        const y = (value, step) => bottom - value * (bottom - top) / (4 * step);
        const minutesColor = overall ? series.find(line => line.metric === "minutes").color : "#2054b4";

        ctx.fillStyle = overall ? series[0].color : "#46566d";
        ctx.textAlign = "left";
        ctx.fillText(overall || activityMetric === "count" ? "Times" : "Hours", 4, 12);
        if (overall) {
            ctx.fillStyle = minutesColor;
            ctx.textAlign = "right";
            ctx.fillText("Hours", width - 4, 12);
        }
        for (let tick = 0; tick <= 4; tick += 1) {
            const height = y(tick, 1);
            ctx.strokeStyle = "#dce3ed";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(margin, height);
            ctx.lineTo(right, height);
            ctx.stroke();
            ctx.textAlign = "right";
            ctx.fillStyle = overall ? series[0].color : "#46566d";
            ctx.fillText(tick * (overall ? steps.count : sharedStep)
                / (overall || activityMetric === "count" ? 1 : 60), margin - 8, height);
            if (overall) {
                ctx.textAlign = "left";
                ctx.fillStyle = minutesColor;
                ctx.fillText(tick * steps.minutes / 60, right + 8, height);
            }
        }

        ctx.strokeStyle = "#adb9ca";
        ctx.beginPath();
        ctx.moveTo(x(active), top);
        ctx.lineTo(x(active), bottom);
        ctx.stroke();

        for (const line of series) {
            ctx.strokeStyle = line.color;
            ctx.fillStyle = line.color;
            ctx.lineWidth = 2.5;
            ctx.setLineDash(line.dash);
            ctx.beginPath();
            let started = false;
            points.forEach((point, index) => {
                const value = point[field(line)];
                if (value === null) {
                    started = false;
                    return;
                }
                const height = y(value, stepFor(line));
                if (started) ctx.lineTo(x(index), height);
                else ctx.moveTo(x(index), height);
                started = true;
            });
            ctx.stroke();
            ctx.setLineDash([]);
            if (constantPlan(line)) continue;
            points.forEach((point, index) => {
                const value = point[field(line)];
                if (value === null) return;
                ctx.beginPath();
                ctx.arc(x(index), y(value, stepFor(line)), line.radius + (index === active ? 1.5 : 0), 0, 2 * Math.PI);
                ctx.fill();
            });
        }

        ctx.font = "600 11px system-ui, sans-serif";
        function drawLabel(text, left, height, color) {
            ctx.lineWidth = 3;
            ctx.strokeStyle = "#fff";
            ctx.strokeText(text, left, height);
            ctx.fillStyle = color;
            ctx.fillText(text, left, height);
        }

        for (const line of series.filter(constantPlan)) {
            const value = points[0][field(line)];
            ctx.textAlign = "left";
            drawLabel((overall ? "Target " : "Planned ") + pointLabel(value, line.metric),
                      x(0) + 8, y(value, stepFor(line)) - 12, line.color);
        }

        ctx.textAlign = "center";
        points.forEach((point, index) => {
            const labels = [];
            for (const line of series) {
                const value = point[field(line)];
                if (value === null || constantPlan(line)) continue;
                labels.push({value, unit: line.metric, color: line.color, height: y(value, stepFor(line))});
            }
            labels.sort((a, b) => a.height - b.height);
            if (labels.length > 1 && labels.every(label => label.value === 0)) labels.pop();
            for (let label = 1; label < labels.length; label += 1) {
                if (labels[label].height - labels[label - 1].height < 15) {
                    labels[label - 1].height = labels[label].height - 15;
                }
            }
            for (const label of labels) {
                drawLabel(pointLabel(label.value, label.unit), x(index), label.height - 11, label.color);
            }
        });

        ctx.font = "12px system-ui, sans-serif";
        ctx.fillStyle = "#46566d";
        points.forEach((point, index) => ctx.fillText(point.date, x(index), bottom + 20));
    }

    function select(index) {
        if (index === active || index < 0 || index >= points.length) return;
        active = index;
        draw();
    }

    function showTooltip(index, pointerY = 38) {
        const point = points[index];
        if (!point) {
            tooltip.hidden = true;
            return;
        }
        select(index);
        const unit = point.completed_count === 1 ? "time" : "times";
        tooltip.querySelector("strong").textContent = point.range;
        let comparison = "Planned " + point.planned_time + " · Completed " + point.completed_time;
        if (activityMetric === "count") {
            const target = point.planned_count === null ? "–" : point.planned_count;
            comparison = "Planned " + target + " · Completed " + point.completed_count + " " + unit;
        }
        const overallComparison = point.completed_count + " " + unit + " · "
            + point.completed_time + " · Target "
            + (point.planned_count === null ? "–" : point.planned_count) + " times, "
            + point.planned_time;
        tooltip.querySelector("span").textContent = overall
            ? overallComparison
            : comparison;
        tooltip.hidden = false;
        const x = margin + index * (canvas.clientWidth - 2 * margin) / (points.length - 1);
        const left = scrollArea.scrollLeft;
        const right = left + scrollArea.clientWidth - tooltip.offsetWidth - 6;
        const top = Math.max(5, Math.min(pointerY - tooltip.offsetHeight - 12,
                                       canvas.clientHeight - tooltip.offsetHeight - 5));
        tooltip.style.left = Math.max(left + 6, Math.min(x + 12, right)) + "px";
        tooltip.style.top = top + "px";
    }

    function pointAt(event) {
        const rect = canvas.getBoundingClientRect();
        return Math.round((event.clientX - rect.left - margin)
            * (points.length - 1) / (rect.width - 2 * margin));
    }

    function openWeek(index) {
        if (!points[index]) return;
        select(index);
        const week = document.getElementById("analytics-week-" + points[index].key);
        week.open = true;
        week.querySelector("summary").focus({preventScroll: true});
        week.scrollIntoView({block: "nearest"});
    }

    canvas.addEventListener("pointermove", event => {
        const y = event.clientY - canvas.getBoundingClientRect().top;
        if (y < 32 || y > canvas.clientHeight - 36) tooltip.hidden = true;
        else showTooltip(pointAt(event), y);
    });
    canvas.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    canvas.addEventListener("blur", () => { tooltip.hidden = true; });
    canvas.addEventListener("click", event => openWeek(pointAt(event)));
    canvas.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            openWeek(active);
        } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            const index = Math.max(0, Math.min(points.length - 1, active + (event.key === "ArrowLeft" ? -1 : 1)));
            showTooltip(index);
        }
    });
    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    analyticsObservers.push(observer);
    draw();
}


const timeBudget = document.querySelector("#time-budget-panel");
const budgetProfiles = Array.from(timeBudget.querySelectorAll("[data-profile]"));
const budgetStarts = Array.from(timeBudget.querySelectorAll(".budget-days [data-work-start]"));
const budgetEnds = Array.from(timeBudget.querySelectorAll(".budget-days [data-work-end]"));
const dailyBudgetCommitments = budgetProfiles.map(group =>
    Array.from(group.closest("li").querySelectorAll("[data-commitment-timeline]"),
        timeline => Array.from(timeline.querySelectorAll("input")))
);
const budgetCommitmentStarts = [7, 13, 20];
const budgetSleepPairs = Array.from(budgetProfiles, group =>
    Array.from(group.closest("li").querySelectorAll("[data-sleep-start], [data-sleep-end]"))
);
const budgetFields = [...budgetStarts, ...budgetEnds];
const budgetStorageKey = "schedule.timeBudget." + timeBudget.dataset.week;
const budgetDefaultChoices = Array.from(timeBudget.querySelectorAll("[data-use-default]"));
const budgetTemplates = Array.from(timeBudget.querySelectorAll("[data-budget-template]"))
    .sort((a, b) => Number(a.dataset.budgetTemplate) - Number(b.dataset.budgetTemplate));
const budgetTemplatePairs = budgetTemplates.map(template =>
    Array.from(template.querySelectorAll(".budget-clock-range"), range => Array.from(range.querySelectorAll("input")))
);
const budgetTemplatesKey = "schedule.timeBudget.routineTemplates";
const slotGroups = [0, 2];
const slotName = group => group === 0 ? "meal" : "entertainment";
const slotTemplatesKey = group => "schedule.timeBudget." + slotName(group) + "Slots";
const slotDayKey = (group, day) => slotName(group) + "-slots-" + day;
const primaryStart = (row, group) => row.querySelector(`[data-commitment-timeline="${group}"] [data-commitment-start]`);
const budgetSlotTemplate = timeBudget.querySelector("#budget-extra-slot-template");
let budgetSlotId = 0;

function slotPairs(container, group) {
    return Array.from(container.querySelectorAll(`[data-slot-group="${group}"] .budget-extra-slot`), slot => Array.from(slot.querySelectorAll("input")));
}

function addBudgetSlot(container, group, values) {
    const slot = budgetSlotTemplate.content.firstElementChild.cloneNode(true);
    const key = "extra-slot-" + ++budgetSlotId;
    for (const element of slot.querySelectorAll("[id], [for]")) {
        for (const attribute of ["id", "for"]) {
            const value = element.getAttribute(attribute);
            if (value) element.setAttribute(attribute, value.replace("extra-slot-placeholder", key));
        }
    }
    const pair = Array.from(slot.querySelectorAll("input"));
    pair.forEach((field, index) => { field.value = values[index]; });
    slot.dataset.budgetColor = group + 2;
    if (group === 2) {
        slot.querySelector("strong").textContent = "Additional entertainment";
        for (const input of slot.querySelectorAll("input")) {
            input.setAttribute("aria-label", input.getAttribute("aria-label").replace("Additional meals or commute", "Additional entertainment"));
        }
    }
    container.querySelector(`[data-slot-group="${group}"]`).append(slot);
    return pair;
}

function restoreBudgetSlots(container, group, values) {
    if (!Array.isArray(values)) return;
    for (const pair of values) {
        if (Array.isArray(pair) && pair.length === 2 && pair.every(value =>
            typeof value === "number" && value >= 0 && value <= 24)) addBudgetSlot(container, group, pair);
    }
}

function syncBudgetSlots(container, group, defaults) {
    const pairs = slotPairs(container, group);
    for (const pair of pairs.slice(defaults.length)) pair[0].closest(".budget-extra-slot").remove();
    for (const [index, defaultsPair] of defaults.entries()) {
        const values = defaultsPair.map(field => field.value);
        if (pairs[index]) [pairs[index][0].value, pairs[index][1].value] = values;
        else addBudgetSlot(container, group, values);
    }
}

function budgetClock(hours) {
    const minutes = Math.round(Number(hours) * 60);
    return [Math.floor(minutes / 60), minutes % 60]
        .map(part => String(part).padStart(2, "0")).join(":");
}

function drawBudgetTimeline(start, end) {
    const timeline = start.parentElement;
    const labels = timeline.previousElementSibling;
    timeline.style.setProperty("--work-start", Number(start.value) / 24 * 100 + "%");
    timeline.style.setProperty("--work-end", Number(end.value) / 24 * 100 + "%");
    timeline.classList.toggle("at-end", start.value === "24");
    for (const [field, label] of [[start, "[data-start-value]"], [end, "[data-end-value]"]]) {
        const time = budgetClock(field.value);
        labels.querySelector(label).textContent = time;
        field.setAttribute("aria-valuetext", time);
    }
}

function clockHours(value) {
    const [hour, minute] = value.split(":").map(Number);
    return hour + minute / 60;
}

try {
    const saved = JSON.parse(localStorage.getItem(budgetStorageKey)) || {};
    const templates = JSON.parse(localStorage.getItem(budgetTemplatesKey));
    for (const group of slotGroups) {
        const defaults = JSON.parse(localStorage.getItem(slotTemplatesKey(group)));
        budgetTemplates.forEach((template, i) => restoreBudgetSlots(template, group, defaults?.[i]));
        budgetProfiles.forEach((profile, i) => restoreBudgetSlots(profile.closest("li"), group, saved[slotDayKey(group, i)]));
    }
    const legacySleep = JSON.parse(localStorage.getItem("schedule.timeBudget.defaultSleep"));
    const legacyWork = JSON.parse(localStorage.getItem("schedule.timeBudget.workDefaults"));
    for (const [profile, pairs] of budgetTemplatePairs.entries()) {
        for (const [index, [start, end]] of pairs.entries()) {
            const values = templates?.[profile]?.[index];
            if (Array.isArray(values) && values.length === 2
                    && values.every(hours => typeof hours === "number" && hours >= 0 && hours <= 24)) {
                [start.value, end.value] = values;
            } else if (index === 0 && legacyWork?.[profile]?.every(
                value => typeof value === "string" && /^(?:[01][0-9]|2[0-3]):(?:00|15|30|45)$|^24:00$/.test(value)
            )) {
                [start.value, end.value] = legacyWork[profile].map(clockHours);
            } else if (index === 1 && Array.isArray(legacySleep) && legacySleep.length === 2) {
                [start.value, end.value] = legacySleep;
            } else if (index === 1 && typeof legacySleep === "number" && legacySleep >= 5 && legacySleep <= 8) {
                setBudgetDuration(start, end, 23, legacySleep);
            } else if (index >= 2) {
                const hours = saved["commitment-" + (index - 1) + "-" + profile];
                if (typeof hours === "string" && hours !== "" && Number(hours) >= 0 && Number(hours) <= 24) {
                    setBudgetDuration(start, end, budgetCommitmentStarts[index - 2], Number(hours));
                }
            }
        }
    }
    for (const [index, start] of budgetStarts.entries()) {
        const end = budgetEnds[index];
        const legacyDuration = saved["budget-work-" + index];
        const duration = Number(legacyDuration);
        const choice = budgetDefaultChoices[index];
        choice.checked = typeof saved[choice.id] === "boolean" ? saved[choice.id]
            : !(start.id in saved || end.id in saved || typeof legacyDuration === "string");
        if (!(start.id in saved) && !(end.id in saved) && typeof legacyDuration === "string"
                && duration >= 0 && duration <= 24) {
            start.value = Math.min(9, 24 - duration);
            end.value = Number(start.value) + duration;
        }
    }
    for (const pair of budgetSleepPairs) {
        const values = pair.map(field => saved[field.id]);
        if (!values.every(value => typeof value === "string" && value !== ""
                && Number(value) >= 0 && Number(value) <= 24)) continue;
        pair.forEach((field, i) => { field.value = values[i]; });
        pair[0].dataset.custom = "";
    }
    for (const [day, commitments] of dailyBudgetCommitments.entries()) {
        for (const [index, pair] of commitments.entries()) {
            const [start, end] = pair;
            const values = pair.map(field => saved[field.id]);
            const legacy = saved["budget-extra-" + day + "-" + index];
            if (values.every(value => typeof value === "string" && value !== ""
                    && Number(value) >= 0 && Number(value) <= 24)) {
                [start.value, end.value] = values;
            } else if (typeof legacy === "string" && legacy !== ""
                    && Number(legacy) >= 0 && Number(legacy) <= 24) {
                setBudgetDuration(start, end, budgetCommitmentStarts[index], Number(legacy));
            } else {
                continue;
            }
            start.dataset.custom = "";
        }
    }
    for (const profile of budgetProfiles) {
        const radio = Array.from(profile.querySelectorAll("input")).find(option => option.value === saved[profile.id]);
        if (radio) radio.checked = true;
    }
    for (const field of budgetFields) {
        const fallback = field.value;
        const key = field.name || field.id;
        if (typeof saved[key] !== "string") continue;
        field.value = saved[key];
        if (!field.value || !field.validity.valid) field.value = fallback;
    }
} catch {
    // The estimate also works with browser storage disabled.
}

function budgetProfileValue(group) {
    return group.querySelector("input:checked").value;
}

function setBudgetDuration(start, end, anchor, hours) {
    start.value = hours === 24 ? 0 : anchor;
    end.value = hours === 24 ? 24 : (anchor + hours) % 24;
}

function drawBudgetInterval(start, end) {
    const elapsed = Math.round((Number(end.value) - Number(start.value)) * 60);
    start.parentElement.classList.toggle("wraps", elapsed < 0);
    drawBudgetTimeline(start, end);
    return elapsed < 0 ? elapsed + 1440 : elapsed;
}

function budgetTimeline(pairs) {
    const intervals = pairs.map(([start, end]) => [Number(start.value), Number(end.value)]);
    const occupiedBoundaries = intervals.filter(([start, end]) => start !== end).flat();
    const boundaries = [...new Set([0, 24, ...occupiedBoundaries])].sort((a, b) => a - b);
    return boundaries.slice(0, -1).map((start, index) => {
        const end = boundaries[index + 1];
        const active = intervals.flatMap(([from, to], i) => {
            const contains = from <= to ? start >= from && start < to : start >= from || start < to;
            return contains ? [i] : [];
        });
        return {start, end, active};
    });
}

function storedWeekAvailable(saved, useGlobalTemplates) {
    let minutes = 0;
    for (let day = 0; day < 7; day++) {
        const profile = Number(saved["budget-day-" + day] ?? (day >= 5 ? 2 : [0, 2, 3].includes(day) ? 1 : 0));
        const template = budgetTemplatePairs[profile] || budgetTemplatePairs[0];
        const pairs = template.map(fields => fields.map(field => field.value));
        if (!useGlobalTemplates) {
            for (const [index, anchor] of budgetCommitmentStarts.entries()) {
                const end = template[index + 2][1].defaultValue;
                const fallback = (Number(end) - anchor + 24) % 24;
                const value = saved["commitment-" + (index + 1) + "-" + profile];
                const duration = typeof value === "string" && value !== "" && Number(value) >= 0 && Number(value) <= 24
                    ? Number(value) : fallback;
                pairs[index + 2] = duration === 24 ? [0, 24] : [anchor, (anchor + duration) % 24];
            }
        }
        const keys = [String(day), "sleep-" + day, ...budgetCommitmentStarts.map((_, i) => "extra-" + day + "-" + i)];
        const customGroups = new Set();
        for (const [index, key] of keys.entries()) {
            if (index === 0 && saved["budget-default-" + day] === true) continue;
            const values = [saved["budget-start-" + key], saved["budget-end-" + key]];
            if (values.every(value => typeof value === "string" && value !== "" && Number(value) >= 0 && Number(value) <= 24)) {
                pairs[index] = values;
                if (index >= 2) customGroups.add(index - 2);
            } else {
                const legacyKey = index === 0 ? "budget-work-" + day : index >= 2 ? "budget-" + key : "";
                const legacy = saved[legacyKey];
                if (typeof legacy !== "string" || legacy === "" || Number(legacy) < 0 || Number(legacy) > 24
                        || !Number.isFinite(Number(legacy))) continue;
                const duration = Number(legacy);
                const start = index === 0 ? Math.min(9, 24 - duration) : budgetCommitmentStarts[index - 2];
                pairs[index] = duration === 24 ? [0, 24]
                    : [start, index === 0 ? start + duration : (start + duration) % 24];
                if (index >= 2) customGroups.add(index - 2);
            }
        }
        for (const group of slotGroups) {
            const slots = customGroups.has(group) ? saved[slotDayKey(group, day)]
                : slotPairs(budgetTemplates[profile] || budgetTemplates[0], group).map(fields => fields.map(field => Number(field.value)));
            if (Array.isArray(slots)) {
                pairs.push(...slots.filter(pair => Array.isArray(pair) && pair.length === 2 && pair.every(
                    value => typeof value === "number" && value >= 0 && value <= 24
                )));
            }
        }
        const slices = budgetTimeline(pairs.map(pair => pair.map(value => ({value}))));
        minutes += slices.reduce((total, slice) =>
            slice.active.length ? total : total + Math.round((slice.end - slice.start) * 60), 0);
    }
    return minutes;
}

function updateAnalyticsBudget(panel) {
    updateTimeBudget();
    let useGlobalTemplates = false;
    try {
        useGlobalTemplates = localStorage.getItem(budgetTemplatesKey) !== null;
    } catch {
        // Default routines are still available without storage.
    }
    for (const cell of panel.querySelectorAll("[data-budget-available-week]")) {
        const week = cell.dataset.budgetAvailableWeek;
        if (week === timeBudget.dataset.week) {
            cell.textContent = timeBudget.querySelector("#budget-available").textContent;
            continue;
        }
        let saved = {};
        try {
            saved = JSON.parse(localStorage.getItem("schedule.timeBudget." + week)) || {};
        } catch {
            // Use default routines if the week's stored values are unavailable.
        }
        cell.textContent = budgetDuration(storedWeekAvailable(saved, useGlobalTemplates));
    }
}

function budgetDuration(minutes) {
    const hours = Math.floor(minutes / 60);
    const remainder = minutes % 60;
    return [hours && hours + " h", remainder && remainder + " min"].filter(Boolean).join(" ") || "0 min";
}

function drawBudgetPairs(pairs, container, format) {
    const durations = pairs.map(([start, end]) => drawBudgetInterval(start, end));
    container.querySelector("[data-work-value]").textContent = format(durations[0]);
    container.querySelector("[data-day-sleep]").textContent = format(durations[1]);
    for (const [i, output] of Array.from(container.querySelectorAll("[data-commitment-duration]")).entries()) {
        output.textContent = format(durations[i + 2]);
    }
}

function drawBudgetBreakdown(row, pairs, format) {
    const breakdown = row.querySelector(".budget-breakdown");
    const names = Array.from(timeBudget.querySelectorAll(".budget-legend li"), item => item.textContent);
    const extras = slotGroups.flatMap(group => slotPairs(row, group));
    const colors = [0, 1, 2, 3, 4, ...extras.map(([start]) => Number(start.closest(".budget-extra-slot").dataset.budgetColor))];
    for (const [start, end] of extras) {
        start.closest(".budget-extra-slot").querySelector("[data-slot-duration]").textContent =
            format(drawBudgetInterval(start, end));
    }
    const slices = budgetTimeline([pairs[1], pairs[0], ...pairs.slice(2), ...extras]);
    let available = 0;
    let overlap = 0;
    breakdown.replaceChildren(...slices.map(({start, end, active}) => {
        const minutes = Math.round((end - start) * 60);
        if (active.length === 0) available += minutes;
        if (active.length > 1) overlap += minutes;
        const color = active.length > 1 ? 6 : (colors[active[0]] ?? 5);
        const segment = document.createElement("span");
        segment.dataset.budgetColor = color;
        segment.style.width = (end - start) / 24 * 100 + "%";
        const label = active.length > 1 ? active.map(i => names[colors[i]]).join(" + ") : names[color];
        segment.dataset.time = budgetClock(start) + "–" + budgetClock(end) + " · " + format(minutes);
        segment.dataset.label = label;
        return segment;
    }));
    breakdown.setAttribute("aria-label", Array.from(breakdown.children, segment => segment.dataset.time + " " + segment.dataset.label).join("; "));
    const warning = row.querySelector(".budget-overbooked");
    warning.hidden = overlap === 0;
    warning.textContent = overlap ? "Overlap: " + format(overlap) : "";
    return available;
}

const budgetHoverTooltip = document.createElement("div");
budgetHoverTooltip.className = "budget-hover-tooltip";
budgetHoverTooltip.hidden = true;
const budgetHoverTime = document.createElement("strong");
const budgetHoverLabel = document.createElement("span");
budgetHoverTooltip.append(budgetHoverTime, budgetHoverLabel);
timeBudget.append(budgetHoverTooltip);

timeBudget.addEventListener("pointermove", event => {
    const bar = event.target.closest(".budget-breakdown");
    if (!bar || event.pointerType === "touch") {
        budgetHoverTooltip.hidden = true;
        return;
    }
    const segment = Array.from(bar.children).find(item => event.clientX < item.getBoundingClientRect().right)
        || bar.lastElementChild;
    if (!segment) return;
    budgetHoverTime.textContent = segment.dataset.time;
    budgetHoverLabel.textContent = segment.dataset.label;
    budgetHoverTooltip.hidden = false;
    const width = budgetHoverTooltip.offsetWidth;
    const height = budgetHoverTooltip.offsetHeight;
    const bounds = bar.getBoundingClientRect();
    budgetHoverTooltip.style.left = Math.max(8, Math.min(event.clientX - width / 2, window.innerWidth - width - 8)) + "px";
    budgetHoverTooltip.style.top = (bounds.top >= height + 8 ? bounds.top - height - 6 : bounds.bottom + 6) + "px";
});
timeBudget.addEventListener("pointerleave", () => { budgetHoverTooltip.hidden = true; });
window.addEventListener("scroll", () => { budgetHoverTooltip.hidden = true; }, {passive: true});

function updateTimeBudget() {
    const format = budgetDuration;
    for (const [index, template] of budgetTemplates.entries()) {
        drawBudgetPairs(budgetTemplatePairs[index], template, format);
        const available = drawBudgetBreakdown(template, budgetTemplatePairs[index], format);
        template.querySelector("[data-template-available]").textContent = format(available);
    }
    const week = budgetProfiles.map((profile, index) => {
        const workPair = [budgetStarts[index], budgetEnds[index]];
        const pairs = [workPair, budgetSleepPairs[index], ...dailyBudgetCommitments[index]];
        const customized = !budgetDefaultChoices[index].checked
            || pairs.slice(1).some(([start]) => start.hasAttribute("data-custom"));
        profile.classList.toggle("is-custom", customized);
        const defaults = budgetTemplatePairs[Number(budgetProfileValue(profile))];
        for (const [i, [start, end]] of pairs.entries()) {
            if (i === 0 ? budgetDefaultChoices[index].checked : !start.hasAttribute("data-custom")) {
                [start.value, end.value] = defaults[i].map(field => field.value);
            }
        }
        const row = profile.closest("li");
        drawBudgetPairs(pairs, row, format);
        for (const group of slotGroups) {
            if (pairs[group + 2][0].hasAttribute("data-custom")) continue;
            syncBudgetSlots(row, group, slotPairs(budgetTemplates[Number(budgetProfileValue(profile))], group));
        }
        const available = drawBudgetBreakdown(row, pairs, format);
        row.querySelector("[data-available]").textContent = format(available);
        return available;
    });
    for (const field of document.querySelectorAll("#schedule-grid [data-day-available]")) {
        field.textContent = format(week[Number(field.dataset.dayAvailable)]);
    }
    const available = week.reduce((total, minutes) => total + minutes, 0);
    const weeklyGoals = document.querySelector("#weekly-goals-panel").dataset;
    const goals = Number(weeklyGoals.goalMinutes);
    const planned = Number(weeklyGoals.scheduledMinutes);
    const balance = available - planned;
    timeBudget.querySelector("#budget-available").textContent = format(available);
    timeBudget.querySelector("#budget-goals").textContent = format(goals);
    timeBudget.querySelector("#budget-planned").textContent = format(planned);
    const balanceOutput = timeBudget.querySelector("#budget-balance");
    balanceOutput.textContent = (balance < 0 ? "−" : balance > 0 ? "+" : "") + format(Math.abs(balance));
    balanceOutput.dataset.balance = balance < 0 ? "negative" : balance > 0 ? "positive" : "zero";
}

timeBudget.addEventListener("input", event => {
    const field = event.target;
    const sleepPair = budgetSleepPairs.find(pair => pair.includes(field));
    if (sleepPair) sleepPair[0].dataset.custom = "";
    if (field.matches("[data-commitment-start], [data-commitment-end]")) {
        const row = field.closest(".budget-days > li");
        const primary = field.closest(".budget-extra-slot")
            ? row && primaryStart(row, field.closest("[data-slot-group]").dataset.slotGroup)
            : field.parentElement.querySelector("[data-commitment-start]");
        if (primary) primary.dataset.custom = "";
    }
    const startIndex = budgetStarts.indexOf(field);
    const endIndex = budgetEnds.indexOf(field);
    const workIndex = Math.max(startIndex, endIndex);
    if (workIndex >= 0) budgetDefaultChoices[workIndex].checked = false;
    const pair = workIndex >= 0 ? [budgetStarts[workIndex], budgetEnds[workIndex]]
        : budgetTemplatePairs.map(pairs => pairs[0]).find(fields => fields.includes(field));
    if (pair && Number(pair[0].value) > Number(pair[1].value)) {
        const other = field === pair[0] ? pair[1] : pair[0];
        other.value = field.value;
    }
    updateTimeBudget();
});
timeBudget.addEventListener("click", event => {
    const dayButton = event.target.closest(".budget-day-nav button");
    if (dayButton) {
        const row = document.getElementById(dayButton.getAttribute("aria-controls"));
        timeBudget.querySelector(".budget-day-nav [aria-current]")?.removeAttribute("aria-current");
        dayButton.setAttribute("aria-current", "location");
        row.focus({preventScroll: true});
        row.scrollIntoView({block: "start"});
        return;
    }
    const slotButton = event.target.closest("[data-add-slot], [data-remove-slot]");
    if (slotButton) {
        const container = slotButton.closest("[data-budget-template], .budget-days > li");
        const group = Number(slotButton.closest("[data-slot-group]")?.dataset.slotGroup
            ?? slotButton.closest("[data-commitment-timeline]").dataset.commitmentTimeline);
        const primary = primaryStart(container, group);
        primary.dataset.custom = "";
        const slot = slotButton.closest(".budget-extra-slot");
        if (slot) {
            slot.remove();
            primary.closest("[data-commitment-timeline]").querySelector("[data-add-slot]").focus();
        } else {
            addBudgetSlot(container, group, group === 2 ? [21, 21] : [12, 12])[0].focus();
        }
        updateTimeBudget();
        primary.dispatchEvent(new Event("change", {bubbles: true}));
        return;
    }
    const radio = event.target.closest("[data-profile] input");
    if (!radio || !radio.checked) return;
    const index = budgetProfiles.indexOf(radio.closest("[data-profile]"));
    budgetDefaultChoices[index].checked = true;
    delete budgetSleepPairs[index][0].dataset.custom;
    for (const [start] of dailyBudgetCommitments[index]) delete start.dataset.custom;
    updateTimeBudget();
    radio.dispatchEvent(new Event("change", {bubbles: true}));
});

timeBudget.addEventListener("change", event => {
    try {
        if (event.target.closest("[data-budget-template]")) {
            localStorage.setItem(budgetTemplatesKey, JSON.stringify(
                budgetTemplatePairs.map(pairs => pairs.map(fields => fields.map(field => Number(field.value))))
            ));
            for (const group of slotGroups) {
                localStorage.setItem(slotTemplatesKey(group), JSON.stringify(budgetTemplates.map(template =>
                    slotPairs(template, group).map(pair => pair.map(field => Number(field.value)))
                )));
            }
            return;
        }
        if (budgetFields.some(field => !field.validity.valid)) return;
        localStorage.setItem(budgetStorageKey, JSON.stringify(Object.fromEntries([
            ...budgetFields.map(field => [field.name || field.id, field.value]),
            ...budgetProfiles.map(group => [group.id, budgetProfileValue(group)]),
            ...budgetDefaultChoices.map(field => [field.id, field.checked]),
            ...budgetProfiles.flatMap((profile, index) =>
                slotGroups.flatMap(group => dailyBudgetCommitments[index][group][0].hasAttribute("data-custom")
                    ? [[slotDayKey(group, index), slotPairs(profile.closest("li"), group).map(
                        pair => pair.map(field => Number(field.value))
                    )]]
                    : [])
            ),
            ...budgetSleepPairs.filter(([start]) => start.hasAttribute("data-custom")).flat()
                .map(field => [field.id, field.value]),
            ...dailyBudgetCommitments.flat().filter(([start]) => start.hasAttribute("data-custom"))
                .flat().map(field => [field.id, field.value])
        ])));
    } catch {
        // Keep the current estimate available for this visit.
    }
});

let activePlannerView;

function populateWeekTarget(editor) {
    const option = editor.querySelector("[name=goal_key]").selectedOptions[0];
    const input = editor.querySelector("[name=goal_target]");
    const time = option.dataset.unit === "time";
    input.max = time ? "10080" : "1000";
    input.value = option.dataset.target;
    editor.querySelector("[data-week-target-label]").textContent = time ? "Target (min)" : "Target (times)";
}

document.addEventListener("change", event => {
    if (event.target.matches(".weekly-target-editor select")) {
        populateWeekTarget(event.target.closest(".weekly-target-editor"));
    }
});

function updateScheduleStats() {
    const panel = document.querySelector("#analytics-panel");
    const summary = document.getElementById(panel.dataset.defaultWeek).querySelector("summary");
    const labels = panel.querySelector(".analytics-overview-head").children;
    const stats = document.querySelector("#schedule-stats");
    // The schedule heading already displays the week range.
    stats.replaceChildren(...Array.from(summary.children).slice(1).map((value, index) => {
        const group = document.createElement("div");
        const term = document.createElement("dt");
        term.textContent = labels[index + 1].textContent;
        const detail = document.createElement("dd");
        detail.append(value.cloneNode(true));
        group.append(term, detail);
        return group;
    }));
    updateAnalyticsBudget(stats);
}

function showPlannerView() {
    const panels = {
        "#schedule": ["#schedule-tab", "#schedule-panel"],
        "#weekly-template": ["#template-tab", "#template-panel"],
        "#weekly-goals": ["#goals-tab", "#weekly-goals-panel"],
        "#time-budget": ["#time-budget-tab", "#time-budget-panel"],
        "#analytics": ["#analytics-tab", "#analytics-panel"],
        "#edit-goals": ["#edit-goals-tab", "#edit-goals-panel"]
    };
    const current = Object.hasOwn(panels, location.hash) ? location.hash : "#schedule";
    const enteringAnalytics = current === "#analytics" && activePlannerView !== current;
    activePlannerView = current;
    for (const [hash, [tab, panel]] of Object.entries(panels)) {
        const active = current === hash;
        document.querySelector(panel).hidden = !active;
        const link = document.querySelector(tab);
        if (active) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
    }
    if (current === "#weekly-goals") {
        const editor = document.querySelector(".weekly-target-editor");
        if (editor && !editor.dataset.ready) {
            populateWeekTarget(editor);
            editor.dataset.ready = "true";
        }
    }
    if (current === "#schedule") updateScheduleStats();
    if (current === "#time-budget") updateTimeBudget();
    if (current === "#analytics") {
        const panel = document.querySelector("#analytics-panel");
        if (enteringAnalytics) {
            for (const week of panel.querySelectorAll(".analytics-week")) {
                week.open = week.id === panel.dataset.defaultWeek;
            }
        }
        updateAnalyticsBudget(panel);
        updateAnalyticsExpandButton(panel);
        mountAnalyticsChart(panel.querySelector("#analytics-chart"));
        for (const canvas of panel.querySelectorAll(".analytics-task-chart[open] canvas")) {
            mountAnalyticsChart(canvas);
        }
    }
}
window.addEventListener("hashchange", showPlannerView);
showPlannerView();

document.querySelector("#export-week-image").addEventListener("click", event => {
    const button = event.currentTarget;
    const grid = document.querySelector("#schedule-grid");
    const feedback = document.querySelector("#week-feedback");
    button.disabled = true;
    feedback.textContent = "Preparing weekly plan image…";
    try {
        const table = grid.querySelector("table");
        const gridRect = grid.getBoundingClientRect();
        const tableRect = table.getBoundingClientRect();
        const tableX = tableRect.left - gridRect.left + grid.scrollLeft;
        const tableY = tableRect.top - gridRect.top + grid.scrollTop;
        const width = Math.ceil(Math.max(grid.clientWidth, grid.scrollWidth));
        const height = Math.ceil(Math.max(grid.scrollHeight, tableY + table.offsetHeight));
        const canvas = document.createElement("canvas");
        const scale = 2;
        canvas.width = width * scale;
        canvas.height = height * scale;
        const context = canvas.getContext("2d");
        if (!context) throw new Error("Your browser could not create an image canvas.");
        context.scale(scale, scale);
        context.fillStyle = "#fff";
        context.fillRect(0, 0, width, height);
        context.font = "13px system-ui, sans-serif";
        context.textBaseline = "alphabetic";

        function wrappedText(text, x, y, maxWidth, color, font, maxLines = 3) {
            context.font = font;
            context.fillStyle = color;
            const words = text.trim().split(/\s+/).filter(Boolean);
            let line = "";
            let lines = 0;
            for (const word of words) {
                const next = line ? line + " " + word : word;
                if (line && context.measureText(next).width > maxWidth) {
                    context.fillText(line, x, y);
                    y += 15;
                    lines += 1;
                    if (lines >= maxLines) return y;
                    line = word;
                } else {
                    line = next;
                }
            }
            if (line && lines < maxLines) context.fillText(line, x, y);
            return y + 15;
        }

        function drawCard(card, x, y, cardWidth, cardHeight) {
            const accent = getComputedStyle(card).borderInlineStartColor || "#737a89";
            context.fillStyle = "#f3f5f9";
            context.fillRect(x, y, cardWidth, cardHeight);
            context.fillStyle = accent;
            context.fillRect(x, y, 5, cardHeight);
            const title = card.querySelector("strong")?.textContent.trim() || "";
            const complete = card.querySelector(".week-check")?.getAttribute("aria-pressed") === "true";
            let textY = wrappedText((complete ? "✓ " : "") + title, x + 10, y + 17,
                cardWidth - 16, "#172a46", "600 12px system-ui, sans-serif", 2);
            const details = [...card.querySelectorAll(
                ".overflow-origin, .week-time, .backlog-detail, .backlog-duration"
            )].map(item => item.textContent.trim()).filter(Boolean);
            for (const detail of details) {
                textY = wrappedText(detail, x + 10, textY, cardWidth - 16,
                    "#4e5d73", "11px system-ui, sans-serif", 2);
            }
        }

        const rows = [...table.rows];
        for (const [rowIndex, row] of rows.entries()) {
            for (const cell of row.cells) {
                const rect = cell.getBoundingClientRect();
                const x = tableX + rect.left - tableRect.left;
                const y = tableY + rect.top - tableRect.top;
                const cellWidth = rect.width;
                const cellHeight = rect.height;
                const isHeader = rowIndex === 0;
                const anchor = cell.querySelector("a");
                context.fillStyle = anchor?.classList.contains("today") ? "#e6efff"
                    : isHeader ? "#f5f7fc" : "#fff";
                context.fillRect(x, y, cellWidth, cellHeight);
                context.strokeStyle = "#dce3ed";
                context.lineWidth = 1;
                context.strokeRect(x + 0.5, y + 0.5, cellWidth - 1, cellHeight - 1);
                const textColor = anchor?.classList.contains("today") ? "#2054b4"
                    : anchor?.classList.contains("past") ? "#626c7c" : "#172a46";
                if (anchor) {
                    const small = anchor.querySelector("small");
                    const weekday = [...anchor.childNodes]
                        .filter(node => node.nodeType === Node.TEXT_NODE)
                        .map(node => node.textContent.trim()).find(Boolean) || "";
                    wrappedText(weekday, x + 8, y + 19, cellWidth - 14, textColor,
                        anchor.classList.contains("today") ? "700 13px system-ui, sans-serif"
                            : "600 13px system-ui, sans-serif", 1);
                    if (small) wrappedText(small.textContent, x + 8, y + 37, cellWidth - 14,
                        textColor, "12px system-ui, sans-serif", 1);
                    const available = cell.querySelector("[data-day-available]");
                    if (available) {
                        wrappedText("Available", x + 8, y + 57, cellWidth - 14,
                            "#176649", "11px system-ui, sans-serif", 1);
                        wrappedText(available.textContent, x + 8, y + 74, cellWidth - 14,
                            "#176649", "600 13px system-ui, sans-serif", 1);
                    }
                    continue;
                }
                const rowHeader = cell.matches("th");
                if (rowHeader || isHeader) {
                    wrappedText(cell.innerText.trim(), x + 8, y + 20, cellWidth - 14,
                        isHeader ? "#172a46" : "#4e5d73",
                        "600 13px system-ui, sans-serif", 2);
                    continue;
                }
                const cellRect = cell.getBoundingClientRect();
                const cards = [...cell.querySelectorAll(":scope > ul > li.week-activity")];
                for (const card of cards) {
                    const cardRect = card.getBoundingClientRect();
                    const cardX = x + cardRect.left - cellRect.left;
                    const cardY = y + cardRect.top - cellRect.top;
                    drawCard(card, cardX, cardY, cardRect.width, cardRect.height);
                }
                const placeholder = cell.querySelector(":scope > span");
                if (!cards.length && placeholder) {
                    wrappedText(placeholder.textContent.trim(), x + 8, y + 24, cellWidth - 16,
                        "#4e5d73", "13px system-ui, sans-serif", 1);
                }
            }
        }

        const backlog = grid.querySelector(".template-backlog");
        if (backlog) {
            const rect = backlog.getBoundingClientRect();
            const x = rect.left - gridRect.left + grid.scrollLeft;
            const y = rect.top - gridRect.top + grid.scrollTop;
            context.strokeStyle = "#9aaac1";
            context.setLineDash([5, 4]);
            context.strokeRect(x + 0.5, y + 0.5, rect.width - 1, rect.height - 1);
            context.setLineDash([]);
            for (const item of backlog.querySelectorAll("h2, h3, p")) {
                const itemRect = item.getBoundingClientRect();
                const font = item.matches("h2") ? "600 16px system-ui, sans-serif"
                    : item.matches("h3") ? "600 14px system-ui, sans-serif" : "13px system-ui, sans-serif";
                wrappedText(item.textContent.trim(), itemRect.left - gridRect.left + grid.scrollLeft,
                    itemRect.top - gridRect.top + grid.scrollTop + 14, itemRect.width,
                    item.matches("p") ? "#4e5d73" : "#172a46", font, 2);
            }
            for (const card of backlog.querySelectorAll(".week-activity")) {
                const cardRect = card.getBoundingClientRect();
                drawCard(card, cardRect.left - gridRect.left + grid.scrollLeft,
                    cardRect.top - gridRect.top + grid.scrollTop, cardRect.width, cardRect.height);
            }
        }

        const png = canvas.toDataURL("image/png");
        if (!png.startsWith("data:image/png;base64,")) {
            throw new Error("Your browser could not encode the image.");
        }
        const anchor = document.createElement("a");
        const selected = new Date(grid.dataset.viewDay + "T00:00:00");
        selected.setDate(selected.getDate() - (selected.getDay() + 6) % 7);
        const monday = [selected.getFullYear(), String(selected.getMonth() + 1).padStart(2, "0"),
            String(selected.getDate()).padStart(2, "0")].join("-");
        anchor.download = `weekly-plan-${monday}.png`;
        anchor.href = png;
        document.body.append(anchor);
        anchor.click();
        anchor.remove();
        feedback.textContent = "Weekly plan image downloaded.";
    } catch (error) {
        feedback.textContent = "Image export failed: " + error.message;
    } finally {
        button.disabled = false;
    }
});

function analyticsDetails(button) {
    const target = document.getElementById(button.getAttribute("aria-controls"));
    return Array.from(target.querySelectorAll(".analytics-week, .analytics-task-chart"));
}
function updateAnalyticsExpandButton(panel) {
    for (const button of panel.querySelectorAll("[data-analytics-details]")) {
        const items = analyticsDetails(button);
        const expand = button.dataset.analyticsDetails === "expand";
        button.disabled = items.every(item => item.open === expand);
    }
}

document.addEventListener("click", event => {
    const button = event.target.closest("[data-analytics-details]");
    if (!button) return;
    const expanded = button.dataset.analyticsDetails === "expand";
    for (const item of analyticsDetails(button)) item.open = expanded;
    updateAnalyticsExpandButton(button.closest("#analytics-panel"));
});
document.addEventListener("toggle", event => {
    const item = event.target;
    if (item.matches(".analytics-task-chart[open]")) mountAnalyticsChart(item.querySelector("canvas"));
    if (item.matches(".analytics-week, .analytics-task-chart")) {
        updateAnalyticsExpandButton(item.closest("#analytics-panel"));
    }
}, true);

const goalsEditor = document.querySelector("#edit-goals-panel");
const goalDialog = document.querySelector("#goal-editor");
const groupDialog = document.querySelector("#group-editor");
document.querySelector("#group-editor-cancel").addEventListener("click", () => groupDialog.close());
goalsEditor.addEventListener("click", (event) => {
    const group = event.target.closest(".group-edit");
    if (!group) return;
    const fields = groupDialog.querySelector("form").elements;
    fields.namedItem("group_key").value = group.dataset.key;
    fields.namedItem("group_title").value = group.dataset.title;
    groupDialog.showModal();
});
goalsEditor.addEventListener("click", (event) => {
    const edit = event.target.closest(".goal-edit");
    if (!edit) return;
    const fields = goalDialog.querySelector("form").elements;
    for (const field of ["key", "title", "group", "unit", "target"]) {
        fields.namedItem("edit_goal_" + field).value = edit.dataset[field];
    }
    fields.namedItem("edit_goal_start_date").value = edit.dataset.startDate;
    fields.namedItem("edit_goal_target").max = edit.dataset.unit === "time" ? "10080" : "1000";
    fields.namedItem("color_changed").value = "";
    fields.namedItem("use_color").checked = Boolean(edit.dataset.color);
    updatePalette(goalDialog.querySelector(".activity-palette"), edit.dataset.color || edit.dataset.baseColor);
    goalDialog.showModal();
});
document.querySelector("#goal-editor-cancel").addEventListener("click", () => goalDialog.close());
const otherColorForm = document.querySelector("#activity-colors");
if (otherColorForm) {
    const fields = otherColorForm.elements;
    const menu = fields.namedItem("color_activity");
    const updateColor = () => {
        const option = menu.selectedOptions[0];
        fields.namedItem("use_color").checked = Boolean(option.dataset.color);
        updatePalette(otherColorForm.querySelector(".activity-palette"), option.dataset.color || option.dataset.default);
    };
    menu.addEventListener("change", updateColor);
    updateColor();
}
goalDialog.addEventListener("input", (event) => {
    if (event.target.matches('[name="color"], [name="use_color"]')) {
        goalDialog.querySelector('[name="color_changed"]').value = "1";
    }
});
function updatePalette(palette, color) {
    const value = color.toLowerCase();
    palette.querySelector('[name="color"]').value = value;
    palette.querySelector("[data-color-code]").textContent = value;
    for (const swatch of palette.querySelectorAll("[data-swatch]")) {
        swatch.setAttribute("aria-pressed", String(swatch.dataset.swatch === value));
    }
}

function choosePaletteColor(palette, color) {
    updatePalette(palette, color);
    const checkbox = palette.querySelector('[name="use_color"]');
    checkbox.checked = true;
    const changed = checkbox.form.elements.namedItem("color_changed");
    if (changed) changed.value = "1";
}

for (const palette of goalsEditor.querySelectorAll(".activity-palette")) {
    updatePalette(palette, palette.querySelector('[name="color"]').value);
    palette.addEventListener("click", (event) => {
        const swatch = event.target.closest("[data-swatch]");
        if (swatch) choosePaletteColor(palette, swatch.dataset.swatch);
    });
    palette.addEventListener("input", (event) => {
        const input = event.target;
        if (input.matches('[type="color"]')) {
            choosePaletteColor(palette, input.value);
        }
    });
}
let targetQueue = Promise.resolve();
let pendingTargets = 0;
let goalDrag = null;
let goalDropLine = null;
let reorderingGoals = false;

function clearGoalDropLine() {
    goalDropLine?.classList.remove("goal-drop-before", "goal-drop-after");
    goalDropLine = null;
}

function orderedGoalRows() {
    return Array.from(goalsEditor.querySelectorAll("tr[data-order-key]"));
}

function goalDropTarget(event) {
    const hovered = event.target.closest("tr[data-order-key]");
    if (!goalDrag || !hovered || reorderingGoals) return null;
    const parent = goalDrag.dataset.orderParent;
    const rows = orderedGoalRows();
    const anchor = !parent && hovered.dataset.orderParent
        ? rows.find(row => row.dataset.orderKey === hovered.dataset.orderParent)
        : hovered;
    if (!anchor || anchor === goalDrag || anchor.dataset.orderParent !== parent) return null;
    const children = parent ? [] : rows.filter(row => row.dataset.orderParent === anchor.dataset.orderKey);
    const last = children.at(-1) || anchor;
    const top = anchor.getBoundingClientRect().top;
    const bottom = last.getBoundingClientRect().bottom;
    const position = event.clientY < (top + bottom) / 2 ? "before" : "after";
    return {anchor, position, line: position === "before" ? anchor : last};
}

function replaceAnalyticsPanel(updatedAnalytics) {
    const openWeeks = new Set(Array.from(document.querySelectorAll(".analytics-week[open]"), item => item.id));
    for (const item of updatedAnalytics.querySelectorAll(".analytics-week")) {
        item.open = openWeeks.has(item.id);
    }
    const openTrends = new Set(Array.from(document.querySelectorAll(".analytics-task-chart[open]"),
                                          item => item.dataset.activityKey));
    for (const item of updatedAnalytics.querySelectorAll(".analytics-task-chart")) {
        item.open = openTrends.has(item.dataset.activityKey);
    }
    for (const observer of analyticsObservers.splice(0)) observer.disconnect();
    document.querySelector("#analytics-panel").replaceWith(updatedAnalytics);
}

async function moveGoal(source, anchor, position, restoreFocus = false) {
    if (reorderingGoals) return;
    reorderingGoals = true;
    const feedback = goalsEditor.querySelector("#goal-save-feedback");
    try {
        await targetQueue;
        const day = week.dataset.viewDay;
        const body = new URLSearchParams({
            action: "reorder_goal", day, view_day: day,
            goal_key: source.dataset.orderKey, anchor: anchor.dataset.orderKey, position
        });
        const response = await fetch("/", {method: "POST", body});
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        if (!response.ok) {
            feedback.textContent = page.querySelector("#goal-save-feedback")?.textContent
                || "Could not save this order.";
            return;
        }
        const current = new Map(orderedGoalRows().map(row => [row.dataset.orderKey, row]));
        const keys = Array.from(page.querySelectorAll("#edit-goals-panel tr[data-order-key]"),
                                row => row.dataset.orderKey);
        const summary = page.querySelector("#weekly-goals-panel");
        const analytics = page.querySelector("#analytics-panel");
        if (!summary || !analytics || keys.length !== current.size || keys.some(key => !current.has(key))) {
            throw new Error("Unexpected goal list");
        }
        const table = source.parentElement;
        table.append(...keys.map(key => current.get(key)));
        document.querySelector("#weekly-goals-panel").replaceWith(summary);
        replaceAnalyticsPanel(analytics);
        showPlannerView();
        feedback.textContent = "Order saved.";
        if (restoreFocus) source.querySelector(".goal-drag-handle").focus({preventScroll: true});
    } catch {
        feedback.textContent = "Could not refresh the order. Reload the page to check whether it was saved.";
    } finally {
        reorderingGoals = false;
    }
}

goalsEditor.addEventListener("dragstart", (event) => {
    const handle = event.target.closest(".goal-drag-handle");
    if (!handle) return;
    if (reorderingGoals) {
        event.preventDefault();
        return;
    }
    goalDrag = handle.closest("tr");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", goalDrag.dataset.orderKey);
});
goalsEditor.addEventListener("dragover", (event) => {
    const target = goalDropTarget(event);
    clearGoalDropLine();
    if (!target) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    goalDropLine = target.line;
    goalDropLine.classList.add("goal-drop-" + target.position);
});
goalsEditor.addEventListener("dragend", () => {
    goalDrag = null;
    clearGoalDropLine();
});
goalsEditor.addEventListener("drop", (event) => {
    const target = goalDropTarget(event);
    clearGoalDropLine();
    if (!target) return;
    event.preventDefault();
    moveGoal(goalDrag, target.anchor, target.position);
});
goalsEditor.addEventListener("keydown", (event) => {
    const handle = event.target.closest(".goal-drag-handle");
    if (!handle || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const source = handle.closest("tr");
    const siblings = orderedGoalRows().filter(row => row.dataset.orderParent === source.dataset.orderParent);
    const up = event.key === "ArrowUp";
    const anchor = siblings[siblings.indexOf(source) + (up ? -1 : 1)];
    if (anchor) moveGoal(source, anchor, up ? "before" : "after", true);
});


goalsEditor.addEventListener("submit", (event) => {
    if (!pendingTargets) return;
    event.preventDefault();
    const form = event.target;
    const button = event.submitter;
    targetQueue.then(() => form.requestSubmit(button || undefined));
});

goalsEditor.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches("[data-inline-goal]")) {
        event.preventDefault();
        event.target.blur();
    }
});

goalsEditor.addEventListener("change", (event) => {
    const input = event.target.closest("[data-inline-goal]");
    if (!input || input.value === (input.dataset.pending ?? input.dataset.saved)) return;
    if (!input.reportValidity()) return;
    const value = input.value;
    const feedback = goalsEditor.querySelector("#goal-save-feedback");
    const day = week.dataset.viewDay;
    input.dataset.pending = value;
    pendingTargets += 1;
    targetQueue = targetQueue.then(async () => {
        try {
            const body = new URLSearchParams({
                action: "set_goal_target", day, view_day: day,
                goal_key: input.dataset.inlineGoal, goal_target: value
            });
            const response = await fetch("/", {method: "POST", body});
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            if (!response.ok) {
                feedback.textContent = page.querySelector("#goal-save-feedback")?.textContent
                    || "Could not save this target.";
                return;
            }
            const updatedGoals = page.querySelector("#weekly-goals-panel");
            if (!updatedGoals) throw new Error("Invalid response");
            document.querySelector("#weekly-goals-panel").replaceWith(updatedGoals);
            replaceAnalyticsPanel(page.querySelector("#analytics-panel"));
            showPlannerView();
            input.dataset.saved = value;
            feedback.textContent = "Target saved.";
        } catch {
            feedback.textContent = "Could not save this target. Try again.";
        } finally {
            if (input.dataset.pending === value) delete input.dataset.pending;
            pendingTargets -= 1;
        }
    });
});
goalsEditor.addEventListener("change", (event) => {
    const field = event.target.closest("[data-goal-unit]");
    if (!field) return;
    const target = field.closest("[data-goal-row]").querySelector("[data-goal-target]");
    target.value = "";
    target.max = field.value === "time" ? "10080" : "1000";
});

activityChoice.addEventListener("change", () => {
    const option = activityChoice.selectedOptions[0];
    const isCustom = option.value === "custom";
    const fields = editorForm.elements;
    const name = fields.namedItem("name");
    customName.hidden = !isCustom;
    name.required = isCustom;
    name.value = option.dataset.name || "";
    fields.namedItem("category").value = option.dataset.category || "other";
    fields.namedItem("duration").value = option.dataset.duration || 60;
    if (isCustom) name.focus();
});

function openEditor(button) {
    editorGrid = button.closest(".week-grid");
    const adding = button.matches(".week-add");
    const fields = editorForm.elements;
    const cell = button.closest("td");
    editorContext = {
        action: adding ? "add" : "edit_time",
        day: adding ? cell.dataset.date : button.dataset.source,
        id: button.dataset.id || "",
        period: adding ? cell.dataset.period : ""
    };
    editor.querySelector("h2").textContent = adding ? "Add activity" : button.dataset.name;
    editor.querySelector("#week-editor-new").hidden = !adding;
    editorForm.reset();
    customName.hidden = true;
    activityChoice.disabled = !adding;
    fields.namedItem("name").required = false;
    fields.namedItem("name").disabled = !adding;
    fields.namedItem("category").disabled = !adding;
    fields.namedItem("category").value = "other";
    fields.namedItem("duration").value = button.dataset.duration || 60;
    editorError.textContent = "";
    editor.showModal();
    (adding ? activityChoice : fields.namedItem("duration")).focus();
}

editor.querySelector("#week-editor-cancel").addEventListener("click", () => editor.close());
editorForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving) return;
    const values = Object.fromEntries(new FormData(editorForm));
    const saved = await saveWeek({...values, ...editorContext}, editorGrid, editorError);
    if (saved && editor.open) editor.close();
});

function highlight(target, mode = "drop-target") {
    highlighted?.classList.remove("drop-target", "drop-before", "drop-after");
    highlighted = target;
    highlighted?.classList.add(mode);
}

function dropDestination(event) {
    if (!dragged) return null;
    const cell = event.target.closest("td[data-date]");
    if (!cell || !event.currentTarget.contains(dragged)) return null;
    if (cell === dragged.closest("td")) {
        const anchor = event.target.closest(".week-activity");
        if (!anchor || anchor === dragged) return null;
        const rect = anchor.getBoundingClientRect();
        const position = event.clientY < rect.top + rect.height / 2 ? "before" : "after";
        return {cell, anchor, position};
    }
    if (dragged.dataset.complete === "true" || cell.dataset.period === "Unscheduled") return null;
    return {cell};
}

for (const grid of grids) {
    grid.addEventListener("dragstart", (event) => {
        const activity = event.target.closest("[draggable=true]");
        if (!activity || saving) {
            event.preventDefault();
            return;
        }
        dragged = activity;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", activity.dataset.id);
    });

    grid.addEventListener("dragover", (event) => {
        const target = dropDestination(event);
        if (!target || saving) {
            highlight(null);
            return;
        }
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        highlight(target.anchor || target.cell, target.anchor ? "drop-" + target.position : "drop-target");
    });

    grid.addEventListener("dragend", () => {
        dragged = null;
        highlight(null);
    });

    grid.addEventListener("drop", (event) => {
        const target = dropDestination(event);
        if (!target || saving) return;
        event.preventDefault();
        const fields = dragged.dataset.goalTask === "true"
            ? {
                action: "add",
                day: target.cell.dataset.date,
                name: dragged.dataset.name,
                category: dragged.dataset.category,
                duration: dragged.dataset.duration,
                period: target.cell.dataset.period,
                ...(dragged.dataset.goalSplitId ? {
                    goal_split_id: dragged.dataset.goalSplitId,
                    goal_split_part: dragged.dataset.goalSplitPart,
                    goal_split_count: dragged.dataset.goalSplitCount,
                    goal_split_total: dragged.dataset.goalSplitTotal,
                    goal_split_scope: dragged.dataset.goalSplitScope,
                    goal_split_goal: dragged.dataset.goalSplitGoal
                } : {})
            }
            : {
                day: dragged.dataset.source,
                id: dragged.dataset.id,
                period: target.cell.dataset.period
            };
        if (dragged.dataset.goalTask === "true") {
            saveWeek(fields, grid);
        } else if (target.anchor) {
            saveWeek({...fields, action: "reorder", anchor: target.anchor.dataset.id, position: target.position}, grid);
        } else {
            saveWeek({...fields, action: "drop", target_day: target.cell.dataset.date}, grid);
        }
    });

    grid.addEventListener("click", (event) => {
        const button = event.target.closest(
            ".goal-split, .goal-split-confirm, .goal-split-cancel, .goal-merge, "
            + ".week-delete, .week-check, .week-time, .week-add"
        );
        if (!button || saving) return;
        if (button.matches(".goal-split")) {
            const actions = button.closest(".goal-card-actions");
            const form = actions.querySelector(".goal-split-form");
            form.hidden = false;
            button.hidden = true;
            button.setAttribute("aria-expanded", "true");
            form.querySelector("input").focus();
        } else if (button.matches(".goal-split-cancel")) {
            const actions = button.closest(".goal-card-actions");
            actions.querySelector(".goal-split-form").hidden = true;
            const splitButton = actions.querySelector(".goal-split");
            if (splitButton) {
                splitButton.hidden = false;
                splitButton.setAttribute("aria-expanded", "false");
            }
        } else if (button.matches(".goal-split-confirm")) {
            const card = button.closest(".goal-task-card");
            const count = Number(card.querySelector(".goal-split-count").value);
            if (!Number.isInteger(count) || count < 2 || count > 20
                    || count > Number(card.dataset.duration)) {
                document.getElementById(grid.dataset.feedback).textContent =
                    `Enter a whole number from 2 to ${Math.min(20, Number(card.dataset.duration))}.`;
                return;
            }
            saveWeek({
                action: "split_goal",
                day: grid.dataset.viewDay,
                split_goal: card.dataset.goalSplitGoal || button.closest(".goal-card-actions")
                    .querySelector(".goal-split").dataset.goal,
                split_scope: card.dataset.goalSplitScope
                    || button.closest(".goal-card-actions").querySelector(".goal-split").dataset.scope,
                split_count: String(count),
                split_parent_id: card.dataset.goalSplitId || "",
                split_parent_part: card.dataset.goalSplitPart || ""
            }, grid);
        } else if (button.matches(".goal-merge")) {
            saveWeek({
                action: "merge_goal",
                day: grid.dataset.viewDay,
                split_goal: button.dataset.goal,
                split_scope: button.dataset.scope,
                split_id: button.dataset.splitId
            }, grid);
        } else if (button.matches(".week-delete")) {
            saveWeek({action: "remove", day: button.dataset.source, id: button.dataset.id}, grid);
        } else if (button.matches(".week-check")) {
            saveWeek({action: "toggle_complete", day: button.dataset.source, id: button.dataset.id}, grid);
        } else {
            openEditor(button);
        }
    });
}

async function saveWeek(fields, grid, errorTarget) {
    const body = new URLSearchParams({...fields, view_day: grid.dataset.viewDay});
    if (grid.dataset.template) body.set("template", "1");
    const feedback = document.getElementById(grid.dataset.feedback);
    saving = true;
    highlight(null);
    try {
        const response = await fetch("/", {method: "POST", body});
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const updatedFeedback = page.getElementById(grid.dataset.feedback);
        const updatedTables = Array.from(grids, current => page.querySelector("#" + current.id + " table"));
        const updatedScheduleBacklog = page.querySelector("#schedule-backlog");
        const updatedTemplateBacklog = page.querySelector("#template-backlog");
        const updatedChoices = page.querySelector("#week-activity-choice");
        const updatedGoals = page.querySelector("#weekly-goals-panel");
        const updatedAnalytics = page.querySelector("#analytics-panel");
        if (!updatedFeedback || updatedTables.some(table => !table) || !updatedScheduleBacklog
                || !updatedTemplateBacklog
                || !updatedChoices || !updatedGoals || !updatedAnalytics) {
            throw new Error("Invalid response");
        }
        if (!response.ok) {
            if (errorTarget) {
                errorTarget.textContent = updatedFeedback.textContent;
            } else {
                feedback.replaceChildren(...updatedFeedback.childNodes);
            }
            return false;
        }
        const vertical = window.scrollY;
        for (const [index, current] of Array.from(grids).entries()) {
            const horizontal = current.scrollLeft;
            current.replaceChildren(updatedTables[index]);
            if (current.id === "template-grid") current.append(updatedTemplateBacklog);
            else current.append(updatedScheduleBacklog);
            current.scrollLeft = horizontal;
        }
        activityChoice.replaceChildren(...updatedChoices.children);
        document.querySelector("#weekly-goals-panel").replaceWith(updatedGoals);
        replaceAnalyticsPanel(updatedAnalytics);
        showPlannerView();
        feedback.replaceChildren(...updatedFeedback.childNodes);
        window.scrollTo({top: vertical, behavior: "instant"});
        return true;
    } catch {
        (errorTarget || feedback).textContent = "Could not refresh the schedule. Reload the page to check whether the change was saved.";
        return false;
    } finally {
        saving = false;
    }
}
</script>"""


class App(BaseHTTPRequestHandler):
    def page(self, day, error="", status=200):
        with DATA_LOCK:
            state = load()
            if ensure_goal_start_dates(state):
                save(state)
        content = render(state, day, error).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def local_host(self):
        return self.headers.get("Host") in {
            f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"
        }

    def do_GET(self):
        if not self.local_host():
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path != "/":
            self.send_error(404)
            return
        try:
            day = date.fromisoformat(parse_qs(url.query).get("day", [date.today().isoformat()])[0])
            if not 1900 <= day.year <= 9998:
                raise ValueError
        except ValueError:
            self.page(date.today(), "Choose a valid date.", 400)
            return
        self.page(day)

    def do_POST(self):
        if not self.local_host():
            self.send_error(403)
            return
        if urlsplit(self.path).path != "/":
            self.send_error(404)
            return
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            self.send_error(403)
            return
        raw_length = self.headers.get("Content-Length", "")
        if not raw_length.isascii() or not raw_length.isdecimal() or len(raw_length) > 5:
            self.send_error(400)
            return
        length = int(raw_length)
        if not 0 < length <= 16384:
            self.send_error(400)
            return
        day = date.today()
        response_day = day
        try:
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            candidate = date.fromisoformat(fields.get("day", [""])[0])
            if not 1900 <= candidate.year <= 9998:
                raise ValueError
            day = candidate
            response_day = day
            inplace = fields.get("action", [""])[0] in {
                "drop", "reorder", "remove", "add", "edit_time", "toggle_complete",
                "set_goal_target", "reorder_goal", "split_goal", "merge_goal",
            } and "view_day" in fields
            if inplace:
                view_day = date.fromisoformat(fields["view_day"][0])
                if not 1900 <= view_day.year <= 9998:
                    raise ValueError
                response_day = view_day
            with DATA_LOCK:
                state = load()
                ensure_goal_start_dates(state)
                if fields.get("template") == ["1"]:
                    destination = apply_template_change(state, day, fields)
                else:
                    action = fields.get("action", [""])[0]
                    if action in CALENDAR_ACTIONS or action in {"split_goal", "merge_goal"}:
                        project_week(state, day)
                        if action in {"move", "drop"} and "target_day" in fields:
                            project_week(state, date.fromisoformat(fields["target_day"][0]))
                    destination = apply_change(state, day, fields)
                save(state)
        except ValidationError as error:
            self.page(response_day, str(error), 400)
            return
        except ValueError:
            self.page(response_day, "Check the date, time, and number of minutes.", 400)
            return
        if inplace:
            self.page(response_day)
            return
        self.send_response(303)
        action = fields.get("action", [""])[0]
        anchor = {"drop": "#weekly", "edit_goals": "#edit-goals", "set_week_goal_target": "#weekly-goals"}.get(action, "#weekly")
        self.send_header("Location", "/?" + urlencode({"day": destination.isoformat()}) + anchor)
        self.end_headers()


def main():
    parser = argparse.ArgumentParser(description="Personal Time Planner")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), App) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        print(f"Personal Time Planner is running at {address}", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
