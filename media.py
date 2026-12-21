"""Latest MLCS YouTube uploads for the website (YouTube has no browser-readable feed, so the bot fetches it).

Run:  python media.py   -> out/youtube.json
Reads the channel's Videos tab (no API key needed). Twitch VODs and live status are read by the site itself.
"""
import json
import os
import re
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "https://www.youtube.com/channel/UCtdO6ofUdWoHujo7EiHVIxA/videos"   # @MLCSOfficial


def fetch():
    req = urllib.request.Request(CHANNEL, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8")
    data = json.loads(re.search(r"var ytInitialData = (\{.*?\});</script>", html, re.S).group(1))
    found = []

    def walk(o):
        if isinstance(o, dict):
            if "lockupViewModel" in o:
                found.append(o["lockupViewModel"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    videos = []
    for lv in found:
        vid = lv.get("contentId")
        md = (lv.get("metadata") or {}).get("lockupMetadataViewModel") or {}
        if not vid or not md:
            continue
        parts = [p["text"]["content"] for row in md.get("metadata", {}).get("contentMetadataViewModel", {}).get("metadataRows", [])
                 for p in row.get("metadataParts", []) if p.get("text")]
        length = re.search(r'"text":\s*"(\d+:\d\d(?::\d\d)?)"', json.dumps(lv))
        videos.append({"id": vid, "title": md.get("title", {}).get("content", ""),
                       "views": next((p for p in parts if re.match(r"^[\d.,]+[KM]?$|views", p)), ""),
                       "ago": next((p for p in parts if "ago" in p), ""), "length": length.group(1) if length else ""})
    return videos[:12]


def main():
    try:
        videos = fetch()
    except Exception as e:  # keep the last good list if YouTube changes its page
        print(f"YouTube fetch failed: {e}")
        return
    if not videos:
        print("YouTube page had no videos; keeping the old list")
        return
    os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
    p = os.path.join(HERE, "out", "youtube.json")
    text = json.dumps({"channel": "https://www.youtube.com/@MLCSOfficial", "videos": videos}, indent=1, ensure_ascii=False) + "\n"
    if not os.path.exists(p) or open(p, encoding="utf-8").read() != text:
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    print(f"{len(videos)} YouTube video(s)")


if __name__ == "__main__":
    main()
