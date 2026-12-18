"""Plain-language Discord messages built from aggregate numbers (counts of people, medians, shares)."""
from __future__ import annotations

import datetime as dt
import math
import re
import unicodedata
from statistics import mean

from . import config

RED, GREEN, NEUTRAL = 0xED4245, 0x57F287, 0x5865F2
WEEKLY_COLOR, MONTHLY_COLOR = 0xF0A73A, 0x3FB8AF

UP, DOWN, ABOUT = "▲", "▼", "≈"
MAX_TITLE = 60     # characters, for text and plan titles
NO_PINGS = {"parse": []}  # titles come from content; never let one ping @everyone
LINK = re.compile(r"://|www\.|discord\.gg|discord(?:app)?\.com/invite", re.IGNORECASE)

LANGUAGE_NAMES = {"bo": "Tibetan", "en": "English", "zh": "Chinese", "hi": "Hindi", "pi": "Pali", "ne": "Nepali"}
MAIN_LANGUAGES = ("en", "bo", "zh")

EXTRAS_COLOR = 0x99AAB5


# ---------- formatting ----------

def d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def n(x: float) -> str:
    return f"{int(round(x)):,}"


def _round_secs(secs: float) -> int:
    """Round a duration to what people can picture: 5 seconds, half a minute, a minute or 5 minutes."""
    s = max(0, int(round(secs)))
    step = 5 if s < 60 else 30 if s < 600 else 60 if s < 3600 else 300
    return int(round(s / step)) * step


def minutes(secs: float) -> str:
    """'45 sec', '4½ min', '12 min', '1 h 20 min'."""
    s = _round_secs(secs)
    if s < 60:
        return f"{s} sec"
    if s < 3600:
        m, half = divmod(s, 60)
        return f"{m}{'½' if half else ''} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def pct(part: float, whole: float) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "–"


def day_label(day: dt.date) -> str:  # "Thu 8 Oct"
    return f"{day:%a} {day.day} {day:%b}"


def range_label(start: dt.date, end: dt.date) -> str:  # "28 Sep – 4 Oct"
    if start.month == end.month:
        return f"{start.day} – {end.day} {end:%b}"
    return f"{start.day} {start:%b} – {end.day} {end:%b}"


def ordinal(k: int) -> str:
    suffix = "th" if 10 <= k % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(k % 10, "th")
    return f"{k}{suffix}"


def sign(x: float) -> int:
    return (x > 0) - (x < 0)


def md(text: str) -> str:
    """Escape Discord markdown in data, so a title can't turn into bold text, a link or a quote."""
    return "".join("\\" + ch if ch in "\\*_~`|<>[]" else ch for ch in text)


def short(title: str, limit: int = MAX_TITLE) -> str:
    """Shorten a title without breaking a Tibetan stack or an Indic conjunct.

    Cutting by code points can separate a base letter from its vowel signs or subjoined letters,
    so the cut moves back until it sits before a base letter, preferring a tsheg or a space.
    """
    title = " ".join(title.split())
    if len(title) <= limit:
        return title
    cut = limit - 1
    while cut > 0 and (unicodedata.category(title[cut]).startswith("M")
                       or "VIRAMA" in unicodedata.name(title[cut - 1], "")
                       or title[cut - 1] in "‌‍"):
        cut -= 1
    for k in range(cut, max(cut - 15, 0), -1):
        if title[k - 1] in " ་།":  # space, tsheg, shad
            cut = k
            break
    return title[:cut].rstrip(" ,·-") + "…"


def title(t: str) -> str:
    # Titles come from app events, and anyone can send events to PostHog, so never show a link.
    if LINK.search(t):
        return "(title hidden: it contained a link)"
    return md(short(t))


def lang_name(code: str) -> str:
    """Name for a language code from app events. Anything that isn't a plain code shows as unknown."""
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    return code if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", code or "") else "unknown"


# ---------- daily ----------

