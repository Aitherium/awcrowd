"""Read-only Discourse source adapter for awcrowd.

Supports two read-only shapes under the `discourse:<target>` spec:
1. Local JSON export file: `discourse:/path/to/discourse-topic.json` (single topic JSON
   from `/t/<id>.json`, a list of topic JSON objects, or `{"topics": [...]}`).
2. Live Discourse HTTP(S) forum or category URL:
   `discourse:https://forums.example.com` or
   `discourse:https://forums.example.com/c/rfcs/5`
   (reads latest topics + posts over Discourse's standard JSON endpoints using stdlib
   `urllib`, keeping `awcrowd` zero-dependency).

Every post becomes one `Response(kind="post", source="discourse.post", ...)` whose
`ref` points directly to the canonical Discourse post URL and whose `value` records
the post's like count. Accepted answers carry `choice="accepted_answer"`.
"""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..model import Response

_TAG_RE = re.compile(r"<[^>]+>")


def _ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _strip_html(cooked: str) -> str:
    if not cooked:
        return ""
    text = re.sub(r"(?i)<br\s*/?>", "\n", cooked)
    text = re.sub(r"(?i)</(p|div|li|h[1-6]|blockquote|pre)>", "\n", text)
    text = _TAG_RE.sub("", text)
    return html.unescape(text).strip()


def _like_count(post: dict[str, Any]) -> int:
    if "like_count" in post and post["like_count"] is not None:
        return int(post["like_count"])
    for act in post.get("actions_summary") or []:
        if isinstance(act, dict) and act.get("id") == 2:
            return int(act.get("count") or 0)
    return 0


def _topic_doc_to_responses(
    doc: dict[str, Any],
    *,
    world: str,
    base_url: str,
    visibility: str,
) -> list[Response]:
    tid = str(doc.get("id") or "")
    slug = str(doc.get("slug") or f"topic-{tid}")
    title = str(doc.get("title") or "")
    cat_id = doc.get("category_id")
    accepted_num = (doc.get("accepted_answer") or {}).get("post_number")
    posts = ((doc.get("post_stream") or {}).get("posts")) or doc.get("posts") or []

    out: list[Response] = []
    for p in posts:
        if not isinstance(p, dict):
            continue
        pnum = int(p.get("post_number") or 0)
        username = str(p.get("username") or p.get("author") or "")
        if not username:
            continue
        raw_body = str(p.get("raw") or "").strip()
        cooked_body = _strip_html(str(p.get("cooked") or ""))
        text = raw_body or cooked_body
        likes = _like_count(p)
        is_accepted = bool(
            p.get("accepted_answer") or (accepted_num is not None and pnum == accepted_num)
        )
        ref = (
            f"{base_url.rstrip('/')}/t/{slug}/{tid}/{pnum}"
            if base_url and pnum
            else f"discourse://{world}/t/{tid}/{pnum}"
        )
        out.append(
            Response(
                kind="post",
                source="discourse.post",
                world=world,
                topic_id=f"discourse:{tid}:{pnum}",
                topic=title,
                respondent=username,
                at=_ts(p.get("created_at") or p.get("updated_at") or 0),
                choice="accepted_answer" if is_accepted else "",
                value=float(likes),
                text=text,
                roles=[f"trust_level_{int(p.get('trust_level') or 0)}"],
                ref=ref,
                visibility=visibility,
                meta={
                    "topic_id": tid,
                    "post_id": p.get("id"),
                    "post_number": pnum,
                    "category_id": cat_id,
                    "accepted_answer": is_accepted,
                    "likes": likes,
                },
            )
        )
    return out


def _http_get_json(url: str, *, timeout: float = 15.0) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "awcrowd-discourse/0.1.0"}
    api_key = os.environ.get("AWDISCOURSE_API_KEY", "").strip()
    api_user = os.environ.get("AWDISCOURSE_API_USERNAME", "").strip()
    user_api_key = os.environ.get("AWDISCOURSE_USER_API_KEY", "").strip()
    if api_key and api_user:
        headers["Api-Key"] = api_key
        headers["Api-Username"] = api_user
    elif user_api_key:
        headers["User-Api-Key"] = user_api_key
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def read(
    target: str,
    world_visibility: dict[str, str] | None = None,
    *,
    max_topics: int = 20,
    timeout: float = 15.0,
) -> list[Response]:
    """Read Discourse posts from a local JSON file or live http(s) Discourse URL."""
    vis = world_visibility or {}
    t = (target or "").strip()

    if t.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(t)
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        world = parsed.netloc.lower()
        visibility = vis.get(world, "public")
        path = parsed.path.rstrip("/")
        qs = f"?{parsed.query}" if parsed.query else ""
        if path and not path.endswith(".json"):
            list_url = f"{base_url}{path}.json{qs}"
        elif path.endswith(".json"):
            list_url = t
        else:
            list_url = f"{base_url}/latest.json{qs}"

        doc = _http_get_json(list_url, timeout=timeout)
        if "post_stream" in doc:
            return _topic_doc_to_responses(
                doc, world=world, base_url=base_url, visibility=visibility
            )
        topics = ((doc.get("topic_list") or {}).get("topics")) or []
        out: list[Response] = []
        for item in topics[: max(1, int(max_topics))]:
            tid = item.get("id")
            if tid is None:
                continue
            tdoc = _http_get_json(f"{base_url}/t/{int(tid)}.json", timeout=timeout)
            out.extend(
                _topic_doc_to_responses(
                    tdoc, world=world, base_url=base_url, visibility=visibility
                )
            )
        return out

    # Local JSON snapshot (single topic, list of topics, or {"topics": [...]})
    p = Path(t)
    doc = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(doc, list):
        items = doc
        base_url = ""
        world = p.stem
    elif isinstance(doc, dict) and isinstance(doc.get("topics"), list):
        items = doc["topics"]
        base_url = str(doc.get("base_url") or "")
        world = str(doc.get("world") or urllib.parse.urlparse(base_url).netloc or p.stem)
    elif isinstance(doc, dict):
        items = [doc]
        base_url = str(doc.get("base_url") or "")
        world = str(doc.get("world") or urllib.parse.urlparse(base_url).netloc or p.stem)
    else:
        return []

    visibility = vis.get(world, "public")
    out: list[Response] = []
    for item in items:
        if isinstance(item, dict):
            out.extend(
                _topic_doc_to_responses(
                    item, world=world, base_url=base_url, visibility=visibility
                )
            )
    return out
