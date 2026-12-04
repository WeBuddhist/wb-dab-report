"""HogQL queries and the aggregate numbers each report needs.

Every query returns counts of people, event counts or medians. No person IDs or per-person rows
leave PostHog. Days are UTC days (the project's timezone).
"""
from __future__ import annotations

import datetime as dt
from typing import Callable

from . import config
from .periods import DAY, Period

Run = Callable[[str], list[dict]]

SIGNED_IN = ("auth_login_succeeded", "auth_guest_started")
SETUP_STARTED = "onboarding_started"  # only new accounts see the setup
SETUP_DONE = "onboarding_completed"
FUNNEL_KEYS = ("installed", "saw_screen", "returning", "new_people", "signed_up", "guests", "finished_setup",
               "practised", "returning_practised")
FIRST_PRACTICE = ("reader_opened", "group_event_live_entered", "plan_day_viewed", "mala_session_started",
                  "timer_started", "recitation_collection_opened")

# Counted as "practised" in the daily report: reading, plans, mala and timer.
PRACTICE = ("reader_opened", "plan_day_viewed", "mala_session_started", "timer_started")

# report key -> column in q_period_activity
ACTIVITY_COLUMNS = {
    "read": "readers", "live": "live_people", "plan_open": "plan_openers", "plan_day": "plan_day_people",
    "plan_days_completed": "plan_days_completed", "mala": "mala_people", "mala_rounds": "mala_rounds",
    "timer": "timer_people",
}


def _ts(day: dt.date) -> str:
    return f"'{day.isoformat()}'"


