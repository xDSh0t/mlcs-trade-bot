"""Match of the Week: a Discord poll of the week's matchups, posted when the week starts (Monday 12:00 AM ET).

When the poll ends the bot counts the votes, leaving out anyone who voted for a match their own team plays in
(their team = a team role in the MLCS server), announces the winner and saves out/motw.json; the website marks
that series as Match of the Week on the Schedule, Standings, team pages, result cards and the weekly recap.

config.json:  "motw_channel": channel for the polls, "motw_hours": how long a poll runs (default 24),
              "team_guild": server whose team roles say which team a voter is on (default: the MLCS server).
Match threads: when the week starts the bot also opens a thread per series in "thread_channel" (matchup, week, win chance,
head-to-head, what to do), pinging both teams' roles when that server has them.
Mock now:  python motw.py --mock S1G1 <channel id> [poll hours]   (poll + match threads)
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
    body = {"content": f"⭐ **Match of the Week vote · {week_label(pre)}**\nVote for the match you're most hyped for. Votes for a match your own team plays in don't count."
                       + ("\n-# Mock poll for testing" if mock else ""),
            "poll": {"question": {"text": q[:300]}, "answers": [{"poll_media": {"text": f"{m['a']} vs {m['b']}"[:55]}} for m in ms],
                     "duration": int(hours), "allow_multiselect": False, "layout_type": 1},
            "allowed_mentions": {"parse": []}}
    msg = call(tok, "POST", f"/channels/{channel}/messages", body)
    answers = {str(a["answer_id"]): ms[i] for i, a in enumerate(msg["poll"]["answers"])}
    print(f"MOTW: poll {msg['id']} for {pre} with {len(ms)} matches, {hours}h.")
    gid = msg.get("guild_id") or (call(tok, "GET", f"/channels/{channel}") or {}).get("guild_id")
    return {"pre": pre, "label": week_label(pre), "channel": channel, "guild": gid, "message": msg["id"], "answers": answers,
            "ends": msg["poll"].get("expiry"), "done": False, "mock": mock}


def threads(tok, channel, pre, mock=False, have=None):
    """One thread per series of the week, opened with everything the two teams need (skips series in `have`)."""
    ms = [m for m in matchups(pre) if m.get("a") and m.get("b") and m["key"] not in (have or {})]
    info = call(tok, "GET", f"/channels/{channel}")
    roles = {}
    try:
        roles = {r["name"].lower(): r["id"] for r in call(tok, "GET", f"/guilds/{info['guild_id']}/roles")}
    except Exception:
        pass
    out = {}
    for m in ms:
        ping = lambda t: f"<@&{roles[t.lower()]}>" if t.lower() in roles else f"@{t}"
        rids = [roles[t.lower()] for t in (m["a"], m["b"]) if t.lower() in roles]
        th = call(tok, "POST", f"/channels/{channel}/threads", {"name": f"{m['ab']} vs {m['bb']} · {m['tab']}"[:100], "type": 11, "auto_archive_duration": 10080})
        c = m.get("chance") or .5
        hg = f" (games: {m['ab']} {m['h2hGames']})" if m.get("h2hGames") else ""
        text = (f"## ⚔️ {m['a']} vs {m['b']}\n**{week_label(pre)} · {m['slot']} · Bo{m['bo']}** · {m.get('when', '')}\n{ping(m['a'])} {ping(m['b'])}\n\n"
                f"📊 **Win chance:** {m['ab']} {round(100 * c)}% · {m['bb']} {round(100 * (1 - c))}%\n"
                f"🤝 **Head-to-head:** {m['h2h']}{hg}\n\n"
                f"🗓️ **Captains:** agree on a day and time here.\n"
                f"🏁 **After the series:** post the score and the ballchasing group in the score reports channel.\n"
                f"🔗 <https://mlcs-website.pages.dev/#schedule> · <https://mlcs-website.pages.dev/#team/{urllib.parse.quote(m['a'])}> · <https://mlcs-website.pages.dev/#team/{urllib.parse.quote(m['b'])}>"
                + ("\n-# Mock match thread for testing" if mock else ""))
        call(tok, "POST", f"/channels/{th['id']}/messages", {"content": text, "allowed_mentions": {"parse": [], "roles": rids}})
        out[m["key"]] = th["id"]
    print(f"Match threads: {len(out)} opened for {pre}.")
    return {"pre": pre, "channel": channel, "threads": out, "mock": mock}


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
            + f"\n<https://mlcs-website.pages.dev/#schedule>" + ("\n-# Mock poll for testing" if e.get("mock") else ""))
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


def run(cfg, tok, api, NoAccess, guild, path):
    channel = cfg.get("motw_channel")
    if not channel:
        return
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
    for pre, day in WEEK_START.items():
        start = et_monday_midnight(day)
        if not (tch and start <= now < start + 7 * 86400):
            continue
        ct = state["threads"].get(pre)
        if ct and ct.get("mock"):
            ct = None
        try:
            new = threads(tok, tch, pre, have=(ct or {}).get("threads"))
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
    else:
        print(__doc__)
