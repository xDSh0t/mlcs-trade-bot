"""MLCS Staff tools on the website: what staff ask for there, done in Discord by the bot.

The website (Staff section, server = Cloudflare /api/staff) keeps a list of staff actions. Every run this picks up the new ones:
  react          approve a roster move (react :MLCSLogoS1:) or mark it an exception (react 🆓) in #transactions
  delete_thread  delete a match thread (staff can only delete them; the bot opens them at week start, see motw.py)
  post           post a weekly recap, a result card or a player ranking graphic (screenshotted from the website)
and tells the website how each one went (shown next to the button, with the staff member's name).

Approvals made this way are saved in out/staff_reacts.json so bot.py counts them as MLCS Staff approvals.

config.json:
  "staff_test_channel": channel id -> TEST MODE: nothing touches the real channels. Approvals are shown as a copy of the
                        roster move in this channel with the bot's reaction on it; posts go here too.
  "staff_post_channel": where posts go when not in test mode.
Match threads are deleted wherever they are (they live in motw.py's "thread_channel").
Test by hand:  python staff.py --site http://127.0.0.1:8788/
"""
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import results

UA = "MLCSTradeBot (local, 1.0)"
API = "https://discord.com/api/v10"
LOGO = "MLCSLogoS1:1585445746864296118"
MLCS_GUILD = "1486451046053183621"
TX_CHANNEL = "1502469570215022632"


def origin():
    u = urllib.parse.urlparse(results.SITE)
    return f"{u.scheme}://{u.netloc}"