def what_changed(s: dict) -> str:
    """One sentence on what moved on the report day and the most likely driver, from aggregate signals only."""
    i = len(s["people"]) - 1
    cur, prev = s["people"][i], s["people"][i - 1]
    delta = cur - prev
    prev_day = f"{d(s['dates'][i - 1]):%A}"

    if abs(delta) < max(10, 0.03 * prev):
        return f"about the same number of people as {prev_day}; nothing stands out."

    streak, j = 0, i
    while j > 0 and sign(s["people"][j] - s["people"][j - 1]) == sign(delta):
        streak, j = streak + 1, j - 1
    word = "rise" if delta > 0 else "drop"
    head = (f"the {ordinal(streak)} daily {word} in a row" if streak >= 3
            else f"{'more' if delta > 0 else 'fewer'} people than {prev_day} ({n(prev)} → {n(cur)})")

    # Where: one platform carrying the change while the other held steady.
    where = ""
    da = s["android"][i] - s["android"][i - 1]
    dp = s["apple"][i] - s["apple"][i - 1]

    def steady(x, base):
        return abs(x) <= max(10, 0.05 * base)

    if sign(da) == sign(delta) and abs(da) >= 0.7 * abs(delta) and steady(dp, s["apple"][i - 1]):
        where = f"almost all on Android ({n(s['android'][i - 1])} → {n(s['android'][i])}; iPhone & iPad steady)"
    elif sign(dp) == sign(delta) and abs(dp) >= 0.7 * abs(delta) and steady(da, s["android"][i - 1]):
        where = f"almost all on iPhone & iPad ({n(s['apple'][i - 1])} → {n(s['apple'][i])}; Android steady)"

    # Why: the signal that moved the same way and accounts for the largest share of the change.
    causes = []
    for key, more, fewer, min_abs in (
        ("push_open_people", "more people opened the app from a notification",
         "fewer people opened the app from a notification", 15),
        ("live_people", "more people joined a live session", "fewer people joined a live session", 20),
        ("new", "more first-time people", "fewer first-time people", 15),
    ):
        dx = s[key][i] - s[key][i - 1]
        if sign(dx) == sign(delta) and abs(dx) >= min_abs and abs(dx) >= 0.25 * abs(delta):
            causes.append((abs(dx) / abs(delta), f"{more if dx > 0 else fewer} ({n(s[key][i - 1])} → {n(s[key][i])})"))
    causes.sort(key=lambda c: -c[0])

    sentence = ", ".join([head] + ([where] if where else []))
    if causes:
        share, why = causes[0]
        sentence += f", {'likely' if share >= 0.5 else 'partly'} because {why}"
    elif not where:
        sentence += "; no single platform or activity stands out"
    return sentence + "."


def airbridge_downloads(x: dict | None) -> int | None:
    """Downloads from Airbridge (installs that were opened at least once), or None when Airbridge isn't set up
    or couldn't be fetched. The summary shows downloads only from Airbridge, so there's one downloads number."""
    i = (x or {}).get("installs")
    return sum(r["installs"] for r in i["channels"]) if i else None


def downloads_note(x: dict | None) -> str:
    """Footer note naming where the downloads number comes from, or '' when it isn't shown."""
    i = (x or {}).get("installs")
    return f" · Downloads: Airbridge, days in {i['timezone']}" if i else ""


def tracking_start_label() -> str:  # "25 Sep"
    start = config.TRACKING_START
    return f"{start.day} {start:%b}"


def live_event_note(s: dict) -> str:
    """" (158 in The 41st Kagyu Monlam)": the live event most people joined, when its title is known."""
    top = s.get("top_live")
    if not top:
        return ""
    count = "all" if top["people"] >= s["live_people"][-1] else n(top["people"])
    return f" ({count} in {title(top['title'])})"


