"""Reads loosely-typed MLCS transaction messages and pulls out draft pick moves.

Handles misspelled team names, role pings (once a role-id map is supplied),
and the many ways people write a pick ("S1 Chicago Round 1 Pick", "HOU 1st",
"rd2 from Destin", "Philly's second rounder", ...).
"""
import difflib
import re

TEAMS = {
    "VAN": ["Vancouver Ravens", "Vancouver", "Ravens", "Seattle Sonics", "Seattle", "Sonics"],
    "SD":  ["San Diego Sol", "San Diego", "Sol", "San Diego Dinosaurs", "Dinosaurs", "Dinos"],
    "LV":  ["Las Vegas Lights", "Las Vegas", "Vegas", "Lights"],
    "TOR": ["Toronto Tempest", "Toronto", "Tempest"],
    "CLE": ["Cleveland Steel", "Cleveland", "Steel", "Malibu Breeze", "Malibu", "Breeze"],
    "SED": ["Sedona Sentinels", "Sedona", "Sentinels"],
    "NY":  ["New York Knights", "New York", "Knights", "NYK"],
    "NO":  ["New Orleans Krewe", "New Orleans", "Orleans", "Krewe", "NOLA"],
    "CHC": ["Chicago Union", "Chicago Flames", "Chicago", "Union", "Flames", "CHI"],
    "JAX": ["Jacksonville Kings", "Jacksonville", "Kings", "Jax"],
    "LA":  ["Los Angeles Devils", "Los Angeles", "Devils", "LA Devils", "LA Pulse", "Pulse"],
    "HOU": ["Houston Havoc", "Houston", "Havoc"],
    "CIN": ["Cincinnati Aces", "Cincinnati", "Cincy", "Cinci", "Aces", "Atlanta Archangels", "Atlanta", "Archangels"],
    "PHI": ["Philadelphia Phantoms", "Philadelphia", "Philly", "Phantoms"],
    "OKC": ["Oklahoma City Bison", "Oklahoma City", "Oklahoma", "Bison"],
    "DES": ["Destin Hurricanes", "Destin", "Hurricanes", "Canes"],
}
# Short codes only count when typed in capitals (so "no" / "la" in a sentence don't match)
ABBR = {a: a for a in TEAMS}
ABBR.update({"CIN": "CIN", "CINCY": "CIN", "ATL": "CIN", "SEA": "VAN", "MAL": "CLE",
             "LAD": "LA", "NOLA": "NO", "NYK": "NY", "CHI": "CHC", "SDS": "SD", "LVL": "LV"})

_KEYS = []  # (lowercase key words tuple, team)
for code, names in TEAMS.items():
    for n in names:
        _KEYS.append((tuple(n.lower().split()), code))
_KEYS.sort(key=lambda k: -len(k[0]))  # try longest names first

ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
       "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
       "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
NUM_ROUNDS = 5

RECEIVE_RE = re.compile(r"\b(re[cs]i?e?[a-z]{0,4}v[a-z]*|rec[a-z]*|gets?|getting|acquires?|acquiring|receiving)\b\s*:?", re.I)
SPLIT_RE = re.compile(r"\s*(?:&|\+|,|/|;|\band\b|\bplus\b)\s*", re.I)
WORD_RE = re.compile(r"[A-Za-z][A-Za-z.']*|\d+(?:st|nd|rd|th)?", re.I)


def _close(a, b):
    if len(b) < 5:
        return a == b
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def find_teams(text, role_names=None):
    """Return [(team, start_char)] for every team mentioned in text, in order."""
    found = []
    if role_names:
        for m in re.finditer(r"<@&(\d+)>", text):
            t = match_team(role_names.get(m.group(1), ""))
            if t:
                found.append((t, m.start()))
        text = re.sub(r"<@&\d+>", lambda m: " " * len(m.group(0)), text)
    text = re.sub(r"<@!?\d+>|@\S+", lambda m: " " * len(m.group(0)), text)  # player pings
    words = [(m.group(0), m.start()) for m in WORD_RE.finditer(text)]
    i = 0
    while i < len(words):
        w, pos = words[i]
        bare = w.strip(".'").removesuffix("'s").removesuffix("s'")
        if bare.isupper() and bare in ABBR:
            found.append((ABBR[bare], pos)); i += 1; continue
        hit = None
        for key, code in _KEYS:
            n = len(key)
            seg = [x[0].lower().strip(".'").removesuffix("'s") for x in words[i:i + n]]
            if len(seg) == n and all(_close(s, k) for s, k in zip(seg, key)):
                hit = (code, n); break
        if hit:
            found.append((hit[0], pos)); i += hit[1]
        else:
            i += 1
    return found


def match_team(text):
    t = find_teams(text)
    return t[0][0] if t else None


def find_round(text):
    low = text.lower()
    m = re.search(r"\b(?:round|rnd|rd|r)\s*\.?\s*#?\s*(\d)\b", low) or \
        re.search(r"\b(\d)\s*(?:st|nd|rd|th)?\s*(?:round|rounder|rd|rnd|pick)\b", low)
    if m and 1 <= int(m.group(1)) <= NUM_ROUNDS:
        return int(m.group(1))
    for w in re.findall(r"[a-z0-9]+", low):
        if w in ORD and ORD[w] <= NUM_ROUNDS and re.search(r"round|rounder|rd|pick", low):
            return ORD[w]
    return None


