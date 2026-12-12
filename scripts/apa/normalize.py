"""跨平台字段归一化。

各平台原始字段名差异极大，这里用「候选字段表」而不是硬编码分支，
新增平台只要补一张映射表即可，避免每接一个源就改一次代码。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Iterable

from .models import Review

# 每个字段给一组候选 key，按优先级命中第一个非空值
FIELD_MAP: dict[str, dict[str, tuple[str, ...]]] = {
    "jd": {
        "review_id": ("id", "commentId", "guid"),
        "text": ("content", "commentData", "text"),
        "rating": ("score", "rating"),
        "created_at": ("creationTime", "commentDate", "created"),
        "author_name": ("nickname", "userNickName", "userName"),
        "author_level": ("userLevel", "userLevelId"),
        "has_image": ("images", "pictureInfoList", "pics"),
        "useful_votes": ("usefulVoteCount", "usefulVotes"),
        "sku_spec": ("productColor", "productSize", "auctionSku"),
    },
    "taobao": {
        "review_id": ("rate_id", "id", "rateId"),
        "text": ("rate_content", "content"),
        "rating": ("score", "rate_score"),
        "created_at": ("rate_date", "created", "date"),
        "author_name": ("display_user_nick", "user_nick", "nick"),
        "author_level": ("user_level", "buyer_level"),
        "has_image": ("pics", "images"),
        "append_text": ("add_feedback", "append"),
        "useful_votes": ("useful", "vote_count"),
        "sku_spec": ("auction_sku", "sku"),
    },
    "pdd": {
        "review_id": ("review_id", "id"),
        "text": ("comment", "content"),
        "rating": ("rating", "score"),
        "created_at": ("time", "created_at", "date"),
        "author_name": ("name", "user_name"),
        "author_level": ("level",),
        "has_image": ("images", "pics"),
        "useful_votes": ("useful", "like_count"),
        "sku_spec": ("specs", "sku"),
    },
}

_GENERIC = {
    "review_id": ("review_id", "id"),
    "text": ("text", "content", "comment"),
    "rating": ("rating", "score"),
    "created_at": ("created_at", "time", "date", "created"),
    "author_name": ("author_name", "nickname", "user", "nick"),
    "author_level": ("author_level", "level"),
    "has_image": ("has_image", "images", "pics"),
    "append_text": ("append_text", "append"),
    "useful_votes": ("useful_votes", "useful", "likes"),
    "sku_spec": ("sku_spec", "spec", "sku"),
}


_ID_PATTERNS = {
    "jd": re.compile(r"(?:item\.jd\.com|item\.m\.jd\.com|u\.jd\.com)/(?:product/)?(\d{6,})"),
    "taobao": re.compile(r"[?&]id=(\d{6,})"),
    "pdd": re.compile(r"goods_id=(\d{6,})"),
}


def extract_ids(url: str) -> dict[str, str]:
    """从商品链接里抠出平台商品 id。

    漏斗只给 cid 不给 id，尽调那一步就得让用户重贴链接——
    这是「漏斗→尽调断点」的根因，所以在这里一次性解决。
    """
    out: dict[str, str] = {}
    if not url:
        return out
    for platform, pat in _ID_PATTERNS.items():
        m = pat.search(url)
        if m:
            out[platform] = m.group(1)
    if "taobao" in out and "tmall" in url:
        out["tmall"] = out["taobao"]
    return out


def _pick(record: dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in record and record[k] not in (None, "", [], {}):
            return record[k]
    return None


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (list, tuple)):
        return len(v) > 0
    if isinstance(v, str):
        return bool(v.strip())
    return bool(v)


def _as_int(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def _as_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


_CN_DATE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")


def _norm_time(v: Any) -> str | None:
    if not v:
        return None
    s = str(v).strip()
    if not s:
        return None
    m = _CN_DATE.search(s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        try:
            return datetime(y, mo, d, tzinfo=timezone.utc).isoformat()
        except ValueError:
            return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[: len(fmt) + 4], fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return None


def _stable_id(platform: str, sku: str, text: str, author: str) -> str:
    h = hashlib.sha1(f"{platform}|{sku}|{text}|{author}".encode("utf-8")).hexdigest()
    return h[:16]


def normalize_records(
    records: list[dict[str, Any]],
    platform: str = "jd",
    sku_id: str = "",
    tier: str = "unknown",
) -> list[Review]:
    """把任意平台的原始记录列表转成 Review 列表。"""
    mapping = FIELD_MAP.get(platform, _GENERIC)
    merged = {**_GENERIC, **mapping}
    out: list[Review] = []

    for rec in records:
        if not isinstance(rec, dict):
            continue
        text = str(_pick(rec, merged["text"]) or "").strip()
        author = str(_pick(rec, merged["author_name"]) or "").strip()
        rid = str(_pick(rec, merged["review_id"]) or "").strip()
        if not rid:
            rid = _stable_id(platform, sku_id, text, author)

        append_text = str(_pick(rec, merged["append_text"]) or "").strip()

        out.append(
            Review(
                review_id=rid,
                platform=platform,
                text=text,
                rating=_as_float(_pick(rec, merged["rating"])),
                created_at=_norm_time(_pick(rec, merged["created_at"])),
                author_name=author,
                author_level=_as_int(_pick(rec, merged["author_level"])),
                has_image=_as_bool(_pick(rec, merged["has_image"])),
                has_append=bool(append_text),
                append_text=append_text,
                useful_votes=_as_int(_pick(rec, merged["useful_votes"])) or 0,
                sku_id=sku_id or str(rec.get("sku_id", "")),
                sku_spec=str(_pick(rec, merged["sku_spec"]) or ""),
                tier=tier,
                raw=rec,
            )
        )
    return out


def dedupe(reviews: list[Review]) -> list[Review]:
    """按 review_id 去重，保留信息更全的一条。"""
    best: dict[str, Review] = {}
    for r in reviews:
        key = f"{r.platform}:{r.review_id}"
        cur = best.get(key)
        if cur is None:
            best[key] = r
            continue
        score = lambda x: (bool(x.text), len(x.text), x.has_image, x.has_append)
        if score(r) > score(cur):
            best[key] = r
    return list(best.values())