def daily_payload(s: dict, dashboard_url: str = config.DASHBOARD_URL, extras: dict | None = None) -> dict:
    i = len(s["people"]) - 1
    day, prev_day = d(s["dates"][i]), d(s["dates"][i - 1])
    vs_prev = f"{prev_day:%a}"
    week = slice(i - 7, i)  # the 7 days before the report day

    def line(emoji, label, key):
        return f"{emoji} **{n(s[key][i])}** {label}"

    lines = []
    if s["people"][i] == 0:
        lines.append("⚠️ **No app activity was recorded for this day.** Data may not have reached PostHog.")
    def time_line():
        return f"⏱️ **{minutes(s['typical_secs'][i])}** median time in the app"

    new, total = s["new"][i], s["people"][i]
    downloads = airbridge_downloads(extras)
    lines += [
        "\n".join(([f"📲 **{n(downloads)}** downloads"] if downloads is not None else []) + [
            line("🙏", "practiced (reading, plans, mala or timer)", "practised"),
            time_line(),
        ]),
        "\n".join([
            f"🌱 **{n(new)}** new users",
            f"🔁 **{n(max(total - new, 0))}** returning users",
            f"👥 **{n(total)}** daily active users",
        ]),
        "\n".join(
            # Live sessions only run on event days; a 0 every other day would be noise.
            ([line("📺", "joined a live session", "live_people") + live_event_note(s)] if s["live_people"][i] else [])
            + [line("🔔", "opened a notification", "push_open_people")]
        ),
    ]
    avg_people = mean(s["people"][week])
    ratio = s["people"][i] / avg_people - 1 if avg_people else 0
    color = RED if ratio <= -0.05 else GREEN if ratio >= 0.05 else NEUTRAL

    embeds = [{
        "title": f"📱 WeBuddhist app · {day_label(day)}",
        "url": dashboard_url,
        "color": color,
        "description": "\n\n".join(lines),
        "footer": {"text": "Mobile app (iPhone, iPad, Android) · A day runs 5:30 AM–5:30 AM IST · "
                           "Time counts only while the app is on screen" + downloads_note(extras)},
    }]
    more = extras_embed(extras, "daily")
    if more:
        embeds.append(more)
    return {"username": config.BOT_NAME, "allowed_mentions": NO_PINGS, "embeds": embeds}


# ---------- weekly / monthly ----------

TOP_TEXTS = 3  # how many of the most-read texts the message lists

# "How often they came": (last day count in the group, label), in order. None means "and up".
DAY_GROUPS = {
    "weekly": ((1, "on one day only"), (3, "on 2–3 days"), (None, "on 4 days or more")),
    "monthly": ((1, "on one day only"), (4, "on 2–4 days"), (14, "on 5–14 days"), (None, "on 15 days or more")),
}


def live_days(p: dict, tracking_start: dt.date) -> int:
    return sum(1 for x in p["daily_dates"] if d(x) >= tracking_start)


def avg_per_day(p: dict, tracking_start: dt.date) -> float:
    vals = [v for x, v in zip(p["daily_dates"], p["daily_people"]) if d(x) >= tracking_start]
    return sum(vals) / len(vals) if vals else 0


def _lang_line(langs: dict) -> str:
    total = sum(langs.values())
    if not total:
        return "no reading yet"
    main = sorted(((k, v) for k, v in langs.items() if k in MAIN_LANGUAGES), key=lambda kv: -kv[1])
    other = total - sum(v for _, v in main)
    parts = [f"{LANGUAGE_NAMES[k]} {pct(v, total)}" for k, v in main]
    if other:
        parts.append(f"other {pct(other, total)}")
    return " · ".join(parts)


def how_often(days_active: dict, kind: str) -> str:
    """'**66%** came on one day only · **20%** on 2–3 days · **14%** on 4 days or more', or '' with no data.

    days_active: {number of days: people who opened the app on that many days of the period}.
    """
    total = sum(days_active.values())
    if not total:
        return ""
    parts, first = [], 1
    for last, label in DAY_GROUPS[kind]:
        people = sum(v for k, v in days_active.items() if int(k) >= first and (last is None or int(k) <= last))
        parts.append(f"**{pct(people, total)}** {'' if parts else 'came '}{label}")
        first = (last or 0) + 1
    return " · ".join(parts)


