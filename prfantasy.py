"""Power Ranking Team fantasy league: posts what happens on the website in Discord.

The league lives on the website (mlcs-website.pages.dev, Power Ranking Team tab; server = Cloudflare /api/prt). Every run this:
  1. sends the website the current list of members with the Power Rankings Team role,
  2. posts the website's new events, each with a graphic screenshotted from the site (#prg/...):
       offer          -> #pr-fantasy-offers: pings whoever was offered the trade (+ link button)
       offer_result   -> #pr-fantasy-offers: pings whoever made the offer (accepted / declined)
       trade, pickup  -> #pr-fantasy-log, as they happen
       draft_done     -> #pr-fantasy-log: every team after the draft
       lineups        -> #pr-fantasy-log: everyone's locked lineup + captain at each deadline
       draft_skip     -> #pr-fantasy-log: the admin skipped someone's pick (no ping)
  3. during the slow draft (config "prt_draft_pings": true): pings whoever is up in #pr-fantasy-log, then again every
     6 hours they're still up, but never between midnight and 10 AM US Eastern (a ping due then waits until 10 AM).
  4. posts the leaderboard in #pr-fantasy-board 12 hours after each fantasy week's games end.

config.json:
  "prt_channels": {"offers": id, "log": id, "board": id}, "prt_role": role id,
  "prt_ping_only": user id  -> test mode: nobody else is ever pinged; that user gets the pings that would go to a member.
Test by hand:  python prfantasy.py --site http://127.0.0.1:8788/ --channel <id for every post> [--force-board  (post leaderboards now)]
"""
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse
import uuid

import results

UA = "MLCSTradeBot (local, 1.0)"
LINKS = "https://mlcs-website.pages.dev/"   # buttons always point at the real website
MOCK_NOTE = ""   # test posts look exactly like the real ones
EXAMPLE_NOTE = chr(10) + "-# Example post (made-up league) to show what this channel will look like. The real league starts after the draft."
REMIND_MS = 6 * 3600 * 1000      # slow draft: remind whoever is up every 6 hours
QUIET_ET = (0, 10)               # ...but never from midnight to 10 AM US Eastern
BOARD_DELAY = 12 * 3600 * 1000   # leaderboard: 12 h after a fantasy week's last games (score reports usually in by then)


def origin():
    u = urllib.parse.urlparse(results.SITE)
    return f"{u.scheme}://{u.netloc}"


def site_api(tok, path, body=None):
    req = urllib.request.Request(origin() + "/api/prt/" + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bot " + tok, "User-Agent": UA, "content-type": "application/json"}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def avatar(u, guild, m=None):
    if m and m.get("avatar"):
        return f"https://cdn.discordapp.com/guilds/{guild}/users/{u['id']}/avatars/{m['avatar']}.png?size=128"
    if u.get("avatar"):
        return f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.png?size=128"
    return f"https://cdn.discordapp.com/embed/avatars/{(int(u['id']) >> 22) % 6}.png"


def role_members(api, tok, guild, role):
    out, after = [], "0"
    while True:
        ms = api(f"/guilds/{guild}/members?limit=1000&after={after}", tok)
        for m in ms:
            if role in m.get("roles", []) and not m["user"].get("bot"):
                u = m["user"]
                out.append({"id": u["id"], "name": m.get("nick") or u.get("global_name") or u["username"], "avatar": avatar(u, guild, m)})
        if len(ms) < 1000:
            return out
        after = ms[-1]["user"]["id"]


def post(tok, channel, content, png, users, button=None):
    payload = {"content": content, "allowed_mentions": {"parse": [], "users": users}}
    if png:
        payload["attachments"] = [{"id": 0, "filename": "prt.png"}]
    if button:
        payload["components"] = [{"type": 1, "components": [{"type": 2, "style": 5, "label": button[0], "url": button[1]}]}]
    boundary = uuid.uuid4().hex
    body = f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n".encode()
    if png:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"prt.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + open(png, "rb").read() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://discord.com/api/v10/channels/{channel}/messages", data=body, method="POST",
                                 headers={"Authorization": "Bot " + tok, "User-Agent": UA, "Content-Type": f"multipart/form-data; boundary={boundary}"})
    while True:
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(json.load(e).get("retry_after", 1)) + 0.2)
                continue
            raise RuntimeError(f"Discord {e.code}: {e.read().decode('utf-8', 'replace')[:200]}")


