from __future__ import annotations

"""Benchmark chat QA performance via /chat/ask and export reports."""

import argparse
import csv
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib import error, request


SCRIPT_PATH = Path(__file__).resolve()
SCRIPT_DIR = SCRIPT_PATH.parent
REPO_ROOT = SCRIPT_DIR.parent.parent


@dataclass
class EvalCase:
    query: str
    session_id: int | None
    collection_ids: list[str] | None
    expected_video_ids: list[str]
    expected_keywords: list[str]


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    idx = int(round((len(ordered) - 1) * p))
    idx = max(0, min(len(ordered) - 1, idx))
    return float(ordered[idx])


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _resolve_path(path_text: str, *, must_exist: bool = True) -> Path:
    raw_path = Path(path_text)
    candidates = [raw_path]

    if not raw_path.is_absolute():
        benchmark_root = REPO_ROOT / "docs" / "benchmarks"
        benchmark_candidates = [
            benchmark_root / raw_path,
            benchmark_root / raw_path.name,
        ]
        candidates.extend(
            [
                Path.cwd() / raw_path,
                SCRIPT_DIR / raw_path,
                REPO_ROOT / raw_path,
                *benchmark_candidates,
            ]
        )

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve() if candidate.is_absolute() else candidate
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.exists() or not must_exist:
            return resolved

    return raw_path.resolve() if raw_path.is_absolute() else raw_path


def _http_json(method: str, url: str, payload: dict[str, Any] | None, timeout_sec: float) -> dict[str, Any]:
    data_bytes = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = request.Request(url=url, data=data_bytes, method=method, headers=headers)
    with request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8")
        if not raw.strip():
            return {}
        return json.loads(raw)


def _load_cases(dataset_path: str | None, query: str | None, repeat: int) -> list[EvalCase]:
    if dataset_path:
        path = _resolve_path(dataset_path)
        if not path.exists():
            raise FileNotFoundError(f"Dataset not found: {path}")

        # Support UTF-8 files with or without BOM.
        text = path.read_text(encoding="utf-8-sig").strip()
        if not text:
            raise ValueError("Dataset is empty")

        rows: list[dict[str, Any]]
        if path.suffix.lower() in {".jsonl", ".ndjson"}:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            loaded = json.loads(text)
            if not isinstance(loaded, list):
                raise ValueError("Dataset JSON must be a list")
            rows = [row for row in loaded if isinstance(row, dict)]

        cases: list[EvalCase] = []
        for row in rows:
            raw_query = str(row.get("query", "")).strip()
            if not raw_query:
                continue
            cases.append(
                EvalCase(
                    query=raw_query,
                    session_id=_safe_int(row.get("session_id"), default=0)
                    if row.get("session_id") is not None
                    else None,
                    collection_ids=[str(item) for item in (row.get("collection_ids") or []) if str(item)]
                    or None,
                    expected_video_ids=[
                        str(item) for item in (row.get("expected_video_ids") or []) if str(item)
                    ],
                    expected_keywords=[
                        str(item).strip()
                        for item in (row.get("expected_keywords") or [])
                        if str(item).strip()
                    ],
                )
            )

        if not cases:
            raise ValueError("No valid cases loaded from dataset")
        return cases

    if not query or not query.strip():
        raise ValueError("Provide --dataset or --query")

    n = max(1, int(repeat))
    return [
        EvalCase(
            query=query.strip(),
            session_id=None,
            collection_ids=None,
            expected_video_ids=[],
            expected_keywords=[],
        )
        for _ in range(n)
    ]


