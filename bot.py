"""MLCS trade bot: reads the transactions channel, applies pick trades on top of
Bus's base order, and writes the current pick ownership.

Run:  python bot.py            (reads token.txt or DISCORD_BOT_TOKEN)
      python bot.py --offline  (re-uses messages.json from the last run)

The whole channel is re-read every run, so edited or deleted trade posts are
picked up automatically.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from parse_trades import parse_message
import transactions

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://discord.com/api/v10"
# Season 1 hub sheet, Free Agents tab: player name + Discord username, so the history shows sheet names
HUB_CSV = "https://docs.google.com/spreadsheets/d/1AFd5d2fF3-lhocMHGi0KzT3dUyV_d077bfhV0XOrNqA/export?format=csv&gid=969680045"
TEAM_ORDER = ["VAN", "SD", "LV", "TOR", "CLE", "SED", "NY", "NO",
              "CHC", "JAX", "LA", "HOU", "CIN", "PHI", "OKC", "DES"]


def path(name):
    return os.path.join(HERE, name)


def load_config():
    with open(path("config.json"), encoding="utf-8") as f:
        return json.load(f)


def token():
    t = os.environ.get("DISCORD_BOT_TOKEN")
    for name in ("token.txt", "token.txt.txt"):  # Notepad + hidden extensions can double it
        if not t and os.path.exists(path(name)):
            t = open(path(name), encoding="utf-8-sig").read().strip()
    if not t:
        sys.exit("No bot token: put it in token.txt next to bot.py (or set DISCORD_BOT_TOKEN).")
    return t


class NoAccess(Exception):
    pass


def api(route, tok, soft=False):
    req = urllib.request.Request(API + route, headers={
        "Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)"})
    while True:
        try:
            with urllib.request.urlopen(req) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(json.load(e).get("retry_after", 1)) + 0.2)
                continue
            if soft and e.code in (403, 404):
                raise NoAccess(e.code)
            body = e.read().decode("utf-8", "replace")
            hints = {401: "token is wrong or was reset",
                     403: "bot can't see that channel (check View Channel + Read Message History)",
                     404: "channel id is wrong, or the bot isn't in that server"}
            sys.exit(f"Discord error {e.code} on {route}: {hints.get(e.code, body)}")


def fetch_messages(cfg, tok):
    """Reads the transactions channel; until the bot can see it, falls back to the old channel."""
    tried = [(cfg["channel_id"], cfg.get("start_after_message_id"))]
    if cfg.get("fallback_channel_id"):
        tried.append((cfg["fallback_channel_id"], cfg.get("fallback_start_after_message_id")))
    for i, (ch, after) in enumerate(tried):
        try:
            return read_channel(ch, after, tok, soft=i < len(tried) - 1)
        except NoAccess as e:
            print(f"Can't read channel {ch} yet ({e}); trying the fallback channel.")


def read_channel(ch, after, tok, soft=False):
    info = api(f"/channels/{ch}", tok, soft)
    print(f"Reading #{info.get('name', ch)} ({ch})")
    roles = {r["id"]: r["name"] for r in api(f"/guilds/{info['guild_id']}/roles", tok)}
    msgs, after = [], after or "0"
    while True:
        page = api(f"/channels/{ch}/messages?limit=100&after={after}", tok)
        if not page:
            break
        msgs.extend(page)
        after = max(page, key=lambda m: int(m["id"]))["id"]
        if len(page) < 100:
            break
    msgs.sort(key=lambda m: int(m["id"]))
    global RAW, CHANNEL, GUILD
    RAW, CHANNEL, GUILD = msgs, ch, info["guild_id"]
    slim = [{"id": m["id"], "time": m["timestamp"], "author": m["author"].get("global_name") or m["author"]["username"],
             "content": m.get("content", ""),
             "embeds": [" ".join(filter(None, [e.get("title"), e.get("description")] +
                                        [f"{fl.get('name', '')}: {fl.get('value', '')}" for fl in e.get("fields", [])]))
                        for e in m.get("embeds", [])]} for m in msgs]
    return slim, roles


RAW, CHANNEL, GUILD = [], None, None
ROSTER_KINDS = {"signing", "release", "trade"}


def check_approvals(entries, roles, tok, cfg):
    """Roster moves (players signed, dropped or traded) posted after approval_since_message_id only count once
    someone with an MLCS Staff role has reacted with the MLCS logo. Marks each one "approved" or "pending"."""
    since = int(cfg.get("approval_since_message_id") or 0)
    if not since or not GUILD:
        return
    emoji_rx = re.compile(cfg.get("approval_emoji", "mlcs"), re.I)
    staff_rx = re.compile(cfg.get("approval_role", "staff"), re.I)
    raw = {m["id"]: m for m in RAW}
    members = {}

    def staff_name(uid, user):
        if uid not in members:
            try:
                members[uid] = api(f"/guilds/{GUILD}/members/{uid}", tok, soft=True)
            except NoAccess:
                members[uid] = {}
        mem = members[uid]
        if any(staff_rx.search(roles.get(r, "")) for r in mem.get("roles", [])):
            return transactions.clean_name(mem.get("nick") or user.get("global_name") or user["username"])
        return None

    exc_rx = re.compile(cfg.get("exception_emoji", "^🆓$"))

    def staff_reactor(e, em):
        key = f"{em['name']}:{em['id']}" if em.get("id") else em["name"]
        try:
            users = api(f"/channels/{CHANNEL}/messages/{e['id']}/reactions/{urllib.parse.quote(key)}?limit=100", tok, soft=True)
        except NoAccess:
            return None
        return next((w for w in (staff_name(u["id"], u) for u in users) if w), None)

    for e in entries:
        if int(e["id"]) <= since or not (set(e["kinds"]) & ROSTER_KINDS) or not e["players"]:
            continue
        e["approval"] = "pending"
        for r in (raw.get(e["id"]) or {}).get("reactions", []):
            em = r.get("emoji") or {}
            name = em.get("name") or ""
            if e["approval"] != "approved" and emoji_rx.search(name):
                who = staff_reactor(e, em)
                if who:
                    e["approval"], e["approved_by"] = "approved", who
            # 🆓 from MLCS Staff: an exception (e.g. a player left the server) - allowed outside a window and doesn't use a move
            if not e.get("exception") and exc_rx.search(name):
                who = staff_reactor(e, em)
                if who:
                    e["exception"], e["exception_by"] = True, who
                    e["approval"], e["approved_by"] = "approved", e.get("approved_by") or who
    # approvals / exceptions staff made on the website (the bot reacted for them; see staff.py)
    web = json.load(open(path("out/staff_reacts.json"), encoding="utf-8")) if os.path.exists(path("out/staff_reacts.json")) else {}
    for e in entries:
        w = web.get(e["id"])
        if not w or e.get("approval") is None:
            continue
        if w.get("exception") and not e.get("exception"):
            e["exception"], e["exception_by"] = True, w["exception"]
        if e["approval"] != "approved" and (w.get("approve") or w.get("exception")):
            e["approval"], e["approved_by"] = "approved", w.get("approve") or w.get("exception")
    pend = [e for e in entries if e.get("approval") == "pending"]
    if pend:
        print(f"{len(pend)} roster move(s) waiting for an MLCS Staff logo reaction:")
        for e in pend:
            print(f"  {e['date']}  {e['text'][:90]!r}")


def free_agents(cfg, tok, hub):
    """Everyone holding the Free Agent S1 role (needs the Server Members Intent switched on in the Developer Portal).
    Returns None when the member list can't be read, so the website falls back to the hub sheet."""
    role_rx = re.compile(cfg.get("free_agent_role", "^free agent s1$"), re.I)
    rid = next((r["id"] for r in api(f"/guilds/{GUILD}/roles", tok) if role_rx.search(r["name"].strip())), None)
    if not rid:
        print("No Free Agent S1 role found.")
        return None
    members, after = [], "0"
    try:
        while True:
            page = api(f"/guilds/{GUILD}/members?limit=1000&after={after}", tok, soft=True)
            members += page
            if len(page) < 1000:
                break
            after = page[-1]["user"]["id"]
    except NoAccess:
        print("Can't read the member list: switch on Server Members Intent (Developer Portal > Bot).")
        return None
    out = []
    for m in members:
        if rid not in m.get("roles", []) or m["user"].get("bot"):
            continue
        u = m["user"]
        shown = m.get("nick") or u.get("global_name") or u["username"]
        out.append({"discord": u["username"], "name": hub.get(u["username"].lower()) or transactions.clean_name(shown)})
    print(f"{len(out)} member(s) have the Free Agent S1 role.")
    return sorted(out, key=lambda f: f["name"].lower())


