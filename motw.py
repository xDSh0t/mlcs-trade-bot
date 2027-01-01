"""Match of the Week: a Discord poll of the week's matchups, posted when the week starts (Monday 12:00 AM ET).

When the poll ends the bot counts the votes, leaving out anyone who voted for a match their own team plays in
(their team = a team role in the MLCS server), announces the winner and saves out/motw.json; the website marks
that series as Match of the Week on the Schedule, Standings, team pages, result cards and the weekly recap.

config.json:  "motw_channel": channel for the polls, "motw_hours": how long a poll runs (default 24),
              "team_guild": server whose team roles say which team a voter is on (default: the MLCS server).
Match threads: the Sunday before each week at 8:00 PM ET (or the time staff set in Match Ops) the bot opens a private thread per series in "thread_channel" with the league's
match thread message, pinging both teams' roles, then edits in MLCS Caster / Officials / Staff so they're added without a ping.
Mock now:  python motw.py --mock S1G1 <channel id> [poll hours]   (poll + match threads)
Showmatch: python motw.py --showmatch <channel id> PHI NY "Saturday, January 2nd at 8:00 PM EST" [--yes]
           one private thread like a match thread; without --yes it only prints a preview.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request

API = "https://discord.com/api/v10"
MLCS_GUILD = "1486451046053183621"
# each week's Monday (same calendar as the website); a regional week covers both quarterfinal rounds
WEEK_START = {"S1G1": "2027-01-11", "S1G2": "2027-01-18", "S1G3": "2027-01-25", "S1R1": "2027-02-01", "S1R3": "2027-02-08", "S1R4": "2027-02-15",
              "S2G1": "2027-03-01", "S2G2": "2027-03-08", "S2G3": "2027-03-15", "S2R1": "2027-03-22", "S2R3": "2027-03-29", "S2R4": "2027-04-05",
              "F1": "2027-04-12", "F2": "2027-04-19", "F3": "2027-04-26"}
LABEL = {"G": "Groups week {w}", "R1": "Regional quarterfinals", "R3": "Regional semifinals", "R4": "Regional grand finals"}


def week_label(pre):
    if pre.startswith("F"):
        return "Finals · " + {"1": "Quarterfinals", "2": "Semifinals", "3": "Grand final"}[pre[1]]
    split = f"Split {pre[1]}"
    return f"{split} · " + (LABEL["G"].format(w=pre[3]) if pre[2] == "G" else LABEL[pre[2:]])


def et_monday_midnight(day):   # "2027-01-11" -> that Monday 12:00 AM US Eastern, as UTC epoch seconds
    d = dt.datetime.fromisoformat(day)
    dst = dt.datetime(d.year, 3, 8) <= d < dt.datetime(d.year, 11, 1)   # close enough for Mondays (EDT from mid-March)
    return (d + dt.timedelta(hours=4 if dst else 5)).replace(tzinfo=dt.timezone.utc).timestamp()


def call(tok, method, route, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + route, data=data, method=method, headers={"Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)",
                                                                                 **({"Content-Type": "application/json"} if data else {})})
    for _ in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                t = r.read()
                return json.loads(t) if t else None
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(json.load(e).get("retry_after", 1)) + .3)
                continue
            raise


def matchups(pre):
    """The week's matchups (teams + win chance) as the website has them."""
    import results
    return results.dom_json("weekmatches/" + pre, "weekmatches") or []


def create(tok, channel, pre, hours, mock=False):
    ms = [m for m in matchups(pre) if m.get("a") and m.get("b")][:10]
    if len(ms) < 2:
        print(f"MOTW: fewer than 2 matchups known for {pre}, no poll.")
        return None
    q = f"⭐ Match of the Week · {week_label(pre)}: which match are you watching?"
    body = {"content": f"⭐ **Match of the Week vote · {week_label(pre)}**\nVote for the match you're most hyped for. Votes for a match your own team plays in don't count.",
            "poll": {"question": {"text": q[:300]}, "answers": [{"poll_media": {"text": f"{m['a']} vs {m['b']}"[:55]}} for m in ms],
                     "duration": int(hours), "allow_multiselect": False, "layout_type": 1},
            "allowed_mentions": {"parse": []}}
    msg = call(tok, "POST", f"/channels/{channel}/messages", body)
    answers = {str(a["answer_id"]): ms[i] for i, a in enumerate(msg["poll"]["answers"])}
    print(f"MOTW: poll {msg['id']} for {pre} with {len(ms)} matches, {hours}h.")
    gid = msg.get("guild_id") or (call(tok, "GET", f"/channels/{channel}") or {}).get("guild_id")
    return {"pre": pre, "label": week_label(pre), "channel": channel, "guild": gid, "message": msg["id"], "answers": answers,
            "ends": msg["poll"].get("expiry"), "done": False, "mock": mock}


