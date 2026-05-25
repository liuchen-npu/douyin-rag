"""
自定义异常类层次结构

本模块定义了应用中使用的所有自定义异常类，提供统一的异常处理机制。
所有异常类继承自BaseAppException，确保异常信息的一致性和可追溯性。
"""

from __future__ import annotations

from typing import Any


class BaseAppException(Exception):
    """
    应用基础异常类

    所有自定义异常类的基类，提供统一的异常信息结构和序列化方法。

    Attributes:
        message: 异常的主要描述信息
        details: 异常的详细信息，可包含上下文数据

    Example:
        >>> raise BaseAppException("操作失败", {"reason": "网络超时"})
    """

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化异常实例

        Args:
            message: 异常的主要描述信息
            details: 异常的详细信息字典，可选
        """
        self.message = message
        self.details = details or {}
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        """
        将异常信息转换为字典格式

        Returns:
            包含异常类型、消息和详情的字典

        Example:
            >>> exc = BaseAppException("错误", {"key": "value"})
            >>> exc.to_dict()
            {'error': 'BaseAppException', 'message': '错误', 'details': {'key': 'value'}}
        """
        return {
            "error": self.__class__.__name__,
            "message": self.message,
            "details": self.details,
        }


# ============================================================================
# 配置相关异常
# ============================================================================


class ConfigException(BaseAppException):
    """
    配置异常基类

    用于配置相关的错误，如配置缺失、配置格式错误等。
    """

    pass


class MissingConfigError(ConfigException):
    """
    配置缺失错误

    当必要的配置项未设置时抛出。

    Example:
        >>> raise MissingConfigError("QWEN_API_KEY", "使用Qwen服务必须配置API密钥")
    """

    def __init__(self, config_name: str, hint: str = "") -> None:
        """
        初始化配置缺失异常

        Args:
            config_name: 缺失的配置项名称
            hint: 配置提示信息
        """
        message = f"缺少必要配置项: {config_name}"
        if hint:
            message += f"。{hint}"
        super().__init__(message, {"config_name": config_name, "hint": hint})


class InvalidConfigError(ConfigException):
    """
    配置无效错误

    当配置项的值不符合要求时抛出。

    Example:
        >>> raise InvalidConfigError("PORT", "端口号必须在1-65535之间", {"value": 70000})
    """

    def __init__(
        self, config_name: str, reason: str, details: dict[str, Any] | None = None
    ) -> None:
        """
        初始化配置无效异常

        Args:
            config_name: 无效的配置项名称
            reason: 无效的原因说明
            details: 额外的详细信息
        """
        message = f"配置项 {config_name} 无效: {reason}"
        full_details = {"config_name": config_name, "reason": reason}
        if details:
            full_details.update(details)
        super().__init__(message, full_details)


# ============================================================================
# 服务相关异常
# ============================================================================


class ServiceException(BaseAppException):
    """
    服务异常基类

    用于外部服务调用相关的错误，如LLM服务、ASR服务等。
    """

    pass


class LLMServiceError(ServiceException):
    """
    LLM服务错误

    当LLM服务调用失败时抛出。

    Example:
        >>> raise LLMServiceError("Qwen", "API调用超时", {"model": "qwen-plus"})
    """

    def __init__(
        self, service_name: str, reason: str, details: dict[str, Any] | None = None
    ) -> None:
        """
        初始化LLM服务异常

        Args:
            service_name: 服务名称
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"LLM服务 {service_name} 调用失败: {reason}"
        full_details = {"service_name": service_name, "reason": reason}
        if details:
            full_details.update(details)
        super().__init__(message, full_details)


