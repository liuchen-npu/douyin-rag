from __future__ import annotations

"""SQLite FTS5 索引服务：为标题/转写提供更稳的关键词召回。"""

import logging
import re
from collections import OrderedDict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import SessionLocal, engine
from app.models import VideoCache

settings = get_settings()
logger = logging.getLogger(__name__)

FTS_TABLE_NAME = "video_cache_fts"
_WORD_RE = re.compile(r"[a-z0-9_+#.\-]{2,}", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_QUERY_NOISE = [
    "给我",
    "帮我",
    "请问",
    "我想",
    "有哪些",
    "什么",
    "哪些",
    "相关",
    "关于",
    "视频",
    "内容",
    "收藏",
    "里面",
    "全部",
    "这个",
    "那个",
    "一下",
    "如何",
    "怎么",
]


def _normalize_text(text: str) -> str:
    """
    Normalize whitespace and casing.
    """
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _ordered_unique(items: list[str]) -> list[str]:
    """
    Keep insertion order while de-duplicating search tokens.
    """
    return list(OrderedDict((item, None) for item in items if item).keys())


def _extract_word_tokens(text: str) -> list[str]:
    """
    Extract Latin/number tokens.
    """
    return [match.group(0) for match in _WORD_RE.finditer(text)]


def _extract_cjk_tokens(text: str, *, compact: bool) -> list[str]:
    """
    Build CJK-friendly ngram tokens for FTS.
    """
    tokens: list[str] = []
    for match in _CJK_RE.finditer(text):
        value = match.group(0).strip()
        if not value:
            continue

        if len(value) == 1:
            tokens.append(value)
            continue

        if len(value) <= 4:
            tokens.append(value)

        for idx in range(len(value) - 1):
            tokens.append(value[idx : idx + 2])

        if not compact and len(value) <= 8:
            for idx in range(len(value) - 2):
                tokens.append(value[idx : idx + 3])

    return tokens


def build_search_document(title: str, transcript_text: str) -> str:
    """
    Build a compact search field optimized for SQLite FTS5 matching.
    """
    title_norm = _normalize_text(title)
    transcript_norm = _normalize_text(transcript_text)

    title_tokens = _ordered_unique(
        _extract_word_tokens(title_norm) + _extract_cjk_tokens(title_norm, compact=False)
    )
    body_tokens = _ordered_unique(
        _extract_word_tokens(transcript_norm) + _extract_cjk_tokens(transcript_norm, compact=True)
    )

    # Repeat title tokens once to give title matches a stronger bm25 signal.
    all_tokens = title_tokens + title_tokens + body_tokens
    return " ".join(_ordered_unique(all_tokens))


def _clean_query_text(query: str) -> str:
    """
    Remove high-frequency natural-language wrappers from Chinese user queries.
    """
    normalized = _normalize_text(query)
    for token in _QUERY_NOISE:
        normalized = normalized.replace(token, " ")
    return re.sub(r"\s+", " ", normalized).strip()


def build_match_query(query: str) -> str:
    """
    Build an FTS5 MATCH expression from user input.
    """
    cleaned = _clean_query_text(query)
    if not cleaned:
        return ""

    groups: list[list[str]] = []

    word_tokens = _ordered_unique(_extract_word_tokens(cleaned))
    for token in word_tokens[:4]:
        groups.append([token])

    for match in _CJK_RE.finditer(cleaned):
        value = match.group(0).strip()
        if len(value) < 2:
            continue
        tokens = _ordered_unique(_extract_cjk_tokens(value, compact=False))
        if tokens:
            groups.append(tokens[:6])

    if not groups:
        fallback_tokens = _ordered_unique(_extract_cjk_tokens(cleaned, compact=False))
        if not fallback_tokens:
            return ""
        groups = [fallback_tokens[:6]]

    def _quote(token: str) -> str:
        return '"' + token.replace('"', '""') + '"'

    return " AND ".join(
        f"({' OR '.join(_quote(token) for token in group)})" for group in groups[:6]
    )


class SqliteFtsService:
    def is_enabled(self) -> bool:
        """
        FTS is only used for SQLite in this project.
        """
        return settings.database_url.startswith("sqlite")

    def ensure_schema(self) -> None:
        """
        Create the FTS5 virtual table if it does not exist.
        """
        if not self.is_enabled():
            return

        with engine.begin() as conn:
            conn.exec_driver_sql(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE_NAME}
                USING fts5 (
                    platform_item_id UNINDEXED,
                    title,
                    transcript_text,
                    search_text
                )
                """
            )

    def rebuild_index(self) -> None:
        """
        Rebuild the FTS table from successful cached videos.
        """
        if not self.is_enabled():
            return

        self.ensure_schema()
        with SessionLocal() as db:
            rows = (
                db.query(VideoCache)
                .filter(VideoCache.status == "success")
                .order_by(VideoCache.id.asc())
                .all()
            )
            conn = db.connection()
            conn.exec_driver_sql(f"DELETE FROM {FTS_TABLE_NAME}")
            for row in rows:
                conn.exec_driver_sql(
                    f"""
                    INSERT INTO {FTS_TABLE_NAME} (platform_item_id, title, transcript_text, search_text)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        row.platform_item_id,
                        row.title or "",
                        row.transcript_text or "",
                        build_search_document(row.title or "", row.transcript_text or ""),
                    ),
                )
            db.commit()

    def sync_if_needed(self) -> None:
        """
        Best-effort startup sync so old successful caches also get indexed.
        """
        if not self.is_enabled():
            return

        self.ensure_schema()

        with SessionLocal() as db:
            cache_count = (
                db.scalar(
                    select(func.count())
                    .select_from(VideoCache)
                    .where(VideoCache.status == "success")
                )
                or 0
            )
            result = db.connection().exec_driver_sql(f"SELECT COUNT(*) FROM {FTS_TABLE_NAME}")
            fts_count = int(result.scalar() or 0)

        if int(cache_count) != int(fts_count):
            logger.info(
                "FTS index count mismatch (%s != %s), rebuilding index", fts_count, cache_count
            )
            self.rebuild_index()

    def upsert_video(self, db: Session, cache: VideoCache) -> None:
        """
        Upsert one successful cache entry into the FTS table.
        """
        if not self.is_enabled():
            return

        self.ensure_schema()
        conn = db.connection()
        conn.exec_driver_sql(
            f"DELETE FROM {FTS_TABLE_NAME} WHERE platform_item_id = ?",
            (cache.platform_item_id,),
        )
        conn.exec_driver_sql(
            f"""
            INSERT INTO {FTS_TABLE_NAME} (platform_item_id, title, transcript_text, search_text)
            VALUES (?, ?, ?, ?)
            """,
            (
                cache.platform_item_id,
                cache.title or "",
                cache.transcript_text or "",
                build_search_document(cache.title or "", cache.transcript_text or ""),
            ),
        )

    def delete_videos(self, db: Session, platform_item_ids: list[str]) -> None:
        """
        Delete orphaned rows from the FTS table.
        """
        if not self.is_enabled():
            return

        ids = [item for item in platform_item_ids if item]
        if not ids:
            return

        placeholders = ",".join("?" for _ in ids)
        db.connection().exec_driver_sql(
            f"DELETE FROM {FTS_TABLE_NAME} WHERE platform_item_id IN ({placeholders})",
            tuple(ids),
        )

    def search(self, db: Session, query: str, scope_ids: set[str], limit: int) -> list[dict]:
        """
        Search FTS5 index and return ordered hits.
        """
        if not self.is_enabled():
            return []

        match_query = build_match_query(query)
        if not match_query:
            return []

        params: list[object] = [match_query]
        sql = (
            f"SELECT platform_item_id, title, transcript_text "
            f"FROM {FTS_TABLE_NAME} "
            f"WHERE {FTS_TABLE_NAME} MATCH ?"
        )

        if scope_ids:
            placeholders = ",".join("?" for _ in scope_ids)
            sql += f" AND platform_item_id IN ({placeholders})"
            params.extend(sorted(scope_ids))

        sql += f" ORDER BY bm25({FTS_TABLE_NAME}) LIMIT ?"
        params.append(limit)

        rows = db.connection().exec_driver_sql(sql, tuple(params)).all()

        hits: list[dict] = []
        for idx, row in enumerate(rows, start=1):
            transcript = str(row[2] or "")
            title = str(row[1] or "")
            excerpt = transcript[: settings.rag_excerpt_chars] if transcript else title
            hits.append(
                {
                    "chunk_id": f"{row[0]}:fts",
                    "platform_item_id": str(row[0]),
                    "title": title,
                    "score": 1.0 / idx,
                    "text": excerpt,
                }
            )
        return hits


_fts_service: SqliteFtsService | None = None


def get_fts_service() -> SqliteFtsService:
    """
    Return singleton FTS service.
    """
    global _fts_service
    if _fts_service is None:
        _fts_service = SqliteFtsService()
    return _fts_service
