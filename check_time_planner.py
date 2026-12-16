import importlib.util
from datetime import date, timedelta
from io import BytesIO
import json
from html import unescape
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlencode

spec = importlib.util.spec_from_file_location("planner", Path(__file__).with_name("time_planner.py"))
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)

class Connection:
    def __init__(self, request):
        self.request = BytesIO(request)
        self.response = BytesIO()
    def makefile(self, *args):
        return self.request
    def sendall(self, data):
        self.response.write(data)

with TemporaryDirectory() as temp:
    planner.DATA = Path(temp) / "data.json"
    assert planner.duration_text(59) == "59 min"
    assert planner.duration_text(60) == "60 min"
    assert planner.duration_text(61) == "1 h 1 min"
    assert planner.duration_text(120) == "2 h"
    initial = planner.load()
    assert any(row["name"] == "Basketball" for day_plan in initial["days"].values()
               for row in day_plan["activities"])
    planner.save({"days": {}, "budgets": {"study": 120}})
    day = "2026-12-12"
    def send(method, path, body=b"", host="127.0.0.1:8765", headers=""):
        request = (f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n"
                   f"Content-Length: {len(body)}\r\n{headers}\r\n").encode() + body
        conn = Connection(request)
        planner.App(conn, ("127.0.0.1", 1), SimpleNamespace(server_port=8765))
        return conn.response.getvalue().decode()
    def page():
        return send("GET", f"/?day={day}")
    def post(action, **fields):
        body = urlencode(dict(day=day, action=action, **fields)).encode()
        assert "303" in send("POST", "/", body).splitlines()[0]
        return page()

    navigation = page()
    goal_start_date_default = planner.default_goal_start_date()
    assert planner.load()["goal_start_date_default"] == goal_start_date_default
    old_goal_state = {"weekly_goals": {"Basketball": {"unit": "count", "count": [0, None, 5]}}}
    assert planner.ensure_goal_start_dates(old_goal_state)
    assert old_goal_state["weekly_goals"]["Basketball"]["start_date"] == goal_start_date_default
    assert not planner.ensure_goal_start_dates(old_goal_state)
    assert 'class="week-nav-button week-nav-arrow"' in navigation
    assert navigation.index('id="schedule-grid"') < navigation.index('id="export-week-image"')
    assert 'class="week-export-actions"><button type="button" id="export-week-image">Export image</button>' in navigation
    assert 'weekly-plan-${monday}.png' in navigation
    assert f'href="/?day={date.fromisoformat(day) - timedelta(days=7)}"\n aria-label="Previous week"' in navigation
    assert '<a class="week-nav-button" href="/">Today</a>' in navigation
    assert f'href="/?day={date.fromisoformat(day) + timedelta(days=7)}"\n aria-label="Next week"' in navigation
    assert '<span aria-hidden="true">←</span>' in navigation
    assert '<span aria-hidden="true">→</span>' in navigation
    assert (f'<input id="week-date" type="date" name="day" value="{day}" required>'
            in navigation)
    assert 'method="get" class="week-date-picker"' in navigation
    assert '>Jump to week<input' in navigation
    picked_date = send("GET", "/?day=2026-12-21")
    assert 'value="2026-12-21"' in picked_date
    goals_nav = navigation.split('id="weekly-goals-panel"', 1)[1].split("</nav>", 1)[0]
    assert goals_nav.count('class="week-nav-button week-nav-arrow"') == 2
    assert f'/?day={date.fromisoformat(day) - timedelta(days=7)}#weekly-goals' in goals_nav
    assert f'/?day={date.fromisoformat(day) + timedelta(days=7)}#weekly-goals' in goals_nav
    assert '<a class="week-nav-button" href="/#weekly-goals">Today</a>' in goals_nav
    assert '<form action="/#weekly-goals" method="get" class="week-date-picker">' in goals_nav
    assert 'id="goals-week-date" type="date" name="day" value="2026-12-21"' in picked_date
    today = date.today()
    today_grid = planner.week_overview(
        {"days": {}}, planner.start_of_week(today), today
    )
    assert 'class="today"' in today_grid
    prior_week = planner.start_of_week(today) - timedelta(days=7)
    for offset in range(7):
        assert today_grid.count(f'data-day-available="{offset}"') == 1
    prior_grid = planner.week_overview({"days": {}}, prior_week, prior_week)
    assert prior_grid.count('class="past"') == 7 and 'class="today"' not in prior_grid
    future_week = planner.start_of_week(today) + timedelta(days=7)
    future_grid = planner.week_overview({"days": {}}, future_week, future_week)
    assert 'class="past"' not in future_grid and 'class="today"' not in future_grid
    assert ".week-grid th a { display: block; color: var(--ink); }" in navigation
    assert ".week-grid th a small { color: inherit; }" in navigation
    assert ".week-grid th a.today { color: var(--blue);" in navigation

    assert "Weekly time budget" not in page() and "day-panel" not in page()
    assert page().split("</table>", 1)[0].count('scope="col"') == 8
    assert 'scope="row">Before bed' not in page()
    legacy_day = planner.new_day()
    legacy_day["activities"] = [{**planner.activity("Late reading", "growth", 15), "period": "Before bed"}]
    legacy_state = {"days": {day: legacy_day}}
    legacy_html = planner.render(legacy_state, date.fromisoformat(day))
    evening_row = legacy_html.split('scope="row">Evening', 1)[1].split("</tr>", 1)[0]
    assert "Late reading" in evening_row and 'scope="row">Before bed' not in legacy_html
    assert "var(--card-accent) 38%" in legacy_html
    post("sample")
    assert "Basketball" in page()
    rows = json.loads(planner.DATA.read_text())["days"][day]["activities"]
    breakfast, basketball, _, study = rows
    post("finish", id=breakfast["id"], actual_start="08:00", actual_length=60)
    result = post("finish", id=basketball["id"], actual_start="09:00", actual_length=150)
    schedule, _ = planner.schedule(planner.load()["days"][day])
    assert schedule[basketball["id"]][:2] == (540, 690)
    assert schedule[study["id"]][:2] == (750, 810)
    assert "Needs rescheduling" in post("hours", start="08:00", end="13:00")
    post("add", name="Appointment", category="other", duration=30, fixed="11:00")
    assert any("overlaps with" in warning for warning in planner.schedule(planner.load()["days"][day])[1])
    result = post("finish", id=study["id"], actual_start="12:00", actual_length=40)
    assert planner.weekly_totals(planner.load(), date.fromisoformat(day))[1]["study"] == 40
    post("undo", id=study["id"])
    assert planner.weekly_totals(planner.load(), date.fromisoformat(day))[1]["study"] == 0
    drop = urlencode(dict(action="drop", day=day, id=study["id"],
                          target_day="2026-12-13", period="Afternoon", view_day=day)).encode()
    result = send("POST", "/", drop)
    assert "200" in result.splitlines()[0] and "Location:" not in result
    assert f'data-view-day="{day}"' in result
    assert json.loads(planner.DATA.read_text())["days"]["2026-12-13"]["activities"][0]["id"] == study["id"]
    assert 'aria-label="Delete Gen AI Course"' in result
    remove = urlencode(dict(action="remove", day="2026-12-13", id=study["id"], view_day=day)).encode()
    removed = send("POST", "/", remove)
    assert "200" in removed.splitlines()[0] and "Location:" not in removed
    assert 'aria-label="Delete Gen AI Course"' not in removed
    assert json.loads(planner.DATA.read_text())["days"]["2026-12-13"]["activities"] == []
    added = send("POST", "/", urlencode(dict(
        action="add", day=day, view_day=day, name="Upper-body workout",
        period="Evening", duration=90, category="basketball", color="#7A3CD1")).encode())
    assert "200" in added.splitlines()[0] and "Location:" not in added
    assert 'aria-label="Edit duration for Upper-body workout"' in added
    assert 'style="--activity-color: #7a3cd1"' in added
    schedule_dialog = added.split('<dialog id="week-editor"', 1)[1].split("</dialog>", 1)[0]
    assert 'type="color"' not in schedule_dialog
    assert '<select name="category">' not in schedule_dialog
    assert '<input type="hidden" name="category" value="other">' in schedule_dialog
    assert 'class="week-add"' in added
    assert 'id="week-activity-choice"' in added
    assert 'data-name="Basketball" data-category="basketball" data-duration="90"' in added
    assert '<option value="custom">Custom activity…</option>' in added
    assert 'data-name="Appointment" data-category="other" data-duration="30"' in added
    workout = json.loads(planner.DATA.read_text())["days"][day]["activities"][-1]
    edited = send("POST", "/", urlencode(dict(
        action="edit_time", day=day, view_day=day, id=workout["id"],
        duration=75)).encode())
    assert "200" in edited.splitlines()[0] and "1 h 15 min</button>" in edited
    updated = json.loads(planner.DATA.read_text())["days"][day]["activities"][-1]
    assert updated == {**workout, "duration": 75}
    assert updated["period"] == "Evening" and updated["fixed"] is None
    assert updated["color"] == "#7a3cd1"
    invalid_color = urlencode(dict(action="edit_time", day=day, view_day=day,
                                   id=workout["id"], duration=75, color="red")).encode()
    assert "400" in send("POST", "/", invalid_color).splitlines()[0]
    reset_color = urlencode(dict(action="edit_time", day=day, view_day=day,
                                 id=workout["id"], duration=75, color="")).encode()
    assert 'style="--activity-color: #7a3cd1"' not in send("POST", "/", reset_color)
    assert "Planned start (optional)" not in edited
    check = urlencode(dict(action="toggle_complete", day=day, id=workout["id"], view_day=day)).encode()
    checked = send("POST", "/", check)
    assert 'aria-pressed="true" aria-label="Undo completion: Upper-body workout"' in checked
    checked_row = json.loads(planner.DATA.read_text())["days"][day]["activities"][-1]
    assert checked_row["checked_off"] and checked_row["actual"] is None
    assert '<tr class="goal-group"><th colspan="3"><span class="goal-group-label">Strength Training</span></th></tr>' in checked
    assert 'aria-label="Strength Training weekly target"' not in checked
    assert '<th scope="row">Total</th><td>17 h 30 min</td>' in checked
    assert '<tr class="goal-child"><th scope="row">Upper-body workout</th><td>–</td><td class="goal-progress">1 h 15 min</td>' in checked
    assert '<tr class="goal-child"><th scope="row">Lower-body workout</th><td>–</td><td class="goal-progress pending">0 min</td>' in checked
    assert '<td class="goal-progress pending">2 h 45 min</td></tr></tfoot>' in checked
    assert '>Completed<' not in checked.split('id="schedule-grid"', 1)[1].split("</table>", 1)[0]
    analytics = checked.split('id="analytics-panel"', 1)[1].split('id="edit-goals-panel"', 1)[0]
    series = json.loads(unescape(re.search(r'data-series="([^"]+)"', analytics).group(1)))
    assert len(series) == 1 and series[-1]["completed_count"] == 3 and series[-1]["completed_minutes"] == 225
    assert series[-1]["planned_count"] is None and series[-1]["planned_minutes"] == 1050
    assert series[-1]["completed_time"] == "3 h 45 min"
    assert "Charts show each week separately;" in analytics
    assert '<span class="analytics-actual">Times completed this week</span>' in analytics
    assert '<span class="analytics-count-target">Times target</span>' in analytics
    assert '<span class="analytics-hours">Hours completed this week</span>' in analytics
    assert '<span class="analytics-time-target">Hours target</span>' in analytics
    assert '{key: "planned", metric: "count", color: "#176649", dash: [7, 4]' in checked
    assert '{key: "planned", metric: "minutes", color: "#2054b4", dash: [7, 4]' in checked
    assert analytics.index("Weekly overview") < analytics.index("Activity trends")
    for scope in ("analytics-weeks", "analytics-task-charts"):
        assert analytics.count(f'data-analytics-details="expand" aria-controls="{scope}"') == 2
        assert analytics.count(f'data-analytics-details="collapse" aria-controls="{scope}"') == 2
    assert 'class="analytics-tooltip" role="tooltip" aria-live="polite" hidden' in analytics
    assert "analytics-reading" not in analytics and 'id="analytics-metric"' not in analytics
    assert '<span class="analytics-plan">Planned</span>' in analytics
    assert '<span class="analytics-actual">Completed</span>' in analytics
    basketball_trend = analytics.split('data-activity-key="basketball"', 1)[1].split("</details>", 1)[0]
    basketball_series = json.loads(unescape(re.search(r'data-series="([^"]+)"', basketball_trend).group(1)))
    assert basketball_series[-1]["planned_count"] is None and basketball_series[-1]["completed_count"] == 1
    assert basketball_series[-1]["planned_minutes"] == 450 and basketball_series[-1]["completed_minutes"] == 90
    workout_trend = analytics.split('data-activity-key="upper-body workout"', 1)[1].split("</details>", 1)[0]
    workout_series = json.loads(unescape(re.search(r'data-series="([^"]+)"', workout_trend).group(1)))
    assert workout_series[-1]["planned_minutes"] is None and workout_series[-1]["completed_minutes"] == 75
    key = planner.start_of_week(date.fromisoformat(day))
    assert f'data-default-week="analytics-week-{key}"' in analytics
    assert f'id="analytics-week-{key}" class="analytics-week" open' in analytics
    assert len(re.findall(r'class="analytics-week" open', analytics)) == 1
    assert '<th scope="row">Basketball</th><td>7 h 30 min</td><td>1 h 30 min</td>' in analytics
    assert 'aria-label="Basketball progress" aria-valuetext="20%"' in analytics
    assert 'aria-label="Dec 7–Dec 13, 2026 progress" aria-valuetext="2%"' in analytics
    assert 'aria-label="No positive target"' in analytics
    assert 'value="100" aria-label="Test progress" aria-valuetext="150%"' in planner.analytics_progress(1.5, "Test progress")
    assert "Scheduled activities" not in analytics
    assert "Task details for" not in analytics
    assert "Progress against weekly goals" in analytics
    assert "Log time" not in analytics and "2 h 30 min" not in basketball_trend
    assert 'action="/#analytics"' in analytics

    def checked_activity(name, duration):
        row = planner.activity(name, "basketball", duration)
        row["checked_off"] = True
        return row

    cumulative_state = {
        "days": {
            "2026-12-07": {"activities": [checked_activity("Basketball", 60),
                                           checked_activity("Untracked old task", 15)]},
            "2026-12-09": {"activities": [checked_activity("Basketball", 360)]},
            "2026-12-14": {"activities": [checked_activity("Basketball", 30)]},
        },
        "goal_start_date_default": "2026-12-08",
        "weekly_goals": {
            "Basketball": {"unit": "time", "target": 450, "start_date": "2026-12-09"}
        },
    }
    cumulative_html = planner.analytics_panel(
        cumulative_state, date(2026, 12, 14), date(2026, 12, 14)
    )
    cumulative_series = json.loads(
        unescape(re.search(r'data-series="([^"]+)"', cumulative_html).group(1))
    )
    assert len(cumulative_series) == 2
    assert cumulative_series[0]["completed_minutes"] == 360
    assert cumulative_series[-1]["completed_minutes"] == 30
    assert cumulative_series[-1]["completed_time"] == "30 min"
    basketball_trend = cumulative_html.split(
        'data-activity-key="basketball"', 1
    )[1].split("</details>", 1)[0]
    basketball_series = json.loads(
        unescape(re.search(r'data-series="([^"]+)"', basketball_trend).group(1))
    )
    assert basketball_series[0]["completed_minutes"] == 360
    assert basketball_series[-1]["completed_minutes"] == 30
    assert basketball_series[0]["planned_minutes"] == 450
    assert basketball_series[-1]["planned_minutes"] == 450
    assert '<th scope="row">Basketball</th><td>7 h 30 min</td><td>6 h</td>' in cumulative_html
    assert '<th scope="row">Basketball</th><td>7 h 30 min</td><td>30 min</td>' in cumulative_html
    mixed_unit_state = {
        "days": {
            "2026-12-14": {"activities": [checked_activity("Basketball", 120),
                                           checked_activity("Gen AI", 15)]},
        },
        "goal_start_date_default": "2026-12-07",
        "weekly_goals": {
            "Basketball": {"unit": "count", "target": 5, "start_date": "2026-12-07"},
            "Gen AI": {"unit": "time", "target": 120, "start_date": "2026-12-07"},
        },
    }
    mixed_unit_html = planner.analytics_panel(
        mixed_unit_state, date(2026, 12, 14), date(2026, 12, 14)
    )
    mixed_unit_series = json.loads(
        unescape(re.search(r'data-series="([^"]+)"', mixed_unit_html).group(1))
    )
    assert mixed_unit_series[-1]["completed_count"] == 2
    assert mixed_unit_series[-1]["completed_minutes"] == 15
    assert mixed_unit_series[-1]["completed_time"] == "15 min"
    basketball_trend = mixed_unit_html.split(
        'data-activity-key="basketball"', 1
    )[1].split("</details>", 1)[0]
    basketball_series = json.loads(
        unescape(re.search(r'data-series="([^"]+)"', basketball_trend).group(1))
    )
    assert basketball_series[-1]["completed_count"] == 1
    assert basketball_series[-1]["completed_minutes"] == 0
    empty_current_week = {
        **cumulative_state,
        "days": {key: value for key, value in cumulative_state["days"].items()
                 if key != "2026-12-14"},
    }
    empty_week_html = planner.analytics_panel(
        empty_current_week, date(2026, 12, 14), date(2026, 12, 14)
    )
    empty_week_series = json.loads(
        unescape(re.search(r'data-series="([^"]+)"', empty_week_html).group(1))
    )
    assert empty_week_series[-1]["completed_count"] == 0
    assert empty_week_series[-1]["completed_minutes"] == 0

    unchecked = send("POST", "/", check)
    assert 'aria-pressed="false" aria-label="Mark complete: Upper-body workout"' in unchecked
    goals = {"action": "edit_goals", "day": day}
    for index, (name, defaults, _) in enumerate(planner.WEEKLY_GOALS):
        if name in planner.GOAL_GROUPS:
            continue
        goals[f"unit_{index}"] = "count" if name in {"Strength Training", "Lower-body workout"} else "time"
        goals[f"target_{index}"] = {"Strength Training": 3, "Upper-body workout": 120, "Lower-body workout": 2}.get(
            name, defaults if defaults is not None else "")
    legacy = {"weekly_goals": {"Basketball": {"unit": "count", "count": [0, None, 5]}}}
    assert planner.goal_settings(legacy, "Basketball", 450) == {
        "unit": "count", "target": 0, "start_date": goal_start_date_default
    }
    legacy["weekly_goals"]["Basketball"]["count"][1] = 4
    assert planner.goal_settings(legacy, "Basketball", 450)["target"] == 4
    saved_goals = send("POST", "/", urlencode(goals).encode())
    assert "303" in saved_goals.splitlines()[0] and "#edit-goals" in saved_goals
    counted = send("POST", "/", check)
    assert '<tr class="goal-child"><th scope="row">Upper-body workout</th><td>2 h</td><td class="goal-progress pending">1 h 15 min</td>' in counted
    assert '<td class="goal-progress pending">2 h 45 min + 0 times</td></tr></tfoot>' in counted
    assert '<th scope="row">Total</th><td>19 h 30 min + 2 times</td>' in counted
    assert 'id="edit-goals-panel"' in counted
    assert counted.count('class="quiet goal-edit"') == len(planner.WEEKLY_GOALS) - len(planner.GOAL_GROUPS)
    assert 'name="edit_goal_group"' in counted
    assert "Heavy overtime" not in counted
    counted_analytics = counted.split('id="analytics-panel"', 1)[1]
    assert '<span>2 times · 19 h 30 min</span><strong>0 times · 2 h 45 min</strong>' in counted_analytics
    lower_trend = counted_analytics.split('data-activity-key="lower-body workout"', 1)[1].split("</details>", 1)[0]
    assert 'data-analytics-unit="count"' in lower_trend
    lower_series = json.loads(unescape(re.search(r'data-series="([^"]+)"', lower_trend).group(1)))
    assert lower_series[-1]["planned_count"] == 2 and lower_series[-1]["completed_count"] == 0
    add_goal = {**goals, "goal_operation": "add", "new_goal_name": "Core workout",
                "new_goal_unit": "count", "new_goal_target": 2, "new_goal_group": "Strength Training"}
    assert "303" in send("POST", "/", urlencode(add_goal).encode()).splitlines()[0]
    assert '<tr class="goal-child"><th scope="row">Core workout</th><td>2 times</td>' in page()
    state = json.loads(planner.DATA.read_text())
    remove_goal = {"action": "edit_goals", "day": day, "goal_operation": "remove:Upper-body workout"}
    for index, (name, default, _) in enumerate(planner.goal_rows(state)):
        if name in planner.GOAL_GROUPS:
            continue
        settings = planner.goal_settings(state, name, default)
        remove_goal[f"unit_{index}"] = settings["unit"]
        remove_goal[f"target_{index}"] = settings["target"] if settings["target"] is not None else ""
    assert "303" in send("POST", "/", urlencode(remove_goal).encode()).splitlines()[0]
    removed_goal_page = page()
    assert "Remove goal: Upper-body workout" not in removed_goal_page
    assert "Edit duration for Upper-body workout" in removed_goal_page
    rename = {"action": "edit_goals", "day": day}
    state = planner.load()
    for index, (name, default, _) in enumerate(planner.goal_rows(state)):
        if name in planner.GOAL_GROUPS:
            continue
        settings = planner.goal_settings(state, name, default)
        rename[f"unit_{index}"] = settings["unit"]
        rename[f"target_{index}"] = settings["target"] if settings["target"] is not None else ""
        if name == "Basketball":
            rename[f"title_{index}"] = "Hoops"
    assert "303" in send("POST", "/", urlencode(rename).encode()).splitlines()[0]
    renamed = page()
    assert '<th scope="row">Hoops</th><td>7 h 30 min</td><td class="goal-progress pending">1 h 30 min</td>' in renamed
    assert 'data-name="Hoops"' in renamed
    def submit_goals(operation):
        state = planner.load()
        fields = {"action": "edit_goals", "day": day, "goal_operation": operation}
        for index, (name, default, _) in enumerate(planner.goal_rows(state)):
            if name in planner.GOAL_GROUPS:
                continue
            goal = planner.goal_settings(state, name, default)
            fields[f"unit_{index}"] = goal["unit"]
            fields[f"target_{index}"] = goal["target"] if goal["target"] is not None else ""
        return send("POST", "/", urlencode(fields).encode())
    before_archive = planner.load()
    assert "303" in submit_goals("archive:Basketball").splitlines()[0]
    assert "303" in submit_goals("save").splitlines()[0]
    archived = planner.load()
    assert archived["weekly_goals"]["Basketball"] == before_archive["weekly_goals"]["Basketball"]
    assert archived["days"] == before_archive["days"]
    archived_page = page()
    assert "Archived goals (1)" in archived_page and "Restore goal: Hoops" in archived_page
    assert "Hoops goal name" not in archived_page and '<th scope="row">Hoops</th>' not in archived_page
    assert "303" in submit_goals("restore:Basketball").splitlines()[0]
    assert '<th scope="row">Hoops</th><td>7 h 30 min</td><td class="goal-progress pending">1 h 30 min</td>' in page()
    changed = urlencode(dict(action="edit_goals", day=day, goal_operation="edit",
                             edit_goal_key="Basketball", edit_goal_title="Basketball practice",
                             edit_goal_unit="count", edit_goal_target=4,
                             edit_goal_start_date="2026-12-08",
                             edit_goal_group="Strength Training")).encode()
    assert "303" in send("POST", "/", changed).splitlines()[0]
    grouped = page()
    assert '<tr class="goal-child"><th scope="row">Basketball practice</th><td>4 times</td><td class="goal-progress pending">1 time</td>' in grouped
    assert planner.goal_parent(planner.load(), "Basketball") == "Strength Training"
    assert planner.load()["weekly_goals"]["Basketball"]["start_date"] == "2026-12-08"
    ungrouped = urlencode(dict(action="edit_goals", day=day, goal_operation="edit",
                               edit_goal_key="Lower-body workout", edit_goal_title="Leg day",
                               edit_goal_unit="count", edit_goal_target=2, edit_goal_group="")).encode()
    assert "303" in send("POST", "/", ungrouped).splitlines()[0]
    assert planner.goal_parent(planner.load(), "Lower-body workout") == ""
    assert '<tr><th scope="row">Leg day</th>' in page()
    assert '<option value="">No group</option>' in page()
    assert '<details class="new-goal" open>' in grouped
    assert 'data-inline-goal="Basketball" data-saved="4" value="4"' in grouped
    target_request = urlencode(dict(action="set_goal_target", day=day, view_day=day,
                                    goal_key="Basketball", goal_target=6)).encode()
    target_saved = send("POST", "/", target_request)
    assert "200" in target_saved.splitlines()[0] and "Location:" not in target_saved
    settings = planner.load()["weekly_goals"]["Basketball"]
    assert settings["target"] == 6 and settings["unit"] == "count"
    assert settings["title"] == "Basketball practice" and settings["group"] == "Strength Training"
    create_group = urlencode(dict(action="edit_goals", day=day, goal_operation="add_group",
                                  new_group_name="Learning")).encode()
    assert "303" in send("POST", "/", create_group).splitlines()[0]
    assert "400" in send("POST", "/", create_group).splitlines()[0]
    group_page = page()
    assert '<th colspan="3"><span class="goal-group-label">Learning</span></th>' in group_page
    assert group_page.count('<option value="Learning">Learning</option>') == 2
    assert 'data-name="Learning"' not in group_page
    add_to_group = urlencode(dict(action="edit_goals", day=day, goal_operation="add",
                                 new_goal_name="Python practice", new_goal_unit="count",
                                 new_goal_target=2, new_goal_group="Learning")).encode()
    assert "303" in send("POST", "/", add_to_group).splitlines()[0]
    assert '<tr class="goal-child"><th scope="row">Python practice</th><td>2 times</td>' in page()
    assert planner.goal_parent(planner.load(), "Python practice") == "Learning"
    goal_color = urlencode(dict(action="edit_goals", day=day, goal_operation="edit",
                                edit_goal_key="Basketball", edit_goal_title="Basketball practice",
                                edit_goal_unit="count", edit_goal_target=6, edit_goal_group="Strength Training",
                                color="#2644c1", use_color="on")).encode()
    assert "303" in send("POST", "/", goal_color).splitlines()[0]
    color_page = page()
    assert 'style="--activity-color: #2644c1"' in color_page
    assert 'data-color="#2644c1">Edit</button>' in color_page
    assert 'style="--goal-dot: #2644c1" title="#2644c1"></span>Basketball practice' in color_page
    assert 'style="--goal-dot: #25816e" title="#25816e"></span>Leg day' in color_page
    goal_dialog = color_page.split('<dialog id="goal-editor"', 1)[1].split("</dialog>", 1)[0]
    assert goal_dialog.count("data-swatch=") == 88
    assert goal_dialog.index('data-swatch="#2a1a4c"') < goal_dialog.index('data-swatch="#f1eff2"')
    assert 'data-swatch="#3e7cb7"' in goal_dialog
    assert 'type="range"' not in goal_dialog
    assert 'name="color" type="color"' in goal_dialog
    assert 'name="edit_goal_start_date"' in goal_dialog
    other_color = urlencode(dict(action="edit_goals", day=day, goal_operation="activity_color",
                                 color_activity="Appointment", color="#33aabb", use_color="on")).encode()
    assert "303" in send("POST", "/", other_color).splitlines()[0]
    assert 'style="--activity-color: #33aabb"' in page()
    rename_group = urlencode(dict(action="edit_goals", day=day, goal_operation="rename_group",
                                  group_key="Learning", group_title="Professional Learning")).encode()
    assert "303" in send("POST", "/", rename_group).splitlines()[0]
    renamed_group = page()
    assert 'class="goal-group-label">Professional Learning</span>' in renamed_group
    assert '<option value="Learning">Professional Learning</option>' in renamed_group
    assert '<details class="new-group" open>' in renamed_group
    edit_panel = renamed_group.split('<section id="edit-goals-panel"', 1)[1]
    assert edit_panel.index('>Professional Learning</span>') < edit_panel.index('>Python practice</th>')
    assert edit_panel.index('<summary>Add group</summary>') < edit_panel.index('<h2>Manage groups</h2>') < edit_panel.index('Delete group: Professional Learning')
    delete_group = urlencode(dict(action="edit_goals", day=day,
                                  goal_operation="delete_group:Learning")).encode()
    assert "303" in send("POST", "/", delete_group).splitlines()[0]
    ungrouped_page = page()
    assert 'class="goal-group-label">Professional Learning</span>' not in ungrouped_page
    assert '<tr><th scope="row">Python practice</th><td>2 times</td>' in ungrouped_page
    assert planner.goal_parent(planner.load(), "Python practice") == ""
    second = urlencode(dict(action="add", day=day, view_day=day, name="Core workout",
                             period="Evening", duration=45, category="basketball")).encode()
    assert "200" in send("POST", "/", second).splitlines()[0]
    state = planner.load()
    core = next(row for row in state["days"][day]["activities"] if row["name"] == "Core workout")
    before = planner.original_slots(state["days"][day])
    reorder = urlencode(dict(action="reorder", day=day, view_day=day, id=core["id"],
                              period="Evening", anchor=workout["id"], position="before")).encode()
    reordered = send("POST", "/", reorder)
    assert "200" in reordered.splitlines()[0] and "Location:" not in reordered
    assert reordered.index("<strong>Core workout</strong>") < reordered.index("<strong>Upper-body workout</strong>")
    updated_plan = planner.load()["days"][day]
    assert planner.original_slots(updated_plan) == before and core["id"] in updated_plan["week_order"]["Evening"]
    assert 'class="goal-drag-handle" draggable="true"' in page()
    move_group = urlencode(dict(action="reorder_goal", day=day, view_day=day,
                                goal_key="Strength Training", anchor="Reading", position="after")).encode()
    group_moved = send("POST", "/", move_group)
    assert "200" in group_moved.splitlines()[0] and "Location:" not in group_moved
    order = [row[0] for row in planner.goal_rows(planner.load())]
    assert order.index("Reading") < order.index("Strength Training") < order.index("Core workout")
    move_child = urlencode(dict(action="reorder_goal", day=day, view_day=day,
                                goal_key="Core workout", anchor="Basketball", position="before")).encode()
    child_moved = send("POST", "/", move_child)
    assert "200" in child_moved.splitlines()[0]
    order = [row[0] for row in planner.goal_rows(planner.load())]
    assert order.index("Core workout") + 1 == order.index("Basketball")
    invalid_move = urlencode(dict(action="reorder_goal", day=day, view_day=day,
                                   goal_key="Core workout", anchor="Reading", position="before")).encode()
    assert "400" in send("POST", "/", invalid_move).splitlines()[0]
    assert 'value="archive_group:' not in page()
    assert "303" in submit_goals("archive:Basketball").splitlines()[0]
    archive_panel = page().split('<section id="edit-goals-panel"', 1)[1]
    assert archive_panel.index("<h2>Manage groups</h2>") < archive_panel.index("<summary>Archived goals")
    assert archive_panel.index("<summary>Other activity colors") < archive_panel.index("<summary>Archived goals")
    assert 'class="archived-groups"' not in archive_panel
    assert "303" in submit_goals("restore:Basketball").splitlines()[0]
    new_goal = urlencode(dict(action="edit_goals", day=day, goal_operation="add",
                               new_goal_name="Template reading", new_goal_unit="time",
                               new_goal_target=90, color="#aa5522", use_color="on")).encode()
    assert "303" in send("POST", "/", new_goal).splitlines()[0]
    assert planner.load()["weekly_goals"]["Template reading"]["color"] == "#aa5522"
    assert planner.load()["weekly_goals"]["Template reading"]["start_date"] == goal_start_date_default
    assert 'autocomplete="off"' in page()
    assert 'class="new-goal-color"><summary>Activity color</summary>' in page()

    template_add = urlencode(dict(action="add", template=1, day=day, view_day=day,
                                   name="Template reading", period="Morning",
                                   category="growth", duration=45)).encode()
    template_response = send("POST", "/", template_add)
    assert "200" in template_response.splitlines()[0]
    assert '<a id="template-tab" href="#weekly-template">Weekly template</a>' in template_response
    template_grid = template_response.split('id="template-grid"', 1)[1].split("</table>", 1)[0]
    assert "<strong>Template reading</strong>" in template_grid and "week-check" not in template_grid
    assert 'style="--activity-color: #aa5522"' in template_grid
    assert "<strong>Template reading</strong>" not in template_response.split('id="schedule-grid"', 1)[1].split("</table>", 1)[0]
    state = planner.load()
    template_id = state["week_template"]["5"]["activities"][0]["id"]
    drag_template = urlencode(dict(action="drop", template=1, day=day, view_day=day,
                                    id=template_id, target_day="2026-12-13", period="Afternoon")).encode()
    assert "200" in send("POST", "/", drag_template).splitlines()[0]
    first_monday = planner.start_of_week(date.today()) + timedelta(days=7)
    sunday = first_monday + timedelta(days=6)
    following_sunday = sunday + timedelta(days=7)
    projected = planner.load()
    planner.project_week(projected, first_monday)
    copied = projected["days"][str(sunday)]["activities"][0]
    assert copied["id"] != template_id and copied["actual"] is None and copied["duration"] == 45
    next_page = send("GET", f"/?day={sunday}")
    assert "<strong>Template reading</strong>" in next_page.split('id="schedule-grid"', 1)[1].split("</table>", 1)[0]
    complete_copy = urlencode(dict(action="toggle_complete", day=str(sunday), view_day=str(sunday),
                                   id=copied["id"])).encode()
    assert "200" in send("POST", "/", complete_copy).splitlines()[0]
    revise = urlencode(dict(action="edit_time", template=1, day="2026-12-13", view_day=day,
                            id=template_id, duration=60)).encode()
    assert "200" in send("POST", "/", revise).splitlines()[0]
    state = planner.load()
    planner.project_week(state, following_sunday)
    assert state["days"][str(sunday)]["activities"][0]["checked_off"]
    assert state["days"][str(sunday)]["activities"][0]["duration"] == 45
    following = state["days"][str(following_sunday)]["activities"][0]
    assert following["duration"] == 60 and not planner.is_complete(following)
    assert following["id"] != copied["id"]

    monday = date(2026, 12, 14)
    fits = planner.activity("Fits", "other", 75, fixed=1230)
    fits["period"] = "Evening"
    overflow = planner.activity("Overflow task", "other", 60, fixed=1290)
    overflow["period"] = "Evening"
    crowded_plan = {"start": 480, "end": 1380, "activities": [fits, overflow]}
    crowded_state = {
        "days": {},
        "week_template": {"0": crowded_plan},
        "template_versions": {"2026-12-14": {"0": crowded_plan}},
    }
    allocation = planner.template_allocation(crowded_plan, monday)
    assert allocation["overflow"] == {overflow["id"]}
    assert "remaining" not in allocation
    crowded_page = planner.render(crowded_state, monday)
    template_table = crowded_page.split('id="template-grid"', 1)[1].split("</table>", 1)[0]
    template_queue = crowded_page.split('id="template-backlog"', 1)[1].split("</section>", 1)[0]
    assert "<strong>Fits</strong>" in template_table
    assert "<strong>Overflow task</strong>" not in template_table
    assert "<strong>Overflow task</strong>" in template_queue
    assert "min free" not in crowded_page and "Free time" not in crowded_page
    assert len(crowded_state["days"][str(monday)]["activities"]) == 1

    selected_goals = {"Basketball", "Gen AI"}
    backlog_state = {
        "days": {},
        "week_template": {"0": {
            "start": 480,
            "end": 1380,
            "activities": [planner.activity("Basketball", "basketball", 60)
                           for _ in range(4)]
            + [planner.activity("Gen AI", "study", 30)],
        }},
        "weekly_goals": {
            "Basketball": {"unit": "count", "target": 5, "title": "Basketball"},
            "Gen AI": {"unit": "time", "target": 120, "title": "Gen AI"},
        },
        "removed_goals": [name for name, _, _ in planner.WEEKLY_GOALS
                          if name not in selected_goals and name != "Strength Training"],
        "removed_groups": ["Strength Training"],
        "activity_choices": {},
    }
    backlog_cards, overages = planner.template_goal_backlog(backlog_state)
    assert [(card["name"], card["duration"]) for card in backlog_cards] == [
        ("Basketball", 60), ("Gen AI", 90)
    ]
    assert not overages
    backlog_html = planner.template_backlog_markup(backlog_state, monday)
    assert 'data-goal-task="true"' in backlog_html
    assert 'data-name="Basketball"' in backlog_html and 'data-duration="60"' in backlog_html
    assert 'data-name="Gen AI"' in backlog_html and 'data-duration="90"' in backlog_html
    assert backlog_html.count('class="goal-split"') == 1
    assert 'data-goal="Gen AI" data-scope="template"' in backlog_html
    assert 'class="goal-split-count" type="number" min="2" max="20" value="2"' in backlog_html
    assert ".goal-task-card:hover .goal-card-actions" in navigation
    assert "opacity: 0; pointer-events: none" in navigation
    assert 'class="goal-split-form" hidden' in backlog_html
    assert "window.prompt(\"How many equal parts?" not in navigation
    planner.apply_template_change(backlog_state, monday, {
        "action": ["split_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["template"], "split_count": ["2"],
    })
    split_cards, _ = planner.template_goal_backlog(
        backlog_state,
        [row for plan in backlog_state["week_template"].values() for row in plan["activities"]],
        split_scope="template", week=monday,
    )
    gen_ai_parts = [card for card in split_cards if card["goal"] == "Gen AI"]
    assert [(card["duration"], card["split_part"], card["split_count"])
            for card in gen_ai_parts] == [(45, 1, 2), (45, 2, 2)]
    split_html = planner.template_backlog_markup(backlog_state, monday)
    assert "Part 1 of 2" not in split_html and "Part 2 of 2" not in split_html
    assert 'data-goal-split-part="1"' in split_html
    assert 'data-goal-split-part="2"' in split_html
    assert split_html.count('class="goal-split"') == 2
    assert split_html.count('class="goal-merge"') == 2
    planner.apply_template_change(backlog_state, monday, {
        "action": ["split_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["template"], "split_parent_id": [gen_ai_parts[0]["split_id"]],
        "split_parent_part": [str(gen_ai_parts[0]["split_part"])], "split_count": ["3"],
    })
    nested_parts, _ = planner.template_goal_backlog(
        backlog_state,
        [row for plan in backlog_state["week_template"].values() for row in plan["activities"]],
        split_scope="template", week=monday,
    )
    nested_gen_ai_parts = [card for card in nested_parts if card["goal"] == "Gen AI"]
    assert sorted(card["duration"] for card in nested_gen_ai_parts) == [15, 15, 15, 45]
    nested_html = planner.template_backlog_markup(backlog_state, monday)
    assert nested_html.count('class="goal-split"') == 4
    assert nested_html.count('class="goal-merge"') == 4
    assert "Part 1 of" not in nested_html
    nested_state = planner.deepcopy(backlog_state)
    nested_card = next(card for card in nested_gen_ai_parts if card["duration"] == 15)
    planner.apply_template_change(nested_state, monday, {
        "action": ["add"], "day": [str(monday)], "name": [nested_card["name"]],
        "category": [nested_card["category"]], "duration": [str(nested_card["duration"])],
        "period": ["Morning"], "goal_split_id": [nested_card["split_id"]],
        "goal_split_part": [str(nested_card["split_part"])],
        "goal_split_count": [str(nested_card["split_count"])],
        "goal_split_total": [str(nested_card["split_total"])],
        "goal_split_scope": ["template"], "goal_split_goal": [nested_card["goal"]],
    })
    remaining_nested, _ = planner.template_goal_backlog(
        nested_state,
        [row for plan in nested_state["week_template"].values() for row in plan["activities"]],
        split_scope="template", week=monday,
    )
    assert sorted(card["duration"] for card in remaining_nested
                  if card["goal"] == "Gen AI") == [15, 15, 45]
    try:
        planner.apply_template_change(nested_state, monday, {
            "action": ["merge_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
            "split_scope": ["template"], "split_id": [nested_card["split_id"]],
        })
    except planner.ValidationError:
        pass
    else:
        raise AssertionError("A split group with scheduled parts must not be merged.")

    merged_state = planner.deepcopy(backlog_state)
    planner.apply_template_change(merged_state, monday, {
        "action": ["merge_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["template"], "split_id": [nested_gen_ai_parts[0]["split_id"]],
    })
    merged_parts, _ = planner.template_goal_backlog(
        merged_state,
        [row for plan in merged_state["week_template"].values() for row in plan["activities"]],
        split_scope="template", week=monday,
    )
    merged_gen_ai_parts = [card for card in merged_parts if card["goal"] == "Gen AI"]
    assert sorted(card["duration"] for card in merged_gen_ai_parts) == [45, 45]
    planner.apply_template_change(merged_state, monday, {
        "action": ["merge_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["template"], "split_id": [merged_gen_ai_parts[0]["split_id"]],
    })
    merged_parts, _ = planner.template_goal_backlog(
        merged_state,
        [row for plan in merged_state["week_template"].values() for row in plan["activities"]],
        split_scope="template", week=monday,
    )
    merged_gen_ai_parts = [card for card in merged_parts if card["goal"] == "Gen AI"]
    assert len(merged_gen_ai_parts) == 1 and merged_gen_ai_parts[0]["duration"] == 90
    assert "split_id" not in merged_gen_ai_parts[0]

    schedule_split_state = {
        **backlog_state,
        "days": {},
        "weekly_goals": {key: dict(value) for key, value in backlog_state["weekly_goals"].items()},
        "goal_splits": {},
    }
    planner.apply_change(schedule_split_state, monday, {
        "action": ["split_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["schedule"], "split_count": ["3"],
    })
    schedule_parts, _ = planner.template_goal_backlog(
        schedule_split_state, [], split_scope="schedule", week=monday
    )
    first_part = next(card for card in schedule_parts if card["goal"] == "Gen AI")
    planner.apply_change(schedule_split_state, monday, {
        "action": ["add"], "day": [str(monday)], "name": [first_part["name"]],
        "category": [first_part["category"]], "duration": [str(first_part["duration"])],
        "period": ["Morning"], "goal_split_id": [first_part["split_id"]],
        "goal_split_part": [str(first_part["split_part"])],
        "goal_split_count": [str(first_part["split_count"])],
        "goal_split_total": [str(first_part["split_total"])],
        "goal_split_scope": ["schedule"], "goal_split_goal": [first_part["goal"]],
    })
    remaining_parts, _ = planner.template_goal_backlog(
        schedule_split_state,
        schedule_split_state["days"][str(monday)]["activities"],
        split_scope="schedule", week=monday,
    )
    remaining_gen_ai_parts = [card for card in remaining_parts if card["goal"] == "Gen AI"]
    assert [(card["duration"], card["split_part"]) for card in remaining_gen_ai_parts] == [
        (40, 2), (40, 3)
    ]
    old_split_id = first_part["split_id"]
    schedule_split_state["weekly_goals"]["Gen AI"]["target"] = 200
    planner.apply_change(schedule_split_state, monday, {
        "action": ["split_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["schedule"], "split_count": ["2"],
    })
    new_split = schedule_split_state["goal_splits"]["schedule"][str(monday)]["Gen AI"]
    assert new_split["id"] != old_split_id and new_split["parts"] == [80, 80]

    remainder_state = {
        "days": {},
        "week_template": {},
        "weekly_goals": {"Gen AI": {"unit": "time", "target": 91}},
    }
    planner.apply_change(remainder_state, monday, {
        "action": ["split_goal"], "day": [str(monday)], "split_goal": ["Gen AI"],
        "split_scope": ["schedule"], "split_count": ["2"],
    })
    assert remainder_state["goal_splits"]["schedule"][str(monday)]["Gen AI"]["parts"] == [46, 45]

    schedule_state = {
        **backlog_state,
        "days": {str(monday): {
            "start": 480,
            "end": 1380,
            "activities": [planner.activity("Basketball", "basketball", 60)
                           for _ in range(3)]
            + [planner.activity("Gen AI", "study", 120)],
        }},
        "template_weeks": [monday.isoformat()],
    }
    schedule_page = planner.render(schedule_state, monday)
    schedule_queue = schedule_page.split('id="schedule-backlog"', 1)[1].split("</section>", 1)[0]
    assert 'class="week-legend"' not in schedule_page
    assert 'id="template-backlog"' in schedule_page
    assert schedule_queue.count('data-name="Basketball"') == 2
    assert 'data-name="Gen AI"' not in schedule_queue
    planner.apply_template_change(backlog_state, monday, {
        "action": ["add"], "day": [str(monday)], "name": ["Basketball"],
        "category": ["basketball"], "duration": ["60"], "period": ["Morning"],
    })
    planner.apply_template_change(backlog_state, monday, {
        "action": ["add"], "day": [str(monday)], "name": ["Gen AI"],
        "category": ["study"], "duration": ["90"], "period": ["Evening"],
    })
    remaining_cards, remaining_overages = planner.template_goal_backlog(backlog_state)
    assert not remaining_cards and not remaining_overages

    over_target_state = {
        **backlog_state,
        "week_template": {"0": {
            "start": 480,
            "end": 1380,
            "activities": [planner.activity("Basketball", "basketball", 60)
                           for _ in range(6)]
            + [planner.activity("Gen AI", "study", 120)],
        }},
    }
    excess_cards, excess = planner.template_goal_backlog(over_target_state)
    assert not excess_cards
    assert ("Basketball", "1 extra session") in excess
    assert "Over target: Basketball by 1 extra session." in planner.template_backlog_markup(
        over_target_state, monday
    )

    moved_state = {
        "days": {},
        "week_template": {"0": crowded_plan},
        "template_versions": {"2026-12-14": {"0": crowded_plan}},
    }
    planner.apply_template_change(moved_state, monday, {
        "action": ["drop"], "id": [overflow["id"]],
        "target_day": ["2026-12-15"], "period": ["Evening"],
    })
    moved = moved_state["week_template"]["1"]["activities"][0]
    assert moved["id"] == overflow["id"] and moved["fixed"] == 1230

    added_state = {"days": {}, "week_template": {}}
    planner.apply_template_change(added_state, monday, {
        "action": ["add"], "name": ["Late task"], "category": ["other"],
        "duration": ["120"], "period": ["Evening"],
    })
    late_task = added_state["week_template"]["0"]["activities"][0]
    assert late_task["fixed"] == 1230
    planner.apply_template_change(added_state, monday, {
        "action": ["add"], "name": ["Extra task"], "category": ["other"],
        "duration": ["30"], "period": ["Evening"],
    })
    added_plan = added_state["week_template"]["0"]
    assert len(planner.template_allocation(added_plan, monday)["overflow"]) == 1

    target_reached = urlencode(dict(action="set_goal_target", day=day, view_day=day,
                                   goal_key="Basketball", goal_target=1)).encode()
    reached_page = send("POST", "/", target_reached)
    assert '<th scope="row">Basketball practice</th><td>1 time</td><td class="goal-progress">1 time</td>' in reached_page
    assert "403" in send("GET", "/", host="example.com").splitlines()[0]
    assert "403" in send("POST", "/", b"action=budget",
                         headers="Origin: http://example.com\r\n").splitlines()[0]
    print("HTTP handler checks passed")