def period_payload(kind: str, cur: dict, prev: dict, tracking_start: dt.date = config.TRACKING_START,
                   dashboard_url: str = config.DASHBOARD_URL, charts: list[tuple[str, str]] = (),
                   extras: dict | None = None, footer_note: str = "") -> dict:
    """kind: 'weekly' or 'monthly'. charts: [(filename, alt text)], one per section, in order.

    extras: what extras.collect() returned. footer_note: a line added to the report's footer.

    Kept short on purpose: the headline numbers, then three sections of a few lines each. Every line is
    this period's own number, with no "vs last week" on it; the charts show the period before. A number
    from the headline isn't repeated in a section, and the sections use the headline's words.
    """
    weekly = kind == "weekly"
    start, end = d(cur["start"]), d(cur["end"])
    preview = cur.get("preview", False)
    prev_partial = d(prev["start"]) < tracking_start
    if weekly:
        prev_name = "launch week" if prev_partial else "last week"
    else:
        prev_name = f"{d(prev['start']):%B}"
    when = ("this week" if weekly else f"in {start:%B}") + (" so far" if preview else "")
    a, f, plat = cur["activities"], cur["funnel"], cur["platform"]
    cb = cur.get("came_back")

    # --- headline numbers ---
    if weekly:
        header = f"**📅 Weekly report · {day_label(start)} – {day_label(end)}{' (so far)' if preview else ''}**"
    elif preview:
        header = f"**🗓️ Monthly report · {start:%B} (1–{end.day} so far)**"
    else:
        header = f"**🗓️ Monthly report · {start:%B %Y}**"
    downloads = airbridge_downloads(extras)
    summary = [
        header,
        "",
        *([f"📲 **{n(downloads)}** downloads"] if downloads is not None else []),
        f"🙏 **{n(cur.get('practised', 0))}** practiced (reading, plans, mala or timer)",
        f"⏱️ **{minutes(cur['typical_secs'])}** median time in the app a day",
        "",
        f"🌱 **{n(cur['new'])}** new users",
        f"🔁 **{n(max(cur['people'] - cur['new'], 0))}** returning users",
        f"👥 **{n(cur['people'])}** {'weekly' if weekly else 'monthly'} active users",
    ]
    if not weekly:
        t = cur.get("totals") or {}
        since = ((extras or {}).get("installs") or {}).get("total_since")
        total_line = f"**Total since {tracking_start_label()}:** **{n(t.get('people', 0))}** users"
        if since is not None:
            total_line += f" · **{n(since)}** downloads"
        summary += ["", total_line]
    content = "\n".join(summary)

    # --- People ---
    people_lines = [f"**{n(avg_per_day(cur, tracking_start))}** active users on an average day"]
    if cb:
        people_lines.append(f"**{pct(cb['back'], cb['cohort'])}** of {prev_name}'s new users came back {when} "
                            f"({n(cb['back'])} of {n(cb['cohort'])})")
    often = how_often(cur.get("days_active") or {}, kind)
    if often:
        people_lines.append(often)
    spread = cur["time_spread"]
    if spread["timed_people"]:
        people_lines.append(f"Each day, **{pct(spread['quick_people'], spread['timed_people'])}** closed it within a "
                            f"minute · **{pct(spread['long_people'], spread['timed_people'])}** stayed half an hour "
                            "or more")
    people_lines.append(f"**{n(a['push_open'])}** opened a notification")
    tot = sum(plat.values())
    if tot:
        people_lines.append(f"Android **{pct(plat['Android'], tot)}** · iPhone & iPad "
                            f"**{pct(plat['iPhone & iPad'], tot)}**")

    # --- What people did ---
    did_lines = [
        f"**{n(a['read'])}** read a text",
        f"**{n(a['plan_open'])}** opened a plan · {n(a['plan_day'])} finished a plan day",
        f"**{n(a['mala'])}** used the mala counter · {n(a['mala_rounds'])} rounds",
        f"**{n(a['timer'])}** finished a meditation timer",
        f"**{n(a['live'])}** joined a live session",
        f"**{n(a['follow'])}** followed a space · {n(a['prayed'])} prayed for a request · "
        f"{n(a['prayer_request'])} asked for prayers",
    ]
    if sum(cur["languages"].values()):
        did_lines.append(f"Reading language: {_lang_line(cur['languages'])}")
    if cur.get("top_texts"):
        did_lines += ["", "**Most-read texts** (people)"]
        did_lines += [f"{k}. {title(t)} · {lang_name(lang)} · {n(c)}"
                      for k, (t, lang, c) in enumerate(cur["top_texts"][:TOP_TEXTS], 1)]
    if cur.get("top_plans"):
        did_lines += ["", "**Most-opened plans**"]
        did_lines += [f"{k}. {title(t)} · {n(o)} opened · {n(c)} finished a day"
                      for k, (t, o, c) in enumerate(cur["top_plans"], 1)]

    # --- New users: their first day ---
    # f["new_people"] is the same count as the headline's "new users". Guests never see the welcome setup
    # and nearly everyone who signs up finishes it, so that step is left to the chart.
    new_users = f["new_people"]
    if new_users:
        got_in = f["signed_up"] + f["guests"]
        new_lines = [
            f"**{n(got_in)}** of the {n(new_users)} new users signed up or continued as a guest "
            f"({pct(got_in, new_users)}) · {n(new_users - got_in)} left",
            f"**{n(f['practised'])}** read or practiced on day one ({pct(f['practised'], new_users)})",
        ]
        methods = [(label, f[key]) for label, key in (
            ("Google", "signed_up_google"), ("Apple", "signed_up_apple"), ("phone", "signed_up_phone"),
            ("email", "signed_up_email"), ("guest", "guests")) if f[key]]
        if methods:
            new_lines.insert(1, "Of those: " + " · ".join(f"{label} {n(c)}" for label, c in methods))
    else:
        new_lines = [f"No new users {when}."]

    span = "Mon–Sun weeks" if weekly else "Calendar months"
    footer = (f"Mobile app · {span}; a day runs 5:30 AM–5:30 AM IST · Counts are people, not visits · "
              "Time counts only while the app is on screen" + downloads_note(extras)) + \
        (f" · {footer_note}" if footer_note else "")

    color = WEEKLY_COLOR if weekly else MONTHLY_COLOR
    sections = [("👥 People", people_lines), ("📖 What people did", did_lines),
                ("🌱 New users: their first day", new_lines)]
    embeds = []
    for k, (heading, body) in enumerate(sections):
        embed = {"title": heading, "color": color, "description": "\n".join(body)}
        if k == 0:
            embed["url"] = dashboard_url
        if k < len(charts):
            embed["image"] = {"url": f"attachment://{charts[k][0]}"}
        embeds.append(embed)
    embeds[-1]["footer"] = {"text": footer}
    more = extras_embed(extras, kind)
    if more:
        embeds.append(more)

    payload = {"username": config.BOT_NAME, "allowed_mentions": NO_PINGS, "content": content, "embeds": embeds}
    if charts:
        payload["attachments"] = [{"id": k, "filename": fn, "description": alt} for k, (fn, alt) in enumerate(charts)]
    return payload


