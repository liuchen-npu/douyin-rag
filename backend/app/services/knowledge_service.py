from __future__ import annotations

"""知识入库任务服务：下载音频、转写、切块、向量化、写入状态。"""

import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import and_, delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import FavoriteCollection, FavoriteVideo, SyncTask, VideoCache
from app.schemas import SyncTaskDTO
from app.services.asr_service import transcribe_audio
from app.services.chroma_service import get_chroma_service
from app.services.favorites_service import favorites_service
from app.services.fts_service import get_fts_service
from app.services.llm_service import QwenClient
from app.services.media_service import download_audio
from app.services.metrics_service import metrics_service
from app.services.text_processing import build_chunks

logger = logging.getLogger(__name__)
settings = get_settings()

_video_processing_locks: dict[str, threading.Lock] = {}
_video_processing_locks_guard = threading.Lock()
NON_AUDIO_SKIP_HINT = "内容不满足音频转写格式（图文/纯图片），已自动跳过。"
RETRY_IDS_PREFIX = "__retry_ids__:"
FAILED_ITEM_ID_RE = re.compile(r"^\s*(\d{8,})\s*:")


def _safe_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _cache_time_coverage_ratio(cache: VideoCache) -> float | None:
    """
    Compute time coverage ratio by chunk end timestamp over expected duration.
    """
    expected = _safe_int(cache.duration_sec)
    if expected is None or expected <= 0:
        return None

    payload = cache.chunk_payload
    if not isinstance(payload, list) or not payload:
        return None

    end_ms_values: list[int] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        end_ms = _safe_int(item.get("end_ms"))
        if end_ms is None or end_ms < 0:
            continue
        end_ms_values.append(end_ms)

    if not end_ms_values:
        return None

    coverage = max(end_ms_values) / 1000.0 / float(expected)
    return max(0.0, min(1.2, coverage))


def _get_video_processing_lock(platform_item_id: str) -> threading.Lock:
    """
    Return a per-video lock so duplicate videos across collections are processed serially.
    """
    with _video_processing_locks_guard:
        lock = _video_processing_locks.get(platform_item_id)
        if lock is None:
            lock = threading.Lock()
            _video_processing_locks[platform_item_id] = lock
        return lock


def _cache_is_reusable(cache: VideoCache | None) -> bool:
    """
    A successful cache entry can be reused without downloading and transcribing again.
    """
    if cache is None:
        return False

    basic_ok = (
        cache.status == "success"
        and int(cache.chunk_count or 0) > 0
        and bool(cache.transcript_text or cache.chunk_payload)
    )
    if not basic_ok:
        return False

    coverage = _cache_time_coverage_ratio(cache)
    expected_duration = _safe_int(cache.duration_sec)

    if expected_duration is not None and expected_duration > 0 and coverage is None:
        logger.info(
            "Cache for %s is not reusable: expected duration exists but coverage is unknown",
            cache.platform_item_id,
        )
        return False

    if coverage is not None and coverage < settings.cache_reuse_min_coverage:
        logger.info(
            "Cache for %s is not reusable: coverage %.2f < %.2f",
            cache.platform_item_id,
            coverage,
            settings.cache_reuse_min_coverage,
        )
        return False

    return True


def _is_persistent_stale_cookie_error(error_msg: str) -> bool:
    text = (error_msg or "").lower()
    return (
        "stale even after refresh" in text
        or "fresh cookies" in text
        or "douyin cookies are stale" in text
    )


def _is_non_audio_content_error(error_msg: str) -> bool:
    text = (error_msg or "").lower()
    keywords = [
        "no audio",
        "no audio stream",
        "does not contain any stream",
        "matches no streams",
        "requested format is not available",
        "background image",
        "image post",
        "图文",
        "背景图",
        "无音频",
        "no chunks generated from transcript",
    ]
    return any(token in text for token in keywords)


