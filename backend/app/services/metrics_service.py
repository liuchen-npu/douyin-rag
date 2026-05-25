from __future__ import annotations

"""Runtime metrics aggregation for observability dashboards."""

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


_RAG_STAGE_NAMES = (
    "route",
    "dense",
    "fts",
    "build_context",
    "history",
    "llm_generate",
    "db_commit",
)


@dataclass
class _EndpointMetric:
    count: int = 0
    errors: int = 0
    latencies_ms: deque[int] = field(default_factory=lambda: deque(maxlen=400))


def _safe_percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    idx = int(round((len(ordered) - 1) * p))
    idx = max(0, min(len(ordered) - 1, idx))
    return float(ordered[idx])


def _latency_snapshot(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {
            "count": 0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "max_ms": 0.0,
        }

    count = len(values)
    avg = float(sum(values)) / float(count)
    p50 = _safe_percentile(values, 0.50)
    p95 = _safe_percentile(values, 0.95)
    max_v = float(max(values))
    return {
        "count": int(count),
        "avg_ms": round(avg, 2),
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "max_ms": round(max_v, 2),
    }


def _safe_ratio(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _format_percent(value: float) -> str:
    return f"{_safe_ratio(value) * 100:.1f}%"


def _format_ms(value: float) -> str:
    return f"{max(0.0, float(value)):.0f}ms"


class MetricsService:
    """
    Collect lightweight in-memory metrics for backend observability.

    The data is intentionally bounded by fixed-size deques to avoid
    unbounded memory growth in long-running processes.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_at = datetime.utcnow()
        self._started_perf = time.perf_counter()

        self._http_requests_total = 0
        self._http_errors_total = 0
        self._http_latencies_ms: deque[int] = deque(maxlen=3000)
        self._http_by_endpoint: dict[tuple[str, str], _EndpointMetric] = {}

        self._rag_requests_total = 0
        self._rag_stream_requests = 0
        self._rag_non_stream_requests = 0
        self._rag_errors_total = 0
        self._rag_weak_context_total = 0
        self._rag_total_hits = 0
        self._rag_hit_requests = 0
        self._rag_route_counter: dict[str, int] = defaultdict(int)
        self._rag_filter_mode_counter: dict[str, int] = defaultdict(int)
        self._rag_latencies_ms: deque[int] = deque(maxlen=3000)
        self._rag_scope_sizes: deque[int] = deque(maxlen=3000)
        self._rag_dense_hit_counts: deque[int] = deque(maxlen=3000)
        self._rag_fts_hit_counts: deque[int] = deque(maxlen=3000)
        self._rag_merged_hit_counts: deque[int] = deque(maxlen=3000)
        self._rag_context_chars: deque[int] = deque(maxlen=3000)
        self._rag_history_chars: deque[int] = deque(maxlen=3000)
        self._rag_prompt_chars: deque[int] = deque(maxlen=3000)
        self._rag_stage_latencies_ms: dict[str, deque[int]] = {
            name: deque(maxlen=3000) for name in _RAG_STAGE_NAMES
        }

        self._task_total = 0
        self._task_success = 0
        self._task_failed = 0
        self._task_skipped = 0
        self._task_durations_sec: deque[float] = deque(maxlen=1000)
        self._task_finish_times: deque[datetime] = deque(maxlen=1000)
        self._task_video_ingested_total = 0
        self._task_video_reused_total = 0
        self._task_video_skipped_total = 0
        self._task_video_failed_total = 0

    def record_http_request(
        self, method: str, path: str, status_code: int, duration_ms: int
    ) -> None:
        normalized_method = (method or "GET").upper()
        normalized_path = (path or "/").strip() or "/"
        safe_duration = max(0, int(duration_ms))
        status = int(status_code)

        with self._lock:
            self._http_requests_total += 1
            if status >= 400:
                self._http_errors_total += 1

            self._http_latencies_ms.append(safe_duration)

            key = (normalized_method, normalized_path)
            metric = self._http_by_endpoint.get(key)
            if metric is None:
                metric = _EndpointMetric()
                self._http_by_endpoint[key] = metric

            metric.count += 1
            metric.latencies_ms.append(safe_duration)
            if status >= 400:
                metric.errors += 1

    def record_rag_request(
        self,
        route: str,
        latency_ms: int,
        hit_count: int,
        weak_context: bool,
        stream: bool,
        success: bool = True,
        *,
        stages: dict[str, int] | None = None,
        scope_size: int = 0,
        dense_hit_count: int = 0,
        fts_hit_count: int = 0,
        filter_mode: str = "unknown",
        context_chars: int = 0,
        history_chars: int = 0,
        prompt_chars: int = 0,
    ) -> None:
        normalized_route = (route or "unknown").strip() or "unknown"
        normalized_filter_mode = (filter_mode or "unknown").strip() or "unknown"
        safe_latency = max(0, int(latency_ms))
        safe_hits = max(0, int(hit_count))
        safe_scope_size = max(0, int(scope_size))
        safe_dense_hits = max(0, int(dense_hit_count))
        safe_fts_hits = max(0, int(fts_hit_count))
        safe_context_chars = max(0, int(context_chars))
        safe_history_chars = max(0, int(history_chars))
        safe_prompt_chars = max(0, int(prompt_chars))

        with self._lock:
            self._rag_requests_total += 1
            if stream:
                self._rag_stream_requests += 1
            else:
                self._rag_non_stream_requests += 1

            if not success:
                self._rag_errors_total += 1

            if weak_context:
                self._rag_weak_context_total += 1

            self._rag_route_counter[normalized_route] += 1
            self._rag_filter_mode_counter[normalized_filter_mode] += 1
            self._rag_latencies_ms.append(safe_latency)
            self._rag_scope_sizes.append(safe_scope_size)
            self._rag_dense_hit_counts.append(safe_dense_hits)
            self._rag_fts_hit_counts.append(safe_fts_hits)
            self._rag_merged_hit_counts.append(safe_hits)
            self._rag_context_chars.append(safe_context_chars)
            self._rag_history_chars.append(safe_history_chars)
            self._rag_prompt_chars.append(safe_prompt_chars)
            self._rag_total_hits += safe_hits
            if safe_hits > 0:
                self._rag_hit_requests += 1

            if stages:
                for stage_name, stage_latency in stages.items():
                    bucket = self._rag_stage_latencies_ms.get(stage_name)
                    if bucket is not None:
                        bucket.append(max(0, int(stage_latency)))

    def record_task_result(
        self,
        status: str,
        duration_sec: float,
        ingested_count: int,
        reused_count: int,
        skipped_count: int,
        failed_count: int,
    ) -> None:
        normalized_status = (status or "").strip().lower()
        safe_duration = max(0.0, float(duration_sec))

        with self._lock:
            self._task_total += 1
            if normalized_status == "success":
                self._task_success += 1
            elif normalized_status == "failed":
                self._task_failed += 1
            elif normalized_status == "skipped":
                self._task_skipped += 1

            self._task_durations_sec.append(safe_duration)
            self._task_finish_times.append(datetime.utcnow())

            self._task_video_ingested_total += max(0, int(ingested_count))
            self._task_video_reused_total += max(0, int(reused_count))
            self._task_video_skipped_total += max(0, int(skipped_count))
            self._task_video_failed_total += max(0, int(failed_count))

    def build_overview(
        self,
        queue_snapshot: dict[str, int | bool] | None = None,
        knowledge_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = datetime.utcnow()

        with self._lock:
            http_latencies = list(float(v) for v in self._http_latencies_ms)
            rag_latencies = list(float(v) for v in self._rag_latencies_ms)

            http_requests_total = int(self._http_requests_total)
            http_errors_total = int(self._http_errors_total)
            http_error_rate = (
                float(http_errors_total) / float(http_requests_total)
                if http_requests_total > 0
                else 0.0
            )

            top_endpoints: list[dict[str, Any]] = []
            for (method, path), metric in self._http_by_endpoint.items():
                count = int(metric.count)
                errors = int(metric.errors)
                endpoint_latencies = [float(v) for v in metric.latencies_ms]
                endpoint_error_rate = float(errors) / float(count) if count > 0 else 0.0
                top_endpoints.append(
                    {
                        "method": method,
                        "path": path,
                        "count": count,
                        "errors": errors,
                        "error_rate": round(endpoint_error_rate, 4),
                        "avg_ms": round(sum(endpoint_latencies) / len(endpoint_latencies), 2)
                        if endpoint_latencies
                        else 0.0,
                        "p95_ms": round(_safe_percentile(endpoint_latencies, 0.95), 2)
                        if endpoint_latencies
                        else 0.0,
                    }
                )

            top_endpoints.sort(
                key=lambda item: (item["count"], item["errors"], item["p95_ms"]),
                reverse=True,
            )
            top_endpoints = top_endpoints[:6]

            rag_requests_total = int(self._rag_requests_total)
            rag_hit_rate = (
                float(self._rag_hit_requests) / float(rag_requests_total)
                if rag_requests_total > 0
                else 0.0
            )
            rag_avg_hits = (
                float(self._rag_total_hits) / float(rag_requests_total)
                if rag_requests_total > 0
                else 0.0
            )
            rag_weak_context_rate = (
                float(self._rag_weak_context_total) / float(rag_requests_total)
                if rag_requests_total > 0
                else 0.0
            )
            rag_scope_sizes = list(float(v) for v in self._rag_scope_sizes)
            rag_dense_hit_counts = list(float(v) for v in self._rag_dense_hit_counts)
            rag_fts_hit_counts = list(float(v) for v in self._rag_fts_hit_counts)
            rag_merged_hit_counts = list(float(v) for v in self._rag_merged_hit_counts)
            rag_context_chars = list(float(v) for v in self._rag_context_chars)
            rag_history_chars = list(float(v) for v in self._rag_history_chars)
            rag_prompt_chars = list(float(v) for v in self._rag_prompt_chars)
            rag_stage_latency = {
                stage_name: _latency_snapshot([float(v) for v in values])
                for stage_name, values in self._rag_stage_latencies_ms.items()
            }

            task_durations = list(self._task_durations_sec)
            recent_window_start = now - timedelta(hours=1)
            recent_finished = [
                item for item in self._task_finish_times if item >= recent_window_start
            ]

            task_avg_sec = (
                round(sum(task_durations) / len(task_durations), 2) if task_durations else 0.0
            )
            task_p95_sec = (
                round(_safe_percentile(task_durations, 0.95), 2) if task_durations else 0.0
            )
            task_throughput_per_hour = round(float(len(recent_finished)), 2)

            payload: dict[str, Any] = {
                "generated_at": now,
                "started_at": self._started_at,
                "uptime_sec": int(max(0.0, time.perf_counter() - self._started_perf)),
                "http": {
                    "requests_total": http_requests_total,
                    "errors_total": http_errors_total,
                    "error_rate": round(http_error_rate, 4),
                    "latency": _latency_snapshot(http_latencies),
                    "top_endpoints": top_endpoints,
                },
                "rag": {
                    "requests_total": rag_requests_total,
                    "stream_requests": int(self._rag_stream_requests),
                    "non_stream_requests": int(self._rag_non_stream_requests),
                    "errors_total": int(self._rag_errors_total),
                    "weak_context_total": int(self._rag_weak_context_total),
                    "weak_context_rate": round(rag_weak_context_rate, 4),
                    "avg_hits_per_request": round(rag_avg_hits, 2),
                    "retrieval_hit_rate": round(rag_hit_rate, 4),
                    "route_distribution": dict(
                        sorted(self._rag_route_counter.items(), key=lambda item: item[0])
                    ),
                    "filter_mode_distribution": dict(
                        sorted(self._rag_filter_mode_counter.items(), key=lambda item: item[0])
                    ),
                    "latency": _latency_snapshot(rag_latencies),
                    "stage_latency": rag_stage_latency,
                    "avg_scope_size": round(
                        sum(rag_scope_sizes) / len(rag_scope_sizes), 2
                    ) if rag_scope_sizes else 0.0,
                    "avg_dense_hits": round(
                        sum(rag_dense_hit_counts) / len(rag_dense_hit_counts), 2
                    ) if rag_dense_hit_counts else 0.0,
                    "avg_fts_hits": round(
                        sum(rag_fts_hit_counts) / len(rag_fts_hit_counts), 2
                    ) if rag_fts_hit_counts else 0.0,
                    "avg_merged_hits": round(
                        sum(rag_merged_hit_counts) / len(rag_merged_hit_counts), 2
                    ) if rag_merged_hit_counts else 0.0,
                    "avg_context_chars": round(
                        sum(rag_context_chars) / len(rag_context_chars), 2
                    ) if rag_context_chars else 0.0,
                    "avg_history_chars": round(
                        sum(rag_history_chars) / len(rag_history_chars), 2
                    ) if rag_history_chars else 0.0,
                    "avg_prompt_chars": round(
                        sum(rag_prompt_chars) / len(rag_prompt_chars), 2
                    ) if rag_prompt_chars else 0.0,
                },
                "tasks": {
                    "tasks_total": int(self._task_total),
                    "success_tasks": int(self._task_success),
                    "failed_tasks": int(self._task_failed),
                    "skipped_tasks": int(self._task_skipped),
                    "avg_duration_sec": task_avg_sec,
                    "p95_duration_sec": task_p95_sec,
                    "throughput_per_hour": task_throughput_per_hour,
                    "videos_ingested_total": int(self._task_video_ingested_total),
                    "videos_reused_total": int(self._task_video_reused_total),
                    "videos_skipped_total": int(self._task_video_skipped_total),
                    "videos_failed_total": int(self._task_video_failed_total),
                },
                "queue": {
                    "queue_depth": 0,
                    "unique_enqueued": 0,
                    "workers_running": 0,
                    "worker_concurrency": 0,
                    "manager_running": False,
                },
                "knowledge": knowledge_snapshot or {},
            }

        if queue_snapshot:
            payload["queue"] = {
                "queue_depth": int(queue_snapshot.get("queue_depth", 0)),
                "unique_enqueued": int(queue_snapshot.get("unique_enqueued", 0)),
                "workers_running": int(queue_snapshot.get("workers_running", 0)),
                "worker_concurrency": int(queue_snapshot.get("worker_concurrency", 0)),
                "manager_running": bool(queue_snapshot.get("manager_running", False)),
            }

        return payload

metrics_service = MetricsService()