def hub_names():
    import csv
    import io
    try:
        with urllib.request.urlopen(urllib.request.Request(HUB_CSV, headers={"User-Agent": "MLCSTradeBot"}), timeout=30) as r:
            rows = list(csv.reader(io.StringIO(r.read().decode("utf-8"))))
    except Exception as e:
        print(f"(hub sheet unavailable, using Discord names: {e})")
        return {}
    return {r[3].strip().lower(): r[2].strip() for r in rows[6:] if len(r) > 4 and r[2].strip() and r[3].strip()}


def apply_trades(msgs, roles, base):
    owner = {(p["original"], p["round"]): p["owner"] for p in base}
    log, warnings = [], []
    for m in msgs:
        text = "\n".join([m["content"]] + m["embeds"])
        moves, notes = parse_message(text, roles, order={p["pick"]: (p["original"], p["round"]) for p in base})
        for n in notes:
            warnings.append(f"[{m['time'][:10]} msg {m['id']}] {n}")
        for mv in moves:
            key = (mv["original"], mv["round"])
            if key not in owner:
                warnings.append(f"[{m['time'][:10]} msg {m['id']}] unknown pick {key}")
                continue
            before = owner[key]
            if before == mv["receiver"]:
                warnings.append(f"[{m['time'][:10]} msg {m['id']}] {mv['receiver']} already owns {key[0]} RD{key[1]}")
                continue
            if mv["giver"] and before != mv["giver"]:
                warnings.append(f"[{m['time'][:10]} msg {m['id']}] {key[0]} RD{key[1]} was owned by {before}, "
                                f"not {mv['giver']} - applied anyway")
            owner[key] = mv["receiver"]
            log.append({"message_id": m["id"], "date": transactions.et_date(m["id"]), "pick": f"{key[0]} RD{key[1]}",
                        "from": before, "to": mv["receiver"], "text": mv["text"]})
    return owner, log, warnings


