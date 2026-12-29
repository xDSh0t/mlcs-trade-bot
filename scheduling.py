"""Match scheduling, read from the match threads: teams agree on a time in their thread and ping MLCS Officials / MLCS
Caster, and someone with those roles answers. Every run this reads the threads that have new messages and works out
the agreed time and who's casting / officiating, saved to out/schedule.json (the website's Staff > Scheduling list).

With ANTHROPIC_API_KEY set (a GitHub secret), Claude reads each changed thread and fills in the details. Without it a
simple fallback is used: the last message that pings Officials/Caster is taken as the agreed time (its text is shown,
not worked out), and people with the Caster / Officials role who posted after it are listed.

Nothing is ever posted: this only reads the threads.
Test by hand:  python scheduling.py           (reads every known match thread, prints what it found)
"""
import datetime as dt
import json
import os
import re
import sys
import time
import zoneinfo

import motw

ET = zoneinfo.ZoneInfo("America/New_York")
MODEL = "claude-opus-5-5"
ROLE_TAGS = {"mlcs caster": "Caster", "mlcs officials": "Official", "mlcs staff": "Staff"}
TIME_RX = re.compile(r"\b(\d{1,2}(:\d\d)?\s*(am|pm|a\.m\.|p\.m\.)|\d{1,2}:\d\d|tonight|tmrw|tomorrow|mon|tue|wed|thu|fri|sat|sun)", re.I)

SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["scheduled", "proposed", "not_scheduled", "played", "rescheduling"]},
        "time_et": {"type": ["string", "null"], "description": "agreed start, America/New_York, 'YYYY-MM-DD HH:MM' 24h"},
        "casters": {"type": "array", "items": {"type": "string"}},
        "officials": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string", "description": "one short line for staff, e.g. 'waiting on JAX to confirm' or 'caster needed'"},
        "evidence": {"type": "string", "description": "the message that settles the time, quoted briefly"},
    },
    "required": ["status", "time_et", "casters", "officials", "note", "evidence"],
    "additionalProperties": False,
}
PROMPT = """You read a Rocket League league's private match thread, where two teams schedule their series and then ping
MLCS Officials / MLCS Caster so staff can join. Work out where scheduling stands right now.

- status: "scheduled" when both teams have agreed a time; "proposed" when a time is offered but not agreed; "rescheduling"
  when an agreed time was dropped and a new one isn't set; "played" when the thread shows the games already happened;
  otherwise "not_scheduled".
- time_et: the latest agreed (or, if only proposed, the latest proposed) start time, converted to America/New_York and
  written as "YYYY-MM-DD HH:MM" (24h). Resolve days like "wed" or "tomorrow" from the message dates and the series
  week given below. If a time zone isn't stated, assume ET. null if there's no time at all.
- casters / officials: names of the people who said they'll cast / officiate this series (people tagged [Caster] or
  [Official] saying "I got it", "I'll cast", etc.). Don't list someone who only got pinged, or who backed out.
- note: one short line for staff (what's missing or what changed). evidence: the deciding message, quoted briefly.

Series: {label}. Teams: {teams}. The series week runs {week}. Now: {now} ET.

Thread (oldest first, times in ET, [role] tags show MLCS staff roles):
{transcript}"""


def _ms(t):
    return int(dt.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp() * 1000)


def messages(tok, tid):
    out, before = [], None
    for _ in range(4):   # newest 400 messages at most
        page = motw.call(tok, "GET", f"/channels/{tid}/messages?limit=100" + (f"&before={before}" if before else "")) or []
        out += page
        if len(page) < 100:
            break
        before = page[-1]["id"]
    return out[::-1]


def transcript(msgs, roles, member_roles):
    lines = []
    for m in msgs:
        if m.get("type") not in (0, 19) or not (m.get("content") or "").strip():
            continue
        a = m["author"]
        if a.get("bot") and "match thread" not in (m.get("content") or "").lower()[:300]:
            continue
        txt = m["content"]
        for u in m.get("mentions") or []:
            txt = re.sub(rf"<@!?{u['id']}>", "@" + (u.get("global_name") or u["username"]), txt)
        txt = re.sub(r"<@&(\d+)>", lambda x: "@" + roles.get(x.group(1), "role"), txt)
        tags = [ROLE_TAGS[roles.get(r, "").lower()] for r in member_roles.get(a["id"], []) if roles.get(r, "").lower() in ROLE_TAGS]
        when = dt.datetime.fromtimestamp(_ms(m["timestamp"]) / 1000, ET).strftime("%a %b %d %I:%M %p")
        name = (m.get("member") or {}).get("nick") or a.get("global_name") or a["username"]
        lines.append(f"[{when}] {name}{''.join(f' [{t}]' for t in tags)}: {txt[:600]}")
    return "\n".join(lines)


