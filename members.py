"""Players who left the MLCS server or were banned, for the website's Staff > Health tab (out/left_players.json).

Every run this reads the server's member list (needs the Server Members Intent, like the free agent list) and, if the bot
may see it, the ban list, and checks every player on the Season 1 hub sheet (sheet name + Discord username) against them.
Only players who are missing are written out, with when the bot first noticed. Nobody is pinged and nothing is posted.
Test by hand:  python members.py
"""
import json
import os
import re
import time
import unicodedata


def norm(s):
    """'LĘMŲR' -> 'lemur', '_.sakuta_.' -> 'sakuta': letters and numbers only, accents dropped."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", s)


def names_of(m):
    """Every way a member can be written: username, display name, nickname and the name part of "TEAM | Name"."""
    u, nick = m["user"], m.get("nick") or ""
    out = {norm(u["username"]), norm(u.get("global_name")), norm(nick), norm(nick.split("|")[-1])}
    return {x for x in out if x}


def present(user, name, keys):
    """The hub player is in the server if a member's name matches the hub username or the sheet name, or one contains
    the other (4+ letters both, so 'innitbruv42' finds 'innitbruv420' but short names don't match by accident)."""
    want = {x for x in (norm(user), norm(name)) if x}
    for k in want:
        if k in keys["exact"]:
            return True
        if len(k) >= 4 and any(len(c) >= 4 and (k in c or c in k) for c in keys["all"]):
            return True
    return False


def run(cfg, tok, api, NoAccess, guild, path, hub=None):
    import bot
    hub = hub if hub is not None else bot.hub_names()   # discord username (lowercase) -> sheet name
    if not hub:
        print("Left players: no hub names, skipped.")
        return
    members, after = [], "0"
    try:
        while True:
            page = api(f"/guilds/{guild}/members?limit=1000&after={after}", tok, soft=True)
            members += page
            if len(page) < 1000:
                break
            after = page[-1]["user"]["id"]
    except (NoAccess, SystemExit):
        print("Left players: can't read the member list (Server Members Intent), skipped.")
        return
    if len(members) < 20:   # a broken read must never mark the whole league as gone
        print(f"Left players: only {len(members)} members read, skipped.")
        return
    here = {m["user"]["username"].lower() for m in members}
    keys = {"exact": set().union(*(names_of(m) for m in members))}
    keys["all"] = keys["exact"]
    banned = None
    try:
        banned, b_after = set(), "0"
        while True:
            page = api(f"/guilds/{guild}/bans?limit=1000&after={b_after}", tok, soft=True)
            banned |= {b["user"]["username"].lower() for b in page}
            if len(page) < 1000:
                break
            b_after = page[-1]["user"]["id"]
    except (Exception, SystemExit):
        banned = None   # the bot isn't allowed to see bans: "left" covers both
    p = path("out/left_players.json")
    try:
        old = {x["discord"]: x for x in json.load(open(p, encoding="utf-8")).get("players", [])}
    except Exception:
        old = {}
    now = int(time.time() * 1000)
    out = []
    for user, name in sorted(hub.items(), key=lambda kv: kv[1].lower()):
        if user in here or present(user, name, keys):   # a slightly different Discord name isn't "left"
            continue
        how = "banned" if banned is not None and user in banned else "left"
        prev = old.get(user) or {}
        out.append({"name": name, "discord": user, "how": how, "since": prev.get("since") or now})
    data = {"players": out, "bans_checked": banned is not None, "members": len(members)}
    try:
        same = json.load(open(p, encoding="utf-8"))
        same.pop("updated", None)
    except Exception:
        same = None
    if same != data:
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump({**data, "updated": now}, f, indent=1, ensure_ascii=False)
            f.write("\n")
    print(f"Left players: {len(out)} hub player(s) not in the server ({sum(x['how'] == 'banned' for x in out)} banned).")


if __name__ == "__main__":
    import bot
    cfg = json.load(open(bot.path("config.json"), encoding="utf-8")) if os.path.exists(bot.path("config.json")) else {}
    import results
    run(cfg, bot.token(), bot.api, bot.NoAccess, results.MLCS_GUILD, bot.path)