STAFF_ROLES = ["MLCS Caster", "MLCS Officials", "MLCS Staff"]   # added to every match thread without being pinged


def week_title(pre):   # "S1G1" -> "Split 1 Group Stage Week 1"
    if pre.startswith("F"):
        return "Finals " + {"1": "Quarterfinals", "2": "Semifinals", "3": "Grand Final"}[pre[1]]
    split = f"Split {pre[1]}"
    return f"{split} Group Stage Week {pre[3]}" if pre[2] == "G" else f"{split} Regionals " + {"R1": "Quarterfinals", "R2": "Quarterfinals", "R3": "Semifinals", "R4": "Grand Final"}[pre[2:4]]


def thread_text(pre, m, ping, score, staff, mock, tpl=None):
    if tpl:   # the message staff set on the website (Match Ops > Match threads): {a} {b} {week} {bo} {scores} {staff}
        t = (tpl.replace("{a}", ping(m["a"])).replace("{b}", ping(m["b"])).replace("{week}", week_title(pre))
             .replace("{bo}", str(m["bo"])).replace("{scores}", score))
        if "{staff}" in t:
            return t.replace("{staff}", staff + "\n\n" if staff else "")
        return t + ("\n\n" + staff if staff else "")   # the staff roles always have to be mentioned, or they can't see the thread
    return (f"Welcome to MLCS Season 1 {week_title(pre)}\n{ping(m['a'])} Vs. {ping(m['b'])}\n\n"
            f"This series will be a best of {m['bo']}. Replays must be submitted with a ballchasing link in {score} by the winning team's captain or owner "
            f"by Sunday at 11:59PM EST. You must use the Team Voice Channels provided in the MLCS Server.\n\n"
            f"PLEASE ENSURE THAT PLAYER ANONYMIZATION IS DISABLED\n\n"
            + (staff + "\n\n" if staff else "") + "Best of Luck!")


def threads(tok, channel, pre, mock=False, have=None, tpl=None):
    """One private thread per series of the week. The message pings both teams (which adds them to the thread), then is
    edited to add the MLCS Caster / Officials / Staff roles: an edit never notifies anyone, but the mention still adds
    those roles to the thread so they can see it. Skips series in `have`."""
    import results
    ms = [m for m in matchups(pre) if m.get("a") and m.get("b") and m["key"] not in (have or {})]
    info = call(tok, "GET", f"/channels/{channel}")
    test = str(channel) == str(results._cfg().get("test_channel") or "")
    roles, score = {}, "s1-score-reports"
    try:
        roles = {r["name"].lower(): r["id"] for r in call(tok, "GET", f"/guilds/{info['guild_id']}/roles")}
        score = next((f"<#{c['id']}>" for c in call(tok, "GET", f"/guilds/{info['guild_id']}/channels") if c["name"] == "s1-score-reports"), score)
    except Exception:
        pass
    sids = [roles[r.lower()] for r in STAFF_ROLES if r.lower() in roles]
    staff = "\n".join(f"<@&{roles[r.lower()]}>" if r.lower() in roles else f"@{r}" for r in STAFF_ROLES)
    out = {}
    for m in ms:
        ping = lambda t: f"<@&{roles[t.lower()]}>" if t.lower() in roles and not test else f"@{t}"
        rids = [roles[t.lower()] for t in (m["a"], m["b"]) if t.lower() in roles]
        th = call(tok, "POST", f"/channels/{channel}/threads", {"name": f"{m['ab']} vs {m['bb']} · {m['tab']}"[:100], "type": 12, "invitable": False, "auto_archive_duration": 10080})
        text, allowed = results.test_safe(channel, thread_text(pre, m, ping, score, "", mock, tpl), rids)
        msg = call(tok, "POST", f"/channels/{th['id']}/messages", {"content": text, "allowed_mentions": allowed})
        if not test:   # in the test channel only the test people are added, never the staff roles
            call(tok, "PATCH", f"/channels/{th['id']}/messages/{msg['id']}", {"content": thread_text(pre, m, ping, score, staff, mock, tpl), "allowed_mentions": {"parse": [], "roles": rids + sids}})
        out[m["key"]] = th["id"]
    print(f"Match threads: {len(out)} opened for {pre}.")
    return {"pre": pre, "channel": channel, "guild": info.get("guild_id"), "threads": out, "mock": mock}


