from __future__ import annotations

"""启动自检：检查 ffmpeg、Playwright、Chroma 与模型缓存目录。"""

import logging
import shutil
from pathlib import Path

from app.core.config import get_settings
from app.core.validators import ConfigValidator

settings = get_settings()
logger = logging.getLogger(__name__)


def _embedding_provider() -> str:
    """
    Return normalized embedding provider for startup validation.
    """
    provider = (settings.embedding_provider or "").strip().lower()
    return provider or "local"


def run_startup_checks() -> None:
    """
    执行启动检查

    检查系统依赖、配置项和运行环境，确保应用可以正常启动。

    Raises:
        MissingConfigError: 当必要配置项缺失时
    """
    if not settings.startup_validate:
        return

    # 执行配置验证
    ConfigValidator.validate_or_raise()

    issues: list[str] = []

    ffmpeg_ok = False
    if settings.ffmpeg_path.strip() and Path(settings.ffmpeg_path.strip()).exists():
        ffmpeg_ok = True
    if shutil.which("ffmpeg"):
        ffmpeg_ok = True
    if not ffmpeg_ok:
        issues.append(
            "ffmpeg not found in PATH and FFMPEG_PATH is not set. Ingest will fail until ffmpeg is available."
        )

    browser_path = Path(settings.playwright_browsers_path)
    chromium_exists = any(browser_path.glob("chromium-*/chrome-win/chrome.exe"))
    if not chromium_exists and not settings.playwright_browser_channel.strip():
        issues.append(
            "Playwright Chromium runtime not found in project storage. Run: "
            "uv run --project backend playwright install chromium"
        )

    chroma_dir = Path(settings.chroma_persist_directory)
    if not chroma_dir.exists():
        issues.append(f"Chroma persist directory missing: {chroma_dir}")

    cache_dir = Path(settings.local_embedding_cache_dir)
    if not cache_dir.exists():
        issues.append(f"Local embedding cache directory missing: {cache_dir}")

    provider = _embedding_provider()
    if provider not in {"local", "fastembed", "qwen", "remote", "api"}:
        issues.append("EMBEDDING_PROVIDER is unsupported. Use one of: local, fastembed, qwen.")
    elif provider in {"qwen", "remote", "api"}:
        if not settings.qwen_api_key.strip():
            issues.append("QWEN_API_KEY is empty while EMBEDDING_PROVIDER uses Qwen API.")
        if not settings.qwen_base_url.strip():
            issues.append("QWEN_BASE_URL is empty while EMBEDDING_PROVIDER uses Qwen API.")
        model_name = (settings.qwen_embedding_model or "").strip()
        if not model_name or model_name.lower() == "local":
            issues.append(
                "QWEN_EMBEDDING_MODEL is invalid while EMBEDDING_PROVIDER uses Qwen API. "
                "Example: text-embedding-v3"
            )

    if issues:
        for issue in issues:
            logger.warning("Startup check: %s", issue)
    else:
        logger.info("Startup checks passed")
