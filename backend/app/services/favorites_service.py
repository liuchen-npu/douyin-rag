from __future__ import annotations

"""收藏夹同步服务：把采集快照与本地库做差异对齐。"""

from collections import OrderedDict

from sqlalchemy import delete, desc, func, select
from sqlalchemy.orm import Session

from app.models import FavoriteCollection, FavoriteVideo, VideoCache
from app.schemas import FavoriteCollectionDTO, FavoriteVideoDTO
from app.services.chroma_service import get_chroma_service
from app.services.douyin_collector import FavoriteScrapeSnapshot, collector
from app.services.fts_service import get_fts_service

ALL_COLLECTION_ID = "all"
ALL_COLLECTION_TITLE = "全部收藏"
INVALID_VIDEO_ERROR_KEYWORDS = (
    "作品不存在",
    "视频不存在",
    "内容不存在",
    "已删除",
    "私密",
    "不可见",
    "无法查看",
    "not found",
    "unavailable",
    "private",
    "forbidden",
    "not available",
)
NON_AUDIO_VIDEO_ERROR_KEYWORDS = (
    "no chunks generated from transcript",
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
)
NON_AUDIO_SKIP_HINT = "内容不满足音频转写格式（图文/纯图片），已自动跳过。"


def _looks_like_invalid_video_error(error_msg: str) -> bool:
    text = (error_msg or "").strip().lower()
    if not text:
        return False
    return any(token in text for token in INVALID_VIDEO_ERROR_KEYWORDS)


def _looks_like_non_audio_video_error(error_msg: str) -> bool:
    text = (error_msg or "").strip().lower()
    if not text:
        return False
    return any(token in text for token in NON_AUDIO_VIDEO_ERROR_KEYWORDS)


def _normalize_video_status(status: str | None, error_msg: str) -> str:
    normalized_status = (status or "pending").strip().lower()
    if normalized_status == "failed" and _looks_like_non_audio_video_error(error_msg or ""):
        return "skipped"
    return normalized_status


def _matches_video_keyword(row: FavoriteVideo, keyword: str) -> bool:
    normalized_keyword = (keyword or "").strip().lower()
    if not normalized_keyword:
        return True

    title = (row.title or "").strip().lower()
    author = (row.author or "").strip().lower()
    return normalized_keyword in title or normalized_keyword in author