def showmatch_text(a, b, ping, when, staff):
    return (f"Welcome to the MLCS Season 1 Official Showmatch\n{ping(a)} Vs. {ping(b)}\n\n"
            f"This showmatch will be played on {when}. You must use the Team Voice Channels provided in the MLCS Server.\n\n"
            f"PLEASE ENSURE THAT PLAYER ANONYMIZATION IS DISABLED\n\n"
            + (staff + "\n\n" if staff else "") + "Best of Luck!")


def showmatch(tok, channel, a, b, when, post=False):
    """A one-off private thread for a showmatch (not a league series): same as a match thread, the message pings both
    teams' roles, then is edited to add MLCS Caster / Officials / Staff without a ping. `a`/`b` are team names or
    abbreviations (PHI, NY...), `when` is the text after "played on". Without post=True it only prints a preview."""
    import bot
    import results
    full = lambda t: bot.TEAM_NAMES.get(t.upper(), t)
    a, b = full(a), full(b)
    ab = {v: k for k, v in bot.TEAM_NAMES.items()}
    name = f"{ab.get(a, a)} vs {ab.get(b, b)} · Showmatch"
    info = call(tok, "GET", f"/channels/{channel}")
    test = str(channel) in {str(c) for c in [results._cfg().get("test_channel"), *(results._cfg().get("test_channels") or [])] if c}
    roles = {r["name"].lower(): r["id"] for r in call(tok, "GET", f"/guilds/{info['guild_id']}/roles")}
    missing = [t for t in (a, b, *STAFF_ROLES) if t.lower() not in roles]
    if missing:
        raise SystemExit(f"Showmatch: no role named {', '.join(missing)} in that server, nothing made.")
    ping = lambda t: f"<@&{roles[t.lower()]}>" if not test else f"@{t}"
    rids, sids = [roles[a.lower()], roles[b.lower()]], [roles[r.lower()] for r in STAFF_ROLES]
    staff = "\n".join(f"<@&{i}>" for i in sids)
    if not post:
        print(f"PREVIEW (nothing posted) · #{info.get('name')} · thread \"{name}\" · private\n--- first message (pings {a} + {b}):\n"
              + showmatch_text(a, b, lambda t: '@' + t, when, "") + f"\n--- then edited to (adds {', '.join(STAFF_ROLES)} without a ping):\n"
              + showmatch_text(a, b, lambda t: '@' + t, when, "\n".join('@' + r for r in STAFF_ROLES)) + "\n--- add --yes to make it.")
        return None
    th = call(tok, "POST", f"/channels/{channel}/threads", {"name": name[:100], "type": 12, "invitable": False, "auto_archive_duration": 10080})
    text, allowed = results.test_safe(channel, showmatch_text(a, b, ping, when, ""), rids)
    msg = call(tok, "POST", f"/channels/{th['id']}/messages", {"content": text, "allowed_mentions": allowed})
    if not test:   # in a test channel only the test people are added, never the staff roles
        call(tok, "PATCH", f"/channels/{th['id']}/messages/{msg['id']}", {"content": showmatch_text(a, b, ping, when, staff), "allowed_mentions": {"parse": [], "roles": rids + sids}})
    print(f"Showmatch thread made: {name} ({th['id']}).")
    return {"a": a, "b": b, "when": when, "channel": channel, "guild": info.get("guild_id"), "thread": th["id"], "at": int(time.time())}


