"""
配置验证器单元测试

测试ConfigValidator的功能。
"""

from __future__ import annotations

import pytest

from app.core.exceptions import MissingConfigError
from app.core.validators import ConfigValidator


class TestConfigValidator:
    """测试ConfigValidator类"""

    def test_validate_returns_list(self):
        """测试validate方法返回列表"""
        errors = ConfigValidator.validate()
        assert isinstance(errors, list)

    def test_validate_or_raise_with_valid_config(self, monkeypatch, tmp_path):
        """测试有效配置时validate_or_raise不抛出异常"""
        from pathlib import Path

        # Mock配置对象
        class MockSettings:
            qwen_api_key = "test-key"
            qwen_base_url = "https://test.api.com"
            qwen_chat_model = "test-model"
            embedding_provider = "local"
            qwen_embedding_model = "text-embedding-v3"
            storage_path = Path(tmp_path)

        monkeypatch.setattr("app.core.validators.get_settings", lambda: MockSettings())

        # 应该不抛出异常
        try:
            ConfigValidator.validate_or_raise()
        except MissingConfigError:
            pytest.fail("validate_or_raise不应该抛出异常")

    def test_required_configs_defined(self):
        """测试必要配置项列表已定义"""
        assert hasattr(ConfigValidator, "REQUIRED_CONFIGS")
        assert isinstance(ConfigValidator.REQUIRED_CONFIGS, list)
        assert len(ConfigValidator.REQUIRED_CONFIGS) > 0
        assert "qwen_api_key" in ConfigValidator.REQUIRED_CONFIGS
