"""Announcements + stream schedule for the website.

Reads the latest posts in #announcements, #gameday-announcements, #match-schedule and #match-vods and writes
out/announcements.json. The website shows them on its Announcements page and works out the stream schedule
(teams, game time, casters, officials, stream link, VODs) from the game day / match schedule posts.

Mentions stay as Discord wrote them (<@id>, <@&id>, <#id>, <t:unix:F>); the names they stand for are in the
users / roles / channels maps, so the website can draw team logos and link channels.
Only View Channel + Read Message History are needed in those channels.
"""
import json
import os
import re
import time
import urllib.parse

KEEP = {"announcements": 60, "gameday": 60, "schedule": 60, "vods": 60}   # newest posts kept per channel
NAMES = {"announcements": r"^[^a-z0-9]*announcements?$", "gameday": r"game.?day", "schedule": r"match.?schedule", "vods": r"match.?vods?"}


def _signed_ok(url, prev):
    """Keep last run's attachment link while its signature is good for 2+ hours (stops the file changing every run)."""
    m = re.search(r"[?&]ex=([0-9a-f]+)", prev or "")
    return bool(m) and int(m.group(1), 16) > time.time() + 7200 and prev.split("?")[0] == url.split("?")[0]


def run(cfg, tok, api, NoAccess, guild, path):
    if not guild:
        return
    chans = dict(cfg.get("announcement_channels") or {})
    try:
        listing = api(f"/guilds/{guild}/channels", tok, soft=True)
    except NoAccess:
        listing = []
    chan_names = {c["id"]: c["name"] for c in listing}
    for key, rx in NAMES.items():   # not in config.json: find the channel by its name
        if not chans.get(key):
            hit = next((c for c in listing if c.get("type") in (0, 5) and re.search(rx, c["name"], re.I)), None)
            if hit:
                chans[key] = hit["id"]
    roles = {}
    try:
        roles = {r["id"]: r["name"] for r in api(f"/guilds/{guild}/roles", tok, soft=True)}
    except NoAccess:
        pass
    out_path = path("out/announcements.json")
    old = json.load(open(out_path, encoding="utf-8")) if os.path.exists(out_path) else {}
    old_att = {a["id"]: a["url"] for p in old.get("posts", []) for a in p.get("images", [])}
    posts, users, used_roles, used_chans = read(api, tok, NoAccess, {k: v for k, v in chans.items() if k in KEEP}, KEEP, roles, chan_names, old_att)
    if not posts:
        return
    posts.sort(key=lambda p: int(p["id"]), reverse=True)
    data = {"guild": guild, "channels": {k: v for k, v in chans.items() if k in KEEP}, "users": users,
            "roles": used_roles, "chans": used_chans, "posts": posts}
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    if not os.path.exists(out_path) or open(out_path, encoding="utf-8").read() != text:
        with open(out_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    print(f"Announcements: {len(posts)} post(s) from {', '.join(k for k in chans if k in KEEP)}.")


def read(api, tok, NoAccess, chans, keep, roles, chan_names, old_att=None):
    """Messages of {key: channel id} (newest `keep[key]` each) -> (posts, users, roles used, channels used)."""
    old_att = old_att or {}
    posts, users, used_roles, used_chans = [], {}, {}, {}
    for key, ch in chans.items():
        if not ch:
            continue
        try:
            msgs = api(f"/channels/{ch}/messages?limit={keep[key]}", tok, soft=True)
        except NoAccess as e:
            print(f"Can't read the {key} channel {ch} ({e}): give the bot View Channel + Read Message History there.")
            continue
        for m in msgs:
            text = m.get("content", "")
            if m.get("type") not in (0, 19) or (not text.strip() and not m.get("attachments") and not m.get("embeds")):
                continue
            for u in m.get("mentions", []):
                users[u["id"]] = (u.get("member") or {}).get("nick") or u.get("global_name") or u["username"]
            for rid in re.findall(r"<@&(\d+)>", text):
                if rid in roles:
                    used_roles[rid] = roles[rid]
            for cid in re.findall(r"<#(\d+)>", text):
                if cid in chan_names:
                    used_chans[cid] = chan_names[cid]
            a = m["author"]
            avatar = f"https://cdn.discordapp.com/avatars/{a['id']}/{a['avatar']}.png?size=64" if a.get("avatar") \
                else f"https://cdn.discordapp.com/embed/avatars/{(int(a['id']) >> 22) % 6}.png"
            images = []
            for att in m.get("attachments", []):
                if (att.get("content_type") or "").startswith("image/"):
                    url = old_att[att["id"]] if _signed_ok(att["url"], old_att.get(att["id"])) else att["url"]
                    images.append({"id": att["id"], "url": url, "w": att.get("width"), "h": att.get("height")})
            embeds = []
            for e in m.get("embeds", []):
                img = (e.get("image") or e.get("thumbnail") or {}).get("url", "")
                if "discordapp" in img:   # Discord's own links expire
                    img = ""
                embeds.append({k: v for k, v in {"type": e.get("type"), "title": e.get("title"), "url": e.get("url"),
                                                 "desc": (e.get("description") or "")[:400], "provider": (e.get("provider") or {}).get("name"),
                                                 "image": img}.items() if v})
            posts.append({"id": m["id"], "ch": key, "channel": ch, "time": m["timestamp"], "edited": m.get("edited_timestamp"),
                          "author": (m.get("member") or {}).get("nick") or a.get("global_name") or a["username"], "avatar": avatar,
                          "content": text, "images": images, "embeds": embeds})
    return posts, users, used_roles, used_chans