def graphic(spec):
    """Screenshot the website's #prg/<spec> graphic at its real height; returns (png path, meta)."""
    meta = results.dom_json("prg/" + spec, "cardmeta")
    if not meta or not meta.get("height"):
        raise RuntimeError(f"the website didn't draw #prg/{spec}")
    png = os.path.join(tempfile.gettempdir(), f"mlcs-prt-{uuid.uuid4().hex[:8]}.png")
    results._run([f"--screenshot={png}"], results.SITE + "#prg/" + spec, height=meta["height"])
    if not os.path.exists(png) or os.path.getsize(png) < 5000:
        raise RuntimeError(f"no screenshot for #prg/{spec}")
    return png, meta


def et_hour(ms):
    """Hour of the day in US Eastern time (EDT from the 2nd Sunday of March to the 1st Sunday of November, 2 AM)."""
    import datetime as dt
    t = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
    def nth_sunday(y, m, n):
        d = dt.datetime(y, m, 1, tzinfo=dt.timezone.utc)
        return d + dt.timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    start = nth_sunday(t.year, 3, 2) + dt.timedelta(hours=7)    # 2 AM EST = 7 AM UTC
    end = nth_sunday(t.year, 11, 1) + dt.timedelta(hours=6)     # 2 AM EDT = 6 AM UTC
    return (t + dt.timedelta(hours=-4 if start <= t < end else -5)).hour


def mention(cfg, u):
    """(text, user ids) to ping a member; in test mode ("prt_ping_only") only that user is ever pinged."""
    only = cfg.get("prt_ping_only")
    if only:
        return (f"<@{only}> (for **{u['name']}**)" if only != u["id"] else f"<@{only}>"), [only]
    return f"<@{u['id']}>", [u["id"]]


