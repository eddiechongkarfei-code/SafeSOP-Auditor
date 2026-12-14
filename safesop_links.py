"""Learning links for audit findings: technique videos and safety guides from safety_links.json.

Each finding gets up to two topics, matched on the words of its title, detail and fix (English or Chinese).
A finding no topic matches gets its category's fallback topic, so every issue shows at least one link.
"""

import json
import re
import urllib.parse
from pathlib import Path

LINKS_FILE = Path(__file__).resolve().parent / "safety_links.json"
MAX_TOPICS = 2
MAX_LINKS = 3
BILIBILI = "https://search.bilibili.com/all?keyword="

_topics = None


def load(path=LINKS_FILE):
    """Topics from the JSON file, with their patterns compiled. A missing or broken file gives no links, never an error."""
    global _topics
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        topics = []
        for t in data["topics"]:
            topics.append({**t, "re": re.compile(f"(?:{t.get('en') or '$^'})|(?:{t.get('zh') or '$^'})", re.I)})
        _topics = {"list": topics, "by_id": {t["id"]: t for t in topics}, "fallback": data.get("fallback", {})}
    except (OSError, ValueError, KeyError, re.error) as e:
        print(f"safety_links.json could not be read ({e}); issues are shown without links.", flush=True)
        _topics = {"list": [], "by_id": {}, "fallback": {}}
    return _topics


def links_for(finding):
    """{'topics': [...], 'items': [...], 'bilibili': url} for one finding, or None when there is nothing to show."""
    data = _topics or load()
    # The title names the problem, so it decides first; the detail and fix only when the title matches nothing.
    title = str(finding.get("title") or "")
    text = " ".join(str(finding.get(k) or "") for k in ("title", "detail", "fix"))
    chosen = [t for t in data["list"] if t["re"].search(title)][:MAX_TOPICS] or \
             [t for t in data["list"] if t["re"].search(text)][:MAX_TOPICS]
    if not chosen:
        fb = data["by_id"].get(data["fallback"].get(finding.get("category")))
        chosen = [fb] if fb else []
    if not chosen:
        return None
    items, seen = [], set()
    for t in chosen:
        for link in t.get("links", []):
            if link["url"] not in seen and len(items) < MAX_LINKS:
                seen.add(link["url"])
                items.append({k: link.get(k) for k in ("title", "title_zh", "source", "kind", "url")})
    keyword = chosen[0].get("bilibili")
    return {"topics": [t["id"] for t in chosen], "items": items,
            "bilibili": BILIBILI + urllib.parse.quote(keyword) if keyword else None}


def attach(findings):
    """Add a 'links' entry to every finding that has any."""
    for f in findings:
        links = links_for(f)
        if links:
            f["links"] = links
    return findings