class ASRServiceError(ServiceException):
    """
    ASR服务错误

    当语音识别服务失败时抛出。

    Example:
        >>> raise ASRServiceError("音频转写失败", {"audio_file": "test.mp3"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化ASR服务异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"ASR服务失败: {reason}"
        super().__init__(message, details)


class ChromaServiceError(ServiceException):
    """
    ChromaDB服务错误

    当向量数据库操作失败时抛出。

    Example:
        >>> raise ChromaServiceError("向量检索失败", {"collection": "videos"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化ChromaDB服务异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"ChromaDB服务失败: {reason}"
        super().__init__(message, details)


class MediaServiceError(ServiceException):
    """
    媒体服务错误

    当媒体文件处理失败时抛出。

    Example:
        >>> raise MediaServiceError("音频提取失败", {"video_id": "123"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化媒体服务异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"媒体服务失败: {reason}"
        super().__init__(message, details)


# ============================================================================
# 数据相关异常
# ============================================================================


class DataException(BaseAppException):
    """
    数据异常基类

    用于数据处理相关的错误，如数据不存在、数据格式错误等。
    """

    pass


class VideoNotFoundError(DataException):
    """
    视频不存在错误

    当请求的视频不存在时抛出。

    Example:
        >>> raise VideoNotFoundError("123", "视频已删除或不存在")
    """

    def __init__(self, video_id: str, reason: str = "") -> None:
        """
        初始化视频不存在异常

        Args:
            video_id: 视频ID
            reason: 不存在的原因
        """
        message = f"视频 {video_id} 不存在"
        if reason:
            message += f": {reason}"
        super().__init__(message, {"video_id": video_id, "reason": reason})


class AudioExtractionError(DataException):
    """
    音频提取错误

    当从视频中提取音频失败时抛出。

    Example:
        >>> raise AudioExtractionError("视频无音轨", {"video_id": "123"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化音频提取异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"音频提取失败: {reason}"
        super().__init__(message, details)


class TranscriptionError(DataException):
    """
    转写错误

    当音频转写为文本失败时抛出。

    Example:
        >>> raise TranscriptionError("音频格式不支持", {"audio_file": "test.mp3"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化转写异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"音频转写失败: {reason}"
        super().__init__(message, details)


class TaskNotFoundError(DataException):
    """
    任务不存在错误

    当请求的任务不存在时抛出。

    Example:
        >>> raise TaskNotFoundError(123, "任务已完成或已删除")
    """

    def __init__(self, task_id: int, reason: str = "") -> None:
        """
        初始化任务不存在异常

        Args:
            task_id: 任务ID
            reason: 不存在的原因
        """
        message = f"任务 {task_id} 不存在"
        if reason:
            message += f": {reason}"
        super().__init__(message, {"task_id": task_id, "reason": reason})


# ============================================================================
# 外部API相关异常
# ============================================================================


class ExternalAPIException(BaseAppException):
    """
    外部API异常基类

    用于外部API调用相关的错误。
    """

    pass


class DouyinAuthError(ExternalAPIException):
    """
    抖音认证错误

    当抖音登录态失效或认证失败时抛出。

    Example:
        >>> raise DouyinAuthError("Cookie已过期", {"action": "请重新登录"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化抖音认证异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"抖音认证失败: {reason}"
        super().__init__(message, details)


class NetworkError(ExternalAPIException):
    """
    网络错误

    当网络请求失败时抛出。

    Example:
        >>> raise NetworkError("连接超时", {"url": "https://api.example.com"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化网络异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"网络请求失败: {reason}"
        super().__init__(message, details)


# ============================================================================
# 业务逻辑相关异常
# ============================================================================


class BusinessException(BaseAppException):
    """
    业务异常基类

    用于业务逻辑相关的错误。
    """

    pass


class NonAudioContentError(BusinessException):
    """
    非音频内容错误

    当视频内容不包含音频时抛出。

    Example:
        >>> raise NonAudioContentError("视频为纯图片内容", {"video_id": "123"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化非音频内容异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"非音频内容: {reason}"
        super().__init__(message, details)


class TaskExecutionError(BusinessException):
    """
    任务执行错误

    当任务执行过程中出现错误时抛出。

    Example:
        >>> raise TaskExecutionError("处理超时", {"task_id": 123, "stage": "transcription"})
    """

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """
        初始化任务执行异常

        Args:
            reason: 错误原因
            details: 额外的详细信息
        """
        message = f"任务执行失败: {reason}"
        super().__init__(message, details)