class KnowledgeService:
    # 仅阻止删除“正在执行”的任务；排队与重试等待可直接删除。
    ACTIVE_DELETE_BLOCK_STATUSES = {"running", "processing"}

    def create_sync_tasks(self, db: Session, collection_ids: list[str]) -> list[SyncTask]:
        """
        功能：创建 KnowledgeService.create_sync_tasks 对应的资源或记录。
        参数：
        - db：输入参数。
        - collection_ids：输入参数。
        返回值：
        - list[SyncTask]：函数处理结果。
        """
        collections = favorites_service.resolve_collection_ids(db, collection_ids)
        if not collections:
            return []

        jobs: list[SyncTask] = []
        for collection in collections:
            active = db.execute(
                select(SyncTask).where(
                    SyncTask.collection_id == collection.id,
                    SyncTask.status.in_(["pending", "running", "processing", "retry_scheduled"]),
                )
            ).scalar_one_or_none()
            if active is not None:
                jobs.append(active)
                continue

            job = SyncTask(
                task_type="knowledge_sync",
                collection_id=collection.id,
                collection_platform_id=collection.platform_collection_id,
                status="pending",
                step="queued",
                progress_total=0,
                progress_done=0,
            )
            db.add(job)
            jobs.append(job)

        db.commit()
        for job in jobs:
            db.refresh(job)
        return jobs

    def get_task(self, db: Session, task_id: int) -> SyncTask | None:
        """
        功能：获取 KnowledgeService.get_task 对应的数据或对象。
        参数：
        - db：输入参数。
        - task_id：输入参数。
        返回值：
        - SyncTask | None：函数处理结果。
        """
        return db.execute(
            select(SyncTask)
            .where(SyncTask.id == task_id)
            .options(selectinload(SyncTask.collection))
        ).scalar_one_or_none()

    def list_tasks(self, db: Session, limit: int = 20) -> list[SyncTask]:
        """
        Return recent sync tasks for dashboard visualization.
        """
        return (
            db.execute(
                select(SyncTask)
                .options(selectinload(SyncTask.collection))
                .order_by(SyncTask.created_at.desc(), SyncTask.id.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )

    def recover_unfinished_task_ids(self) -> list[int]:
        """
        Recover unfinished sync tasks after a backend restart.
        """
        db = SessionLocal()
        try:
            rows = (
                db.execute(
                    select(SyncTask).where(
                        SyncTask.task_type.in_(["knowledge_sync", "knowledge_retry_failed"]),
                        SyncTask.status.in_(["pending", "running"]),
                    )
                )
                .scalars()
                .all()
            )

            recovered_ids: list[int] = []
            for task in rows:
                if task.status == "running":
                    task.status = "pending"
                    task.step = "recovered_after_restart"
                    task.message = "Recovered after backend restart"
                recovered_ids.append(task.id)

            db.commit()
            return recovered_ids
        finally:
            db.close()

    def delete_tasks(
        self, db: Session, task_ids: list[int] | None = None, delete_all: bool = False
    ) -> dict[str, int]:
        """
        Delete selected tasks (or all tasks), skipping actively running ones.
        """
        if delete_all:
            target_ids = [row[0] for row in db.execute(select(SyncTask.id)).all()]
        else:
            target_ids = [int(item) for item in (task_ids or []) if int(item) > 0]

        unique_ids = sorted(set(target_ids))
        if not unique_ids:
            return {"requested": 0, "deleted": 0, "skipped_active": 0}

        rows = db.execute(
            select(SyncTask.id, SyncTask.status).where(SyncTask.id.in_(unique_ids))
        ).all()
        active_ids = {
            int(task_id)
            for task_id, status in rows
            if (status or "").strip().lower() in self.ACTIVE_DELETE_BLOCK_STATUSES
        }
        deletable_ids = [int(task_id) for task_id, _ in rows if int(task_id) not in active_ids]

        deleted = 0
        if deletable_ids:
            result = db.execute(delete(SyncTask).where(SyncTask.id.in_(deletable_ids)))
            deleted = int(result.rowcount or 0)

        db.commit()
        return {
            "requested": len(unique_ids),
            "deleted": deleted,
            "skipped_active": len(active_ids),
        }

    def to_dto(self, task: SyncTask) -> SyncTaskDTO:
        """
        功能：执行 KnowledgeService.to_dto 的核心业务逻辑。
        参数：
        - task：输入参数。
        返回值：
        - SyncTaskDTO：函数处理结果。
        """
        collection_title = None
        if task.collection is not None:
            collection_title = task.collection.title

        readable_collection = collection_title or task.collection_platform_id or "未知收藏夹"
        task_name = readable_collection

        return SyncTaskDTO(
            id=task.id,
            task_type=task.task_type,
            collection_id=task.collection_platform_id,
            collection_title=collection_title,
            task_name=task_name,
            status=task.status,
            step=task.step,
            progress_total=task.progress_total,
            progress_done=task.progress_done,
            message=task.message,
            error_msg=task.error_msg,
            retry_count=task.retry_count,
            created_at=task.created_at,
            started_at=task.started_at,
            finished_at=task.finished_at,
        )

    @staticmethod
    def _parse_retry_video_ids_payload(payload: str) -> list[str]:
        raw = (payload or "").strip()
        if not raw.startswith(RETRY_IDS_PREFIX):
            return []

        id_text = raw[len(RETRY_IDS_PREFIX) :]
        ids = [item.strip() for item in id_text.split(",") if item.strip()]
        return list(dict.fromkeys(ids))

    @staticmethod
    def _extract_failed_video_ids_from_task_error(error_msg: str) -> list[str]:
        ids: list[str] = []
        for line in (error_msg or "").splitlines():
            match = FAILED_ITEM_ID_RE.match(line)
            if match is None:
                continue
            ids.append(match.group(1))
        return list(dict.fromkeys(ids))

    def _resolve_retry_video_ids(self, db: Session, source_task: SyncTask) -> list[str]:
        if source_task.collection_id is None:
            return []

        collection_item_ids = [
            row[0]
            for row in db.execute(
                select(FavoriteVideo.platform_item_id).where(
                    FavoriteVideo.collection_id == source_task.collection_id,
                    FavoriteVideo.is_active.is_(True),
                )
            ).all()
            if row[0]
        ]
        if not collection_item_ids:
            return []

        collection_item_id_set = set(collection_item_ids)
        parsed_failed_ids = self._extract_failed_video_ids_from_task_error(source_task.error_msg)
        if parsed_failed_ids:
            return [item_id for item_id in parsed_failed_ids if item_id in collection_item_id_set]

        failed_query = select(VideoCache.platform_item_id).where(
            VideoCache.platform_item_id.in_(collection_item_ids),
            VideoCache.status == "failed",
        )
        if source_task.started_at is not None:
            failed_query = failed_query.where(VideoCache.updated_at >= source_task.started_at)
        if source_task.finished_at is not None:
            failed_query = failed_query.where(VideoCache.updated_at <= source_task.finished_at)

        rows = db.execute(failed_query).all()
        return list(dict.fromkeys([row[0] for row in rows if row[0]]))

    def create_retry_task_for_failed_videos(self, db: Session, source_task_id: int) -> SyncTask:
        source_task = self.get_task(db, source_task_id)
        if source_task is None:
            raise ValueError("任务不存在")

        if (source_task.status or "").strip().lower() != "failed":
            raise ValueError("仅失败任务支持重试")

        if source_task.collection_id is None:
            raise ValueError("该任务缺少收藏夹信息，无法重试")

        active_task = db.execute(
            select(SyncTask).where(
                SyncTask.collection_id == source_task.collection_id,
                SyncTask.id != source_task.id,
                SyncTask.status.in_(["pending", "running", "processing", "retry_scheduled"]),
            )
        ).scalar_one_or_none()
        if active_task is not None:
            raise RuntimeError("当前收藏夹已有任务在执行，请稍后再试")

        retry_video_ids = self._resolve_retry_video_ids(db, source_task)
        if not retry_video_ids:
            raise ValueError("未找到该任务可重试的失败视频")

        retry_task = SyncTask(
            task_type="knowledge_retry_failed",
            collection_id=source_task.collection_id,
            collection_platform_id=source_task.collection_platform_id,
            status="pending",
            step="queued",
            progress_total=len(retry_video_ids),
            progress_done=0,
            message=f"准备重试任务 #{source_task.id} 的失败视频 {len(retry_video_ids)} 条",
            error_msg=f"{RETRY_IDS_PREFIX}{','.join(retry_video_ids)}",
        )
        db.add(retry_task)
        db.commit()
        db.refresh(retry_task)
        return retry_task

    def process_task(self, task_id: int) -> str:
        """
        功能：执行 KnowledgeService.process_task 的核心业务逻辑。
        参数：
        - task_id：输入参数。
        返回值：
        - str：函数处理结果。
        """
        db = SessionLocal()
        task_started_perf = time.perf_counter()
        ok_count = 0
        reused_count = 0
        skipped_count = 0
        failed_count = 0

        def _record_task_metrics(status: str) -> None:
            metrics_service.record_task_result(
                status=status,
                duration_sec=max(0.0, time.perf_counter() - task_started_perf),
                ingested_count=ok_count,
                reused_count=reused_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
            )

        try:
            task = db.get(SyncTask, task_id)
            if task is None:
                return "missing"

            if task.collection_id is None:
                task.status = "failed"
                task.step = "missing_collection"
                task.error_msg = "Collection not found"
                task.finished_at = datetime.utcnow()
                db.commit()
                _record_task_metrics(task.status)
                return task.status

            collection = db.get(FavoriteCollection, task.collection_id)
            if collection is None:
                task.status = "failed"
                task.step = "missing_collection"
                task.error_msg = "Collection not found"
                task.finished_at = datetime.utcnow()
                db.commit()
                _record_task_metrics(task.status)
                return task.status

            retry_item_id_set = set(self._parse_retry_video_ids_payload(task.error_msg))
            is_retry_task = (task.task_type or "").strip().lower() == "knowledge_retry_failed"

            task.status = "running"
            task.step = "loading"
            if is_retry_task and retry_item_id_set:
                task.message = f"重试失败视频中，共 {len(retry_item_id_set)} 条"
            else:
                task.message = ""
            task.error_msg = ""
            task.started_at = datetime.utcnow()

            videos = (
                db.execute(
                    select(FavoriteVideo)
                    .where(
                        FavoriteVideo.collection_id == collection.id,
                        FavoriteVideo.is_active.is_(True),
                    )
                    .order_by(FavoriteVideo.updated_at.desc())
                )
                .scalars()
                .all()
            )

            by_item_id: dict[str, FavoriteVideo] = {}
            for row in videos:
                by_item_id.setdefault(row.platform_item_id, row)

            platform_ids = list(by_item_id.keys())
            if retry_item_id_set:
                platform_ids = [item_id for item_id in platform_ids if item_id in retry_item_id_set]

            if is_retry_task and not platform_ids:
                task.status = "failed"
                task.step = "failed"
                task.progress_total = 0
                task.progress_done = 0
                task.message = "没有找到可重试的视频（可能已被移除或状态已变化）"
                task.error_msg = "No retryable videos found for this task"
                task.finished_at = datetime.utcnow()
                db.commit()
                _record_task_metrics(task.status)
                return task.status

            task.progress_total = len(platform_ids)
            task.progress_done = 0
            db.commit()

            # 每个任务复用同一批服务实例，减少重复初始化开销
            qwen = QwenClient()
            chroma = get_chroma_service()
            fts = get_fts_service()

            failures: list[str] = []

            for idx, platform_item_id in enumerate(platform_ids, start=1):
                task.step = "processing"
                task.progress_done = idx - 1
                db.commit()

                source = by_item_id[platform_item_id]
                cache: VideoCache | None = None
                audio_path: Path | None = None
                try:
                    with _get_video_processing_lock(platform_item_id):
                        db.expire_all()
                        cache = db.execute(
                            select(VideoCache).where(
                                VideoCache.platform_item_id == platform_item_id
                            )
                        ).scalar_one_or_none()
                        if cache is None:
                            cache = VideoCache(
                                platform_item_id=platform_item_id,
                                url=source.url,
                                title=source.title,
                                author=source.author,
                                duration_sec=source.duration_sec,
                                status="pending",
                            )
                            db.add(cache)
                            db.flush()

                        if _cache_is_reusable(cache):
                            reused_count += 1
                            logger.info(
                                "Knowledge task %s reused cached result for video %s",
                                task_id,
                                platform_item_id,
                            )
                            continue

                        if (
                            cache.status == "failed"
                            and int(cache.retry_count or 0) >= settings.task_retry_count
                            and _is_persistent_stale_cookie_error(cache.error_msg)
                        ):
                            skipped_count += 1
                            logger.warning(
                                "Knowledge task %s skipped persistently stale-cookie video %s after %s retries",
                                task_id,
                                platform_item_id,
                                cache.retry_count,
                            )
                            continue

                        if cache.status == "skipped":
                            skipped_count += 1
                            logger.info(
                                "Knowledge task %s skipped known non-audio content %s",
                                task_id,
                                platform_item_id,
                            )
                            continue

                        if cache.status == "failed" and _is_non_audio_content_error(
                            cache.error_msg
                        ):
                            skipped_count += 1
                            cache.status = "skipped"
                            cache.error_msg = NON_AUDIO_SKIP_HINT
                            cache.retry_count = 0
                            logger.info(
                                "Knowledge task %s skipped no-audio content %s",
                                task_id,
                                platform_item_id,
                            )
                            continue

                        cache.status = "processing"
                        cache.error_msg = ""
                        db.commit()

                        audio_path = download_audio(
                            source.url,
                            platform_item_id,
                            expected_duration_sec=source.duration_sec,
                        )
                        raw_segments, language = transcribe_audio(audio_path)
                        chunk_results = build_chunks(raw_segments)
                        if not chunk_results:
                            raise RuntimeError("No chunks generated from transcript")

                        chunk_texts = [chunk.text for chunk in chunk_results]
                        embeddings = qwen.embed_texts(chunk_texts)

                        collection_ids = db.execute(
                            select(FavoriteCollection.platform_collection_id)
                            .join(
                                FavoriteVideo, FavoriteVideo.collection_id == FavoriteCollection.id
                            )
                            .where(
                                FavoriteVideo.platform_item_id == platform_item_id,
                                FavoriteVideo.is_active.is_(True),
                            )
                        ).all()
                        collection_id_values = [row[0] for row in collection_ids]

                        # 先删后写，保证同一视频的向量是最新版本
                        chroma.delete_videos([platform_item_id])
                        chunk_ids = chroma.upsert_video_chunks(
                            platform_item_id=platform_item_id,
                            title=source.title,
                            collection_ids=collection_id_values,
                            chunks=chunk_texts,
                            embeddings=embeddings,
                            lang=language,
                            source="asr_local",
                        )

                        cache.transcript_text = "\n".join(seg.text for seg in raw_segments)
                        cache.transcript_lang = language
                        cache.chunk_count = len(chunk_results)
                        # 保留 chunk 元数据，后续可用于定位与调试
                        cache.chunk_payload = [
                            {
                                "chunk_id": chunk_ids[i],
                                "text": chunk_results[i].text,
                                "token_count": chunk_results[i].token_count,
                                "start_ms": chunk_results[i].start_ms,
                                "end_ms": chunk_results[i].end_ms,
                                "lang": chunk_results[i].lang,
                            }
                            for i in range(len(chunk_results))
                        ]
                        cache.content_source = "asr_local"
                        cache.status = "success"
                        cache.error_msg = ""
                        cache.processed_at = datetime.utcnow()
                        cache.retry_count = 0
                        fts.upsert_video(db, cache)

                        ok_count += 1
                except Exception as exc:  # noqa: BLE001
                    logger.exception(
                        "Knowledge task %s failed for video %s", task_id, platform_item_id
                    )
                    exc_text = str(exc)
                    is_non_audio_error = _is_non_audio_content_error(exc_text)
                    if cache is not None:
                        if is_non_audio_error:
                            cache.status = "skipped"
                            cache.error_msg = NON_AUDIO_SKIP_HINT
                            cache.retry_count = 0
                        else:
                            cache.status = "failed"
                            cache.error_msg = exc_text[:4000]
                            cache.retry_count += 1
                    if is_non_audio_error:
                        skipped_count += 1
                        logger.info(
                            "Knowledge task %s skipped non-audio video %s: %s",
                            task_id,
                            platform_item_id,
                            exc_text,
                        )
                    else:
                        display_name = (source.title or "").strip() or platform_item_id
                        failures.append(f"{platform_item_id}: {display_name} | {exc}")
                        failed_count += 1
                finally:
                    if audio_path and audio_path.exists():
                        try:
                            audio_path.unlink(missing_ok=True)
                        except Exception:  # noqa: BLE001
                            pass
                    task.progress_done = idx
                    db.commit()

            task.finished_at = datetime.utcnow()
            task.step = "done"
            skip_reason = ""
            if skipped_count > 0:
                skip_reason = f"（其中 {skipped_count} 条内容不满足音频转写格式，如图文/纯图片）"

            if failed_count == 0:
                all_skipped = ok_count == 0 and reused_count == 0 and skipped_count > 0
                task.status = "skipped" if all_skipped else "success"
                task.message = f"处理完成：入库 {ok_count}，复用 {reused_count}，跳过 {skipped_count}{skip_reason}"
                task.error_msg = ""
            else:
                task.status = "failed"
                task.message = (
                    f"处理完成：入库 {ok_count}，复用 {reused_count}，"
                    f"跳过 {skipped_count}，失败 {failed_count}{skip_reason}"
                )
                task.error_msg = "\n".join(failures[:20])[:4000]
            db.commit()
            _record_task_metrics(task.status)
            return task.status

        except Exception as exc:  # noqa: BLE001
            logger.exception("Sync task %s crashed", task_id)
            db.rollback()

            task = db.get(SyncTask, task_id)
            if task is None:
                failed_count = max(failed_count, 1)
                _record_task_metrics("failed")
                return "failed"

            task.error_msg = str(exc)[:4000]
            if task.retry_count < settings.task_retry_count:
                task.retry_count += 1
                task.status = "pending"
                task.step = "retry_scheduled"
            else:
                task.status = "failed"
                task.step = "failed"
                task.finished_at = datetime.utcnow()
            db.commit()
            if task.status == "failed":
                failed_count = max(failed_count, 1)
            _record_task_metrics(task.status)
            return task.status
        finally:
            db.close()

    def stats(self, db: Session) -> dict:
        """
        功能：执行 KnowledgeService.stats 的核心业务逻辑。
        参数：
        - db：输入参数。
        返回值：
        - dict：函数处理结果。
        """
        total_collections = (
            db.scalar(
                select(func.count())
                .select_from(FavoriteCollection)
                .where(
                    and_(
                        FavoriteCollection.platform == "douyin",
                        FavoriteCollection.is_active.is_(True),
                    )
                )
            )
            or 0
        )
        total_videos = (
            db.scalar(
                select(func.count(func.distinct(FavoriteVideo.platform_item_id))).where(
                    FavoriteVideo.is_active.is_(True)
                )
            )
            or 0
        )

        active_platform_ids_subquery = (
            select(func.distinct(FavoriteVideo.platform_item_id))
            .where(FavoriteVideo.is_active.is_(True))
            .scalar_subquery()
        )

        status_rows = db.execute(
            select(VideoCache.status, func.count())
            .where(VideoCache.platform_item_id.in_(active_platform_ids_subquery))
            .group_by(VideoCache.status)
        ).all()
        status_counts = {
            str(status or "").strip().lower(): int(count or 0) for status, count in status_rows
        }

        processed_videos = status_counts.get("success", 0)
        skipped_videos = status_counts.get("skipped", 0)
        failed_videos = status_counts.get("failed", 0)
        pending_videos = sum(
            status_counts.get(item, 0)
            for item in ["pending", "processing", "running", "retry_scheduled"]
        )

        total_chunks = (
            db.scalar(
                select(func.sum(VideoCache.chunk_count)).where(
                    VideoCache.status == "success",
                    VideoCache.platform_item_id.in_(active_platform_ids_subquery),
                )
            )
            or 0
        )

        task_total = (
            db.scalar(
                select(func.count())
                .select_from(SyncTask)
                .where(SyncTask.task_type == "knowledge_sync")
            )
            or 0
        )
        task_success = (
            db.scalar(
                select(func.count())
                .select_from(SyncTask)
                .where(SyncTask.task_type == "knowledge_sync", SyncTask.status == "success")
            )
            or 0
        )
        task_failed = (
            db.scalar(
                select(func.count())
                .select_from(SyncTask)
                .where(SyncTask.task_type == "knowledge_sync", SyncTask.status == "failed")
            )
            or 0
        )
        task_active = (
            db.scalar(
                select(func.count())
                .select_from(SyncTask)
                .where(
                    SyncTask.task_type == "knowledge_sync",
                    SyncTask.status.in_(["pending", "running", "processing", "retry_scheduled"]),
                )
            )
            or 0
        )

        process_coverage_rate = (
            float(processed_videos) / float(total_videos) if total_videos > 0 else 0.0
        )
        finished_tasks = int(task_success) + int(task_failed)
        task_success_rate = (
            float(task_success) / float(finished_tasks) if finished_tasks > 0 else 0.0
        )

        return {
            "total_collections": int(total_collections),
            "total_videos": int(total_videos),
            "processed_videos": int(processed_videos),
            "skipped_videos": int(skipped_videos),
            "failed_videos": int(failed_videos),
            "pending_videos": int(pending_videos),
            "total_chunks": int(total_chunks),
            "process_coverage_rate": round(process_coverage_rate, 4),
            "task_total": int(task_total),
            "task_success": int(task_success),
            "task_failed": int(task_failed),
            "task_active": int(task_active),
            "task_success_rate": round(task_success_rate, 4),
        }


knowledge_service = KnowledgeService()
