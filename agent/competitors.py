"""Watch peer channels without any paid API: YouTube RSS + watch-page view counts."""
from __future__ import annotations

import json
import re
import urllib.parse

from .tools import UA, html_to_text, http_get


def resolve_channel_id(handle_or_id: str) -> str:
    """@handle, channel URL, or UC... id -> UC... id."""
    raw = (handle_or_id or "").strip()
    if re.match(r"^UC[\w-]{20,}$", raw):
        return raw
    if raw.startswith("http"):
        url = raw
    elif raw.startswith("@"):
        url = "https://www.youtube.com/" + raw
    else:
        url = "https://www.youtube.com/@" + raw
    markup, _ = http_get(url, timeout=25)
    m = re.search(r'"channelId":"(UC[\w-]{20,})"', markup) or re.search(r'"externalId":"(UC[\w-]{20,})"', markup)
    if m:
        return m.group(1)
    m = re.search(r'href="https://www\.youtube\.com/channel/(UC[\w-]{20,})"', markup)
    if m:
        return m.group(1)
    raise ValueError(f"could not resolve channel id for {handle_or_id}")


def channel_feed(channel_id: str) -> list:
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    markup, _ = http_get(url, timeout=25)
    entries = []
    for block in re.findall(r"<entry>(.*?)</entry>", markup, re.S):
        def pick(tag: str) -> str:
            m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", block, re.S)
            return html_to_text(m.group(1)) if m else ""
        video_id = pick("yt:videoId")
        entries.append({
            "video_id": video_id,
            "title": pick("title"),
            "published": pick("published")[:10],
            "url": f"https://www.youtube.com/watch?v={video_id}" if video_id else pick("link"),
            "views": None,
            "channel": pick("name"),
        })
    return entries


def video_views(video_id: str) -> int | None:
    if not video_id:
        return None
    try:
        markup, _ = http_get(f"https://www.youtube.com/watch?v={video_id}", timeout=25)
    except Exception:
        return None
    m = re.search(r'"viewCount":"([\d,]+) views?"', markup)
    if m:
        return int(m.group(1).replace(",", ""))
    m = re.search(r'"shortViewCount":\{"simpleText":"([\d.,]+)\s*([KM]?)', markup)
    if m:
        value = float(m.group(1).replace(",", ""))
        mult = {"": 1, "K": 1_000, "M": 1_000_000}.get(m.group(2), 1)
        return int(value * mult)
    m = re.search(r'"viewCount":"(\d+)"', markup)
    return int(m.group(1)) if m else None


def watch(channels: list, top: int = 5, with_views: int = 6) -> dict:
    """channels: list of @handles / ids. Returns a per-channel digest."""
    report = []
    for handle in channels:
        try:
            cid = resolve_channel_id(handle)
            videos = channel_feed(cid)
        except Exception as exc:
            report.append({"channel": handle, "error": f"{type(exc).__name__}: {exc}"})
            continue
        for video in videos[:with_views]:
            video["views"] = video_views(video["video_id"])
        ranked = sorted(videos[:with_views], key=lambda v: (v.get("views") or 0), reverse=True)
        titles = [v["title"] for v in videos[:10] if v.get("title")]
        report.append({
            "channel": handle,
            "channel_id": cid,
            "channel_name": videos[0]["channel"] if videos else "",
            "recent_count": len(videos),
            "latest_date": videos[0]["published"] if videos else "",
            "top_by_views": ranked[:top],
            "title_patterns": {
                "avg_len": round(sum(len(t) for t in titles) / max(1, len(titles)), 1),
                "questions": sum(1 for t in titles if "?" in t or "؟" in t),
                "numbers": sum(1 for t in titles if re.search(r"\d", t)),
                "caps_words": sum(1 for t in titles if re.search(r"\b[A-Z]{3,}\b", t)),
            },
        })
    return {"channels": report}


def digest_text(data: dict) -> str:
    lines = ["# عين على المنافسين", ""]
    for ch in data.get("channels", []):
        if ch.get("error"):
            lines.append(f"## {ch['channel']} — فشل: {ch['error']}")
            continue
        lines.append(f"## {ch.get('channel_name') or ch['channel']} ({ch['channel']})")
        lines.append(f"آخر فيديو: {ch.get('latest_date')} · عدد الفيديوهات في الفيد: {ch.get('recent_count')}")
        for v in ch.get("top_by_views", []):
            views = f"{v['views']:,}" if v.get("views") else "؟"
            lines.append(f"- {v['title']} — {views} مشاهدة — {v['published']} — {v['url']}")
        tp = ch.get("title_patterns", {})
        lines.append(f"- أنماط العناوين: متوسط الطول {tp.get('avg_len')} حرف · أسئلة {tp.get('questions')} · "
                     f"أرقام {tp.get('numbers')} · كلمات كابيتال {tp.get('caps_walls', tp.get('caps_words'))}")
        lines.append("")
    return "\n".join(lines)