class FavoritesService:
    async def sync_from_douyin(self, db: Session) -> dict:
        # 从抖音侧拉取最新收藏夹快照
        """
        功能：执行 FavoritesService.sync_from_douyin 的同步逻辑。
        参数：
        - db：输入参数。
        返回值：
        - dict：函数处理结果。
        """
        snapshot = await collector.fetch_snapshot(max_collections=100, max_items_per_collection=500)

        collections_by_platform = self._sync_collections(db, snapshot)
        added, removed = self._sync_videos_and_cache(db, snapshot, collections_by_platform)
        db.commit()

        total_collections = (
            db.scalar(
                select(func.count())
                .select_from(FavoriteCollection)
                .where(
                    FavoriteCollection.platform == "douyin", FavoriteCollection.is_active.is_(True)
                )
            )
            or 0
        )
        total_videos = (
            db.scalar(
                select(func.count(func.distinct(FavoriteVideo.platform_item_id)))
                .select_from(FavoriteVideo)
                .where(FavoriteVideo.is_active.is_(True))
            )
            or 0
        )

        return {
            "collections_total": int(total_collections),
            "videos_total": int(total_videos),
            "added_videos": added,
            "removed_videos": removed,
        }

    def _sync_collections(
        self,
        db: Session,
        snapshot: FavoriteScrapeSnapshot,
    ) -> dict[str, FavoriteCollection]:
        """
        功能：执行 FavoritesService._sync_collections 的同步逻辑。
        参数：
        - db：输入参数。
        - snapshot：输入参数。
        返回值：
        - dict[str, FavoriteCollection]：函数处理结果。
        """
        existing = (
            db.execute(select(FavoriteCollection).where(FavoriteCollection.platform == "douyin"))
            .scalars()
            .all()
        )
        existing_map = {row.platform_collection_id: row for row in existing}

        seen: set[str] = set()
        for col in snapshot.collections:
            seen.add(col.platform_collection_id)
            row = existing_map.get(col.platform_collection_id)
            if row is None:
                row = FavoriteCollection(
                    platform="douyin",
                    platform_collection_id=col.platform_collection_id,
                    title=col.title,
                    item_count=col.item_count,
                    cover_url=col.cover_url,
                    is_active=True,
                )
                db.add(row)
                existing_map[col.platform_collection_id] = row
            else:
                row.title = col.title
                row.item_count = col.item_count
                row.cover_url = col.cover_url
                row.is_active = True

        for row in existing:
            if row.platform_collection_id not in seen:
                row.is_active = False

        db.flush()
        return existing_map

    def _sync_videos_and_cache(
        self,
        db: Session,
        snapshot: FavoriteScrapeSnapshot,
        collections_by_platform: dict[str, FavoriteCollection],
    ) -> tuple[int, int]:
        # 目标关系：collection_id + platform_item_id
        """
        功能：执行 FavoritesService._sync_videos_and_cache 的同步逻辑。
        参数：
        - db：输入参数。
        - snapshot：输入参数。
        - collections_by_platform：输入参数。
        返回值：
        - tuple[int, int]：函数处理结果。
        """
        desired_pairs: dict[tuple[int, str], dict] = {}
        desired_video_payload: dict[str, dict] = {}

        for video in snapshot.videos:
            desired_video_payload[video.platform_item_id] = {
                "url": video.url,
                "title": video.title,
                "author": video.author,
                "duration_sec": video.duration_sec,
            }
            for collection_platform_id in video.collection_ids:
                collection = collections_by_platform.get(collection_platform_id)
                if collection is None:
                    continue
                desired_pairs[(collection.id, video.platform_item_id)] = {
                    "collection_id": collection.id,
                    "platform_item_id": video.platform_item_id,
                    "url": video.url,
                    "title": video.title,
                    "author": video.author,
                    "duration_sec": video.duration_sec,
                }

        active_collections = db.execute(
            select(FavoriteCollection.id).where(
                FavoriteCollection.platform == "douyin",
                FavoriteCollection.is_active.is_(True),
            )
        ).all()
        active_collection_ids = [row[0] for row in active_collections]

        existing_rows = []
        if active_collection_ids:
            existing_rows = (
                db.execute(
                    select(FavoriteVideo).where(
                        FavoriteVideo.collection_id.in_(active_collection_ids)
                    )
                )
                .scalars()
                .all()
            )
        existing_map = {(row.collection_id, row.platform_item_id): row for row in existing_rows}
        existing_video_ids = {row.platform_item_id for row in existing_rows}
        desired_video_ids = set(desired_video_payload.keys())
        added_video_ids = desired_video_ids - existing_video_ids

        for key, payload in desired_pairs.items():
            row = existing_map.get(key)
            if row is None:
                db.add(
                    FavoriteVideo(
                        collection_id=payload["collection_id"],
                        platform_item_id=payload["platform_item_id"],
                        url=payload["url"],
                        title=payload["title"],
                        author=payload["author"],
                        duration_sec=payload["duration_sec"],
                        is_active=True,
                    )
                )
                continue
            row.url = payload["url"]
            row.title = payload["title"]
            row.author = payload["author"]
            row.duration_sec = payload["duration_sec"]
            row.is_active = True

        removed_ids: set[str] = set()
        for key, row in existing_map.items():
            if key in desired_pairs:
                continue
            removed_ids.add(row.platform_item_id)
            db.delete(row)

        cache_rows = db.execute(select(VideoCache)).scalars().all()
        cache_map = {row.platform_item_id: row for row in cache_rows}
        for platform_item_id, payload in desired_video_payload.items():
            cache = cache_map.get(platform_item_id)
            if cache is None:
                db.add(
                    VideoCache(
                        platform_item_id=platform_item_id,
                        url=payload["url"],
                        title=payload["title"],
                        author=payload["author"],
                        duration_sec=payload["duration_sec"],
                        status="pending",
                    )
                )
            else:
                cache.url = payload["url"]
                cache.title = payload["title"]
                cache.author = payload["author"]
                cache.duration_sec = payload["duration_sec"]

        db.flush()

        # 删除已不在任何收藏夹中的视频缓存与向量
        if removed_ids:
            still_used_ids = {
                row[0]
                for row in db.execute(
                    select(FavoriteVideo.platform_item_id).where(
                        FavoriteVideo.platform_item_id.in_(removed_ids)
                    )
                ).all()
            }
            orphan_ids = sorted(removed_ids - still_used_ids)
            if orphan_ids:
                db.execute(delete(VideoCache).where(VideoCache.platform_item_id.in_(orphan_ids)))
                chroma = get_chroma_service()
                chroma.delete_videos(orphan_ids)
                get_fts_service().delete_videos(db, orphan_ids)

        removed_video_ids = existing_video_ids - desired_video_ids
        return len(added_video_ids), len(removed_video_ids)

    def list_collections(self, db: Session) -> list[FavoriteCollectionDTO]:
        """
        功能：列出 FavoritesService.list_collections 对应的数据集合。
        参数：
        - db：输入参数。
        返回值：
        - list[FavoriteCollectionDTO]：函数处理结果。
        """
        total = (
            db.scalar(
                select(func.count(func.distinct(FavoriteVideo.platform_item_id))).where(
                    FavoriteVideo.is_active.is_(True)
                )
            )
            or 0
        )

        rows = (
            db.execute(
                select(FavoriteCollection)
                .where(
                    FavoriteCollection.platform == "douyin",
                    FavoriteCollection.is_active.is_(True),
                )
                .order_by(desc(FavoriteCollection.item_count), desc(FavoriteCollection.updated_at))
            )
            .scalars()
            .all()
        )

        local_counts = {
            row[0]: int(row[1])
            for row in db.execute(
                select(
                    FavoriteVideo.collection_id,
                    func.count(func.distinct(FavoriteVideo.platform_item_id)),
                )
                .where(FavoriteVideo.is_active.is_(True))
                .group_by(FavoriteVideo.collection_id)
            ).all()
        }

        result = [
            FavoriteCollectionDTO(
                id=0,
                collection_id=ALL_COLLECTION_ID,
                title=ALL_COLLECTION_TITLE,
                item_count=int(total),
                is_active=True,
            )
        ]
        for row in rows:
            result.append(
                FavoriteCollectionDTO(
                    id=row.id,
                    collection_id=row.platform_collection_id,
                    title=row.title,
                    item_count=local_counts.get(row.id, 0),
                    is_active=row.is_active,
                )
            )
        return result

    def cleanup_invalid_videos(
        self, db: Session, collection_id: str = ALL_COLLECTION_ID
    ) -> dict[str, int]:
        """
        Remove failed videos that are very likely deleted/hidden/private from local favorites.
        """
        target_collection_db_id: int | None = None
        if collection_id != ALL_COLLECTION_ID:
            collection = db.execute(
                select(FavoriteCollection).where(
                    FavoriteCollection.platform == "douyin",
                    FavoriteCollection.platform_collection_id == collection_id,
                    FavoriteCollection.is_active.is_(True),
                )
            ).scalar_one_or_none()
            if collection is None:
                return {"removed_relations": 0, "removed_orphan_videos": 0}
            target_collection_db_id = collection.id

        query = select(FavoriteVideo.platform_item_id)
        if target_collection_db_id is None:
            query = query.where(FavoriteVideo.is_active.is_(True))
        else:
            query = query.where(
                FavoriteVideo.collection_id == target_collection_db_id,
                FavoriteVideo.is_active.is_(True),
            )

        candidate_ids = sorted({row[0] for row in db.execute(query).all() if row[0]})
        if not candidate_ids:
            return {"removed_relations": 0, "removed_orphan_videos": 0}

        failed_rows = db.execute(
            select(VideoCache.platform_item_id, VideoCache.error_msg).where(
                VideoCache.platform_item_id.in_(candidate_ids),
                VideoCache.status == "failed",
            )
        ).all()
        invalid_ids = sorted(
            {
                platform_item_id
                for platform_item_id, error_msg in failed_rows
                if _looks_like_invalid_video_error(error_msg or "")
            }
        )
        if not invalid_ids:
            return {"removed_relations": 0, "removed_orphan_videos": 0}

        relation_delete_query = delete(FavoriteVideo).where(
            FavoriteVideo.platform_item_id.in_(invalid_ids)
        )
        if target_collection_db_id is not None:
            relation_delete_query = relation_delete_query.where(
                FavoriteVideo.collection_id == target_collection_db_id
            )
        relation_result = db.execute(relation_delete_query)
        removed_relations = int(relation_result.rowcount or 0)

        still_used_ids = {
            row[0]
            for row in db.execute(
                select(FavoriteVideo.platform_item_id).where(
                    FavoriteVideo.platform_item_id.in_(invalid_ids)
                )
            ).all()
        }
        orphan_ids = sorted(set(invalid_ids) - still_used_ids)
        removed_orphan_videos = 0
        if orphan_ids:
            cache_result = db.execute(
                delete(VideoCache).where(VideoCache.platform_item_id.in_(orphan_ids))
            )
            removed_orphan_videos = int(cache_result.rowcount or 0)
            get_chroma_service().delete_videos(orphan_ids)
            get_fts_service().delete_videos(db, orphan_ids)

        db.commit()
        return {
            "removed_relations": removed_relations,
            "removed_orphan_videos": removed_orphan_videos,
        }

    def list_collection_videos(
        self,
        db: Session,
        collection_id: str,
        page: int,
        size: int,
        status: str | None = None,
        keyword: str | None = None,
    ) -> tuple[list[FavoriteVideoDTO], int]:
        """
        功能：列出 FavoritesService.list_collection_videos 对应的数据集合。
        参数：
        - db：输入参数。
        - collection_id：输入参数。
        - page：输入参数。
        - size：输入参数。
        - status：输入参数。
        - keyword：输入参数。
        返回值：
        - tuple[list[FavoriteVideoDTO], int]：函数处理结果。
        """
        offset = (page - 1) * size
        normalized_status_filter = (status or "").strip().lower()
        if normalized_status_filter in {"", "all"}:
            normalized_status_filter = ""

        normalized_keyword_filter = (keyword or "").strip().lower()
        collection_titles_map: dict[str, list[str]] = {}

        if collection_id == ALL_COLLECTION_ID:
            rows = db.execute(
                select(
                    FavoriteVideo,
                    VideoCache.status,
                    VideoCache.error_msg,
                    VideoCache.retry_count,
                    VideoCache.processed_at,
                )
                .join(
                    VideoCache,
                    VideoCache.platform_item_id == FavoriteVideo.platform_item_id,
                    isouter=True,
                )
                .where(FavoriteVideo.is_active.is_(True))
                .order_by(desc(FavoriteVideo.updated_at), desc(FavoriteVideo.id))
            ).all()

            dedup = OrderedDict()
            for row, status, error_msg, retry_count, processed_at in rows:
                if row.platform_item_id in dedup:
                    continue
                dedup[row.platform_item_id] = (
                    row,
                    status or "pending",
                    error_msg or "",
                    int(retry_count or 0),
                    processed_at,
                )

            values = [
                (row, status_value, error_msg, retry_count, processed_at)
                for row, status_value, error_msg, retry_count, processed_at in dedup.values()
                if (
                    (not normalized_status_filter)
                    or _normalize_video_status(status_value, error_msg) == normalized_status_filter
                )
                and _matches_video_keyword(row, normalized_keyword_filter)
            ]
            total = len(values)
            page_items = values[offset : offset + size]
            page_item_ids = [row.platform_item_id for row, *_ in page_items]
            collection_titles_map = self._load_collection_titles_map(db, page_item_ids)
            return [
                self._to_video_dto(
                    row,
                    status,
                    error_msg,
                    retry_count,
                    processed_at,
                    collection_titles_map.get(row.platform_item_id, []),
                    ALL_COLLECTION_ID,
                )
                for row, status, error_msg, retry_count, processed_at in page_items
            ], total

        collection = db.execute(
            select(FavoriteCollection).where(
                FavoriteCollection.platform == "douyin",
                FavoriteCollection.platform_collection_id == collection_id,
                FavoriteCollection.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if collection is None:
            return [], 0

        rows = db.execute(
            select(
                FavoriteVideo,
                VideoCache.status,
                VideoCache.error_msg,
                VideoCache.retry_count,
                VideoCache.processed_at,
            )
            .join(
                VideoCache,
                VideoCache.platform_item_id == FavoriteVideo.platform_item_id,
                isouter=True,
            )
            .where(
                FavoriteVideo.collection_id == collection.id,
                FavoriteVideo.is_active.is_(True),
            )
            .order_by(desc(FavoriteVideo.updated_at), desc(FavoriteVideo.id))
        ).all()

        filtered_rows = [
            (row, status_value or "pending", error_msg or "", int(retry_count or 0), processed_at)
            for row, status_value, error_msg, retry_count, processed_at in rows
            if (
                (not normalized_status_filter)
                or _normalize_video_status(status_value, error_msg or "")
                == normalized_status_filter
            )
            and _matches_video_keyword(row, normalized_keyword_filter)
        ]

        total = len(filtered_rows)
        page_rows = filtered_rows[offset : offset + size]
        collection_titles_map = self._load_collection_titles_map(
            db, [row.platform_item_id for row, *_ in page_rows]
        )

        return [
            self._to_video_dto(
                row,
                status,
                error_msg,
                retry_count,
                processed_at,
                collection_titles_map.get(row.platform_item_id, []),
                collection_id,
            )
            for row, status, error_msg, retry_count, processed_at in page_rows
        ], total

    def resolve_collection_ids(
        self, db: Session, collection_ids: list[str]
    ) -> list[FavoriteCollection]:
        """
        功能：执行 FavoritesService.resolve_collection_ids 的核心业务逻辑。
        参数：
        - db：输入参数。
        - collection_ids：输入参数。
        返回值：
        - list[FavoriteCollection]：函数处理结果。
        """
        normalized = [item for item in collection_ids if item and item != ALL_COLLECTION_ID]
        if not normalized:
            return (
                db.execute(
                    select(FavoriteCollection).where(
                        FavoriteCollection.platform == "douyin",
                        FavoriteCollection.is_active.is_(True),
                    )
                )
                .scalars()
                .all()
            )

        return (
            db.execute(
                select(FavoriteCollection).where(
                    FavoriteCollection.platform == "douyin",
                    FavoriteCollection.is_active.is_(True),
                    FavoriteCollection.platform_collection_id.in_(normalized),
                )
            )
            .scalars()
            .all()
        )

    def list_platform_item_ids_by_collection(self, db: Session, collection_id: str) -> list[str]:
        """
        功能：列出 FavoritesService.list_platform_item_ids_by_collection 对应的数据集合。
        参数：
        - db：输入参数。
        - collection_id：输入参数。
        返回值：
        - list[str]：函数处理结果。
        """
        if collection_id == ALL_COLLECTION_ID:
            rows = db.execute(
                select(FavoriteVideo.platform_item_id)
                .where(FavoriteVideo.is_active.is_(True))
                .group_by(FavoriteVideo.platform_item_id)
            ).all()
            return [row[0] for row in rows]

        collection = db.execute(
            select(FavoriteCollection).where(
                FavoriteCollection.platform == "douyin",
                FavoriteCollection.platform_collection_id == collection_id,
                FavoriteCollection.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if collection is None:
            return []

        rows = db.execute(
            select(FavoriteVideo.platform_item_id)
            .where(
                FavoriteVideo.collection_id == collection.id,
                FavoriteVideo.is_active.is_(True),
            )
            .group_by(FavoriteVideo.platform_item_id)
        ).all()
        return [row[0] for row in rows]

    @staticmethod
    def _load_collection_titles_map(
        db: Session, platform_item_ids: list[str]
    ) -> dict[str, list[str]]:
        """
        Load all active collection titles for each video to visualize overlap in the UI.
        """
        ids = [item for item in platform_item_ids if item]
        if not ids:
            return {}

        rows = db.execute(
            select(FavoriteVideo.platform_item_id, FavoriteCollection.title)
            .join(FavoriteCollection, FavoriteCollection.id == FavoriteVideo.collection_id)
            .where(
                FavoriteVideo.platform_item_id.in_(ids),
                FavoriteVideo.is_active.is_(True),
                FavoriteCollection.is_active.is_(True),
            )
            .order_by(FavoriteCollection.title.asc())
        ).all()

        result: dict[str, list[str]] = {}
        for platform_item_id, title in rows:
            bucket = result.setdefault(platform_item_id, [])
            if title not in bucket:
                bucket.append(title)
        return result

    @staticmethod
    def _to_video_dto(
        row: FavoriteVideo,
        status: str,
        error_msg: str,
        retry_count: int,
        processed_at,
        collection_titles: list[str],
        collection_id: str,
    ) -> FavoriteVideoDTO:
        """
        功能：执行 FavoritesService._to_video_dto 的内部处理逻辑。
        参数：
        - row：输入参数。
        - status：输入参数。
        - collection_id：输入参数。
        返回值：
        - FavoriteVideoDTO：函数处理结果。
        """
        normalized_status = (status or "pending").strip().lower()
        normalized_error = error_msg or ""

        if normalized_status == "failed" and _looks_like_non_audio_video_error(normalized_error):
            normalized_status = "skipped"
            normalized_error = NON_AUDIO_SKIP_HINT

        if normalized_status == "skipped" and not normalized_error:
            normalized_error = NON_AUDIO_SKIP_HINT

        return FavoriteVideoDTO(
            id=row.id,
            collection_id=collection_id,
            platform_item_id=row.platform_item_id,
            url=row.url,
            title=row.title,
            author=row.author,
            duration_sec=row.duration_sec,
            status=normalized_status,
            collection_titles=collection_titles,
            error_msg=normalized_error,
            retry_count=retry_count,
            processed_at=processed_at,
        )


favorites_service = FavoritesService()
