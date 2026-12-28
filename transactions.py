"""Turns transactions-channel posts into a clean transfer history for the website.

Each post becomes one entry: date, season, the teams and players it mentions, what kind of
move it is (trade / signing / release / tag / staff / picks / notice) and the cleaned text.
Chat that doesn't name a team (reactions, gifs, "approved by me") is skipped.

Run on a DiscordChatExporter JSON export:
    python transactions.py "<export>.json" out/transactions.json
bot.py also calls history() on every run with the messages it downloads.
"""
import json
import re
import sys

TEAMS = ["Vancouver Ravens", "San Diego Sol", "Las Vegas Lights", "Toronto Tempest", "Cleveland Steel", "Sedona Sentinels",
         "New York Knights", "New Orleans Krewe", "Chicago Union", "Jacksonville Kings", "Los Angeles Devils", "Houston Havoc",
         "Cincinnati Aces", "Philadelphia Phantoms", "Oklahoma City Bison", "Destin Hurricanes"]
# old / alternate names -> current team
ALIASES = {"Chicago Flames": "Chicago Union", "Atlanta Archangels": "Cincinnati Aces", "Atlanta": "Cincinnati Aces",
           "Seattle Sonics": "Vancouver Ravens", "Malibu Breeze": "Cleveland Steel", "Los Angeles Pulse": "Los Angeles Devils",
           "San Diego Dinosaurs": "San Diego Sol", "Jaxonville Kings": "Jacksonville Kings"}
S1_OPEN = "2026-10-21"   # "TRANSACTIONS ARE NOW OPEN" - everything from here on is the Season 1 offseason

KINDS = [
    ("notice", r"rosters are now locked|transactions are now open"),
    ("trade", r"\btrades?\b|\brec[ie]+ve?s?\b|\brecive\b|\bget\b|\bacquires?\b"),
    ("signing", r"\bpicks? ?up\b|\bpickup\b|\bsigns?\b"),
    # an untag is a drop: an owner untagging their tagged player drops them; an owner untagging themselves can't play this season
    ("release", r"\bdrops?\b|\breleases?\b|\bun-?tag(s|ged)?\b|enters free agency|step downs?"),
    ("tag", r"(?<!un)(?<!un-)\btags?\b"),
    ("staff", r"capt\w*n|capitan|co[- ]?owner|\bowner(ship)?\b|\bcoach\b|\bagm\b|\bgm\b|caster|app?oints?|designates?|promot|demote"),
    ("lineup", r"active roster|sub roster|\ba sub\b"),
    ("picks", r"\bpicks?\b(?! ?up)|\bround\b|\brd ?\d|\b\d+(st|nd|rd|th)\b|\bs[12] ?r?\d"),
]
ROLE = r"(?:as|for) (?:a |the )?(?:co[- ]?owner|coach|caster|owner|franchise owner|agm)"


def clean_name(s):
    """'VAN | Lemon' -> 'Lemon', 'Shooty 🏆' -> 'Shooty'."""
    s = s.split("|")[-1].strip()
    s = re.sub(r"[^\w.\-'!?() ]+$", "", s).strip()
    return s or "?"



def et_date(msg_id):
    """The date a Discord message was posted, in US Eastern time (EDT from the 2nd Sunday of March to the 1st Sunday of November)."""
    import datetime as dt
    utc = dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=(int(msg_id) >> 22) + 1420070400000)
    def nth_sunday(y, m, n):
        d = dt.datetime(y, m, 1)
        return d + dt.timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    y = utc.year
    dst = nth_sunday(y, 3, 2) + dt.timedelta(hours=7) <= utc < nth_sunday(y, 11, 1) + dt.timedelta(hours=6)   # 2 AM local, in UTC
    return (utc - dt.timedelta(hours=4 if dst else 5)).strftime("%Y-%m-%d")

