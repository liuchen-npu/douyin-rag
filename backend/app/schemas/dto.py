from __future__ import annotations

"""Pydantic DTO 定义，用于 API 请求/响应数据校验。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class LoginStartResponse(BaseModel):
    started: bool
    message: str


class LoginStatusResponse(BaseModel):
    status: Literal["idle", "pending", "logged_in", "failed"]
    message: str = ""


class LoginLogoutResponse(BaseModel):
    success: bool
    message: str


class FavoriteCollectionDTO(BaseModel):
    id: int
    collection_id: str
    title: str
    item_count: int
    is_active: bool


class FavoriteCollectionsResponse(BaseModel):
    items: list[FavoriteCollectionDTO]


class FavoriteVideoDTO(BaseModel):
    id: int
    collection_id: str
    platform_item_id: str
    url: str
    title: str
    author: str
    duration_sec: int | None = None
    status: str
    collection_titles: list[str] = Field(default_factory=list)
    error_msg: str = ""
    retry_count: int = 0
    processed_at: datetime | None = None


class FavoriteVideosResponse(BaseModel):
    items: list[FavoriteVideoDTO]
    page: int
    size: int
    total: int


class FavoritesSyncResponse(BaseModel):
    collections_total: int
    videos_total: int
    added_videos: int
    removed_videos: int


class FavoritesCleanupResponse(BaseModel):
    removed_relations: int
    removed_orphan_videos: int


class KnowledgeSyncRequest(BaseModel):
    collection_ids: list[str] = Field(default_factory=list)


class KnowledgeTasksDeleteRequest(BaseModel):
    task_ids: list[int] = Field(default_factory=list)
    delete_all: bool = False


class KnowledgeTasksDeleteResponse(BaseModel):
    requested: int
    deleted: int
    skipped_active: int


class SyncTaskDTO(BaseModel):
    id: int
    task_type: str
    collection_id: str | None = None
    collection_title: str | None = None
    task_name: str | None = None
    status: str
    step: str
    progress_total: int
    progress_done: int
    message: str
    error_msg: str
    retry_count: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class KnowledgeSyncResponse(BaseModel):
    tasks: list[SyncTaskDTO]


class KnowledgeStatsResponse(BaseModel):
    total_collections: int
    total_videos: int
    processed_videos: int
    skipped_videos: int
    failed_videos: int
    pending_videos: int
    total_chunks: int
    process_coverage_rate: float
    task_total: int
    task_success: int
    task_failed: int
    task_active: int
    task_success_rate: float


class MetricsLatencySnapshot(BaseModel):
    count: int
    avg_ms: float
    p50_ms: float
    p95_ms: float
    max_ms: float


class MetricsHttpEndpointSnapshot(BaseModel):
    method: str
    path: str
    count: int
    errors: int
    error_rate: float
    avg_ms: float
    p95_ms: float


class MetricsHttpSnapshot(BaseModel):
    requests_total: int
    errors_total: int
    error_rate: float
    latency: MetricsLatencySnapshot
    top_endpoints: list[MetricsHttpEndpointSnapshot] = Field(default_factory=list)


class MetricsRagSnapshot(BaseModel):
    requests_total: int
    stream_requests: int
    non_stream_requests: int
    errors_total: int
    weak_context_total: int
    weak_context_rate: float
    avg_hits_per_request: float
    retrieval_hit_rate: float
    route_distribution: dict[str, int] = Field(default_factory=dict)
    filter_mode_distribution: dict[str, int] = Field(default_factory=dict)
    latency: MetricsLatencySnapshot
    stage_latency: dict[str, MetricsLatencySnapshot] = Field(default_factory=dict)
    avg_scope_size: float = 0.0
    avg_dense_hits: float = 0.0
    avg_fts_hits: float = 0.0
    avg_merged_hits: float = 0.0
    avg_context_chars: float = 0.0
    avg_history_chars: float = 0.0
    avg_prompt_chars: float = 0.0


class MetricsTaskSnapshot(BaseModel):
    tasks_total: int
    success_tasks: int
    failed_tasks: int
    skipped_tasks: int
    avg_duration_sec: float
    p95_duration_sec: float
    throughput_per_hour: float
    videos_ingested_total: int
    videos_reused_total: int
    videos_skipped_total: int
    videos_failed_total: int


class MetricsQueueSnapshot(BaseModel):
    queue_depth: int
    unique_enqueued: int
    workers_running: int
    worker_concurrency: int
    manager_running: bool


class MetricsOverviewResponse(BaseModel):
    generated_at: datetime
    started_at: datetime
    uptime_sec: int
    http: MetricsHttpSnapshot
    rag: MetricsRagSnapshot
    tasks: MetricsTaskSnapshot
    queue: MetricsQueueSnapshot
    knowledge: KnowledgeStatsResponse


class ChatHit(BaseModel):
    chunk_id: str
    platform_item_id: str
    title: str
    score: float
    text: str
    url: str = ""
    start_ms: int | None = None
    end_ms: int | None = None


class ChatAskRequest(BaseModel):
    query: str
    session_id: int | None = None
    collection_ids: list[str] | None = None


class ChatAskResponse(BaseModel):
    session_id: int
    route_type: str
    answer: str
    latency_ms: int
    hits: list[ChatHit]


class ChatSessionDTO(BaseModel):
    id: int
    title: str
    message_count: int
    last_message_at: datetime | None = None
    created_at: datetime


class ChatSessionsResponse(BaseModel):
    items: list[ChatSessionDTO]


class ChatMessageDTO(BaseModel):
    id: int
    session_id: int
    role: str
    content: str
    route_type: str
    hits: list[ChatHit] = Field(default_factory=list)
    created_at: datetime


class ChatMessagesResponse(BaseModel):
    session_id: int
    items: list[ChatMessageDTO]


class ErrorResponse(BaseModel):
    detail: str