def site_api(tok, body=None):
    req = urllib.request.Request(origin() + "/api/staff/bot", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bot " + tok, "User-Agent": UA, "content-type": "application/json"}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def call(tok, method, route, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + route, data=data, method=method, headers={"Authorization": "Bot " + tok, "User-Agent": UA, **({"Content-Type": "application/json"} if data else {})})
    import time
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


def react(tok, ch, msg, kind):
    emoji = urllib.parse.quote(LOGO if kind == "approve" else "🆓")
    call(tok, "PUT", f"/channels/{ch}/messages/{msg}/reactions/{emoji}/@me")


def load_json(path, name, default):
    p = path(name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default


def save_json(path, name, data):
    with open(path(name), "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")


def do_react(a, tok, test, path):
    """A website approval / exception counts straight away (out/staff_reacts.json, read by bot.check_approvals), the
    same as a staff reaction in Discord. In test mode the real message isn't touched: the reaction is remembered and
    added in #transactions once test mode is switched off (react_later)."""
    d, by = a["data"], a["by_name"]
    done = load_json(path, "out/staff_reacts.json", {})
    w = done.setdefault(d["message"], {})
    w[d["kind"]] = by
    w["channel"] = d["channel"]
    if test:
        if d["kind"] not in w.setdefault("unreacted", []):
            w["unreacted"].append(d["kind"])
        save_json(path, "out/staff_reacts.json", done)   # counts now, even if the test copy below fails
        link = f"https://discord.com/channels/{MLCS_GUILD}/{d['channel']}/{d['message']}"
        verb = "approved" if d["kind"] == "approve" else "marked as an exception (🆓)"
        quoted = "\n".join("> " + x for x in (d.get("text") or "").splitlines()[:6])
        try:   # a copy of the roster move in the test channel, with the reaction the real one would get
            m = call(tok, "POST", f"/channels/{test}/messages", {"content": f"🧪 **Test:** **{by}** {verb} this roster move on the website\n{quoted}\n<{link}>",
                                                                "allowed_mentions": {"parse": []}})
            react(tok, test, m["id"], d["kind"])
        except Exception as e:
            print(f"Staff: test copy failed ({e})")
        return "Counts on the website now · test mode: the real #transactions message gets the reaction once test mode is off"
    react(tok, d["channel"], d["message"], d["kind"])
    save_json(path, "out/staff_reacts.json", done)
    return "Reacted in #transactions"


def react_later(tok, path):
    """Out of test mode: put the reactions for approvals made on the website during test mode on the real messages."""
    done = load_json(path, "out/staff_reacts.json", {})
    changed = False
    for msg, w in done.items():
        for kind in list(w.get("unreacted") or []):
            try:
                react(tok, w.get("channel") or TX_CHANNEL, msg, kind)
                print(f"Staff: added the {kind} reaction from test mode on {msg}")
            except urllib.error.HTTPError as e:
                if e.code != 404:   # message deleted: nothing to react to
                    print(f"Staff: couldn't react on {msg} ({e})")
                    continue
            w["unreacted"].remove(kind)
            changed = True
        if "unreacted" in w and not w["unreacted"]:
            del w["unreacted"]
    if changed:
        save_json(path, "out/staff_reacts.json", done)


def do_delete(a, tok, path):
    d = a["data"]
    try:
        call(tok, "DELETE", f"/channels/{d['thread']}")
        res = "Thread deleted"
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        res = "The thread was already gone"
    state = load_json(path, "out/motw.json", {"weeks": {}})
    for wk in (state.get("threads") or {}).values():   # remembered, so the bot never opens it again
        if d["key"] in (wk.get("threads") or {}) and d["key"] not in wk.setdefault("deleted", []):
            wk["deleted"].append(d["key"])
            save_json(path, "out/motw.json", state)
    return res


def do_showmatch(a, tok, cfg, path):
    """A showmatch thread from Match Ops on the website: in "showmatch_channel" (#matchthreads), or with test on in the
    test channel (role pings become text there and only the test people are added)."""
    import motw
    d = a["data"]
    channel = (cfg.get("test_channel") or (cfg.get("test_channels") or [None])[0]) if d.get("test") else cfg.get("showmatch_channel")
    if not channel:
        raise RuntimeError("no showmatch channel set (config showmatch_channel)")
    e = motw.showmatch(tok, channel, d["a"], d["b"], d["when"], post=True)
    state = load_json(path, "out/motw.json", {"weeks": {}})
    state.setdefault("showmatches", []).append({**e, "test": bool(d.get("test")), "by": a.get("by_name")})
    save_json(path, "out/motw.json", state)
    return f"Thread made · {e['guild']}/{e['thread']}"


def post_pprank(key, channel, tok, label, note):
    m = results.dom_json(key, "cardmeta") or {}
    png = os.path.join(tempfile.gettempdir(), "mlcs-pprank.png")
    results._run([f"--screenshot={png}"], results.SITE + "#" + key, height=m.get("height") or 900)
    if not os.path.exists(png) or os.path.getsize(png) < 5000:
        raise RuntimeError("no screenshot of the player rankings")
    try:
        return results.post(tok, channel, f"📊 **{m.get('label') or label}**" + (f"\n{note}" if note else ""), png, [])
    finally:
        os.remove(png)


def post_gfx(key, channel, tok, label, note):
    """Any graphic from the website's graphics studio (gfx/<type>/<arg>): screenshot it and post it."""
    m = results.dom_json(key, "cardmeta") or {}
    png = os.path.join(tempfile.gettempdir(), "mlcs-gfx.png")
    thumb = key.startswith("gfx/thumb/")   # thumbnails: 1280x720 at 2x = 2560x1440
    results._run([f"--screenshot={png}", *(["--force-device-scale-factor=2"] if thumb else [])], results.SITE + "#" + key, height=720 if thumb else (m.get("height") or 1000), width=1280 if thumb else None)
    if not os.path.exists(png) or os.path.getsize(png) < 5000:
        raise RuntimeError("no screenshot of the graphic")
    try:
        return results.post(tok, channel, f"🖼 **{m.get('label') or label}**" + (f"\n{note}" if note else ""), png, [])
    finally:
        os.remove(png)


def do_post(a, tok, channel, roles):
    d = a["data"]
    if d["what"] == "recap":
        results.post_recap(d["key"], channel, tok, roles, d.get("note"))
    elif d["what"] == "card":
        results.post_result(d["key"], channel, tok, roles, d.get("note"))
    elif d["what"] == "recaptext":
        results.post_recap_text(d["key"], channel, tok, roles, d.get("note"))
    elif d["what"] == "cardtext":
        results.post_result_text(d["key"], channel, tok, roles)
    elif d["what"] == "pprank":
        post_pprank(d["key"], channel, tok, d.get("label") or "Player rankings", d.get("note"))
    elif d["what"] == "gfx":
        post_gfx(d["key"], channel, tok, d.get("label") or "MLCS", d.get("note"))
    else:
        raise RuntimeError("unknown post")
    return "Posted"


def do_test_post(a, tok, cfg, roles):
    """A test from the website's Bot Posts tab: the made-up season (?demo&upto=<week>, the v2 design unless the old v1 one was picked),
    always posted in the test channel (config demo_channel, else the first of test_channels: far. #test)."""
    d = a["data"]
    channel = cfg.get("demo_channel") or (cfg.get("test_channels") or [None])[0]
    if not channel:
        raise RuntimeError("no test channel set (config demo_channel / test_channels)")
    base = results.SITE
    results.SITE = base.split("?")[0].split("#")[0] + f"?demo&upto={d.get('upto') or 'F3'}" + ("" if d.get("v2", True) else "&v1")
    try:
        do_post(a, tok, channel, roles)
    finally:
        results.SITE = base
    return "Posted in the test channel"


def run(cfg, tok, api, NoAccess, guild, path):
    test = cfg.get("staff_test_channel")
    channel = test or cfg.get("staff_post_channel")
    try:
        got = site_api(tok)
    except Exception as e:
        print(f"Staff: couldn't reach the website ({e})")
        return
    info = {"test": bool(test)}
    if not test:
        react_later(tok, path)
    roles = {}
    if channel:
        try:
            ch = call(tok, "GET", f"/channels/{channel}")
            info["post_channel"] = ch.get("name", "")
            g = call(tok, "GET", f"/guilds/{ch['guild_id']}")
            info["post_guild"] = g.get("name", "")
            roles = {r["id"]: r["name"] for r in call(tok, "GET", f"/guilds/{ch['guild_id']}/roles")}
        except Exception as e:
            print(f"Staff: can't see the post channel {channel} ({e})")
    done = []
    import time as _t
    for a in got.get("actions", []):
        if (a.get("data") or {}).get("at") and _t.time() * 1000 < a["data"]["at"]:
            continue   # a scheduled post: not yet
        try:
            if a["type"] == "react":
                res = do_react(a, tok, test, path)
            elif a["type"] == "delete_thread":
                res = do_delete(a, tok, path)
            elif a["type"] == "showmatch":
                res = do_showmatch(a, tok, cfg, path)
            elif a["type"] == "showmatch_edit":
                import motw
                d = a["data"]
                res = motw.showmatch_edit(tok, d["thread"], d["a"], d["b"], d["when"], test=bool(d.get("test")))
            elif a["type"] == "post" and (a.get("data") or {}).get("test"):
                res = do_test_post(a, tok, cfg, roles)
            elif a["type"] == "post":
                if not channel:
                    raise RuntimeError("no post channel set (config staff_post_channel)")
                res = do_post(a, tok, channel, roles)
            else:
                raise RuntimeError(f"unknown action {a['type']}")
            done.append({"id": a["id"], "ok": True, "result": res})
            print(f"Staff: {a['type']} #{a['id']} by {a['by_name']}: {res}")
        except Exception as e:
            done.append({"id": a["id"], "ok": False, "result": f"Failed: {e}"[:300]})
            print(f"Staff: {a['type']} #{a['id']} failed: {e}")
    try:
        site_api(tok, {"done": done, "info": info})
    except Exception as e:
        print(f"Staff: couldn't report back to the website ({e})")


if __name__ == "__main__":
    if "--site" in sys.argv:
        results.SITE = sys.argv[sys.argv.index("--site") + 1]
        import bot
        here = bot.path
        run(bot.load_config(), bot.token(), bot.api, bot.NoAccess, None, here)
    else:
        print(__doc__)