def entry(msg_id, time, author, content, mentions, roles=(), names=None):
    """mentions: [{'username', 'display'}] for users mentioned in the post; content already has '@display'."""
    names = names or {}
    text = content.replace("\r", "")
    # team mentions: @<Team> or a bare team name
    found = []
    for t in TEAMS + list(ALIASES):
        for m in re.finditer(r"@?\b" + re.escape(t) + r"\b", text, re.I):
            found.append((m.start(), ALIASES.get(t, t)))
    teams = []
    for _, t in sorted(found):
        if t not in teams:
            teams.append(t)
    low = text.lower()
    notice = re.search(KINDS[0][1], low)
    if not teams and not notice:
        return None
    # players: mentioned users who aren't teams, with their sheet name when we know it
    players, seen = [], set()
    for u in mentions:
        disp = u.get("display") or u["username"]
        name = names.get(u["username"].lower()) or clean_name(disp)
        if disp and disp in text:
            text = text.replace("@" + disp, "@" + name)
        if u["username"].lower() not in seen:
            seen.add(u["username"].lower())
            players.append({"name": name, "discord": u["username"]})
    for a, t in ALIASES.items():
        text = re.sub(r"@" + re.escape(a) + r"\b", "@" + t, text)
    # tidy: markdown headings, '-#' small text, custom emoji, extra blank lines
    lines = []
    for ln in text.split("\n"):
        ln = re.sub(r"^\s*-#\s*", "↳ ", ln)
        ln = re.sub(r"^\s*#+\s*", "", ln)
        ln = re.sub(r"<a?:\w+:\d+>|:[A-Za-z0-9_]+:", "", ln)
        ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
        lines.append(ln)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    kinds = ["notice"] if notice else [k for k, rx in KINDS[1:] if re.search(rx, low)]
    if "trade" in kinds and len(teams) < 2 and not re.search(r"\btrades?\b", low):
        kinds.remove("trade")                       # "@Team receive @player" from free agency, or "receive: 7"
        if players and "signing" not in kinds:
            kinds.insert(0, "signing")
        elif not players and "picks" not in kinds:
            kinds.append("picks")
    if "signing" in kinds:
        # "signs @X as co-owner" / "picks up @X as a coach" are staff moves, not roster signings
        clauses = re.findall(r"(?:\bpicks? ?up\b|\bpickup\b|\bsigns?\b)[^\n]*?(?=\band\b|\n|$)", low)
        if clauses and all(re.search(ROLE, c) for c in clauses):
            kinds.remove("signing")
            if "staff" not in kinds:
                kinds.append("staff")
    if not kinds:
        kinds = ["other"]
    date = et_date(msg_id)
    return {"id": msg_id, "date": date, "season": "Season 1" if date >= S1_OPEN else "Season 0", "author": author,
            "teams": teams, "players": players, "kinds": kinds, "text": text}


# a player written as plain text instead of a ping, because they left the server or were banned and can't be pinged
PLAIN = re.compile(r"\b(?:drops?|releases?|cuts?|waives?|un-?tags?|signs?|picks? ?up)\s+@?([A-Za-z0-9_.\-]{2,32})", re.I)
NOT_NAME = {"as", "a", "the", "from", "to", "and", "player", "players", "him", "her", "them", "their", "his", "out", "off", "up"}


def plain_players(e, names=None):
    """Adds the players a roster move names without a ping ("@Team drops speedykoops (left the server)",
    "drop @atootuff (banned)"), matched to their sheet name when the hub knows them (typos allowed)."""
    import difflib
    names = names or {}
    if e.get("players") or not set(e.get("kinds") or []) & {"release", "signing"}:
        return e
    teams = {t.lower() for t in TEAMS + list(ALIASES)}
    by = {**{k.lower(): v for k, v in names.items()}, **{v.lower(): v for v in names.values()}}
    for m in PLAIN.finditer(e["text"]):
        tok = m.group(1).strip(".-")
        if tok.lower() in NOT_NAME or tok.lower() in teams or any(t.startswith(tok.lower() + " ") for t in teams):
            continue
        hit = by.get(tok.lower()) or next(iter(by[k] for k in difflib.get_close_matches(tok.lower(), list(by), 1, 0.85)), None)
        e["players"].append({"name": hit or tok, "discord": tok, "unpinged": True})
    return e


def from_export(path, names=None):
    d = json.load(open(path, encoding="utf-8"))
    out = []
    for m in d["messages"]:
        if m.get("type") not in ("Default", "Reply"):
            continue
        ments = [{"username": u["name"], "display": u.get("nickname") or u["name"]} for u in m.get("mentions", [])]
        e = entry(m["id"], m["timestamp"], m["author"].get("nickname") or m["author"]["name"], m.get("content", ""), ments, names=names)
        if e:
            out.append(e)
    return out


def from_api(msgs, roles, names=None):
    """Raw Discord API messages (bot.py): swap <@id> / <@&id> for readable names first."""
    out = []
    for m in sorted(msgs, key=lambda x: int(x["id"])):
        users = {u["id"]: u for u in m.get("mentions", [])}
        ments = []
        for u in users.values():
            disp = (u.get("member") or {}).get("nick") or u.get("global_name") or u["username"]
            ments.append({"username": u["username"], "display": disp})
        content = m.get("content", "")
        content = re.sub(r"<@!?(\d+)>", lambda x: "@" + (((users.get(x[1]) or {}).get("member") or {}).get("nick")
                                                      or (users.get(x[1]) or {}).get("global_name")
                                                      or (users.get(x[1]) or {}).get("username", "someone")), content)
        content = re.sub(r"<@&(\d+)>", lambda x: "@" + roles.get(x[1], "role"), content)
        author = (m.get("member") or {}).get("nick") or m["author"].get("global_name") or m["author"]["username"]
        e = entry(m["id"], m["timestamp"], author, content, ments, names=names)
        if e:
            out.append(e)
    return out


def merge(*lists):
    """Union by message id, oldest first (a live download wins over an older export)."""
    by = {}
    for lst in lists:
        for e in lst:
            by[e["id"]] = e
    return sorted(by.values(), key=lambda e: int(e["id"]))


if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    hist = from_export(src)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        json.dump(hist, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"{len(hist)} transactions -> {dst}")