def find_season(text):
    m = re.search(r"\bs(?:eason|zn|sn)?\s*\.?\s*(\d+)\b", text, re.I)   # "season 2", "s2", "szn 2"
    return int(m.group(1)) if m else None


def is_pick(item):
    return find_round(item) is not None and re.search(r"round|rounder|\brd|\brnd|\br\d|pick|\d(st|nd|rd|th)\b", item, re.I)


OVERALL_RE = re.compile(r"^\s*(?:the\s+)?(?:pick\s*)?#?\s*(\d{1,2})\s*(?:st|nd|rd|th)?\s*(?:overall)?\s*(?:pick)?\s*(?:overall)?\s*$", re.I)
# an overall pick number inside a longer item: "pick #26 from @Chicago Union", "CHI S1 pick 33", "the 14th overall"
OVERALL_IN_RE = re.compile(r"#\s*(\d{1,2})\b|\bpick\s*(\d{1,2})\b|\b(\d{1,2})(?:st|nd|rd|th)?\s+overall\b", re.I)


def overall_number(item):
    """Overall pick number in an item, or None. A bare small number after "pick" ("pick 4") is a round, not pick #4."""
    m = OVERALL_RE.match(item)
    if m:
        return int(m.group(1))
    m = OVERALL_IN_RE.search(item)
    if not m:
        return None
    n = int(m.group(1) or m.group(2) or m.group(3))
    return n if (m.group(1) or m.group(3) or n > NUM_ROUNDS) else None


def parse_message(content, role_names=None, season=1, order=None, require_season=False):
    """-> (moves, notes). moves = [{receiver, original, round, giver}]
    order: {overall pick number: (original team, round)} so "7" / "29th" can be read as picks.
    require_season: only count picks that name the season ("s2 r1"), for future-season picks."""
    sides = []  # (receiver, [items])
    for line in content.splitlines():
        if not line.strip():
            continue
        m = RECEIVE_RE.search(line)
        if m:
            head, body = line[:m.start()], line[m.end():]
        elif ":" in line:
            head, body = line.split(":", 1)
        else:
            if sides:  # continuation line for the previous team
                sides[-1][1].extend(SPLIT_RE.split(line))
            continue
        recv = find_teams(head, role_names)
        if not recv:
            continue
        sides.append((recv[-1][0], [x for x in SPLIT_RE.split(body) if x.strip()]))

    notes, moves = [], []
    teams_in_trade = [s[0] for s in sides]
    for recv, items in sides:
        others = [t for t in teams_in_trade if t != recv]
        listed_season = None  # "season 2 2nd and 3rd round picks": the season carries on to the rest of the list
        # "2nd and 3rd round picks": a bare ordinal takes the "round" from a later item in the same list
        items = [it + " round" if re.search(r"\b[1-5](?:st|nd|rd|th)\s*$", it, re.I) and not re.search(r"round|\brd\b|pick", it, re.I)
                 and any(re.search(r"round", later, re.I) for later in items[i + 1:]) else it for i, it in enumerate(items)]
        for item in items:
            s = find_season(item)
            if s is not None:
                listed_season = s
            elif listed_season is not None and listed_season != season:
                notes.append(f"skipped (season {listed_season}): {item.strip()}")
                continue
            if require_season and (s if s is not None else listed_season) != season:
                continue
            num = overall_number(item)
            if num and order and num in order:  # "7", "29th", "pick #26 from X": overall pick number
                s = find_season(item)
                if s is not None and s != season:
                    notes.append(f"skipped (season {s}): {item.strip()}")
                    continue
                orig, rnd = order[num]
                moves.append({"receiver": recv, "original": orig, "round": rnd,
                              "giver": others[0] if len(others) == 1 else None, "text": item.strip()})
                continue
            if not is_pick(item):
                continue
            s = find_season(item)
            if s is not None and s != season:
                notes.append(f"skipped (season {s}): {item.strip()}")
                continue
            rnd = find_round(item)
            owners = [t for t, _ in find_teams(item, role_names)]
            if owners:
                orig = owners[0]
            elif len(others) == 1:
                orig = others[0]  # "Round 2 pick" with no team = the other side's own pick
                notes.append(f"assumed {orig}'s own pick: {item.strip()}")
            else:
                notes.append(f"could not tell whose pick: {item.strip()}")
                continue
            moves.append({"receiver": recv, "original": orig, "round": rnd,
                          "giver": others[0] if len(others) == 1 else None, "text": item.strip()})
    return moves, notes


if __name__ == "__main__":
    import sys
    msg = sys.stdin.read()
    mv, nt = parse_message(msg)
    for m in mv:
        print(f"{m['original']} RD{m['round']}  ->  {m['receiver']}   (from {m['giver']})   [{m['text']}]")
    for n in nt:
        print("note:", n)
