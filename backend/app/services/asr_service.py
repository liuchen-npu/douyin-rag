from __future__ import annotations

"""ASR 服务：加载 faster-whisper 并把音频转写为分段文本。"""

import logging
from pathlib import Path

from faster_whisper import WhisperModel

from app.core.config import get_settings
from app.services.text_processing import RawSegment

settings = get_settings()
logger = logging.getLogger(__name__)

_model: WhisperModel | None = None


def get_model() -> WhisperModel:
    """
    功能：获取 get_model 对应的数据或对象。
    参数：
    - 无。
    返回值：
    - WhisperModel：函数处理结果。
    """
    global _model
    if _model is None:
        _model = WhisperModel(
            settings.asr_model_size,
            device=settings.asr_device,
            compute_type=settings.asr_compute_type,
        )
    return _model


def transcribe_audio(audio_path: Path) -> tuple[list[RawSegment], str]:
    """
    功能：执行 transcribe_audio 的核心业务逻辑。
    参数：
    - audio_path：输入参数。
    返回值：
    - tuple[list[RawSegment], str]：函数处理结果。
    """

    def _run(
        vad_filter: bool, beam_size: int
    ) -> tuple[list[RawSegment], str, float | None, float | None]:
        model = get_model()
        segments, info = model.transcribe(
            str(audio_path),
            beam_size=beam_size,
            vad_filter=vad_filter,
            condition_on_previous_text=False,
        )

        lang = info.language or "unknown"
        result: list[RawSegment] = []
        for seg in segments:
            text = (seg.text or "").strip()
            if not text:
                continue
            result.append(
                RawSegment(
                    text=text,
                    start_ms=int(seg.start * 1000),
                    end_ms=int(seg.end * 1000),
                    lang=lang,
                )
            )

        duration = float(info.duration) if getattr(info, "duration", None) else None
        duration_after_vad = (
            float(info.duration_after_vad) if getattr(info, "duration_after_vad", None) else None
        )
        return result, lang, duration, duration_after_vad

    first_segments, first_lang, duration, duration_after_vad = _run(vad_filter=True, beam_size=1)
    speech_duration = sum(max(0, seg.end_ms - seg.start_ms) for seg in first_segments) / 1000.0

    need_retry_without_vad = (
        not first_segments
        or (duration is not None and duration >= 20 and speech_duration < 4)
        or (
            duration is not None
            and duration_after_vad is not None
            and duration >= 20
            and duration_after_vad < max(3.0, duration * 0.15)
        )
        or (
            duration is not None
            and duration >= 12
            and len(first_segments) <= 1
            and speech_duration < 5
        )
    )

    if not need_retry_without_vad:
        return first_segments, first_lang

    logger.warning(
        "ASR VAD result looks too short for %s, retrying without VAD (audio=%s, speech=%s, vad_audio=%s)",
        audio_path.name,
        duration,
        round(speech_duration, 2),
        duration_after_vad,
    )
    second_segments, second_lang, _, _ = _run(vad_filter=False, beam_size=3)

    first_chars = sum(len(seg.text) for seg in first_segments)
    second_chars = sum(len(seg.text) for seg in second_segments)
    if second_chars > first_chars:
        return second_segments, second_lang
    return first_segments, first_lang
