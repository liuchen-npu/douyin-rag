from __future__ import annotations

"""Build a real QA eval dataset from local SQLite content."""

import argparse
import json
import random
import re
import sqlite3
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve()
SCRIPT_DIR = SCRIPT_PATH.parent
REPO_ROOT = SCRIPT_DIR.parent.parent


STOPWORDS = {
    "这个",
    "那个",
    "我们",
    "你们",
    "以及",
    "或者",
    "一个",
    "一些",
    "如何",
    "什么",
    "哪些",
    "系统",
    "项目",
    "视频",
    "内容",
    "可以",
    "进行",
    "通过",
    "关于",
}


def _extract_keywords(title: str, transcript_text: str, limit: int = 4) -> list[str]:
    text = f"{title} {transcript_text[:500]}".lower()
    latin = re.findall(r"[a-z][a-z0-9_+\-]{1,20}", text)
    cjk_words = re.findall(r"[\u4e00-\u9fff]{2,6}", text)

    candidates = []
    for token in latin + cjk_words:
        token = token.strip()
        if not token:
            continue
        if token in STOPWORDS:
            continue
        if token.isdigit():
            continue
        candidates.append(token)

    seen: set[str] = set()
    out: list[str] = []
    for token in candidates:
        if token in seen:
            continue
        seen.add(token)
        out.append(token)
        if len(out) >= limit:
            break
    return out


def _read_real_rows(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
              vc.platform_item_id,
              vc.title,
              vc.transcript_text,
              vc.status,
              vc.chunk_count,
              GROUP_CONCAT(DISTINCT fc.platform_collection_id) AS collection_ids
            FROM video_cache vc
            LEFT JOIN favorite_videos fv
              ON fv.platform_item_id = vc.platform_item_id AND fv.is_active = 1
            LEFT JOIN favorite_collections fc
              ON fc.id = fv.collection_id AND fc.is_active = 1
            WHERE vc.status IN ('success', 'skipped')
            GROUP BY vc.platform_item_id, vc.title, vc.transcript_text, vc.status, vc.chunk_count
            """
        ).fetchall()

        result: list[dict] = []
        for row in rows:
            collection_ids = []
            raw_ids = row["collection_ids"]
            if raw_ids:
                collection_ids = [item.strip() for item in str(raw_ids).split(",") if item.strip()]

            result.append(
                {
                    "platform_item_id": str(row["platform_item_id"] or "").strip(),
                    "title": str(row["title"] or "").strip(),
                    "transcript_text": str(row["transcript_text"] or ""),
                    "status": str(row["status"] or "").strip().lower(),
                    "chunk_count": int(row["chunk_count"] or 0),
                    "collection_ids": collection_ids,
                }
            )
        return [item for item in result if item["platform_item_id"] and item["title"]]
    finally:
        conn.close()


def _resolve_path(path_text: str, *, must_exist: bool = True) -> Path:
    raw_path = Path(path_text)
    candidates = [raw_path]

    if not raw_path.is_absolute():
        candidates.extend(
            [
                Path.cwd() / raw_path,
                SCRIPT_DIR / raw_path,
                REPO_ROOT / raw_path,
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


def _build_templates(item: dict) -> list[dict]:
    title = item["title"]
    vid = item["platform_item_id"]
    collection_ids = item["collection_ids"]
    status = item["status"]

    keywords = _extract_keywords(title, item["transcript_text"], limit=4)
    if not keywords:
        keywords = [title[:10]]

    base = {
        "expected_video_ids": [vid],
        "collection_ids": collection_ids or None,
        "expected_keywords": keywords,
        "source": "real_db",
        "must_include_facts": keywords[:2],
        "forbidden_facts": ["与原视频无关的结论"],
    }

    templates = [
        {
            **base,
            "question_type": "fact",
            "difficulty": "easy",
            "query": f"请概括《{title}》的核心内容。",
        },
        {
            **base,
            "question_type": "method",
            "difficulty": "medium",
            "query": f"《{title}》里提到的方法或步骤有哪些？",
        },
        {
            **base,
            "question_type": "summary",
            "difficulty": "medium",
            "query": f"基于《{title}》，给我一份可执行的要点清单。",
        },
    ]

    if status == "skipped":
        templates.append(
            {
                **base,
                "question_type": "troubleshooting",
                "difficulty": "hard",
                "query": f"《{title}》为什么可能被系统跳过处理？",
                "expected_keywords": ["跳过", "无音频", "图文"],
                "must_include_facts": ["可能无音频", "图文内容会被跳过"],
            }
        )
    else:
        templates.append(
            {
                **base,
                "question_type": "fact",
                "difficulty": "hard",
                "query": f"《{title}》与相关主题相比，关键差异是什么？",
            }
        )

    return templates


def build_dataset(rows: list[dict], target_size: int, seed: int) -> list[dict]:
    random.seed(seed)

    pool: list[dict] = []
    for item in rows:
        pool.extend(_build_templates(item))

    random.shuffle(pool)
    if len(pool) < target_size:
        multiplier = (target_size // max(1, len(pool))) + 1
        expanded = pool * multiplier
        random.shuffle(expanded)
        pool = expanded

    selected = pool[:target_size]
    for idx, case in enumerate(selected, start=1):
        case["case_id"] = f"C{idx:04d}"
        case["review_status"] = "pending"
        case["reviewer"] = ""
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(description="Build real QA eval dataset from SQLite")
    parser.add_argument(
        "--db-path",
        default="backend/storage/douyin_rag.db",
        help="Path to SQLite database",
    )
    parser.add_argument(
        "--output",
        default="docs/benchmarks/qa_eval_dataset_real_800.json",
        help="Output dataset path",
    )
    parser.add_argument("--size", type=int, default=800, help="Target sample size (600-1000 suggested)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    args = parser.parse_args()

    if args.size < 1:
        raise ValueError("--size must be positive")

    db_path = _resolve_path(args.db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"DB not found: {db_path}")

    rows = _read_real_rows(db_path)
    if not rows:
        raise RuntimeError("No usable rows found in video_cache")

    dataset = build_dataset(rows=rows, target_size=args.size, seed=args.seed)
    output = _resolve_path(args.output, must_exist=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Built dataset: {output}")
    print(f"Rows from DB: {len(rows)}")
    print(f"Generated cases: {len(dataset)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