def draft_pings(cfg, tok, ch, draft, state, path, now=None, note=""):
    """The slow draft's turn ping + a reminder every 6 hours, never between midnight and 10 AM ET."""
    now = now or time.time() * 1000
    if not draft or now < draft["start"] or not cfg.get("prt_draft_pings"):
        return None
    last = state.get("draft_ping") or {}
    turn = last.get("no") != draft["no"]
    due = draft["since"] if turn else last["at"] + REMIND_MS
    if now < due or QUIET_ET[0] <= et_hour(now) < QUIET_ET[1]:
        return None
    who, users = mention(cfg, draft["owner"])
    L = max(1, draft["total"] // max(1, draft["rounds"]))
    nxt = ", ".join(f"**{x['name']}**" for x in draft.get("next", []))
    if turn:
        text = f"⏰ {who} you're up in the PR Team draft! Pick **#{draft['no']}** of {draft['total']} (round {(draft['no'] - 1) // L + 1}). Pick whenever you're ready on the website." + (f"\n-# Up next: {nxt}" if nxt else "")
    else:
        h = int((now - draft["since"]) // 3600000)
        text = f"⏰ {who} reminder: you've been up for **{h}h** in the PR Team draft (pick **#{draft['no']}** of {draft['total']}). The admin can skip a pick that's held up too long." + (f"\n-# Up next: {nxt}" if nxt else "")
    post(tok, ch["log"], text + note, None, users, ("Make your pick", LINKS + "#prteam/draft"))
    state["draft_ping"] = {"no": draft["no"], "at": now}
    save(path, state)
    print(f"PR fantasy: draft {'turn' if turn else 'reminder'} ping for pick #{draft['no']} ({draft['owner']['name']})")
    return text


def names(ps):
    return " + ".join(f"**{p['name']}**" for p in ps) or "nobody"


def compose(e, ch, cfg, periods):
    """-> (channel, text, graphic spec or None, user ids to ping, button) for one website event."""
    d, only, site = e["data"], cfg.get("prt_ping_only"), LINKS
    def ping(u):   # the member this message is for
        if cfg.get("prt_no_ping"):
            return f"**{u.get('name')}**:"
        return (f"<@{only}> (for **{u.get('name')}**)" if only != u["id"] else f"<@{only}>") if only else f"<@{u['id']}>"
    def pid(u):
        if cfg.get("prt_no_ping"):
            return []
        return [only] if only else [u["id"]]
    def nm(u):
        return f"**{u.get('name', '?')}**"
    t = e["type"]
    if t == "offer":
        return (ch["offers"], f"{ping(d['to'])} 📨 {nm(d['from'])} offered you a trade: you get {names(d['give'])}, they get {names(d['get'])}",
                f"ev/{e['id']}/{e.get('k', '')}", pid(d["to"]), ("Accept or decline on the website", site + "#prteam/trades"))
    if t == "offer_result":
        if d.get("result") == "accepted":
            return (ch["offers"], f"{ping(d['from'])} ✅ {nm(d['to'])} accepted your trade: you get {names(d['get'])}, they get {names(d['give'])}. It's posted in <#{ch['log']}>.",
                    None, pid(d["from"]), None)
        return (ch["offers"], f"{ping(d['from'])} ❌ {nm(d['to'])} declined your offer ({names(d['give'])} for {names(d['get'])}).", None, pid(d["from"]),
                ("Make another offer", site + "#prteam/trades"))
    if t == "trade":
        return (ch["log"], f"🔁 **Trade** · {nm(d['from'])} ⇄ {nm(d['to'])}: {nm(d['from'])} gets {names(d['get'])}, {nm(d['to'])} gets {names(d['give'])}", f"ev/{e['id']}/{e.get('k', '')}", [], None)
    if t == "pickup":
        if d.get("add") and d.get("drop"):
            text = f"➕ **Signing** · {nm(d['member'])} signed **{d['add']['name']}** and dropped **{d['drop']['name']}**"
        elif d.get("add"):
            text = f"➕ **Signing** · {nm(d['member'])} signed **{d['add']['name']}**"
        else:
            text = f"➖ **Release** · {nm(d['member'])} dropped **{d['drop']['name']}**"
        return (ch["log"], text, f"ev/{e['id']}/{e.get('k', '')}", [], None)
    if t == "draft_done":
        return (ch["log"], "📋 **The PR Team draft is done!** Here's every team. Set your starting 3 (under the 4,675 cap) and captain, then confirm your lineup on the website before the deadline.",
                "draft", [], ("Set your lineup", site + "#prteam/team"))
    if t == "draft_skip":
        return (ch["log"], f"⏭ **Pick #{d['no']} skipped** · {nm(d['member'])} took too long, so the admin skipped their pick. They'll sign a free agent for it after the draft.", None, [], None)
    if t == "lineups":
        p = next((x for x in periods if x["key"] == d["week"]), {"label": d["week"]})
        return (ch["log"], f"🔒 **{p['label']} lineups are locked** · captains score ×1.5", f"lineups/{d['week']}", [], ("Full teams on the website", site + "#prteam/home"))
    return None


def load(path):
    p = path("out/prfantasy.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"boards": []}


def save(path, state):
    with open(path("out/prfantasy.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=1)
        f.write("\n")


def run(cfg, tok, api, NoAccess, guild, path, channel_override=None, force_board=False, example=False):
    ch = dict(cfg.get("prt_channels") or {})
    note = EXAMPLE_NOTE if example else MOCK_NOTE if channel_override else ""
    if example:
        cfg = dict(cfg, prt_no_ping=True)
    if not ch.get("offers") and not channel_override:
        return
    if channel_override:
        ch = {"offers": channel_override, "log": channel_override, "board": channel_override}
    try:
        members = role_members(api, tok, cfg.get("team_guild") or guild, cfg["prt_role"])
        if members:
            site_api(tok, "bot", {"members": members})
    except Exception as ex:
        print(f"PR fantasy: couldn't sync members: {ex}")
    # #pr-announcements -> the website's Power Ranking Team tab (members only; the bot only reads that channel)
    if cfg.get("prt_announcements") and not channel_override:
        try:
            import announcements
            g = cfg.get("team_guild") or guild
            roles = {r["id"]: r["name"] for r in api(f"/guilds/{g}/roles", tok)}
            chan_names = {c["id"]: c["name"] for c in api(f"/guilds/{g}/channels", tok)}
            posts, users, used_roles, used_chans = announcements.read(api, tok, NoAccess, {"pr": cfg["prt_announcements"]}, {"pr": 50}, roles, chan_names)
            posts.sort(key=lambda x: int(x["id"]), reverse=True)
            site_api(tok, "bot", {"pr_announcements": {"guild": g, "users": users, "roles": used_roles, "chans": used_chans, "posts": posts}})
        except Exception as ex:
            print(f"PR fantasy: couldn't send #pr-announcements: {ex}")
    got = site_api(tok, "bot")
    periods, posted = got.get("periods", []), []
    for e in got.get("events", []):
        c = compose(e, ch, cfg, periods)
        if not c:
            posted.append(e["id"])
            continue
        channel, text, spec, users, button = c
        png = None
        try:
            if spec:
                png, _ = graphic(spec)
            post(tok, channel, text + note, png, users, button)
            posted.append(e["id"])
            print(f"PR fantasy: posted {e['type']} #{e['id']}")
        except Exception as ex:
            print(f"PR fantasy: couldn't post {e['type']} #{e['id']}: {ex}")
            break   # keep the order; try again next run
        finally:
            if png and os.path.exists(png):
                os.remove(png)
    if posted:
        site_api(tok, "bot", {"ack": posted})
    state, now = load(path), time.time() * 1000
    try:   # slow draft: whoever is up
        draft_pings(cfg, tok, ch, got.get("draft"), state, path, now, note)
    except Exception as ex:
        print(f"PR fantasy: couldn't send the draft ping: {ex}")
    # weekly leaderboard
    st = json.load(urllib.request.urlopen(urllib.request.Request(origin() + "/api/prt/state", headers={"User-Agent": UA}), timeout=60))
    for p in st["periods"]:
        if p["key"] in state["boards"] or not st["lineups"].get(p["key"]) or (now < p["endAt"] + BOARD_DELAY and not force_board):
            continue
        png = None
        try:
            png, meta = graphic(f"board/{p['key']}")
            lead = f" · **{meta['leader']}** leads with {meta['pts']} pts" if meta.get("leader") else ""
            post(tok, ch["board"], f"🏆 **Leaderboard after {p['label']}**{lead}" + note, png, [], ("Full standings on the website", LINKS + "#prteam/home"))
            state["boards"].append(p["key"])
            save(path, state)
            print(f"PR fantasy: posted the leaderboard after {p['key']}")
        except Exception as ex:
            print(f"PR fantasy: couldn't post the leaderboard after {p['key']}: {ex}")
        finally:
            if png and os.path.exists(png):
                os.remove(png)


if __name__ == "__main__":
    import bot
    args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
    if "--site" in args:
        results.SITE = args["--site"]
    test_path = (lambda n: os.path.join(tempfile.gettempdir(), "prt-test-" + os.path.basename(n))) if "--channel" in args or "--example" in sys.argv else bot.path
    run(bot.load_config(), bot.token(), bot.api, bot.NoAccess, "1486451046053183621", test_path, channel_override=args.get("--channel"), force_board="--force-board" in sys.argv, example="--example" in sys.argv)