def ask_claude(label, teams, week, text):
    import anthropic
    client = anthropic.Anthropic()
    now = dt.datetime.now(ET).strftime("%a %Y-%m-%d %H:%M")
    r = client.beta.messages.create(
        model=MODEL, max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": PROMPT.format(label=label, teams=teams, week=week, now=now, transcript=text[-60000:])}],
    )
    if r.stop_reason == "refusal":
        raise RuntimeError("declined")
    return json.loads(next(b.text for b in r.content if b.type == "text"))


def fallback(msgs, roles, member_roles):
    """No API key: the last message pinging Officials/Caster is taken as the agreed time; staff-role posters after it."""
    staff_ids = {i for i, n in roles.items() if n.lower() in ROLE_TAGS}
    ping = None
    for i, m in enumerate(msgs):
        if set(m.get("mention_roles") or []) & staff_ids and TIME_RX.search(m.get("content") or ""):
            ping = i
    if ping is None:
        return {"status": "not_scheduled", "time_et": None, "casters": [], "officials": [], "note": "", "evidence": ""}
    after = msgs[ping + 1:]
    who = lambda tag: sorted({(m.get("member") or {}).get("nick") or m["author"].get("global_name") or m["author"]["username"]
                              for m in after if any(roles.get(r, "").lower() in ROLE_TAGS and ROLE_TAGS[roles[r].lower()] == tag for r in member_roles.get(m["author"]["id"], []))})
    txt = re.sub(r"<@&?\d+>", "", msgs[ping]["content"]).strip()
    return {"status": "proposed", "time_et": None, "casters": who("Caster"), "officials": who("Official"),
            "note": "read without AI: check the time", "evidence": txt[:200]}


def run(cfg, tok, api, NoAccess, guild, path, only=None):
    state = motw.load(path)
    p = path("out/schedule.json")
    try:
        sched = json.load(open(p, encoding="utf-8"))
    except Exception:
        sched = {"series": {}}
    use_ai = bool(os.environ.get("ANTHROPIC_API_KEY"))
    roles, member_roles, changed = {}, {}, False
    for pre, wk in (state.get("threads") or {}).items():
        if wk.get("mock") and not only:
            continue
        week = motw.WEEK_START.get(pre, "")
        if week and time.time() > motw.et_monday_midnight(week) + 21 * 86400:   # old weeks are left alone
            continue
        if not roles and wk.get("guild"):
            roles = {r["id"]: r["name"] for r in motw.call(tok, "GET", f"/guilds/{wk['guild']}/roles")}
        for key, tid in (wk.get("threads") or {}).items():
            if key in (wk.get("deleted") or []) or (only and key not in only):
                continue
            old = sched["series"].get(key) or {}
            try:
                info = motw.call(tok, "GET", f"/channels/{tid}")
            except Exception as ex:
                print(f"Scheduling: thread for {key} not readable ({ex})")
                continue
            if info.get("last_message_id") == old.get("last") and old.get("ai") == use_ai and not only:
                continue   # nothing new in the thread
            msgs = messages(tok, tid)
            for m in msgs:   # who has the Caster / Officials role (looked up once per person)
                aid = m["author"]["id"]
                if aid not in member_roles and not m["author"].get("bot"):
                    try:
                        member_roles[aid] = motw.call(tok, "GET", f"/guilds/{info['guild_id']}/members/{aid}").get("roles", [])
                    except Exception:
                        member_roles[aid] = []
            name = info.get("name", key)
            teams = name.split(" · ")[0]
            span = ""
            if week:
                d = dt.date.fromisoformat(week)
                span = f"{d:%a %b %d} to {d + dt.timedelta(days=6):%a %b %d %Y}"
            try:
                got = ask_claude(name, teams, span, transcript(msgs, roles, member_roles)) if use_ai else fallback(msgs, roles, member_roles)
            except Exception as ex:
                print(f"Scheduling: couldn't read {key} ({ex}), using the fallback")
                got = fallback(msgs, roles, member_roles)
            when = None
            if got.get("time_et"):
                try:
                    when = int(dt.datetime.strptime(got["time_et"], "%Y-%m-%d %H:%M").replace(tzinfo=ET).timestamp() * 1000)
                except ValueError:
                    pass
            sched["series"][key] = {**got, "key": key, "pre": pre, "thread": tid, "guild": info.get("guild_id"), "name": name, "when": when,
                                    "last": info.get("last_message_id"), "ai": use_ai, "updated": int(time.time() * 1000), "messages": len(msgs)}
            changed = True
            print(f"Scheduling: {key} {got['status']} {got.get('time_et') or ''} casters={got['casters']} officials={got['officials']}")
    if changed:
        sched["updated"] = int(time.time() * 1000)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(sched, f, indent=1, ensure_ascii=False)
            f.write("\n")


if __name__ == "__main__":
    import bot
    run({}, bot.token(), bot.api, None, None, bot.path, only=sys.argv[1:] or None)