# Season 2 picks: base_s2.json holds every S2 pick's owner up to its "after" message (built from the channel export);
# newer posts are applied on top. Only picks that name the season count ("s2 r1", "season 2 2nd round").
S2_FIXES = {  # posts the parser can't read on its own: message id -> [(original team, round, new owner)]
    "1578253341325262859": [("CHC", 1, "CHC")],   # "@Chicago Union receive: 7 and there s2 r1" = Chicago's own 1st back from CIN
}


def apply_s2(msgs, roles, owner, after="0"):
    owner, log = dict(owner), []
    for m in msgs:
        if int(m["id"]) <= int(after):
            continue
        text = "\n".join([m["content"]] + m.get("embeds", []))
        if m["id"] in S2_FIXES:
            moves = [{"original": o, "round": r, "receiver": t, "text": text.strip()[:80]} for o, r, t in S2_FIXES[m["id"]]]
        else:
            moves, _ = parse_message(text, roles, season=2, require_season=True)
        for mv in moves:
            key = f"{mv['original']} {mv['round']}"
            if key not in owner or owner[key] == mv["receiver"]:
                continue
            log.append({"message_id": m["id"], "date": transactions.et_date(m["id"]), "pick": f"{mv['original']} RD{mv['round']}",
                        "from": owner[key], "to": mv["receiver"], "text": mv["text"]})
            owner[key] = mv["receiver"]
    return owner, log


def grid_rows(owner, base):
    """Rows for the 'S1 Draft Update' tab (paste at C7), same dash layout as the sheet."""
    lines = []
    for team in TEAM_ORDER:
        row = []
        for rd in range(1, 6):
            mine = owner.get((team, rd)) == team
            acq = [f"{p['original']} RD{rd}" for p in base
                   if p["round"] == rd and p["original"] != team and owner[(p["original"], rd)] == team]
            picks = ([f"Rd {rd}"] if mine else []) + acq
            if not picks:
                cells = ["-", "", ""]
            elif len(picks) == 1:
                cells = ["-", picks[0], "-"]
            elif len(picks) == 2:
                cells = picks + ["-"] if mine else ["-"] + picks
            else:
                cells = picks[:3]
            row += cells
        lines.append(row)
    return lines