def _in(names: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{x}'" for x in names) + ")"


def _period(cur_start: dt.date, column: str = "timestamp") -> str:
    return f"if({column} >= {_ts(cur_start)}, 'cur', 'prev')"


def _new_people(start: dt.date, end: dt.date, extra_columns: str = "", extra_events: tuple[str, ...] = (),
                upto: dt.date | None = None) -> str:
    """One row per person whose first install ever falls between `start` and `end`.

    Installs are looked up from the start of the project, so someone who installed earlier and installs
    again (a new phone, a reinstall) isn't counted a second time, and a day, a week and a month all give
    the same answer for the same days. Screens and the other events are read from the day before `start`.
    """
    events = ("$screen",) + extra_events
    return f"""
    SELECT person_id,
           minIf(timestamp, event = 'Application Installed') AS installed_at,
           groupArrayIf(toUnixTimestamp(timestamp), event = '$screen') AS screen_times{extra_columns}
    FROM events
    WHERE timestamp < {_ts(upto or end + DAY)}
      AND ((event = 'Application Installed' AND timestamp >= {_ts(config.HISTORY_START)})
           OR (event IN {_in(events)} AND timestamp >= {_ts(start - DAY)}))
    GROUP BY person_id
    HAVING installed_at >= {_ts(start)} AND installed_at < {_ts(end)}"""


def _on_day_one(times: str) -> str:
    """True when one of the times in the array `times` falls within a day of the person's install.

    The hour before the install event counts too, because on iPhones the install event often arrives a few
    seconds after the first screen.
    """
    return (f"arrayExists(t -> t >= toUnixTimestamp(installed_at) - 3600 "
            f"AND t < toUnixTimestamp(installed_at) + 86400, {times})")


# A screen within a day of the install means the app was really opened, not just started in the background.
_OPENED = _on_day_one("screen_times")

# Someone who logs in on day one and never sees the welcome setup had an account already (an older
# version of the app, another phone), so they're a returning user, not a new one. Sign up and sign in are
# the same button; only new accounts get the setup.
_ACCOUNT_EVENTS = ("auth_login_succeeded", SETUP_STARTED)
_ACCOUNT_TIMES = f""",
           groupArrayIf(toUnixTimestamp(timestamp), event = 'auth_login_succeeded') AS login_times,
           groupArrayIf(toUnixTimestamp(timestamp), event = '{SETUP_STARTED}') AS setup_start_times"""
_HAD_ACCOUNT = f"({_on_day_one('login_times')} AND NOT {_on_day_one('setup_start_times')})"

# A new user: a first install ever, opened, by someone without an account from before.
_IS_NEW = f"{_OPENED} AND NOT {_HAD_ACCOUNT}"


# ---------- per-day series ----------

def q_daily_activity(start: dt.date, end: dt.date) -> str:
    """People per day: opened the app (by platform), read a text, opened a notification, joined a live session."""
    return f"""
SELECT toString(toDate(timestamp)) AS day,
       toInt(count(DISTINCT if(event = '$screen', person_id, NULL))) AS people,
       toInt(count(DISTINCT if(event = '$screen' AND properties.$os = 'Android', person_id, NULL))) AS android,
       toInt(count(DISTINCT if(event = '$screen' AND properties.$os != 'Android', person_id, NULL))) AS apple,
       toInt(count(DISTINCT if(event = 'reader_opened', person_id, NULL))) AS readers,
       toInt(count(DISTINCT if(event = '$push_notification_opened', person_id, NULL))) AS push_open_people,
       toInt(count(DISTINCT if(event = 'group_event_live_entered', person_id, NULL))) AS live_people,
       toInt(count(DISTINCT if(event = 'Application Installed', person_id, NULL))) AS installs,
       toInt(count(DISTINCT if(event IN {_in(PRACTICE)}, person_id, NULL))) AS practised
FROM events
WHERE timestamp >= {_ts(start)}
  AND timestamp < {_ts(end)}
  AND event IN {_in(("$screen", "$push_notification_opened", "group_event_live_entered", "Application Installed")
                    + PRACTICE)}
GROUP BY day
ORDER BY day
LIMIT 500
"""


def q_daily_new(start: dt.date, end: dt.date) -> str:
    """New users per day: people who installed the app for the first time that day and opened it,
    leaving out those who signed in to an account they already had (see _HAD_ACCOUNT).

    Counted from the install, not from a person's first screen: the app resets the PostHog ID on logout, an
    expired login or cleared data, and the fresh ID's first screen would otherwise look like a new user even
    though nothing was installed.
    """
    return f"""
SELECT toString(toDate(installed_at)) AS day,
       toInt(count()) AS new_people
FROM ({_new_people(start, end, _ACCOUNT_TIMES, _ACCOUNT_EVENTS)}
)
WHERE {_IS_NEW}
GROUP BY day
ORDER BY day
LIMIT 500
"""


def q_totals(day: dt.date) -> str:
    """Everyone who has used the app, and every install recorded, since tracking started: up to the end of the
    report day, and up to the day before (the difference is what the report day added)."""
    return f"""
SELECT toInt(uniqIf(person_id, event = '$screen')) AS people,
       toInt(uniqIf(person_id, event = '$screen' AND timestamp < {_ts(day)})) AS people_before,
       toInt(uniqIf(person_id, event = 'Application Installed')) AS installs,
       toInt(uniqIf(person_id, event = 'Application Installed' AND timestamp < {_ts(day)})) AS installs_before
FROM events
WHERE timestamp >= {_ts(config.TRACKING_START)}
  AND timestamp < {_ts(day + DAY)}
  AND event IN ('$screen', 'Application Installed')
"""


def _person_days(start: dt.date, end: dt.date) -> str:
    """Seconds with the app on screen, per person per day.

    Within each app session, the time between one event and the next counts unless the app was in the
    background then: after 'Application Backgrounded' and before the next 'Application Opened'. PostHog
    keeps a session going while the app is briefly in the background, so first-to-last-event time would
    count that too. A session counts on the day it started.
    """
    return f"""
  SELECT day, person_id, sum(secs) AS user_secs
  FROM (
    SELECT sid,
           min(day0) AS day,
           any(pid) AS person_id,
           sum(if(in_background, 0, gap)) AS secs
    FROM (
      SELECT properties.$session_id AS sid,
             person_id AS pid,
             toDate(timestamp) AS day0,
             dateDiff('second', lagInFrame(timestamp, 1, timestamp) OVER upto_now, timestamp) AS gap,
             -- in the background since the previous event if the app's latest close is newer than its latest open
             coalesce(max(if(event = 'Application Backgrounded', timestamp, NULL)) OVER before_now, toDateTime(0))
               > coalesce(max(if(event = 'Application Opened', timestamp, NULL)) OVER before_now, toDateTime(0))
               AS in_background
      FROM events
      WHERE timestamp >= {_ts(start)}
        AND timestamp < {_ts(end)}
        AND properties.$session_id IN (
          SELECT properties.$session_id
          FROM events
          WHERE event = '$screen'
            AND properties.$session_id IS NOT NULL
            AND timestamp >= {_ts(start)}
            AND timestamp < {_ts(end)}
        )
      WINDOW upto_now AS (PARTITION BY properties.$session_id ORDER BY timestamp
                          ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),
             before_now AS (PARTITION BY properties.$session_id ORDER BY timestamp
                            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    )
    GROUP BY sid
  )
  GROUP BY day, person_id"""


# Columns shared by both time queries: the middle person's on-screen time, and how many people
# had the app on screen for under a minute or for half an hour or more.
_TIME_COLUMNS = """toInt(round(quantile(0.5)(user_secs))) AS median_secs,
       toInt(count()) AS timed_people,
       toInt(countIf(user_secs < 60)) AS quick_people,
       toInt(countIf(user_secs >= 1800)) AS long_people"""


def q_daily_time(start: dt.date, end: dt.date) -> str:
    """On-screen time per person, per day: the middle person, and the quick and long stays."""
    return f"""
SELECT toString(day) AS day,
       {_TIME_COLUMNS}
FROM ({_person_days(start, end)}
)
GROUP BY day
ORDER BY day
LIMIT 500
"""


# ---------- this period vs the previous one ----------

def q_period_activity(prev: Period, cur: Period) -> str:
    return f"""
SELECT {_period(cur.start)} AS period,
       toInt(count(DISTINCT if(event = '$screen', person_id, NULL))) AS people,
       toInt(count(DISTINCT if(event = 'reader_opened', person_id, NULL))) AS readers,
       toInt(count(DISTINCT if(event = 'group_event_live_entered', person_id, NULL))) AS live_people,
       toInt(count(DISTINCT if(event = 'plan_viewed', person_id, NULL))) AS plan_openers,
       toInt(count(DISTINCT if(event = 'plan_day_completed', person_id, NULL))) AS plan_day_people,
       toInt(countIf(event = 'plan_day_completed')) AS plan_days_completed,
       toInt(count(DISTINCT if(event = 'mala_session_started', person_id, NULL))) AS mala_people,
       toInt(countIf(event = 'mala_round_completed')) AS mala_rounds,
       toInt(count(DISTINCT if(event = 'timer_completed', person_id, NULL))) AS timer_people,
       toInt(count(DISTINCT if(event = 'Application Installed', person_id, NULL))) AS installs,
       toInt(count(DISTINCT if(event IN {_in(PRACTICE)}, person_id, NULL))) AS practised
FROM events
WHERE timestamp >= {_ts(prev.start)}
  AND timestamp < {_ts(cur.end)}
  AND event IN {_in(("$screen", "group_event_live_entered", "plan_viewed", "plan_day_completed",
                     "mala_round_completed", "timer_completed", "Application Installed") + PRACTICE)}
GROUP BY period
"""


def q_period_time(prev: Period, cur: Period) -> str:
    return f"""
SELECT if(day >= toDate({_ts(cur.start)}), 'cur', 'prev') AS period,
       {_TIME_COLUMNS}
FROM ({_person_days(prev.start, cur.end)}
)
GROUP BY period
"""


def q_splits(prev: Period, cur: Period) -> str:
    """Each person counted once: the platform they used most, and the language they read in most."""
    return f"""
SELECT period, kind, key, toInt(count()) AS people
FROM (
  SELECT period, 'platform' AS kind, argMax(platform, n) AS key
  FROM (
    SELECT {_period(cur.start)} AS period,
           person_id,
           if(properties.$os = 'Android', 'Android', 'iPhone & iPad') AS platform,
           count() AS n
    FROM events
    WHERE event = '$screen'
      AND timestamp >= {_ts(prev.start)}
      AND timestamp < {_ts(cur.end)}
    GROUP BY period, person_id, platform
  )
  GROUP BY period, person_id
  UNION ALL
  SELECT period, 'language' AS kind, argMax(language, n) AS key
  FROM (
    SELECT {_period(cur.start)} AS period,
           person_id,
           coalesce(properties.language, 'unknown') AS language,
           count() AS n
    FROM events
    WHERE event = 'reader_opened'
      AND timestamp >= {_ts(prev.start)}
      AND timestamp < {_ts(cur.end)}
    GROUP BY period, person_id, language
  )
  GROUP BY period, person_id
)
GROUP BY period, kind, key
ORDER BY period, kind, people DESC
LIMIT 500
"""


def q_came_back(prev: Period, cur: Period) -> str:
    """Of the previous period's new users (same count as its "new users"), how many opened the app in this one."""
    active_now = f""",
           countIf(event = '$screen' AND timestamp >= {_ts(cur.start)}) > 0 AS active_now"""
    return f"""
SELECT toInt(count()) AS cohort,
       toInt(countIf(active_now)) AS back
FROM ({_new_people(prev.start, cur.start, active_now + _ACCOUNT_TIMES, _ACCOUNT_EVENTS, upto=cur.end)}
)
WHERE {_IS_NEW}
"""


def q_days_active(prev: Period, cur: Period) -> str:
    """How many people opened the app on 1 day, 2 days, 3 days... of each period."""
    return f"""
SELECT period, toInt(active_days) AS active_days, toInt(count()) AS people
FROM (
  SELECT {_period(cur.start)} AS period,
         person_id,
         count(DISTINCT toDate(timestamp)) AS active_days
  FROM events
  WHERE event = '$screen'
    AND timestamp >= {_ts(prev.start)}
    AND timestamp < {_ts(cur.end)}
  GROUP BY period, person_id
)
GROUP BY period, active_days
ORDER BY period, active_days
LIMIT 500
"""


def q_funnel(prev: Period, cur: Period) -> str:
    """New users (first install ever) in each period, and what each did within 24 hours of installing.

    - Installs that never showed a screen (the app started in the background) are left out.
    - People who signed in to an account they already had (so no welcome setup) are returning users:
      counted on their own as `returning`, and left out of `new_people` and every step.
    - Sign up and sign in are the same button; a sign-up is a login followed by the welcome setup,
      which the app only shows to new accounts. Guests never see the setup.
    - Each step is checked on its own, not in a fixed order, and only counts within a day of the install
      (see _on_day_one), so a week that ended long ago gets no more time than the one that just ended.
    """
    steps = {
        "login": "event = 'auth_login_succeeded'",
        "guest": "event = 'auth_guest_started'",
        "setup_start": f"event = '{SETUP_STARTED}'",
        "setup": f"event = '{SETUP_DONE}'",
        "practise": f"event IN {_in(FIRST_PRACTICE)}",
    }
    collect = "".join(f""",
           groupArrayIf(toUnixTimestamp(timestamp), {condition}) AS {name}_times"""
                      for name, condition in steps.items())
    checks = "".join(f""",
         {_on_day_one(name + '_times')} AS did_{name}""" for name in steps)
    events = SIGNED_IN + (SETUP_STARTED, SETUP_DONE) + FIRST_PRACTICE
    return f"""
SELECT period,
       toInt(count()) AS installed,
       toInt(countIf(is_opened)) AS saw_screen,
       toInt(countIf(is_returning)) AS returning,
       toInt(countIf(is_new)) AS new_people,
       toInt(countIf(is_new AND did_login AND did_setup_start)) AS signed_up,
       toInt(countIf(is_new AND did_guest AND NOT did_login)) AS guests,
       toInt(countIf(is_new AND did_login AND did_setup_start AND did_setup)) AS finished_setup,
       toInt(countIf(is_new AND (did_login OR did_guest) AND did_practise)) AS practised,
       toInt(countIf(is_returning AND did_practise)) AS returning_practised
FROM (
  SELECT {_period(cur.start, 'installed_at')} AS period,
         {_OPENED} AS is_opened{checks},
         is_opened AND did_login AND NOT did_setup_start AS is_returning,
         is_opened AND NOT is_returning AS is_new
  FROM ({_new_people(prev.start, cur.end, collect, events)}
  )
)
GROUP BY period
"""


def q_top_content(cur: Period, texts: int = 5, plans: int = 3) -> str:
    """Most-read texts (people) and most-opened plans (people who opened, people who finished a day)."""
    return f"""
SELECT kind, title, lang, people, extra
FROM (
  SELECT 'text' AS kind,
         coalesce(properties.text_title, '') AS title,
         coalesce(properties.language, '') AS lang,
         toInt(count(DISTINCT person_id)) AS people,
         toInt(0) AS extra
  FROM events
  WHERE event = 'reader_opened'
    AND timestamp >= {_ts(cur.start)}
    AND timestamp < {_ts(cur.end)}
  GROUP BY title, lang
  HAVING title != ''
  ORDER BY people DESC
  LIMIT {texts}
)
UNION ALL
SELECT kind, title, lang, people, extra
FROM (
  SELECT 'plan' AS kind,
         coalesce(properties.plan_name, '') AS title,
         '' AS lang,
         toInt(count(DISTINCT if(event = 'plan_viewed', person_id, NULL))) AS people,
         toInt(count(DISTINCT if(event = 'plan_day_completed', person_id, NULL))) AS extra
  FROM events
  WHERE event IN ('plan_viewed', 'plan_day_completed')
    AND timestamp >= {_ts(cur.start)}
    AND timestamp < {_ts(cur.end)}
  GROUP BY title
  HAVING title != ''
  ORDER BY people DESC
  LIMIT {plans}
)
"""


# ---------- assembling the numbers ----------

def _num(value) -> int:
    return int(value or 0)


def _by_day(rows: list[dict], key: str, dates: list[dt.date]) -> list[int]:
    found = {str(r["day"]): r[key] for r in rows}
    return [_num(found.get(day.isoformat())) for day in dates]


def daily_series(run: Run, day: dt.date, days: int = 15) -> dict:
    """The report day and the 14 days before it (7 for the average, the rest for "in a row" streaks)."""
    start, end = day - DAY * (days - 1), day + DAY
    dates = [start + DAY * i for i in range(days)]
    activity = run(q_daily_activity(start, end))
    if not any(_num(r["people"]) for r in activity):
        raise ValueError(f"PostHog has no app activity between {start} and {day}.")
    new = run(q_daily_new(start, end))
    times = run(q_daily_time(start, end))
    series = {"dates": [x.isoformat() for x in dates]}
    for key in ("people", "android", "apple", "readers", "push_open_people", "live_people", "installs",
                "practised"):
        series[key] = _by_day(activity, key, dates)
    series["new"] = _by_day(new, "new_people", dates)
    series["typical_secs"] = _by_day(times, "median_secs", dates)
    for key in ("timed_people", "quick_people", "long_people"):
        series[key] = _by_day(times, key, dates)
    return series


def period_data(run: Run, prev: Period, cur: Period) -> dict:
    """Everything the weekly and monthly reports show, for this period ('cur') and the one before ('prev')."""
    dates = prev.dates() + cur.dates()
    people_by_day = _by_day(run(q_daily_activity(prev.start, cur.end)), "people", dates)
    new_by_day = _by_day(run(q_daily_new(prev.start, cur.end)), "new_people", dates)
    activity = {r["period"]: r for r in run(q_period_activity(prev, cur))}
    times = {r["period"]: r for r in run(q_period_time(prev, cur))}
    splits = run(q_splits(prev, cur))
    came_back = run(q_came_back(prev, cur))
    days_active = run(q_days_active(prev, cur))
    funnel = {r["period"]: r for r in run(q_funnel(prev, cur))}
    top = run(q_top_content(cur))

    def block(name: str, period: Period, offset: int) -> dict:
        act, fun, time = activity.get(name, {}), funnel.get(name, {}), times.get(name, {})
        window = slice(offset, offset + period.days)
        platform = {"Android": 0, "iPhone & iPad": 0}
        languages: dict[str, int] = {}
        for r in splits:
            if r["period"] == name and r["kind"] == "platform":
                platform[r["key"]] = _num(r["people"])
            elif r["period"] == name and r["kind"] == "language":
                languages[r["key"]] = _num(r["people"])
        return {
            "start": period.start.isoformat(),
            "end": period.last.isoformat(),
            "people": _num(act.get("people")),
            "installs": _num(act.get("installs")),
            "practised": _num(act.get("practised")),
            "new": sum(new_by_day[window]),
            "daily_dates": [x.isoformat() for x in period.dates()],
            "daily_people": people_by_day[window],
            "daily_new": new_by_day[window],
            "typical_secs": _num(time.get("median_secs")),
            # person-days: each person counted once for every day they used the app
            "time_spread": {k: _num(time.get(k)) for k in ("timed_people", "quick_people", "long_people")},
            "activities": {key: _num(act.get(col)) for key, col in ACTIVITY_COLUMNS.items()},
            "platform": platform,
            "languages": languages,
            "funnel": {k: _num(fun.get(k)) for k in FUNNEL_KEYS},
            # {days: people}: how many people opened the app on that many days of the period
            "days_active": {_num(r["active_days"]): _num(r["people"]) for r in days_active if r["period"] == name},
            "came_back": None,
        }

    before, now = block("prev", prev, 0), block("cur", cur, prev.days)
    totals = run(q_totals(cur.last))
    now["totals"] = {k: _num(totals[0].get(k)) if totals else 0 for k in ("people", "installs")}
    if came_back and _num(came_back[0]["cohort"]):
        now["came_back"] = {"cohort": _num(came_back[0]["cohort"]), "back": _num(came_back[0]["back"])}
    texts = sorted((r for r in top if r["kind"] == "text"), key=lambda r: -_num(r["people"]))
    plans = sorted((r for r in top if r["kind"] == "plan"), key=lambda r: -_num(r["people"]))
    now["top_texts"] = [[r["title"], r["lang"], _num(r["people"])] for r in texts]
    now["top_plans"] = [[r["title"], _num(r["people"]), _num(r["extra"])] for r in plans]
    return {"cur": now, "prev": before}