# ---------- other sources: Airbridge, Firebase ----------

def pct1(x: float) -> str:
    """'99.4%'. Rounded down, so a day with any crash never shows as 100%."""
    return f"{math.floor(x * 10) / 10:.1f}%".replace(".0%", "%")


def points(cur: float | None, prev: float | None, against: str) -> str:
    """Change in a percentage, in points: '▲ 0.3 points vs Sat (99.1%)'."""
    if cur is None or prev is None:
        return f"no {against} to compare"
    diff = cur - prev
    if abs(diff) < 0.1:
        return f"{ABOUT} {against} ({pct1(prev)})"
    return f"{UP if diff > 0 else DOWN} {abs(diff):.1f} points vs {against} ({pct1(prev)})"


def _crash_free(block: dict) -> float | None:
    return 100 * (1 - block["crashed"] / block["active"]) if block["active"] else None


def crash_lines(c: dict, when: str, against: str | None) -> list[str]:
    """against: the day to compare with in the daily report; None (weekly, monthly) leaves the comparison out."""
    cur = c["cur"]
    platforms = [f"{name} {pct1(100 * (1 - k / a))}" for name, (a, k) in cur["by_platform"].items() if a]
    detail = f"{n(cur['crashed'])} of {n(cur['active'])} people had the app crash"
    if len(platforms) > 1:
        detail += " · " + " · ".join(platforms)
    when = f" {when}" if when else ""
    head = f"🛟 **{pct1(_crash_free(cur))} crash-free**{when}"
    if against:
        head += f" · {points(_crash_free(cur), _crash_free(c['prev']), against)}"
    return [head, detail]