def showmatch_edit(tok, thread, a, b, when, test=False):
    """Change a showmatch thread made earlier (from Match Ops on the website): the teams, the time, and the thread name.
    The bot edits its own first message; an edit never pings anyone, and the roles mentioned stay added to the thread."""
    import bot
    import results
    full = lambda t: bot.TEAM_NAMES.get(t.upper(), t)
    a, b = full(a), full(b)
    ab = {v: k for k, v in bot.TEAM_NAMES.items()}
    info = call(tok, "GET", f"/channels/{thread}")
    me = call(tok, "GET", "/users/@me")["id"]
    msgs = [m for m in (call(tok, "GET", f"/channels/{thread}/messages?limit=50") or []) if m["author"]["id"] == me]
    if not msgs:
        raise RuntimeError("couldn't find the bot's message in that thread")
    first = sorted(msgs, key=lambda m: int(m["id"]))[0]
    roles = {r["name"].lower(): r["id"] for r in call(tok, "GET", f"/guilds/{info['guild_id']}/roles")}
    missing = [t for t in (a, b, *STAFF_ROLES) if t.lower() not in roles]
    if missing:
        raise RuntimeError(f"no role named {', '.join(missing)}")
    ping = lambda t: f"<@&{roles[t.lower()]}>" if not test else f"@{t}"
    rids, sids = [roles[a.lower()], roles[b.lower()]], [roles[r.lower()] for r in STAFF_ROLES]
    if test:
        text, allowed = results.test_safe(info.get("parent_id") or thread, showmatch_text(a, b, ping, when, ""), rids)
        body = {"content": text, "allowed_mentions": {"parse": []}}
    else:
        body = {"content": showmatch_text(a, b, ping, when, "\n".join(f"<@&{i}>" for i in sids)), "allowed_mentions": {"parse": [], "roles": rids + sids}}
    call(tok, "PATCH", f"/channels/{thread}/messages/{first['id']}", body)
    call(tok, "PATCH", f"/channels/{thread}", {"name": f"{ab.get(a, a)} vs {ab.get(b, b)} · Showmatch"[:100]})
    return f"Thread updated · {info.get('guild_id')}/{thread}"


def team_of(tok, guild, uid, roles, cache):
    if uid not in cache:
        try:
            m = call(tok, "GET", f"/guilds/{guild}/members/{uid}")
            cache[uid] = [roles[r] for r in m.get("roles", []) if r in roles]
        except Exception:
            cache[uid] = []
    return cache[uid]


def tally(tok, e, team_guild):
    msg = call(tok, "GET", f"/channels/{e['channel']}/messages/{e['message']}")
    poll = msg.get("poll") or {}
    ends = dt.datetime.fromisoformat(poll.get("expiry", e["ends"]).replace("Z", "+00:00")).timestamp()
    if not (poll.get("results") or {}).get("is_finalized") and time.time() < ends:
        return False
    from transactions import TEAMS, ALIASES
    roles = {}
    try:
        roles = {r["id"]: ALIASES.get(r["name"], r["name"]) for r in call(tok, "GET", f"/guilds/{team_guild}/roles") if ALIASES.get(r["name"], r["name"]) in TEAMS}
    except Exception:
        pass
    cache, votes, ignored = {}, {}, 0
    for aid, m in e["answers"].items():
        users, after = [], None
        while True:
            page = call(tok, "GET", f"/channels/{e['channel']}/polls/{e['message']}/answers/{aid}?limit=100" + (f"&after={after}" if after else ""))["users"]
            users += page
            if len(page) < 100:
                break
            after = page[-1]["id"]
        n = 0
        for u in users:
            if set(team_of(tok, team_guild, u["id"], roles, cache)) & {m["a"], m["b"]}:
                ignored += 1          # voted for their own team's match
            else:
                n += 1
        votes[m["key"]] = n
    ms = list(e["answers"].values())
    best = max(ms, key=lambda m: (votes.get(m["key"], 0), -abs((m.get("chance") or .5) - .5)))   # tie: the closer match
    e.update(done=True, key=best["key"], a=best["a"], b=best["b"], votes=votes, ignored=ignored, total=sum(votes.values()))
    pings = " ".join(f"@{t}" for t in (best["a"], best["b"]))
    text = (f"⭐ **Match of the Week · {e['label']}**\n**{best['a']} vs {best['b']}** with **{votes.get(best['key'], 0)}** of {e['total']} votes!"
            + (f"\n-# {ignored} vote{'s' if ignored != 1 else ''} for a voter's own team's match didn't count." if ignored else "")
            + f"\n<https://mlcs-website.pages.dev/#schedule>")
    call(tok, "POST", f"/channels/{e['channel']}/messages", {"content": text, "allowed_mentions": {"parse": []}, "message_reference": {"message_id": e["message"]}})
    print(f"MOTW: {e['pre']} -> {best['a']} vs {best['b']} ({votes.get(best['key'], 0)}/{e['total']}, {ignored} own-team votes left out)")
    return True


