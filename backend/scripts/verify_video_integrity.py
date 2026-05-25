from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

DB_PATH = BACKEND_ROOT / "storage" / "douyin_rag.db"


@dataclass
class IntegrityResult:
    platform_item_id: str
    title: str
    status: str
    duration_sec: int | None
    chunk_count: int
    transcript_chars: int
    start_sec: float | None
    end_sec: float | None
    coverage_ratio: float | None
    verdict: str
    reasons: list[str]


def _safe_payload(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, str) and payload.strip():
        try:
            value = json.loads(payload)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        except Exception:  # noqa: BLE001
            return []
    return []


def _detect_truncated_tail(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if cleaned.endswith(("-", "--", "...", "…")):
        return True

    lowered = cleaned.lower()
    return bool(re.search(r"(?:\b(?:and|or|but|with|to|of|for|in|on)\s*)$", lowered))


def evaluate_video(
    row: sqlite3.Row,
    min_coverage: float,
    min_transcript_chars: int,
) -> IntegrityResult:
    transcript_text = str(row["transcript_text"] or "")
    payload = _safe_payload(row["chunk_payload"])
    chunk_count = int(row["chunk_count"] or 0)

    starts = [int(item.get("start_ms")) for item in payload if item.get("start_ms") is not None]
    ends = [int(item.get("end_ms")) for item in payload if item.get("end_ms") is not None]

    start_sec = min(starts) / 1000.0 if starts else None
    end_sec = max(ends) / 1000.0 if ends else None

    duration_sec = int(row["duration_sec"]) if row["duration_sec"] is not None else None
    coverage_ratio = None
    if duration_sec and duration_sec > 0 and end_sec is not None:
        coverage_ratio = max(0.0, min(1.2, end_sec / float(duration_sec)))

    reasons: list[str] = []

    if row["status"] != "success":
        reasons.append(f"status={row['status']}")
    if chunk_count <= 0:
        reasons.append("chunk_count=0")
    if not payload:
        reasons.append("chunk_payload_empty")
    if len(transcript_text.strip()) < min_transcript_chars:
        reasons.append(f"transcript_chars<{min_transcript_chars}")
    if coverage_ratio is not None and coverage_ratio < min_coverage:
        reasons.append(f"coverage<{min_coverage:.2f}")
    if _detect_truncated_tail(transcript_text):
        reasons.append("tail_looks_truncated")

    critical = {
        "status=pending",
        "status=processing",
        "status=failed",
        "chunk_count=0",
        "chunk_payload_empty",
    }
    if any(reason in critical for reason in reasons):
        verdict = "FAIL"
    elif reasons:
        verdict = "SUSPECT"
    else:
        verdict = "PASS"

    return IntegrityResult(
        platform_item_id=str(row["platform_item_id"]),
        title=str(row["title"] or ""),
        status=str(row["status"]),
        duration_sec=duration_sec,
        chunk_count=chunk_count,
        transcript_chars=len(transcript_text),
        start_sec=start_sec,
        end_sec=end_sec,
        coverage_ratio=coverage_ratio,
        verdict=verdict,
        reasons=reasons,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate video processing completeness")
    parser.add_argument("--video-id", type=str, help="Only check one video by platform_item_id")
    parser.add_argument("--limit", type=int, default=30, help="How many latest videos to inspect")
    parser.add_argument("--min-coverage", type=float, default=0.70, help="Min transcript coverage ratio")
    parser.add_argument("--min-transcript-chars", type=int, default=30, help="Min transcript chars")
    parser.add_argument("--only-problem", action="store_true", help="Show only SUSPECT/FAIL rows")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        return 1

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        if args.video_id:
            rows = conn.execute(
                """
                select platform_item_id, title, status, duration_sec, chunk_count, transcript_text, chunk_payload
                from video_cache
                where platform_item_id = ?
                order by processed_at desc, id desc
                """,
                (args.video_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                select platform_item_id, title, status, duration_sec, chunk_count, transcript_text, chunk_payload
                from video_cache
                order by processed_at desc, id desc
                limit ?
                """,
                (max(1, args.limit),),
            ).fetchall()
    finally:
        conn.close()

    if not rows:
        print("No matched video_cache rows.")
        return 1

    results = [evaluate_video(row, args.min_coverage, args.min_transcript_chars) for row in rows]
    if args.only_problem:
        results = [item for item in results if item.verdict != "PASS"]

    if args.json:
        print(json.dumps([asdict(item) for item in results], ensure_ascii=False, indent=2))
        return 0

    print(f"checked: {len(results)}")
    print("-" * 120)
    for item in results:
        coverage_label = "n/a" if item.coverage_ratio is None else f"{item.coverage_ratio:.2f}"
        span_label = "n/a"
        if item.start_sec is not None and item.end_sec is not None:
            span_label = f"{item.start_sec:.2f}-{item.end_sec:.2f}s"

        print(f"[{item.verdict}] {item.platform_item_id}")
        print(f"  title={item.title}")
        print(
            "  status={status} duration={duration}s chunks={chunks} transcript_chars={chars} "
            "span={span} coverage={coverage}".format(
                status=item.status,
                duration=item.duration_sec,
                chunks=item.chunk_count,
                chars=item.transcript_chars,
                span=span_label,
                coverage=coverage_label,
            )
        )
        if item.reasons:
            print(f"  reasons={'; '.join(item.reasons)}")
        print("-" * 120)

    pass_count = len([x for x in results if x.verdict == "PASS"])
    suspect_count = len([x for x in results if x.verdict == "SUSPECT"])
    fail_count = len([x for x in results if x.verdict == "FAIL"])
    print(f"summary: PASS={pass_count}, SUSPECT={suspect_count}, FAIL={fail_count}")

    return 0 if fail_count == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
