"""
配置验证器

本模块提供配置验证功能，确保应用启动时必要配置项已正确设置。
"""

from __future__ import annotations

import logging

from app.core.config import Settings, get_settings
from app.core.exceptions import MissingConfigError

logger = logging.getLogger(__name__)


class ConfigValidator:
    """
    配置验证器

    验证应用配置的完整性和正确性，确保必要配置项已设置且值有效。

    Example:
        >>> errors = ConfigValidator.validate()
        >>> if errors:
        ...     for error in errors:
        ...         print(error)
    """

    # 必要配置项列表
    REQUIRED_CONFIGS: list[str] = [
        "qwen_api_key",
        "qwen_base_url",
        "qwen_chat_model",
        "embedding_provider",
    ]

    @classmethod
    def validate(cls) -> list[str]:
        """
        验证配置项

        检查所有必要配置项是否已设置且有效。

        Returns:
            错误消息列表，空列表表示验证通过

        Raises:
            MissingConfigError: 当必要配置项缺失时
            InvalidConfigError: 当配置项值无效时

        Example:
            >>> errors = ConfigValidator.validate()
            >>> if not errors:
            ...     print("配置验证通过")
        """
        settings = get_settings()
        errors: list[str] = []

        # 验证必要配置项
        for config_name in cls.REQUIRED_CONFIGS:
            error = cls._validate_required_config(settings, config_name)
            if error:
                errors.append(error)

        # 验证embedding配置组合
        error = cls._validate_embedding_config(settings)
        if error:
            errors.append(error)

        # 验证路径配置
        error = cls._validate_path_config(settings)
        if error:
            errors.append(error)

        if errors:
            logger.warning(f"配置验证失败: {errors}")

        return errors

    @classmethod
    def _validate_required_config(cls, settings: Settings, config_name: str) -> str | None:
        """
        验证单个必要配置项

        Args:
            settings: 配置对象
            config_name: 配置项名称

        Returns:
            错误消息，None表示验证通过
        """
        value = getattr(settings, config_name, None)

        # 检查是否为空
        if value is None or (isinstance(value, str) and not value.strip()):
            return f"缺少必要配置项: {config_name}"

        return None

    @classmethod
    def _validate_embedding_config(cls, settings: Settings) -> str | None:
        """
        验证embedding配置组合

        当使用qwen embedding时，必须配置qwen_embedding_model。

        Args:
            settings: 配置对象

        Returns:
            错误消息，None表示验证通过
        """
        provider = settings.embedding_provider

        if provider == "qwen":
            # 使用qwen embedding时，必须配置embedding模型
            if (
                not settings.qwen_embedding_model
                or settings.qwen_embedding_model.lower() == "local"
            ):
                return (
                    "使用qwen embedding时，必须配置有效的QWEN_EMBEDDING_MODEL "
                    "(例如: text-embedding-v3)"
                )

        return None

    @classmethod
    def _validate_path_config(cls, settings: Settings) -> str | None:
        """
        验证路径配置

        检查关键路径是否可访问。

        Args:
            settings: 配置对象

        Returns:
            错误消息，None表示验证通过
        """
        # 检查storage_path是否可写
        try:
            if not settings.storage_path.exists():
                settings.storage_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return f"无法创建存储路径 {settings.storage_path}: {str(e)}"

        return None

    @classmethod
    def validate_or_raise(cls) -> None:
        """
        验证配置，失败时抛出异常

        Raises:
            MissingConfigError: 当必要配置项缺失时
            InvalidConfigError: 当配置项值无效时

        Example:
            >>> ConfigValidator.validate_or_raise()  # 验证失败会抛出异常
        """
        errors = cls.validate()

        if errors:
            # 将所有错误合并为一个异常
            error_msg = "配置验证失败:\n" + "\n".join(f"  - {err}" for err in errors)
            raise MissingConfigError("配置验证", error_msg)

        logger.info("配置验证通过")
