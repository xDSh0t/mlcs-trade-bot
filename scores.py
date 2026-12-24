"""Score reports: series results + full player stats, straight from the ballchasing groups captains post in Discord.

Captains post in #s1-score-reports like Season 0:  "@Cleveland Steel 3-2 @Jacksonville Kings  https://ballchasing.com/group/..."
(a forfeit is "FFW - FFL"). This reads that channel, downloads every replay in each posted group from the ballchasing API
and writes out/score_reports.json. The website turns it into results, standings, player stats, ratings and records
(it works out which scheduled series each post is); the Stats sheet stays as a backup.

Needs the ballchasing API key: GitHub secret BALLCHASING_TOKEN, or ballchasing_token.txt next to this file.
Each replay is downloaded once; groups posted in the last 3 days are re-checked for replays added later.

Test without Discord:  python scores.py --s0 "<Season 0 score reports export>.csv" [how many posts]
"""
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://ballchasing.com/api"
GROUP_RX = re.compile(r"ballchasing\.com/group/([A-Za-z0-9_-]+)")
REPLAY_RX = re.compile(r"ballchasing\.com/replay/([0-9a-f-]{36})")
MAX_CALLS = 180          # per run, so a busy week never trips ballchasing's limits
RECHECK_DAYS = 3


class Limited(Exception):
    pass


def bc_token(path=None):
    t = os.environ.get("BALLCHASING_TOKEN")
    p = (path or (lambda n: os.path.join(os.path.dirname(os.path.abspath(__file__)), n)))("ballchasing_token.txt")
    if not t and os.path.exists(p):
        t = open(p, encoding="utf-8-sig").read().strip()
    return t or None


