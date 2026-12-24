"""Community Pick'Ems + fan power rankings.

People make a share image on the MLCS website (Pick'Ems -> Share as image, or Power Rankings -> Make your own ->
Share as image) and post it in the Pick'Ems channels in the MLCS Discord. Each image carries a QR code holding the
picks. This reads those channels, decodes the codes and writes out/community.json for the website, which works out
the leaderboard (only posts made before each phase locks count) and the community power rankings.

The bot reacts ✅ to an image it read and ❌ to one it couldn't (a plain screenshot, or posted in the wrong channel).
"""
import base64
import json
import os
import urllib.parse
import urllib.request
import zlib

KINDS = {"pickems_s1": ("pe", "s1"), "pickems_s2": ("pe", "s2"), "pickems_finals": ("pe", "finals"), "power_rankings": ("pr", None), "fantasy": ("fa", None)}
OK, BAD = "✅", "❌"


def decode_qr(data):
    """Text of the QR code in an image, or None."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    det = cv2.QRCodeDetector()
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    for im in (img, gray, cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST),
               cv2.resize(gray, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)):
        try:
            txt, _, _ = det.detectAndDecode(im)
        except cv2.error:
            txt = ""
        if txt:
            return txt
    return None


def unpack(txt):
    """'MLCS1:<base64url of raw-deflated text>' -> 'pe;s1;...' / 'pr;<week>;...', or None."""
    if not txt or not txt.startswith("MLCS1:"):
        return None
    body = txt[6:]
    try:
        return zlib.decompress(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)), -15).decode("utf-8")
    except (ValueError, zlib.error, UnicodeDecodeError):
        return None


def fits(payload, kind):
    """Does a decoded payload belong in this channel?"""
    want, phase = KINDS[kind]
    parts = (payload or "").split(";")
    return len(parts) >= 3 and parts[0] == want and (phase is None or parts[1] == phase)


def avatar_url(user, member):
    uid = user["id"]
    if member.get("avatar"):
        return f"https://cdn.discordapp.com/guilds/{member['guild_id']}/users/{uid}/avatars/{member['avatar']}.png?size=64"
    if user.get("avatar"):
        return f"https://cdn.discordapp.com/avatars/{uid}/{user['avatar']}.png?size=64"
    return f"https://cdn.discordapp.com/embed/avatars/{(int(uid) >> 22) % 6}.png"


def run(cfg, tok, api, NoAccess, guild, path):
    chans = {k: v for k, v in (cfg.get("community_channels") or {}).items() if v and k in KINDS}
    if not chans or not guild:
        return
    out_path = path("out/community.json")
    old = {e["id"]: e for e in json.load(open(out_path, encoding="utf-8"))} if os.path.exists(out_path) else {}
    members, entries, read, bad = {}, [], 0, 0

    def member(uid):
        if uid not in members:
            try:
                m = api(f"/guilds/{guild}/members/{uid}", tok, soft=True)
                m["guild_id"] = guild
                members[uid] = m
            except NoAccess:
                members[uid] = {}
        return members[uid]

    def react(ch, m, emoji):
        if any(r.get("me") and (r.get("emoji") or {}).get("name") == emoji for r in m.get("reactions", [])):
            return
        req = urllib.request.Request(f"https://discord.com/api/v10/channels/{ch}/messages/{m['id']}/reactions/{urllib.parse.quote(emoji)}/@me",
                                     method="PUT", headers={"Authorization": "Bot " + tok, "User-Agent": "MLCSTradeBot (local, 1.0)", "Content-Length": "0"})
        try:
            urllib.request.urlopen(req, timeout=20).close()
        except Exception as e:   # no Add Reactions permission, rate limit: the data still counts
            print(f"  (couldn't react {emoji} on {m['id']}: {e})")

    for kind, ch in chans.items():
        try:
            msgs, after = [], "0"
            while True:
                page = api(f"/channels/{ch}/messages?limit=100&after={after}", tok, soft=True)
                msgs += page
                if len(page) < 100:
                    break
                after = max(page, key=lambda m: int(m["id"]))["id"]
        except NoAccess as e:
            print(f"Can't read the {kind} channel {ch} ({e}): give the bot View Channel + Read Message History there.")
            continue
        for m in sorted(msgs, key=lambda m: int(m["id"])):
            imgs = [a for a in m.get("attachments", []) if (a.get("content_type") or "").startswith("image/")]
            if not imgs or m["author"].get("bot"):
                continue
            sig = ",".join(a["id"] for a in imgs)
            prev = old.get(m["id"])
            if prev and prev.get("att") == sig and prev.get("kind") == kind:
                payload = prev.get("payload")
            else:
                payload = None
                for a in imgs:
                    try:
                        with urllib.request.urlopen(urllib.request.Request(a["url"], headers={"User-Agent": "MLCSTradeBot"}), timeout=30) as r:
                            p = unpack(decode_qr(r.read()))
                    except Exception as e:
                        print(f"  (couldn't read image on {m['id']}: {e})")
                        p = None
                    if p:
                        payload = p
                        break
            good = bool(payload) and fits(payload, kind)
            u, mem = m["author"], member(m["author"]["id"])
            entries.append({"id": m["id"], "kind": kind, "channel": ch, "guild": guild, "att": sig, "time": m["timestamp"], "user": u["id"],
                            "name": mem.get("nick") or u.get("global_name") or u["username"], "username": u["username"],
                            "avatar": avatar_url(u, mem) if mem else avatar_url(u, {}), "payload": payload if good else None})
            react(ch, m, OK if good else BAD)
            read += good
            bad += not good
    text = json.dumps(sorted(entries, key=lambda e: int(e["id"])), indent=1, ensure_ascii=False) + "\n"
    if not os.path.exists(out_path) or open(out_path, encoding="utf-8").read() != text:
        with open(out_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    print(f"Community: {read} share image(s) read, {bad} without a readable MLCS code.")