TEAM_NAMES = {"VAN": "Vancouver Ravens", "SD": "San Diego Sol", "LV": "Las Vegas Lights", "TOR": "Toronto Tempest",
              "CLE": "Cleveland Steel", "SED": "Sedona Sentinels", "NY": "New York Knights", "NO": "New Orleans Krewe",
              "CHC": "Chicago Union", "JAX": "Jacksonville Kings", "LA": "Los Angeles Devils", "HOU": "Houston Havoc",
              "CIN": "Cincinnati Aces", "PHI": "Philadelphia Phantoms", "OKC": "Oklahoma City Bison", "DES": "Destin Hurricanes"}


def write_csv(name, rows):
    import csv
    with open(path(name), "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


def write_if_changed(name, text):
    p = path(name)
    if os.path.exists(p) and open(p, encoding="utf-8").read() == text:
        return
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def main():
    cfg = load_config()
    base = json.load(open(path("base_order_s1.json"), encoding="utf-8"))
    if "--offline" in sys.argv:
        cache = json.load(open(path("messages.json"), encoding="utf-8"))
        msgs, roles = cache["messages"], cache["roles"]
    else:
        tok = token()
        msgs, roles = fetch_messages(cfg, tok)
        json.dump({"messages": msgs, "roles": roles}, open(path("messages.json"), "w", encoding="utf-8"), indent=1)
    owner, log, warnings = apply_trades(msgs, roles, base)
    os.makedirs(path("out"), exist_ok=True)

    # 1) S1 Draft Update grid (paste/IMPORTDATA at C7): 16 rows x 15 cells, sheet's dash layout
    grid = grid_rows(owner, base)
    write_csv("out/s1_grid.csv", grid)
    with open(path("S1_Draft_Update_paste_C7.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join("\t".join(r) for r in grid) + "\n")
    # 2) owners table (same shape as 'S1 Draft Pick Value Data'!Y21:AN36): team name + 15 cells, full labels
    owners = []
    for team, row in zip(TEAM_ORDER, grid):
        owners.append([TEAM_NAMES[team]] + [f"{team} RD{i // 3 + 1}" if c.startswith("Rd ") else c for i, c in enumerate(row)])
    write_csv("out/s1_owners.csv", owners)
    # 3) trade log
    write_csv("out/s1_trades.csv", [["Date", "Pick", "From", "To", "As written", "Message"]] +
              [[t["date"], t["pick"], TEAM_NAMES[t["from"]], TEAM_NAMES[t["to"]], t["text"], t["message_id"]] for t in log])
    # 4) everything for the website
    order = [{"pick": p["pick"], "round": p["round"], "label": f"{p['original']} RD{p['round']}",
              "original": TEAM_NAMES[p["original"]], "owner": TEAM_NAMES[owner[(p["original"], p["round"])]]} for p in base]
    state = {"order": order, "trades": [dict(t, **{"from": TEAM_NAMES[t["from"]], "to": TEAM_NAMES[t["to"]]}) for t in log],
             "warnings": warnings}
    write_if_changed("out/s1_picks.json", json.dumps(state, indent=1, ensure_ascii=False) + "\n")
    # 5) Season 2 pick ownership
    s2 = json.load(open(path("base_s2.json"), encoding="utf-8"))
    s2_owner, s2_log = apply_s2(msgs, roles, s2["owner"], s2["after"])
    s2_state = {"picks": [{"label": f"{t} RD{r}", "round": r, "original": TEAM_NAMES[t], "owner": TEAM_NAMES[s2_owner[f"{t} {r}"]]}
                          for r in range(1, 6) for t in TEAM_ORDER],
                "trades": s2["trades"] + [dict(t, **{"from": TEAM_NAMES[t["from"]], "to": TEAM_NAMES[t["to"]]}) for t in s2_log]}
    write_if_changed("out/s2_picks.json", json.dumps(s2_state, indent=1, ensure_ascii=False) + "\n")
    # 6) transfer history for the website's Transactions page (kept from older runs / the channel export)
    if RAW:
        old = json.load(open(path("out/transactions.json"), encoding="utf-8")) if os.path.exists(path("out/transactions.json")) else []
        hub = hub_names()
        # 6a) staff actions from the website (approve / exception reactions, delete a match thread, bot posts)
        try:
            import staff
            staff.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(staff tools skipped: {e})")
        new = [transactions.plain_players(e, hub) for e in transactions.from_api(RAW, roles, hub)]
        check_approvals(new, roles, tok, cfg)
        hist = transactions.merge(old, new)
        for e in hist:   # dates in US Eastern time (older entries were saved with the UTC date)
            e["date"] = transactions.et_date(e["id"])
        # a drop because the player left the server is an exception on its own (no roster move used, allowed outside a window)
        for e in hist:
            transactions.plain_players(e, hub)   # players who left / were banned are written without a ping
            if not e.get("exception") and "release" in e["kinds"] and re.search(r"\bleft (the )?(server|discord|league)\b", e["text"], re.I):
                e["exception"], e["exception_note"] = True, "Player left the server"
            elif not e.get("exception") and "release" in e["kinds"] and re.search(r"\bbanned\b", e["text"], re.I):
                e["exception"], e["exception_note"] = True, "Player was banned"
        # exceptions listed in config.json by message id: {"<message id>": "reason"}
        for e in hist:
            reason = (cfg.get("exceptions") or {}).get(e["id"])
            if reason:
                e["exception"], e["exception_note"] = True, reason
        write_if_changed("out/transactions.json", json.dumps(hist, indent=1, ensure_ascii=False) + "\n")
        # 7) free agents = everyone with the Free Agent S1 role (the website compares it with the hub sheet + rosters)
        fa = free_agents(cfg, tok, hub)
        if fa is not None:
            write_if_changed("out/free_agents.json", json.dumps(fa, indent=1, ensure_ascii=False) + "\n")
        # 7b) players who left the server or were banned -> out/left_players.json (the website's Health tab; nobody is pinged)
        try:
            import members
            members.run(cfg, tok, api, NoAccess, GUILD, path, hub)
        except (Exception, SystemExit) as e:
            print(f"(left players skipped: {e})")
        # 8) community Pick'Ems + fan power rankings from the share images posted in the Pick'Ems channels
        try:
            import community
            community.run(cfg, tok, api, NoAccess, GUILD, path)
        except ImportError as e:
            print(f"(community channels skipped: {e})")
        # 9) announcements + game day posts (the website's Announcements page and stream schedule)
        try:
            import announcements
            announcements.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:   # never let this stop the transactions update
            print(f"(announcements skipped: {e})")
        # 10) score reports: ballchasing groups posted in #s1-score-reports -> out/score_reports.json (results + stats for the website)
        try:
            import scores
            scores.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(score reports skipped: {e})")
        # 11) Match of the Week poll + match threads when a week starts; the poll is counted (own-team votes left out) when it ends
        try:
            import motw
            motw.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(match of the week skipped: {e})")
        # 11b) scheduling: read the match threads for the staff ping (agreed time) + caster/official -> out/schedule.json (read only)
        try:
            import scheduling
            scheduling.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(scheduling skipped: {e})")
        # 12) result graphics for finished series (only once config.json has "results_channel")
        try:
            import results
            results.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(results skipped: {e})")
        # 13) Power Ranking Team fantasy league: offers, trades, pickups, draft, lineups, leaderboard (from the website)
        try:
            import prfantasy
            prfantasy.run(cfg, tok, api, NoAccess, GUILD, path)
        except Exception as e:
            print(f"(PR fantasy skipped: {e})")
    # once-a-day heartbeat so GitHub keeps the schedule switched on even when nobody trades
    write_if_changed("out/last_checked.txt", time.strftime("%Y-%m-%d", time.gmtime()) + "\n")

    print(f"Read {len(msgs)} message(s), applied {len(log)} pick move(s).")
    for t in log:
        print(f"  {t['date']}  {t['pick']}: {t['from']} -> {t['to']}   [{t['text']}]")
    if warnings:
        print("Check these:")
        for w in warnings:
            print("  " + w)
    print("Wrote out/ (s1_grid.csv, s1_owners.csv, s1_trades.csv, s1_picks.json) and S1_Draft_Update_paste_C7.txt")


if __name__ == "__main__":
    main()