def notification_lines(x: dict, when: str, against: str | None) -> list[str]:
    days = x["days"]
    sent = sum(day["accepted"] for day in days)
    share = {k: sum(day[k] * day["accepted"] for day in days) / sent for k in ("delivered", "pending", "dropped")}
    head = f"🔔 **{share['delivered']:.0f}% of notifications reached** Android phones {when}"
    if x.get("prev"):
        head += f" · {points(share['delivered'], x['prev']['delivered'], against)}"
    return [head, f"{share['pending']:.0f}% waiting for phones that were offline · {share['dropped']:.0f}% dropped · "
                  f"measured on {n(sent)} messages"]


def extras_embed(x: dict | None, kind: str) -> dict | None:
    """One embed with whatever the optional sources returned, or None when none are set up."""
    if not x:
        return None
    blocks, sources, footer = [], [], []
    daily = kind == "daily"
    if x.get("crashes"):
        c = x["crashes"]
        start, end = d(c["start"]), d(c["end"])
        if daily:
            when, against = f"on {day_label(start)}", f"{start - dt.timedelta(days=1):%a}"
        else:
            when, against = (f"({range_label(start, end)})" if c.get("partial") else ""), None
        blocks.append(crash_lines(c, when, against))
        sources.append("crashes")
        footer.append("Crashes: Firebase Crashlytics, a day behind")
    if x.get("notifications"):
        days = x["notifications"]["days"]
        first, last = d(days[0]["date"]), d(days[-1]["date"])
        when = f"on {day_label(last)}" if daily else f"({range_label(first, last)})"
        prev = x["notifications"].get("prev")
        blocks.append(notification_lines(x["notifications"], when, f"{d(prev['date']):%a}" if prev else None))
        sources.append("notifications")
        footer.append("Notifications: Firebase, Android only, up to 5 days behind")
    if x.get("notes"):
        blocks.append([f"⚠️ {note}" for note in x["notes"]])
    if not blocks:
        return None
    if not sources:
        heading = "Other sources"
    elif len(sources) == 1:
        heading = sources[0]
    else:
        heading = ", ".join(sources[:-1]) + " and " + sources[-1]
    embed = {"title": f"📥 {heading[0].upper() + heading[1:]}", "color": EXTRAS_COLOR,
             "description": "\n\n".join("\n".join(b) for b in blocks)}
    if footer:
        embed["footer"] = {"text": " · ".join(footer)}
    return embed


# ---------- Discord limits ----------

def check_limits(payload: dict) -> dict:
    """Character counts against Discord's documented limits; raises ValueError if a message wouldn't post."""
    content = len(payload.get("content", ""))
    total = 0
    for e in payload.get("embeds", []):
        if len(e.get("title", "")) > 256 or len(e.get("description", "")) > 4096:
            raise ValueError("An embed title or description is over Discord's limit.")
        total += len(e.get("title", "").strip()) + len(e.get("description", "").strip())
        total += len(e.get("footer", {}).get("text", "").strip())
        total += sum(len(x["name"].strip()) + len(x["value"].strip()) for x in e.get("fields", []))
    if content > 2000 or total > 6000 or len(payload.get("embeds", [])) > 10:
        raise ValueError(f"Message too long for Discord: {content} text characters, {total} embed characters.")
    return {"content_chars": content, "embed_chars": total, "embeds": len(payload.get("embeds", [])),
            "files": len(payload.get("attachments", []))}
