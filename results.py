"""Match result posts: a graphic of every finished series, posted in Discord.

The website draws the graphic at https://mlcs-website.pages.dev/#card/<series key> (score, every game, series MVP,
the group table or bracket after the result). This opens that page in headless Chrome, screenshots it and posts it
with a line that pings both teams.

Automatic (from bot.py): set "results_channel" in config.json. Every run it reads the list of finished series from
the website (#cardlist) and posts the ones it hasn't posted yet (out/results_posted.json). The first run only
remembers what's already finished, so turning it on never floods the channel with old results.

Test by hand:  python results.py --test S0-P3-S1 <channel id>
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid

SITE = os.environ.get("MLCS_SITE") or "https://mlcs-website.pages.dev/"   # MLCS_SITE: test against another copy
MAX_PER_RUN = 6


def chrome():
    for c in (os.environ.get("CHROME"), shutil.which("google-chrome"), shutil.which("google-chrome-stable"), shutil.which("chromium"),
              shutil.which("chromium-browser"), r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
        if c and os.path.exists(c):
            return c
    raise RuntimeError("Chrome not found (set CHROME to its path)")


def _run(args, url, height=675, width=None):
    prof = tempfile.mkdtemp(prefix="mlcs-card-")
    try:
        return subprocess.run([chrome(), "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", f"--window-size={width or 1200},{height}",
                               "--virtual-time-budget=30000", f"--user-data-dir={prof}", *args, url],
                              capture_output=True, timeout=180).stdout.decode("utf-8", "replace")
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def dom_json(hash_, elem_id):
    """JSON the website put in <pre id=elem_id> on that page (rendered DOM, not the page source)."""
    dom = _run(["--dump-dom"], SITE + "#" + hash_)
    for m in re.finditer(rf'<pre(?: hidden="")? id="{elem_id}">(.*?)</pre>', dom, re.S):
        try:
            return json.loads(html.unescape(m.group(1)))
        except ValueError:
            continue
    return None


def screenshot(key, png):
    _run([f"--screenshot={png}"], SITE + "#card/" + key)
    if not os.path.exists(png) or os.path.getsize(png) < 5000:
        raise RuntimeError(f"no screenshot for {key}")


def _cfg():
    try:
        return json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8"))
    except Exception:
        return {}


def test_safe(channel, content, role_ids, names=None):
    """In the test channel (config "test_channel") nothing but the people in "test_pings" can ever be pinged: role
    mentions become plain text and those people are mentioned instead (which also adds them to a private thread).
    Returns (content, allowed_mentions)."""
    cfg = _cfg()
    if not channel or str(channel) not in {str(c) for c in [cfg.get("test_channel"), *(cfg.get("test_channels") or [])] if c}:
        return content, {"parse": [], "roles": list(role_ids)}
    users = [str(u) for u in cfg.get("test_pings") or []]
    content = re.sub(r"<@&(\d+)>", lambda x: "@" + (names or {}).get(x.group(1), "team"), content)
    content = re.sub(r"<@!?(\d+)>", lambda x: x.group(0) if x.group(1) in users else "@someone", content)
    return content + "\n-# 🧪 test · " + " ".join(f"<@{u}>" for u in users), {"parse": [], "users": users}


def team_ping(team, roles):
    rid = next((i for i, n in roles.items() if n.strip().lower() == team.lower()), None)
    return (f"<@&{rid}>", rid) if rid else (f"@{team}", None)


def post(tok, channel, content, png, role_ids, names=None):
    boundary = uuid.uuid4().hex
    content, allowed = test_safe(channel, content, role_ids, names)
    payload = json.dumps({"content": content, "allowed_mentions": allowed,
                          "attachments": [{"id": 0, "filename": "result.png"}]})
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n{payload}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"result.png\"\r\nContent-Type: image/png\r\n\r\n").encode() \
        + open(png, "rb").read() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://discord.com/api/v10/channels/{channel}/messages", data=body, method="POST",
                                 headers={"Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)",
                                          "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def post_result(key, channel, tok, roles, note=None):
    m = dom_json("card/" + key, "cardmeta")
    if not m or not m.get("winner"):
        raise RuntimeError(f"the website has no finished series {key}")
    w, l = m["winner"], m["loser"]
    hi, lo = max(m["scoreA"], m["scoreB"]), min(m["scoreA"], m["scoreB"])
    (pw, rw), (pl, rl) = team_ping(w, roles), team_ping(l, roles)
    mvp = f" · MVP: **{m['mvp']['name']}**" if m.get("mvp") else ""
    head = "🏆" if m.get("final") else "🏁"
    text = f"{head} **Final · {m['label']}**\n{pw} **{hi}-{lo}** {pl}{mvp}" + (f"\n{note}" if note else "") + f"\n<{SITE}#series/{key}>"
    png = os.path.join(tempfile.gettempdir(), f"mlcs-{key}.png")
    screenshot(key, png)
    try:
        return post(tok, channel, text, png, [r for r in (rw, rl) if r], roles)
    finally:
        os.remove(png)


def post_recap(pre, channel, tok, roles, note=None):
    """The weekly recap graphic (#recap/<week>), sized to its content, with a short summary line."""
    m = dom_json("recap/" + pre, "cardmeta")
    if not m or not m.get("height"):
        raise RuntimeError(f"the website has no recap for {pre}")
    png = os.path.join(tempfile.gettempdir(), f"mlcs-recap-{pre}.png")
    _run([f"--screenshot={png}"], SITE + "#recap/" + pre, height=m["height"])
    ping = lambda t: team_ping(t, roles)
    lines = [f"{'🏆' if m.get('champion') else '📰'} **Weekly recap · {m['label']}**"]
    if m.get("champion"):
        lines.append(f"**{ping(m['champion'])[0]} are the Season 1 champions!**")
    if m.get("potw"):
        lines.append(f"★ {'Finals MVP' if m.get('champion') else 'Player of the week'}: **{m['potw']['name']}** ({m['potw']['team']})")
    if m.get("upset"):
        u = m["upset"]
        lines.append(f"⚡ Biggest upset: {ping(u['winner'])[0]} beat {ping(u['loser'])[0]} ({u['chance']}% win chance)")
    if note:   # a line staff added on the website
        lines.append(note)
    lines.append(f"<{SITE}#schedule>")
    rids = [r for t in [m.get("champion"), *(m.get("upset") or {}).values()] if isinstance(t, str) for r in [ping(t)[1]] if r]
    try:
        return post(tok, channel, "\n".join(lines), png, rids, roles)
    finally:
        os.remove(png)


# ---- text posts: the website writes the post ("text" in #cardmeta) with team tokens, filled in here with the
# MLCS server's team emojis and team role pings: {{T:Team}} = emoji + ping, {{N:Team}} = emoji + **Team**, {{e:Team}} = emoji
API = "https://discord.com/api/v10"
MLCS_GUILD = "1486451046053183621"
EMOJI_ALIAS = {"Chicago Union": "ChicagoFlamesMLCS", "Los Angeles Devils": "LosAngelesPulseMLCS", "Oklahoma City Bison": "OKCBisonMLCS"}


def team_emojis(tok):
    req = urllib.request.Request(f"{API}/guilds/{MLCS_GUILD}/emojis", headers={"Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            by = {e["name"].lower(): f"<{'a' if e.get('animated') else ''}:{e['name']}:{e['id']}>" for e in json.load(r)}
    except Exception as e:
        print(f"(no team emojis: {e})")
        return lambda team: ""
    return lambda team: by.get((EMOJI_ALIAS.get(team) or re.sub(r"[^A-Za-z]", "", team) + "MLCS").lower(), "")


def fill_text(text, roles, emoji):
    """-> (content, role ids pinged)"""
    pinged = []

    def one(m):
        kind, team = m.group(1), m.group(2)
        e = emoji(team)
        if kind == "e":
            return e or f"**{team}**"
        if kind == "T":
            rid = next((i for i, n in roles.items() if n.strip().lower() == team.lower()), None)
            if rid:
                pinged.append(rid)
                return f"{e} <@&{rid}>".strip()
        return f"{e} **{team}**".strip()
    return re.sub(r"\{\{([TNe]):([^}]+)\}\}", one, text), pinged


def post_text(tok, channel, text, roles, emoji=None):
    """Posts the website's text version, split to stay under Discord's 2000 characters (between sections where it can)."""
    content, rids = fill_text(text, roles, emoji or team_emojis(tok))
    parts, cur = [], ""
    for sec in content.split("\n\n"):
        for i, ln in enumerate([sec] if len(sec) <= 1900 else sec.split("\n")):
            if cur and len(cur) + len(ln) + 2 > 1900:
                parts.append(cur); cur = ""
            cur += ("\n\n" if i == 0 else "\n") + ln if cur else ln
    parts.append(cur)
    out = []
    for i, part in enumerate(parts):
        body, allowed = test_safe(channel, part, rids if i == 0 else [], roles)
        if i:   # only the first message pings
            body = body.split("\n-# 🧪 test ·")[0]
            allowed = {"parse": []}
        req = urllib.request.Request(f"{API}/channels/{channel}/messages", data=json.dumps({"content": body, "allowed_mentions": allowed}).encode(), method="POST",
                                     headers={"Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            out.append(json.load(r))
    return out


def post_result_text(key, channel, tok, roles):
    m = dom_json("card/" + key, "cardmeta")
    if not m or not m.get("text"):
        raise RuntimeError(f"the website has no result for {key}")
    return post_text(tok, channel, m["text"], roles)


def post_recap_text(pre, channel, tok, roles, note=None):
    m = dom_json("recap/" + pre, "cardmeta")
    if not m or not m.get("text"):
        raise RuntimeError(f"the website has no recap for {pre}")
    return post_text(tok, channel, m["text"] + (f"\n{note}" if note else ""), roles)


def run(cfg, tok, api, NoAccess, guild, path):
    channel = cfg.get("results_channel")
    if not channel:
        return
    state_path = path("out/results_posted.json")
    done = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else None
    finished = dom_json("cardlist", "cardlist")
    if finished is None:
        print("Results: couldn't read the finished series from the website.")
        return
    keys = [x["key"] for x in finished if x.get("split") != "Season 0"]
    if done is None:   # first run: remember what's already finished, post nothing
        done = keys
    else:
        roles = {}
        try:
            info = api(f"/channels/{channel}", tok, soft=True)
            roles = {r["id"]: r["name"] for r in api(f"/guilds/{info['guild_id']}/roles", tok, soft=True)}
        except NoAccess:
            pass
        for k in [k for k in keys if k not in done][:MAX_PER_RUN]:
            try:
                post_result(k, channel, tok, roles)
                done.append(k)
                print(f"Results: posted {k}")
            except Exception as e:
                print(f"Results: couldn't post {k}: {e}")
    with open(state_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(sorted(set(done)), f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("--text-card", "--text-recap"):   # text post test: python results.py --text-card S0-P3-S1 <channel>
        import bot
        tok = bot.token()
        roles = {r["id"]: r["name"] for r in bot.api(f"/guilds/{MLCS_GUILD}/roles", tok)}   # team roles live in the MLCS server
        msgs = (post_result_text if sys.argv[1] == "--text-card" else post_recap_text)(sys.argv[2], sys.argv[3], tok, roles)
        print("Posted", [m["id"] for m in msgs])
    elif len(sys.argv) == 4 and sys.argv[1] == "--test":
        import bot
        tok = bot.token()
        info = bot.api(f"/channels/{sys.argv[3]}", tok)
        roles = {r["id"]: r["name"] for r in bot.api(f"/guilds/{info['guild_id']}/roles", tok)}
        msg = post_result(sys.argv[2], sys.argv[3], tok, roles)
        print("Posted", msg["id"])
    else:
        print(__doc__)