class BC:
    def __init__(self, token):
        self.token, self.calls, self.last = token, 0, 0.0

    def get(self, route):
        if self.calls >= MAX_CALLS:
            raise Limited("call budget for this run used up")
        for attempt in range(4):
            wait = 0.6 - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                with urllib.request.urlopen(urllib.request.Request(API + route, headers={"Authorization": self.token, "User-Agent": "MLCSTradeBot"}), timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    if attempt == 3:
                        raise Limited("ballchasing rate limit")
                    time.sleep(5 * (attempt + 1))
                    continue
                if e.code == 404:
                    return None
                raise


N = lambda v: round(v, 2) if isinstance(v, float) else (v or 0)


def slim_player(p):
    s = p.get("stats", {})
    c, b, m, o, d = (s.get(k, {}) for k in ("core", "boost", "movement", "positioning", "demo"))
    return {"name": p.get("name", "?"), "pid": f"{(p.get('id') or {}).get('platform', '')}:{(p.get('id') or {}).get('id', '')}",
            "start": N(p.get("start_time", 0)), "end": N(p.get("end_time", 0)),
            "score": N(c.get("score")), "goals": N(c.get("goals")), "assists": N(c.get("assists")), "saves": N(c.get("saves")), "shots": N(c.get("shots")),
            "mvp": bool(c.get("mvp")), "demos": N(d.get("inflicted")), "demosTaken": N(d.get("taken")),
            "bigPads": N(b.get("count_collected_big")), "smallPads": N(b.get("count_collected_small")), "stolenBig": N(b.get("count_stolen_big")),
            "stolenSmall": N(b.get("count_stolen_small")), "overfillStolen": N(b.get("amount_overfill_stolen")),
            "time0Boost": N(b.get("time_zero_boost")), "time100Boost": N(b.get("time_full_boost")),
            "avgSpeed": N(m.get("avg_speed")), "slow": N(m.get("time_slow_speed")), "boostSpeed": N(m.get("time_boost_speed")),
            "supersonic": N(m.get("time_supersonic_speed")), "powerslides": N(m.get("count_powerslide")),
            "defThird": N(o.get("time_defensive_third")), "neutralThird": N(o.get("time_neutral_third")), "offThird": N(o.get("time_offensive_third")),
            "behind": N(o.get("time_behind_ball")), "inFront": N(o.get("time_infront_ball")),
            "mostBack": N(o.get("time_most_back")), "mostForward": N(o.get("time_most_forward"))}


def slim_replay(r):
    side = lambda t: {"name": (t.get("name") or "").strip(), "goals": N(((t.get("stats") or {}).get("core") or {}).get("goals")),
                      "players": [slim_player(p) for p in t.get("players", [])]}
    return {"id": r["id"], "date": r.get("date", ""), "duration": N(r.get("duration")), "overtime": N(r.get("overtime_seconds")) if r.get("overtime") else 0,
            "map": r.get("map_name") or r.get("map_code", ""), "blue": side(r.get("blue") or {}), "orange": side(r.get("orange") or {})}


def parse_post(text, roles):
    """'@A 3-2 @B ...link' -> teams (in the order written), posted score, forfeit, group ids, single replay ids."""
    from transactions import TEAMS, ALIASES
    txt = re.sub(r"<@&(\d+)>", lambda m: "@" + roles.get(m.group(1), "?"), text or "")
    plain = re.sub(r"<a?:\w+:\d+>|:\w+:", " ", re.sub(r"https?://\S+", " ", txt))
    found = sorted((m.start(), ALIASES.get(t, t)) for t in TEAMS + list(ALIASES) for m in re.finditer(r"(?<![A-Za-z])" + re.escape(t) + r"(?![A-Za-z])", plain, re.I))
    teams = list(dict.fromkeys(t for _, t in found))
    sc = re.search(r"(?<!\d)(\d)\s*[-–]\s*(\d)(?!\d)", plain)
    ff = None if sc else re.search(r"\bFF[WL]?\b|forfeit", plain, re.I)   # "4-2 (G6 FF)" is one forfeited game, not a forfeited series
    ffw = re.search(r"\bFFW\b", plain)
    ffwin = None
    if ffw and found:   # the team written just before "FFW"
        before = [t for i, t in found if i < ffw.start()]
        ffwin = before[-1] if before else None
    return {"teams": teams[:2], "score": [int(sc.group(1)), int(sc.group(2))] if sc and not ff and len(teams) >= 2 else None,
            "ff": bool(ff) and len(teams) >= 2, "ffWinner": ffwin,
            "groups": list(dict.fromkeys(GROUP_RX.findall(txt))), "replays": list(dict.fromkeys(REPLAY_RX.findall(txt)))}


def join_posts(posts):
    """A score in one message and the link in the next one (same person, within 15 minutes) are one report."""
    out = []
    for p in posts:
        q = out[-1] if out else None
        if q and p["author"] == q["author"] and abs(_ts(p["time"]) - _ts(q["time"])) < 900 and (
                (not q["groups"] and not q["replays"] and (p["groups"] or p["replays"]) and not p["teams"]) or
                (not q["teams"] and (q["groups"] or q["replays"]) and p["teams"] and not p["groups"])):
            q["groups"] = list(dict.fromkeys(q["groups"] + p["groups"])); q["replays"] = list(dict.fromkeys(q["replays"] + p["replays"]))
            if not q["teams"]:
                q.update(teams=p["teams"], score=p["score"], ff=p["ff"], ffWinner=p["ffWinner"])
            q["text"] = (q["text"] + " / " + p["text"])[:300]
            continue
        out.append(p)
    return [p for p in out if p["groups"] or p["replays"] or (p["ff"] and len(p["teams"]) == 2)]


def _ts(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()


def fetch(posts, old, bc):
    """Fill each post's replays from ballchasing (cached by replay id in the previous output)."""
    maps = old.get("maps") or {}
    if not maps:
        try:
            maps = bc.get("/maps") or {}
        except Exception:
            maps = {}
    fetch.maps = maps
    cache = {r["id"]: r for p in old.get("posts", []) for r in p.get("games", [])}
    checked = {g: t for p in old.get("posts", []) for g, t in (p.get("checked") or {}).items()}
    now = time.time()
    for p in posts:
        ids, p["checked"] = [], {}
        try:
            for g in p["groups"]:
                fresh = now - dt.datetime.fromisoformat(p["time"].replace("Z", "+00:00")).timestamp() < RECHECK_DAYS * 86400
                prev = [r["id"] for r in old_games(old, p["id"], g)]
                if prev and not fresh and g in checked:
                    ids += prev
                    p["checked"][g] = checked[g]
                    continue
                lst = bc.get(f"/replays?group={g}&count=50&sort-by=replay-date&sort-dir=asc") or {"list": []}
                ids += [r["id"] for r in lst.get("list", [])]
                p["checked"][g] = int(now)
            ids += p["replays"]
            games = []
            for rid in dict.fromkeys(ids):
                if rid in cache and cache[rid].get("blue", {}).get("players"):
                    games.append(cache[rid])
                    continue
                r = bc.get(f"/replays/{rid}")
                if r and r.get("status") == "ok":
                    games.append(slim_replay(r))
                    cache[rid] = games[-1]
            for g in games:   # map codes -> names ("paname_dusk_p" -> "Champions Field (Day)")
                g["map"] = maps.get(g.get("map", ""), g.get("map", ""))
            games.sort(key=lambda r: r.get("date", ""))
            for g in games:
                g.setdefault("group", next((x for x in p["groups"]), ""))
            p["games"] = games
        except Limited as e:
            print(f"Scores: {e}; the rest waits for the next run.")
            p["games"] = [cache[i] for i in dict.fromkeys(ids) if i in cache]
            p["incomplete"] = True
            break
    return posts


def old_games(old, msg_id, group):
    for p in old.get("posts", []):
        if p["id"] == msg_id:
            return [r for r in p.get("games", []) if r.get("group") == group or not r.get("group")]
    return []


def write(path, posts):
    data = {"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "maps": getattr(fetch, "maps", {}), "posts": posts}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    if not os.path.exists(path) or open(path, encoding="utf-8").read().split("\n", 1)[0][40:] != text[40:]:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


def run(cfg, tok, api, NoAccess, guild, path):
    ch = cfg.get("score_channel")
    key = bc_token(path)
    if not ch:
        return
    if not key:
        print("Scores: no ballchasing key (BALLCHASING_TOKEN), skipped.")
        return
    try:
        info = api(f"/channels/{ch}", tok, soft=True)
        roles = {r["id"]: r["name"] for r in api(f"/guilds/{info['guild_id']}/roles", tok, soft=True)}
        msgs, after = [], "0"
        while True:
            page = api(f"/channels/{ch}/messages?limit=100&after={after}", tok, soft=True)
            msgs += page
            if len(page) < 100:
                break
            after = max(page, key=lambda m: int(m["id"]))["id"]
    except NoAccess as e:
        print(f"Scores: can't read the score reports channel {ch} ({e}).")
        return
    posts = []
    for m in sorted(msgs, key=lambda m: int(m["id"])):
        text = "\n".join([m.get("content", "")] + [e.get("url", "") for e in m.get("embeds", []) if e.get("url")])
        p = parse_post(text, roles)
        if not (p["groups"] or p["replays"] or p["ff"] or (p["score"] and len(p["teams"]) == 2)):
            continue
        posts.append({"id": m["id"], "time": m["timestamp"], "author": (m.get("member") or {}).get("nick") or m["author"].get("global_name") or m["author"]["username"],
                      "text": m.get("content", "")[:300], **p})
    posts = join_posts(posts)
    out = path("out/score_reports.json")
    old = json.load(open(out, encoding="utf-8")) if os.path.exists(out) else {}
    posts = fetch(posts, old, BC(key))
    write(out, posts)
    print(f"Scores: {len(posts)} score report(s), {sum(len(p.get('games', [])) for p in posts)} replays.")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--s0":
        rows = list(csv.DictReader(open(sys.argv[2], encoding="utf-8-sig")))
        limit = int(sys.argv[3]) if len(sys.argv) > 3 else 10 ** 6
        posts = []
        for i, r in enumerate(rows):
            p = parse_post(r["Content"], {})
            if not (p["groups"] or p["replays"] or p["ff"] or (p["score"] and len(p["teams"]) == 2)):
                continue
            t = dt.datetime.fromisoformat(r["Date"][:19]).replace(tzinfo=dt.timezone(dt.timedelta(hours=-5))).astimezone(dt.timezone.utc)
            posts.append({"id": f"s0-{i}", "time": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "author": r["Author"], "text": r["Content"][:300], **p})
        posts = join_posts(posts)[:limit]
        here = lambda n: os.path.join(os.path.dirname(os.path.abspath(__file__)), n)
        out = here("out/score_reports_s0_test.json")
        old = json.load(open(out, encoding="utf-8")) if os.path.exists(out) else {}
        bc = BC(bc_token())
        posts = fetch(posts, old, bc)
        write(out, posts)
        print(f"{len(posts)} posts, {sum(len(p.get('games', [])) for p in posts)} replays, {bc.calls} API calls -> {out}")
    else:
        print(__doc__)
