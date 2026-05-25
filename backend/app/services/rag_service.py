from __future__ import annotations

"""RAG 服务：查询路由、混合检索、答案生成、会话落库。"""

import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import ChatMessage, ChatSession, FavoriteCollection, FavoriteVideo, VideoCache
from app.schemas import (
    ChatAskResponse,
    ChatHit,
    ChatMessageDTO,
    ChatMessagesResponse,
    ChatSessionDTO,
    ChatSessionsResponse,
)
from app.services.chroma_service import get_chroma_service
from app.services.fts_service import get_fts_service
from app.services.llm_service import QwenClient
from app.services.metrics_service import metrics_service

settings = get_settings()
logger = logging.getLogger(__name__)


class RagService:
    def __init__(self) -> None:
        """
        功能：初始化 RagService 的实例状态。
        参数：
        - 无。
        返回值：
        - None：构造函数不返回业务值。
        """
        self.qwen: QwenClient | None = None

    def _get_qwen(self) -> QwenClient:
        """
        功能：执行 RagService._get_qwen 的内部处理逻辑。
        参数：
        - 无。
        返回值：
        - QwenClient：函数处理结果。
        """
        if self.qwen is None:
            self.qwen = QwenClient()
        return self.qwen

    @staticmethod
    def _normalize_query(query: str) -> str:
        """
        功能：执行 RagService._normalize_query 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - str：函数处理结果。
        """
        query = query.strip()
        query = re.sub(r"\s+", " ", query)
        return query

    @staticmethod
    def _extract_terms(query: str) -> list[str]:
        """
        功能：执行 RagService._extract_terms 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - list[str]：函数处理结果。
        """
        terms = [x.strip().lower() for x in re.split(r"\s+", query) if x.strip()]
        if not terms and query:
            terms = [query.lower()]
        return terms[:8]

    @staticmethod
    def _is_general_query(query: str) -> bool:
        """
        功能：执行 RagService._is_general_query 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        low = query.lower().strip()
        keywords = ["你好", "在吗", "hi", "hello", "你是谁", "谢谢", "早上好", "晚安"]
        return any(token in low for token in keywords)

    @staticmethod
    def _is_list_query(query: str) -> bool:
        """
        功能：执行 RagService._is_list_query 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        return bool(re.search(r"有哪些|列表|清单|目录|都有什么|列出", query))

    @staticmethod
    def _extract_quoted_title(query: str) -> str | None:
        """Extract a video title wrapped by Chinese title quotes 《...》."""
        match = re.search(r"《([^》]{2,120})》", query)
        if not match:
            return None
        title = match.group(1).strip()
        return title or None

    @classmethod
    def _has_specific_video_intent(cls, query: str) -> bool:
        """Whether query is likely asking about one concrete video/item."""
        if cls._extract_quoted_title(query):
            return True
        return bool(re.search(r"这条视频|该视频|这个视频|这期|这一条", query))

    @staticmethod
    def _is_contextual_followup(query: str) -> bool:
        """Whether query likely refers to the previous answer or evidence."""
        return bool(
            re.search(
                r"具体|展开|详细|多说|接着|继续|刚才|上面|上一条|这个|这条|该视频|它|其|讲什么|说什么|什么意思",
                query,
            )
        )

    @staticmethod
    def _is_summary_query(query: str) -> bool:
        """
        功能：执行 RagService._is_summary_query 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        return bool(
            re.search(
                r"总结|概述|概括|回顾|梳理|整体|全部|全库|主题|大意|主要讲|讲了什么|说了什么|内容是什么",
                query,
            )
        )

    @staticmethod
    def _is_structured_request(query: str) -> bool:
        """
        功能：执行 RagService._is_structured_request 的内部处理逻辑。
        参数：
        - query：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        return bool(re.search(r"总结|对比|步骤|清单|列表|框架|归纳", query))

    def _route(self, query: str, has_data: bool) -> str:
        # 先走规则路由，必要时再调用 LLM 路由，降低成本并保证可控性。
        """
        功能：执行 RagService._route 的内部处理逻辑。
        参数：
        - query：输入参数。
        - has_data：输入参数。
        返回值：
        - str：函数处理结果。
        """
        if self._is_general_query(query):
            return "direct"

        # When user points to a concrete video (usually by title), prefer retrieval route.
        if self._has_specific_video_intent(query):
            return "vector" if has_data else "direct"

        if self._is_list_query(query):
            return "db_list"

        if self._is_summary_query(query):
            return "db_content"

        llm_route = self._get_qwen().classify_route(query)
        if llm_route:
            return llm_route

        if not has_data:
            return "direct"
        return "vector"

    def _match_title_video_ids(self, db: Session, scope_ids: set[str], query: str) -> list[str]:
        """Return scoped video ids whose title strongly matches query quoted title/text."""
        if not scope_ids:
            return []

        quoted = self._extract_quoted_title(query)
        if quoted:
            rows = (
                db.query(VideoCache.platform_item_id)
                .filter(
                    VideoCache.platform_item_id.in_(scope_ids),
                    VideoCache.title.ilike(f"%{quoted}%"),
                )
                .limit(8)
                .all()
            )
            ids = [str(row[0]) for row in rows if row and row[0]]
            if ids:
                return ids

        return []

    def _title_targeted_hits(
        self,
        db: Session,
        query: str,
        scope_ids: set[str],
        limit: int,
    ) -> list[dict]:
        """Fast lexical hits for title-targeted questions to improve precision and recall."""
        target_ids = self._match_title_video_ids(db, scope_ids, query)
        if not target_ids:
            return []

        rows = (
            db.query(VideoCache)
            .filter(VideoCache.platform_item_id.in_(target_ids))
            .order_by(VideoCache.processed_at.desc())
            .limit(max(1, limit))
            .all()
        )

        hits: list[dict] = []
        for row in rows:
            text = (row.transcript_text or "")[: settings.rag_excerpt_chars]
            if not text:
                continue
            hits.append(
                {
                    "chunk_id": f"{row.platform_item_id}:title",
                    "platform_item_id": row.platform_item_id,
                    "title": row.title,
                    "score": 100.0,
                    "text": text,
                }
            )
        return hits[:limit]

    def _resolve_scope_item_ids(self, db: Session, collection_ids: list[str] | None) -> set[str]:
        """
        功能：执行 RagService._resolve_scope_item_ids 的内部处理逻辑。
        参数：
        - db：输入参数。
        - collection_ids：输入参数。
        返回值：
        - set[str]：函数处理结果。
        """
        if not collection_ids or "all" in collection_ids:
            rows = db.execute(
                select(FavoriteVideo.platform_item_id)
                .where(FavoriteVideo.is_active.is_(True))
                .group_by(FavoriteVideo.platform_item_id)
            ).all()
            return {row[0] for row in rows}

        final_rows = db.execute(
            select(FavoriteVideo.platform_item_id)
            .join(FavoriteCollection, FavoriteCollection.id == FavoriteVideo.collection_id)
            .where(
                FavoriteVideo.is_active.is_(True),
                FavoriteCollection.is_active.is_(True),
                FavoriteCollection.platform_collection_id.in_(collection_ids),
            )
            .group_by(FavoriteVideo.platform_item_id)
        ).all()
        return {row[0] for row in final_rows}

    def _dense_retrieve(self, query: str, scope_ids: set[str]) -> tuple[list[dict], str]:
        """
        功能：执行 RagService._dense_retrieve 的内部处理逻辑。
        参数：
        - query：输入参数。
        - scope_ids：输入参数。
        返回值：
        - tuple[list[dict], str]：检索结果与过滤模式。
        """
        if not scope_ids:
            return [], "empty_scope"

        query_embedding = self._get_qwen().embed_texts([query])[0]
        chroma = get_chroma_service()
        fetch_top_k = max(settings.rag_topk_dense, settings.rag_topk_dense_fetch)

        filter_mode = "unfiltered"
        where = None
        if len(scope_ids) <= settings.rag_dense_scope_filter_threshold:
            where = {"platform_item_id": {"$in": sorted(scope_ids)}}
            filter_mode = "platform_item_id"

        hits = chroma.search(query_embedding, top_k=fetch_top_k, where=where)
        if where is None:
            hits = [hit for hit in hits if hit["platform_item_id"] in scope_ids]

        return hits[: settings.rag_topk_dense], filter_mode

    def _lexical_score(self, text: str, normalized_query: str, terms: list[str]) -> float:
        """
        功能：执行 RagService._lexical_score 的内部处理逻辑。
        参数：
        - text：输入参数。
        - normalized_query：输入参数。
        - terms：输入参数。
        返回值：
        - float：函数处理结果。
        """
        text_l = text.lower()
        score = 0.0
        if normalized_query and normalized_query.lower() in text_l:
            score += 3.0
        for term in terms:
            if term in text_l:
                score += 1.0
        return score

    def _fts_retrieve_fallback(self, db: Session, query: str, scope_ids: set[str]) -> list[dict]:
        """
        功能：执行 RagService._fts_retrieve_fallback 的内部处理逻辑。
        参数：
        - db：输入参数。
        - query：输入参数。
        - scope_ids：输入参数。
        返回值：
        - list[dict]：函数处理结果。
        """
        if not scope_ids:
            return []

        terms = self._extract_terms(query)
        base = db.query(VideoCache).filter(VideoCache.platform_item_id.in_(scope_ids))

        if terms:
            clauses = [
                VideoCache.transcript_text.ilike(f"%{term}%") | VideoCache.title.ilike(f"%{term}%")
                for term in terms
            ]
            rows = base.filter(or_(*clauses)).limit(settings.rag_topk_fts * 3).all()
        else:
            rows = base.limit(settings.rag_topk_fts).all()

        scored: list[dict] = []
        for row in rows:
            text = row.transcript_text or ""
            score = self._lexical_score((row.title or "") + "\n" + text, query, terms)
            if score <= 0:
                continue
            scored.append(
                {
                    "chunk_id": f"{row.platform_item_id}:fts",
                    "platform_item_id": row.platform_item_id,
                    "title": row.title,
                    "score": score,
                    "text": text[: settings.rag_excerpt_chars] if text else row.title,
                }
            )

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[: settings.rag_topk_fts]

    def _fts_retrieve(self, db: Session, query: str, scope_ids: set[str]) -> list[dict]:
        """
        Use SQLite FTS5 for lexical retrieval, with ILIKE fallback if needed.
        """
        if not scope_ids:
            return []

        try:
            hits = get_fts_service().search(db, query, scope_ids, settings.rag_topk_fts * 3)
            if hits:
                return hits[: settings.rag_topk_fts]
        except Exception as exc:  # noqa: BLE001
            logger.warning("FTS retrieve failed, fallback to ILIKE: %s", exc)

        return self._fts_retrieve_fallback(db, query, scope_ids)

    def _rrf_fuse(self, dense_hits: list[dict], fts_hits: list[dict]) -> list[dict]:
        # 使用 RRF 融合向量召回与关键词召回，兼顾语义与字面匹配。
        """
        功能：执行 RagService._rrf_fuse 的内部处理逻辑。
        参数：
        - dense_hits：输入参数。
        - fts_hits：输入参数。
        返回值：
        - list[dict]：函数处理结果。
        """
        k_base = 60
        scores = defaultdict(float)
        payload: dict[str, dict] = {}

        for rank, hit in enumerate(dense_hits, start=1):
            cid = hit["chunk_id"]
            scores[cid] += 1.0 / (k_base + rank)
            payload[cid] = hit

        for rank, hit in enumerate(fts_hits, start=1):
            cid = hit["chunk_id"]
            scores[cid] += 1.0 / (k_base + rank)
            payload[cid] = hit

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        merged: list[dict] = []
        for cid, score in ranked[: settings.rag_context_count]:
            item = payload[cid]
            merged.append(
                {
                    "chunk_id": item["chunk_id"],
                    "platform_item_id": item["platform_item_id"],
                    "title": item.get("title", ""),
                    "score": score,
                    "text": item.get("text", ""),
                }
            )
        return merged

    def _truncate_context(self, context: str, max_chars: int | None = None) -> str:
        """
        Function: Trim oversized context before sending to the model.
        Params:
        - context: Source context text.
        - max_chars: Optional max length.
        Returns:
        - str: Trimmed context string.
        """
        if not context:
            return ""
        cap = max_chars if max_chars is not None else settings.rag_prompt_max_context_chars
        if cap <= 0:
            return context
        if len(context) <= cap:
            return context
        return context[:cap] + "\n\n[context truncated]"

    @staticmethod
    def _parse_chunk_index(chunk_id: str) -> int | None:
        """
        Parse a numeric chunk index from ids like video_id:3.
        """
        if ":" not in chunk_id:
            return None
        suffix = chunk_id.rsplit(":", 1)[-1].strip()
        if not suffix.isdigit():
            return None
        return int(suffix)

    @staticmethod
    def _as_int(value: object) -> int | None:
        """
        Convert a value to int when possible.
        """
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _build_chat_hits(self, db: Session, hits: list[dict]) -> list[ChatHit]:
        """
        Enrich retrieval hits with timestamps and source URLs for UI evidence panels.
        """
        if not hits:
            return []

        video_ids = sorted(
            {str(hit.get("platform_item_id") or "") for hit in hits if hit.get("platform_item_id")}
        )
        cache_rows = (
            db.query(VideoCache).filter(VideoCache.platform_item_id.in_(video_ids)).all()
            if video_ids
            else []
        )
        cache_map = {row.platform_item_id: row for row in cache_rows}

        enriched: list[ChatHit] = []
        for hit in hits:
            platform_item_id = str(hit.get("platform_item_id") or "")
            chunk_id = str(hit.get("chunk_id") or "")
            cache = cache_map.get(platform_item_id)

            start_ms: int | None = None
            end_ms: int | None = None
            payload_text = ""

            if cache and isinstance(cache.chunk_payload, list):
                matched_payload = None
                for item in cache.chunk_payload:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("chunk_id") or "") == chunk_id:
                        matched_payload = item
                        break

                if matched_payload is None:
                    chunk_index = self._parse_chunk_index(chunk_id)
                    if chunk_index is not None and 0 <= chunk_index < len(cache.chunk_payload):
                        candidate = cache.chunk_payload[chunk_index]
                        if isinstance(candidate, dict):
                            matched_payload = candidate

                if matched_payload is not None:
                    start_ms = self._as_int(matched_payload.get("start_ms"))
                    end_ms = self._as_int(matched_payload.get("end_ms"))
                    payload_text = str(matched_payload.get("text") or "")

            if not payload_text and cache:
                payload_text = str(cache.transcript_text or "")[: settings.rag_excerpt_chars]

            enriched.append(
                ChatHit(
                    chunk_id=chunk_id,
                    platform_item_id=platform_item_id,
                    title=str(hit.get("title") or (cache.title if cache else "")),
                    score=float(hit.get("score") or 0.0),
                    text=str(hit.get("text") or payload_text or ""),
                    url=str(cache.url if cache else ""),
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            )

        return enriched

    def _build_chat_hits_from_message(self, db: Session, message: ChatMessage) -> list[ChatHit]:
        """
        Rebuild evidence metadata for stored assistant messages.
        """
        chunk_ids = message.retrieved_chunk_ids or []
        if not chunk_ids:
            return []

        placeholder_hits: list[dict] = []
        for chunk_id in chunk_ids:
            chunk_id_value = str(chunk_id or "")
            platform_item_id = (
                chunk_id_value.split(":", 1)[0].strip() if ":" in chunk_id_value else ""
            )
            placeholder_hits.append(
                {
                    "chunk_id": chunk_id_value,
                    "platform_item_id": platform_item_id,
                    "title": "",
                    "score": 0.0,
                    "text": "",
                }
            )

        return self._build_chat_hits(db, placeholder_hits)

    def _recent_retrieved_hits(self, db: Session, session_id: int | None) -> list[dict]:
        """
        Reuse the latest retrieved chunks for follow-up questions like "具体讲什么".
        """
        if not session_id:
            return []

        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(settings.chat_history_window)
            .all()
        )

        for row in rows:
            chunk_ids = row.retrieved_chunk_ids or []
            if not chunk_ids:
                continue
            placeholder_hits = []
            for index, chunk_id in enumerate(chunk_ids[: settings.rag_context_count]):
                chunk_id_value = str(chunk_id or "")
                platform_item_id = (
                    chunk_id_value.split(":", 1)[0].strip() if ":" in chunk_id_value else ""
                )
                if not chunk_id_value or not platform_item_id:
                    continue
                placeholder_hits.append(
                    {
                        "chunk_id": chunk_id_value,
                        "platform_item_id": platform_item_id,
                        "title": "",
                        "score": 1.0 / float(index + 1),
                        "text": "",
                    }
                )

            enriched = self._build_chat_hits(db, placeholder_hits)
            hits = [
                {
                    "chunk_id": item.chunk_id,
                    "platform_item_id": item.platform_item_id,
                    "title": item.title,
                    "score": item.score,
                    "text": item.text,
                }
                for item in enriched
                if item.text.strip()
            ]
            if hits:
                return hits

        return []

    def _db_list_context(self, db: Session, scope_ids: set[str]) -> str:
        """
        功能：执行 RagService._db_list_context 的内部处理逻辑。
        参数：
        - db：输入参数。
        - scope_ids：输入参数。
        返回值：
        - str：函数处理结果。
        """
        rows = (
            db.query(VideoCache).filter(VideoCache.platform_item_id.in_(scope_ids)).limit(120).all()
        )
        if not rows:
            return ""
        lines = [f"- {row.title} ({row.platform_item_id})" for row in rows]
        return "\n".join(lines)

    def _db_content_context(self, db: Session, scope_ids: set[str]) -> str:
        """
        功能：执行 RagService._db_content_context 的内部处理逻辑。
        参数：
        - db：输入参数。
        - scope_ids：输入参数。
        返回值：
        - str：函数处理结果。
        """
        rows = (
            db.query(VideoCache)
            .filter(VideoCache.platform_item_id.in_(scope_ids), VideoCache.status == "success")
            .order_by(VideoCache.processed_at.desc())
            .limit(settings.rag_db_content_limit)
            .all()
        )
        if not rows:
            return ""

        parts = []
        for row in rows:
            excerpt = (row.transcript_text or "")[: settings.rag_excerpt_chars]
            if not excerpt:
                continue
            parts.append(f"【{row.title}】\n{excerpt}")
        return "\n\n---\n\n".join(parts)

    def _history_context(self, db: Session, session_id: int | None) -> str:
        """
        功能：执行 RagService._history_context 的内部处理逻辑。
        参数：
        - db：输入参数。
        - session_id：输入参数。
        返回值：
        - str：函数处理结果。
        """
        if not session_id:
            return ""

        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(settings.chat_history_window)
            .all()
        )
        if not rows:
            return ""

        rows = list(reversed(rows))
        lines: list[str] = []
        for row in rows:
            role = "用户" if row.role == "user" else "助手"
            content = (row.content or "").strip()
            if not content:
                continue
            if len(content) > settings.chat_max_content_chars:
                content = content[: settings.chat_max_content_chars] + "..."
            lines.append(f"{role}: {content}")

        return "\n".join(lines)

    @staticmethod
    def _answer_style_rules(is_structured: bool) -> str:
        """
        功能：执行 RagService._answer_style_rules 的内部处理逻辑。
        参数：
        - is_structured：输入参数。
        返回值：
        - str：函数处理结果。
        """
        if is_structured:
            return "自然简洁回答；最多 3 点；不用表格、标题符号。"
        return "自然简洁回答；先给结论，再补充关键细节；不用表格、标题符号。"

    @staticmethod
    def _sanitize_answer_text(answer: str, is_structured: bool) -> str:
        """
        功能：执行 RagService._sanitize_answer_text 的内部处理逻辑。
        参数：
        - answer：输入参数。
        - is_structured：输入参数。
        返回值：
        - str：函数处理结果。
        """
        text = (answer or "").replace("\r\n", "\n").strip()
        if not text:
            return text

        text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)

        clean_lines: list[str] = []
        bullet_idx = 0
        for raw_line in text.split("\n"):
            line = raw_line.strip()
            if not line:
                clean_lines.append("")
                continue

            if re.fullmatch(r"[\|\-\:\s]+", line):
                continue

            if "|" in line:
                parts = [part.strip() for part in line.split("|") if part.strip()]
                line = " ".join(parts) if parts else ""
                if not line:
                    continue

            bullet_match = re.match(r"^\s*[-*•]\s+(.*)$", line)
            if bullet_match:
                if is_structured:
                    bullet_idx += 1
                    line = f"{bullet_idx}. {bullet_match.group(1).strip()}"
                else:
                    line = bullet_match.group(1).strip()
            else:
                if is_structured:
                    line = re.sub(r"^\s*(\d+)\)\s*", r"\1. ", line)
                    line = re.sub(r"^\s*(\d+)[、]\s*", r"\1. ", line)

            line = re.sub(r"[`*_]{1,3}", "", line).strip()
            if line:
                clean_lines.append(line)

        merged = "\n".join(clean_lines)
        if not is_structured:
            merged = re.sub(r"(?<![。！？.!?：:])\n(?!\n)", " ", merged)
        merged = re.sub(r"\n{3,}", "\n\n", merged).strip()
        return merged

    @staticmethod
    def _measure_prompt_chars(system_prompt: str, user_prompt: str) -> int:
        """
        Estimate prompt size using character count.
        """
        return len(system_prompt) + len(user_prompt)

    def _build_vector_context(self, hits: list[dict]) -> str:
        """
        Build a compact prompt context from ranked retrieval hits.
        """
        if not hits:
            return ""

        total_limit = max(400, settings.rag_prompt_max_context_chars_fast)
        per_hit_limit = max(120, total_limit // max(1, settings.rag_context_count))
        parts: list[str] = []
        used = 0

        for hit in hits[: settings.rag_context_count]:
            title = str(hit.get("title") or "").strip()
            text = str(hit.get("text") or "").strip()
            if not text:
                continue

            snippet = text[:per_hit_limit].strip()
            block = f"【{title or '片段'}】{snippet}"
            if parts and used + len(block) + 2 > total_limit:
                break
            parts.append(block)
            used += len(block) + (2 if parts else 0)

        return self._truncate_context("\n\n".join(parts), max_chars=total_limit)

    def _build_prompts(
        self, route: str, query: str, context: str, history_context: str
    ) -> tuple[str, str, bool]:
        """
        Function: Build final system/user prompts for answer generation.
        Params:
        - route: Chosen route type.
        - query: Normalized user query.
        - context: Retrieved context text.
        - history_context: Recent chat history text.
        Returns:
        - tuple[str, str, bool]: system prompt, user prompt, structured flag.
        """
        is_structured = self._is_structured_request(query)
        history_block = f"历史对话：\n{history_context}\n\n" if history_context else ""
        style_rules = self._answer_style_rules(is_structured)

        if route == "direct":
            system = (
                "你是中文助手。遇到“具体讲什么、这个、它、上一条”等指代型问题时，"
                "如果历史对话没有明确对象，要简短请用户指定视频、收藏夹或证据片段。"
                f"{style_rules}"
            )
            user = f"{history_block}问题：{query}"
            return system, user, is_structured

        if route == "db_list":
            system = f"你是收藏知识库助手。按资料回答，先给结论。{style_rules}"
            user = f"{history_block}问题：{query}\n\n可用视频：\n{context}"
            return system, user, is_structured

        if route == "db_content":
            system = f"你是收藏知识库助手。按资料做概述，先给结论。{style_rules}"
            user = f"{history_block}问题：{query}\n\n资料：\n{context}"
            return system, user, is_structured

        system = (
            "你是视频知识库问答助手。仅基于给定资料回答，先给结论再补充证据。"
            "如果用户的问题是对上一轮的追问，要沿用历史对话中的指代关系，不要改成全库泛泛总结；"
            "如果资料无法判断用户指的是哪条内容，先用一句话请用户指定视频或证据。"
            f"{style_rules}"
        )
        user = f"{history_block}问题：{query}\n\n资料：\n{context}"
        return system, user, is_structured

    def _build_answer(self, route: str, query: str, context: str, history_context: str) -> str:
        """
        Function: Generate a non-streaming answer from prompts.
        Params:
        - route: Chosen route type.
        - query: Normalized query.
        - context: Retrieved context.
        - history_context: Recent chat history.
        Returns:
        - str: Final answer text.
        """
        system, user, is_structured = self._build_prompts(route, query, context, history_context)
        answer = self._get_qwen().chat(
            system_prompt=system,
            user_prompt=user,
            timeout_sec=settings.qwen_chat_timeout_sec,
            max_tokens=settings.rag_answer_max_tokens,
        )
        return self._sanitize_answer_text(answer, is_structured)

    def _log_timing(
        self,
        prefix: str,
        route: str,
        total_ms: int,
        scope_count: int,
        hit_count: int,
        stages: dict[str, int],
    ) -> None:
        """
        Function: Write per-stage timing metrics for diagnostics.
        Params:
        - prefix: Log prefix.
        - route: Final route type.
        - total_ms: Total latency in ms.
        - scope_count: Scoped video count.
        - hit_count: Retrieved hit count.
        - stages: Stage timing dictionary.
        Returns:
        - None: Logging side effect only.
        """
        logger.info(
            "%s route=%s total=%sms scope=%s hits=%s stages=%s",
            prefix,
            route,
            total_ms,
            scope_count,
            hit_count,
            stages,
        )

    def answer(
        self,
        db: Session,
        query: str,
        session_id: int | None,
        collection_ids: list[str] | None,
    ) -> ChatAskResponse:
        """
        Function: Run non-streaming RAG answer pipeline.
        Params:
        - db: SQLAlchemy session.
        - query: User input query.
        - session_id: Existing chat session id.
        - collection_ids: Selected collection scope.
        Returns:
        - ChatAskResponse: Answer payload with metadata.
        """
        started = time.perf_counter()
        stages: dict[str, int] = {}

        stage_started = time.perf_counter()
        normalized_query = self._normalize_query(query)
        scope_ids = self._resolve_scope_item_ids(db, collection_ids)
        has_data = bool(scope_ids)
        route = self._route(normalized_query, has_data)
        stages["route"] = int((time.perf_counter() - stage_started) * 1000)

        merged_hits: list[dict] = []
        context = ""
        weak_context = False
        use_recent_hits = False
        dense_hits: list[dict] = []
        fts_hits: list[dict] = []
        dense_filter_mode = "not_used"

        is_contextual_followup = self._is_contextual_followup(normalized_query)
        if is_contextual_followup:
            merged_hits = self._recent_retrieved_hits(db, session_id)
            if merged_hits:
                route = "vector"
                use_recent_hits = True
            elif not self._extract_quoted_title(normalized_query):
                route = "direct"

        if route == "db_list":
            stage_started = time.perf_counter()
            context = self._truncate_context(self._db_list_context(db, scope_ids))
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)
            if not context:
                route = "direct"

        if route == "db_content":
            stage_started = time.perf_counter()
            context = self._truncate_context(self._db_content_context(db, scope_ids))
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)
            if not context:
                route = "direct"

        if route == "vector" and use_recent_hits:
            stage_started = time.perf_counter()
            context = self._build_vector_context(merged_hits)
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)

        if route == "vector" and not use_recent_hits:
            stage_started = time.perf_counter()
            title_hits = self._title_targeted_hits(
                db,
                normalized_query,
                scope_ids,
                settings.rag_context_count,
            )
            dense_hits, dense_filter_mode = self._dense_retrieve(normalized_query, scope_ids)
            stages["dense"] = int((time.perf_counter() - stage_started) * 1000)

            stage_started = time.perf_counter()
            fts_hits = self._fts_retrieve(db, normalized_query, scope_ids)
            stages["fts"] = int((time.perf_counter() - stage_started) * 1000)

            stage_started = time.perf_counter()
            merged_hits = self._rrf_fuse(title_hits + dense_hits, fts_hits)
            if not merged_hits:
                weak_context = True
                context = self._truncate_context(self._db_content_context(db, scope_ids)[:1500])
                route = "db_content" if context else "direct"
            else:
                context = self._build_vector_context(merged_hits)
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)

        stage_started = time.perf_counter()
        history_context = self._history_context(db, session_id)
        stages["history"] = int((time.perf_counter() - stage_started) * 1000)

        system_prompt, user_prompt, _ = self._build_prompts(
            route, normalized_query, context, history_context
        )
        context_chars = len(context)
        history_chars = len(history_context)
        prompt_chars = self._measure_prompt_chars(system_prompt, user_prompt)

        stage_started = time.perf_counter()
        answer = self._get_qwen().chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_sec=settings.qwen_chat_timeout_sec,
            max_tokens=settings.rag_answer_max_tokens,
        )
        answer = self._sanitize_answer_text(answer, self._is_structured_request(normalized_query))
        stages["llm_generate"] = int((time.perf_counter() - stage_started) * 1000)

        effective_context_len = len(re.sub(r"\s+", "", context))
        if weak_context or (
            route == "vector" and (len(merged_hits) <= 1 or effective_context_len < 400)
        ):
            note = "当前资料较少，结论仅供参考，建议补充相关视频后再问一次。"
            if note not in answer:
                answer = f"{answer.rstrip()}\n\n{note}".strip()

        latency_ms = int((time.perf_counter() - started) * 1000)
        chat_hits = self._build_chat_hits(db, merged_hits)

        stage_started = time.perf_counter()
        session = db.get(ChatSession, session_id) if session_id else None
        if not session:
            title = normalized_query[:40] if normalized_query else "New Chat"
            session = ChatSession(title=title)
            db.add(session)
            db.flush()

        db.add(
            ChatMessage(
                session_id=session.id,
                role="user",
                content=query,
                route_type=route,
                retrieved_video_ids=sorted({hit["platform_item_id"] for hit in merged_hits})
                if merged_hits
                else [],
                retrieved_chunk_ids=[hit["chunk_id"] for hit in merged_hits] if merged_hits else [],
                model=settings.qwen_chat_model,
            )
        )
        db.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=answer,
                route_type=route,
                retrieved_video_ids=sorted({hit["platform_item_id"] for hit in merged_hits})
                if merged_hits
                else [],
                retrieved_chunk_ids=[hit["chunk_id"] for hit in merged_hits] if merged_hits else [],
                model=settings.qwen_chat_model,
                latency_ms=latency_ms,
            )
        )
        db.commit()
        stages["db_commit"] = int((time.perf_counter() - stage_started) * 1000)

        self._log_timing("chat.ask", route, latency_ms, len(scope_ids), len(merged_hits), stages)
        metrics_service.record_rag_request(
            route=route,
            latency_ms=latency_ms,
            hit_count=len(merged_hits),
            weak_context=weak_context,
            stream=False,
            success=True,
            stages=stages,
            scope_size=len(scope_ids),
            dense_hit_count=len(dense_hits),
            fts_hit_count=len(fts_hits),
            filter_mode=dense_filter_mode,
            context_chars=context_chars,
            history_chars=history_chars,
            prompt_chars=prompt_chars,
        )

        return ChatAskResponse(
            session_id=session.id,
            route_type=route,
            answer=answer,
            latency_ms=latency_ms,
            hits=chat_hits,
        )

    def answer_stream(
        self,
        db: Session,
        query: str,
        session_id: int | None,
        collection_ids: list[str] | None,
    ) -> Iterable[tuple[str, dict]]:
        """
        Function: Run streaming RAG pipeline and yield SSE events.
        Params:
        - db: SQLAlchemy session.
        - query: User query.
        - session_id: Existing session id.
        - collection_ids: Selected collection scope.
        Returns:
        - Iterable[tuple[str, dict]]: Event name and payload chunks.
        """
        started = time.perf_counter()
        stages: dict[str, int] = {}
        stage_started = time.perf_counter()
        normalized_query = self._normalize_query(query)
        scope_ids = self._resolve_scope_item_ids(db, collection_ids)
        has_data = bool(scope_ids)
        route = self._route(normalized_query, has_data)
        stages["route"] = int((time.perf_counter() - stage_started) * 1000)

        merged_hits: list[dict] = []
        context = ""
        weak_context = False
        use_recent_hits = False
        dense_hits: list[dict] = []
        fts_hits: list[dict] = []
        dense_filter_mode = "not_used"

        is_contextual_followup = self._is_contextual_followup(normalized_query)
        if is_contextual_followup:
            merged_hits = self._recent_retrieved_hits(db, session_id)
            if merged_hits:
                route = "vector"
                use_recent_hits = True
            elif not self._extract_quoted_title(normalized_query):
                route = "direct"

        if route == "db_list":
            stage_started = time.perf_counter()
            context = self._truncate_context(self._db_list_context(db, scope_ids))
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)
            if not context:
                route = "direct"

        if route == "db_content":
            stage_started = time.perf_counter()
            context = self._truncate_context(self._db_content_context(db, scope_ids))
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)
            if not context:
                route = "direct"

        if route == "vector" and use_recent_hits:
            stage_started = time.perf_counter()
            context = self._build_vector_context(merged_hits)
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)

        if route == "vector" and not use_recent_hits:
            stage_started = time.perf_counter()
            title_hits = self._title_targeted_hits(
                db,
                normalized_query,
                scope_ids,
                settings.rag_context_count,
            )
            dense_hits, dense_filter_mode = self._dense_retrieve(normalized_query, scope_ids)
            stages["dense"] = int((time.perf_counter() - stage_started) * 1000)

            stage_started = time.perf_counter()
            fts_hits = self._fts_retrieve(db, normalized_query, scope_ids)
            stages["fts"] = int((time.perf_counter() - stage_started) * 1000)

            stage_started = time.perf_counter()
            merged_hits = self._rrf_fuse(title_hits + dense_hits, fts_hits)
            if not merged_hits:
                weak_context = True
                context = self._truncate_context(self._db_content_context(db, scope_ids)[:1500])
                route = "db_content" if context else "direct"
            else:
                context = self._build_vector_context(merged_hits)
            stages["build_context"] = int((time.perf_counter() - stage_started) * 1000)

        stage_started = time.perf_counter()
        history_context = self._history_context(db, session_id)
        stages["history"] = int((time.perf_counter() - stage_started) * 1000)
        system, user, is_structured = self._build_prompts(
            route, normalized_query, context, history_context
        )
        context_chars = len(context)
        history_chars = len(history_context)
        prompt_chars = self._measure_prompt_chars(system, user)

        parts: list[str] = []
        stage_started = time.perf_counter()
        try:
            for delta in self._get_qwen().stream_chat(
                system_prompt=system,
                user_prompt=user,
                timeout_sec=settings.qwen_stream_timeout_sec,
                max_tokens=settings.rag_answer_max_tokens,
            ):
                if not delta:
                    continue
                parts.append(delta)
                yield "delta", {"text": delta}
            stages["llm_generate"] = int((time.perf_counter() - stage_started) * 1000)

            answer = self._sanitize_answer_text("".join(parts), is_structured)
            effective_context_len = len(re.sub(r"\s+", "", context))
            if weak_context or (
                route == "vector" and (len(merged_hits) <= 1 or effective_context_len < 400)
            ):
                note = "当前资料较少，结论仅供参考，建议补充相关视频后再问一次。"
                if note not in answer:
                    answer = f"{answer.rstrip()}\n\n{note}".strip()
                    yield "delta", {"text": "\n\n" + note}

            latency_ms = int((time.perf_counter() - started) * 1000)
            chat_hits = self._build_chat_hits(db, merged_hits)
            stage_started = time.perf_counter()
            session = db.get(ChatSession, session_id) if session_id else None
            if not session:
                title = normalized_query[:40] if normalized_query else "New Chat"
                session = ChatSession(title=title)
                db.add(session)
                db.flush()

            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="user",
                    content=query,
                    route_type=route,
                    retrieved_video_ids=sorted({hit["platform_item_id"] for hit in merged_hits})
                    if merged_hits
                    else [],
                    retrieved_chunk_ids=[hit["chunk_id"] for hit in merged_hits]
                    if merged_hits
                    else [],
                    model=settings.qwen_chat_model,
                )
            )
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=answer,
                    route_type=route,
                    retrieved_video_ids=sorted({hit["platform_item_id"] for hit in merged_hits})
                    if merged_hits
                    else [],
                    retrieved_chunk_ids=[hit["chunk_id"] for hit in merged_hits]
                    if merged_hits
                    else [],
                    model=settings.qwen_chat_model,
                    latency_ms=latency_ms,
                )
            )
            db.commit()
            stages["db_commit"] = int((time.perf_counter() - stage_started) * 1000)

            self._log_timing(
                "chat.ask.stream", route, latency_ms, len(scope_ids), len(merged_hits), stages
            )
            metrics_service.record_rag_request(
                route=route,
                latency_ms=latency_ms,
                hit_count=len(merged_hits),
                weak_context=weak_context,
                stream=True,
                success=True,
                stages=stages,
                scope_size=len(scope_ids),
                dense_hit_count=len(dense_hits),
                fts_hit_count=len(fts_hits),
                filter_mode=dense_filter_mode,
                context_chars=context_chars,
                history_chars=history_chars,
                prompt_chars=prompt_chars,
            )

            yield "done", {"ok": True}
            yield (
                "meta",
                {
                    "session_id": session.id,
                    "route_type": route,
                    "latency_ms": latency_ms,
                    "hits": [hit.model_dump() for hit in chat_hits],
                },
            )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.exception("chat.ask.stream failed")
            latency_ms = int((time.perf_counter() - started) * 1000)
            metrics_service.record_rag_request(
                route=route,
                latency_ms=latency_ms,
                hit_count=len(merged_hits),
                weak_context=weak_context,
                stream=True,
                success=False,
                stages=stages,
                scope_size=len(scope_ids),
                dense_hit_count=len(dense_hits),
                fts_hit_count=len(fts_hits),
                filter_mode=dense_filter_mode,
                context_chars=context_chars,
                history_chars=history_chars,
                prompt_chars=prompt_chars,
            )
            yield "error", {"message": str(exc)}

    def list_sessions(self, db: Session, limit: int = 30) -> ChatSessionsResponse:
        """
        功能：列出 RagService.list_sessions 对应的数据集合。
        参数：
        - db：输入参数。
        - limit：输入参数。
        返回值：
        - ChatSessionsResponse：函数处理结果。
        """
        rows = (
            db.query(
                ChatSession,
                func.count(ChatMessage.id).label("message_count"),
                func.max(ChatMessage.created_at).label("last_message_at"),
            )
            .outerjoin(ChatMessage, ChatMessage.session_id == ChatSession.id)
            .group_by(ChatSession.id)
            .order_by(desc(func.max(ChatMessage.created_at)), desc(ChatSession.created_at))
            .limit(limit)
            .all()
        )

        items = [
            ChatSessionDTO(
                id=session.id,
                title=session.title,
                message_count=int(message_count or 0),
                last_message_at=last_message_at,
                created_at=session.created_at,
            )
            for session, message_count, last_message_at in rows
        ]
        return ChatSessionsResponse(items=items)

    def get_session_messages(self, db: Session, session_id: int) -> ChatMessagesResponse | None:
        """
        功能：获取 RagService.get_session_messages 对应的数据或对象。
        参数：
        - db：输入参数。
        - session_id：输入参数。
        返回值：
        - ChatMessagesResponse | None：函数处理结果。
        """
        session = db.get(ChatSession, session_id)
        if session is None:
            return None

        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            .all()
        )

        return ChatMessagesResponse(
            session_id=session_id,
            items=[
                ChatMessageDTO(
                    id=row.id,
                    session_id=row.session_id,
                    role=row.role,
                    content=row.content,
                    route_type=row.route_type,
                    hits=self._build_chat_hits_from_message(db, row)
                    if row.role == "assistant"
                    else [],
                    created_at=row.created_at,
                )
                for row in rows
            ],
        )

    def delete_session(self, db: Session, session_id: int) -> bool:
        """
        功能：删除 RagService.delete_session 对应的资源或记录。
        参数：
        - db：输入参数。
        - session_id：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        session = db.get(ChatSession, session_id)
        if session is None:
            return False
        db.delete(session)
        db.commit()
        return True

    def clear_session_messages(self, db: Session, session_id: int) -> bool:
        """
        功能：执行 RagService.clear_session_messages 的核心业务逻辑。
        参数：
        - db：输入参数。
        - session_id：输入参数。
        返回值：
        - bool：函数处理结果。
        """
        session = db.get(ChatSession, session_id)
        if session is None:
            return False

        db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete(
            synchronize_session=False
        )
        db.commit()
        return True


rag_service = RagService()
