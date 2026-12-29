"""Match scheduling, read from the match threads: teams agree on a time in their thread and ping MLCS Officials / MLCS
Caster, and someone with those roles answers. Every run this reads the threads that have new messages and saves, per
series, the last message that pinged Officials/Caster (the agreed time, as the teams wrote it) and the people with the
Caster / Officials role who posted after it, in out/schedule.json (the website's Staff > Scheduling list).

Nothing is ever posted: this only reads the threads.
Test by hand:  python scheduling.py [series keys]   (reads the match threads, prints what it found)
"""
import json
import re
import sys
import time

import motw

ROLE_TAGS = {"mlcs caster": "Caster", "mlcs officials": "Official"}


def messages(tok, tid):
    out, before = [], None
    for _ in range(4):   # newest 400 messages at most
        page = motw.call(tok, "GET", f"/channels/{tid}/messages?limit=100" + (f"&before={before}" if before else "")) or []
        out += page
        if len(page) < 100:
            break
        before = page[-1]["id"]
    return out[::-1]


def name_of(m):
    return (m.get("member") or {}).get("nick") or m["author"].get("global_name") or m["author"]["username"]


def read(msgs, roles, member_roles):
    """The last message pinging Officials/Caster, and the Caster / Officials people who posted after it."""
    staff_ids = {i for i, n in roles.items() if n.lower() in ROLE_TAGS}
    ping = None
    for i, m in enumerate(msgs):
        if not m["author"].get("bot") and set(m.get("mention_roles") or []) & staff_ids:
            ping = i
    if ping is None:
        return {"status": "not_scheduled", "casters": [], "officials": [], "said": "", "by": "", "at": None}
    tag = lambda m: {ROLE_TAGS[roles[r].lower()] for r in member_roles.get(m["author"]["id"], []) if roles.get(r, "").lower() in ROLE_TAGS}
    after = msgs[ping + 1:]
    m = msgs[ping]
    said = re.sub(r"<@&?!?\d+>", "", m["content"]).strip()
    return {"status": "pinged", "casters": sorted({name_of(x) for x in after if "Caster" in tag(x)}),
            "officials": sorted({name_of(x) for x in after if "Official" in tag(x)}), "said": said[:240], "by": name_of(m), "at": m["timestamp"]}


def run(cfg, tok, api, NoAccess, guild, path, only=None):
    state = motw.load(path)
    p = path("out/schedule.json")
    try:
        sched = json.load(open(p, encoding="utf-8"))
    except Exception:
        sched = {"series": {}}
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
            if info.get("last_message_id") == old.get("last") and not only:
                continue   # nothing new in the thread
            msgs = messages(tok, tid)
            for m in msgs:   # who has the Caster / Officials role (looked up once per person)
                aid = m["author"]["id"]
                if aid not in member_roles and not m["author"].get("bot"):
                    try:
                        member_roles[aid] = motw.call(tok, "GET", f"/guilds/{info['guild_id']}/members/{aid}").get("roles", [])
                    except Exception:
                        member_roles[aid] = []
            got = read(msgs, roles, member_roles)
            sched["series"][key] = {**got, "key": key, "pre": pre, "thread": tid, "guild": info.get("guild_id"), "name": info.get("name", key),
                                    "last": info.get("last_message_id"), "updated": int(time.time() * 1000), "messages": len(msgs)}
            changed = True
            print(f"Scheduling: {key} {got['status']} \"{got['said'][:60]}\" casters={got['casters']} officials={got['officials']}")
    if changed:
        sched["updated"] = int(time.time() * 1000)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(sched, f, indent=1, ensure_ascii=False)
            f.write("\n")


if __name__ == "__main__":
    import bot
    run({}, bot.token(), bot.api, None, None, bot.path, only=sys.argv[1:] or None)