def _evaluate_one(
    idx: int,
    case: EvalCase,
    base_url: str,
    timeout_sec: float,
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/chat/ask"
    payload = {
        "query": case.query,
        "session_id": case.session_id,
        "collection_ids": case.collection_ids,
    }

    started = time.perf_counter()
    status_code = 200
    error_text = ""
    response_body: dict[str, Any] = {}

    try:
        response_body = _http_json("POST", url, payload, timeout_sec)
    except error.HTTPError as exc:
        status_code = int(exc.code)
        try:
            body = exc.read().decode("utf-8")
            error_text = body[:1200]
        except Exception:
            error_text = str(exc)
    except Exception as exc:  # noqa: BLE001
        status_code = 0
        error_text = str(exc)

    client_latency_ms = int((time.perf_counter() - started) * 1000)

    ok = status_code == 200 and bool(response_body)
    hits = response_body.get("hits") or []
    answer = str(response_body.get("answer") or "")
    route_type = str(response_body.get("route_type") or "")
    model_latency_ms = _safe_int(response_body.get("latency_ms"), default=0)
    session_id = response_body.get("session_id")

    hit_count = len(hits) if isinstance(hits, list) else 0
    video_ids_from_hits = {
        str(hit.get("platform_item_id") or "")
        for hit in (hits if isinstance(hits, list) else [])
        if isinstance(hit, dict)
    }

    expected_video_match: bool | None = None
    if case.expected_video_ids:
        expected_video_match = bool(video_ids_from_hits.intersection(set(case.expected_video_ids)))

    keyword_coverage: float | None = None
    if case.expected_keywords:
        answer_lower = answer.lower()
        hit_keywords = sum(1 for kw in case.expected_keywords if kw.lower() in answer_lower)
        keyword_coverage = hit_keywords / float(len(case.expected_keywords))

    return {
        "index": idx,
        "query": case.query,
        "ok": ok,
        "status_code": status_code,
        "error": error_text,
        "session_id": session_id,
        "route_type": route_type,
        "hit_count": hit_count,
        "latency_model_ms": model_latency_ms,
        "latency_client_ms": client_latency_ms,
        "expected_video_match": expected_video_match,
        "keyword_coverage": keyword_coverage,
    }


def _run_cases(
    cases: list[EvalCase],
    base_url: str,
    timeout_sec: float,
    concurrency: int,
) -> list[dict[str, Any]]:
    if concurrency <= 1:
        return [
            _evaluate_one(
                idx=idx,
                case=case,
                base_url=base_url,
                timeout_sec=timeout_sec,
            )
            for idx, case in enumerate(cases, start=1)
        ]

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        future_map = {
            pool.submit(
                _evaluate_one,
                idx,
                case,
                base_url,
                timeout_sec,
            ): idx
            for idx, case in enumerate(cases, start=1)
        }
        for future in as_completed(future_map):
            results.append(future.result())

    results.sort(key=lambda item: int(item.get("index") or 0))
    return results


def _build_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    succeeded = [item for item in results if item.get("ok")]
    errors = [item for item in results if not item.get("ok")]

    lat_model = [float(item["latency_model_ms"]) for item in succeeded]
    lat_client = [float(item["latency_client_ms"]) for item in succeeded]
    hits = [int(item["hit_count"]) for item in succeeded]

    retrieval_hit_rate = (
        sum(1 for value in hits if value > 0) / float(len(hits)) if hits else 0.0
    )

    route_distribution: dict[str, int] = {}
    for item in succeeded:
        key = str(item.get("route_type") or "unknown")
        route_distribution[key] = route_distribution.get(key, 0) + 1

    ev_items = [item["expected_video_match"] for item in succeeded if item["expected_video_match"] is not None]
    kw_items = [
        float(item["keyword_coverage"])
        for item in succeeded
        if item["keyword_coverage"] is not None
    ]

    return {
        "total_requests": total,
        "success_requests": len(succeeded),
        "failed_requests": len(errors),
        "success_rate": (len(succeeded) / float(total)) if total else 0.0,
        "retrieval_hit_rate": retrieval_hit_rate,
        "avg_hits_per_request": (sum(hits) / float(len(hits))) if hits else 0.0,
        "model_latency_ms": {
            "avg": round(sum(lat_model) / len(lat_model), 2) if lat_model else 0.0,
            "p50": round(_percentile(lat_model, 0.50), 2),
            "p95": round(_percentile(lat_model, 0.95), 2),
            "max": round(max(lat_model), 2) if lat_model else 0.0,
        },
        "client_latency_ms": {
            "avg": round(sum(lat_client) / len(lat_client), 2) if lat_client else 0.0,
            "p50": round(_percentile(lat_client, 0.50), 2),
            "p95": round(_percentile(lat_client, 0.95), 2),
            "max": round(max(lat_client), 2) if lat_client else 0.0,
        },
        "route_distribution": route_distribution,
        "expected_video_match_rate": (
            sum(1 for item in ev_items if item) / float(len(ev_items)) if ev_items else None
        ),
        "avg_keyword_coverage": (sum(kw_items) / float(len(kw_items))) if kw_items else None,
    }


def _save_reports(
    out_dir: Path,
    run_tag: str,
    config: dict[str, Any],
    summary: dict[str, Any],
    results: list[dict[str, Any]],
    metrics_before: dict[str, Any] | None,
    metrics_after: dict[str, Any] | None,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / f"qa_eval_summary_{run_tag}.json"
    details_path = out_dir / f"qa_eval_details_{run_tag}.csv"

    payload = {
        "run_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "config": config,
        "summary": summary,
        "metrics_before": metrics_before,
        "metrics_after": metrics_after,
    }
    summary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    fieldnames = [
        "index",
        "query",
        "ok",
        "status_code",
        "error",
        "session_id",
        "route_type",
        "hit_count",
        "latency_model_ms",
        "latency_client_ms",
        "expected_video_match",
        "keyword_coverage",
    ]
    with details_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        for row in results:
            writer.writerow({key: row.get(key) for key in fieldnames})

    return summary_path, details_path


def _try_get_metrics_overview(base_url: str, timeout_sec: float) -> dict[str, Any] | None:
    url = f"{base_url.rstrip('/')}/metrics/overview"
    try:
        return _http_json("GET", url, payload=None, timeout_sec=timeout_sec)
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate QA performance via /chat/ask")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Backend base URL")
    parser.add_argument("--dataset", default=None, help="Path to JSON/JSONL eval dataset")
    parser.add_argument("--query", default=None, help="Single query for repeated benchmark")
    parser.add_argument("--repeat", type=int, default=30, help="Repeat count when using --query")
    parser.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    parser.add_argument("--out-dir", default="docs/benchmarks", help="Report output directory")
    parser.add_argument("--concurrency", type=int, default=1, help="Concurrent request workers")
    parser.add_argument("--warmup", type=int, default=0, help="Warmup request count before recording")

    args = parser.parse_args()

    cases = _load_cases(args.dataset, args.query, args.repeat)
    concurrency = max(1, int(args.concurrency))
    warmup = max(0, int(args.warmup))

    if warmup > 0:
        warmup_cases = cases[: min(warmup, len(cases))]
        _run_cases(warmup_cases, args.base_url, args.timeout, min(concurrency, len(warmup_cases) or 1))

    metrics_before = _try_get_metrics_overview(args.base_url, args.timeout)
    results = _run_cases(cases, args.base_url, args.timeout, concurrency)
    metrics_after = _try_get_metrics_overview(args.base_url, args.timeout)
    summary = _build_summary(results)

    run_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    out_dir = _resolve_path(args.out_dir, must_exist=False)

    config = {
        "base_url": args.base_url,
        "dataset": args.dataset,
        "query": args.query,
        "repeat": args.repeat,
        "timeout": args.timeout,
        "concurrency": concurrency,
        "warmup": warmup,
        "out_dir": str(out_dir),
    }
    summary_path, details_path = _save_reports(
        out_dir=out_dir,
        run_tag=run_tag,
        config=config,
        summary=summary,
        results=results,
        metrics_before=metrics_before,
        metrics_after=metrics_after,
    )

    print("=" * 72)
    print("QA Evaluation Completed")
    print("=" * 72)
    print(f"Total requests: {summary['total_requests']}")
    print(f"Success requests: {summary['success_requests']}")
    print(f"Failed requests: {summary['failed_requests']}")
    print(f"Retrieval hit rate: {summary['retrieval_hit_rate'] * 100:.2f}%")
    print(f"Model latency p95: {summary['model_latency_ms']['p95']:.2f} ms")
    print(f"Client latency p95: {summary['client_latency_ms']['p95']:.2f} ms")
    if summary.get("expected_video_match_rate") is not None:
        print(f"Expected video match rate: {summary['expected_video_match_rate'] * 100:.2f}%")
    if summary.get("avg_keyword_coverage") is not None:
        print(f"Avg keyword coverage: {summary['avg_keyword_coverage'] * 100:.2f}%")
    print(f"Summary report: {summary_path}")
    print(f"Details report: {details_path}")
    print("=" * 72)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