def load(path):
    p = path("out/motw.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"weeks": {}}


def save(path, state):
    with open(path("out/motw.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
        f.write("\n")


def staff_dates():
    """Week starts MLCS Staff set on the website (Staff > Dates); the calendar above fills the rest."""
    import results
    u = urllib.parse.urlparse(results.SITE)
    try:
        req = urllib.request.Request(f"{u.scheme}://{u.netloc}/api/staff/dates", headers={"User-Agent": "MLCSTradeBot (local, 1.0)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            weeks = json.load(r).get("weeks") or {}
        for k in WEEK_START:
            if isinstance(weeks.get(k), str) and len(weeks[k]) == 10:
                WEEK_START[k] = weeks[k]
    except Exception as e:
        print(f"MOTW: staff dates unavailable, using the built-in calendar ({e})")


def staff_threads():
    """Match thread settings staff set on the website (Match Ops > Match threads): {"def": message, "weeks": {"S1G1": {"open", "text"}}}."""
    import results
    u = urllib.parse.urlparse(results.SITE)
    try:
        req = urllib.request.Request(f"{u.scheme}://{u.netloc}/api/staff/threads", headers={"User-Agent": "MLCSTradeBot (local, 1.0)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            c = json.load(r)
        return c if isinstance(c, dict) else {}
    except Exception as e:
        print(f"Match threads: website settings unavailable, using the standard message and Monday 12:00 AM ({e})")
        return {}


def et_time(s):   # "2027-01-10 20:00" (US Eastern) -> UTC epoch seconds
    d = dt.datetime.fromisoformat(s.replace(" ", "T"))
    dst = dt.datetime(d.year, 3, 8) <= d < dt.datetime(d.year, 11, 1)
    return (d + dt.timedelta(hours=4 if dst else 5)).replace(tzinfo=dt.timezone.utc).timestamp()


def run(cfg, tok, api, NoAccess, guild, path):
    channel = cfg.get("motw_channel")
    if not channel:
        return
    staff_dates()
    state, changed = load(path), False
    team_guild = cfg.get("team_guild") or MLCS_GUILD
    for e in state["weeks"].values():   # finished polls: count + announce
        if not e.get("done"):
            try:
                changed |= tally(tok, e, team_guild)
            except Exception as ex:
                print(f"MOTW: couldn't count {e['pre']}: {ex}")
    now = time.time()
    state.setdefault("threads", {})
    for pre, day in WEEK_START.items():   # a new week started in the last day: post its poll + open its match threads
        start = et_monday_midnight(day)
        if not (start <= now < start + 86400):
            continue
        cur = state["weeks"].get(pre)
        if not cur or cur.get("mock"):
            e = create(tok, channel, pre, cfg.get("motw_hours", 24))
            if e:
                state["weeks"][pre] = e
                changed = True
    # match threads: every series of the current week, including ones whose teams are only known mid-week (lower bracket)
    tch = cfg.get("thread_channel")
    tcfg = staff_threads() if tch else {}
    for pre, day in WEEK_START.items():
        monday = et_monday_midnight(day)
        wk = (tcfg.get("weeks") or {}).get(pre) or {}
        # threads open the Sunday before the week at 8:00 PM ET, unless staff picked another time on the website;
        # they stay open for new series (e.g. lower bracket teams found mid-week) until the week ends
        sunday = et_time((dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat() + " 20:00")
        try:
            start = et_time(wk["open"]) if wk.get("open") else sunday
        except Exception:
            start = sunday
        if not (tch and start <= now < max(monday + 7 * 86400, start + 86400)):
            continue
        ct = state["threads"].get(pre)
        if ct and ct.get("mock"):
            ct = None
        try:
            new = threads(tok, tch, pre, have=(ct or {}).get("threads"), tpl=wk.get("text") or tcfg.get("def"))
            if new["threads"] or not ct:
                state["threads"][pre] = {**(ct or new), "threads": {**((ct or {}).get("threads") or {}), **new["threads"]}, "mock": False}
                changed = True
        except Exception as ex:
            print(f"Match threads: couldn't open {pre}: {ex}")
    if changed:
        save(path, state)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--mock":
        import bot
        here = bot.path
        state = load(here)
        tok = bot.token()
        e = create(tok, sys.argv[3], sys.argv[2], int(sys.argv[4]) if len(sys.argv) > 4 else 1, mock=True)
        if e:
            state["weeks"][sys.argv[2]] = e
        state.setdefault("threads", {})[sys.argv[2]] = threads(tok, sys.argv[3], sys.argv[2], mock=True)
        save(here, state)
    elif len(sys.argv) >= 6 and sys.argv[1] == "--showmatch":
        import bot
        here = bot.path
        e = showmatch(bot.token(), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], post="--yes" in sys.argv[6:])
        if e:
            state = load(here)
            state.setdefault("showmatches", []).append(e)
            save(here, state)
    else:
        print(__doc__)
