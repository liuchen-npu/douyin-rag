"""
异常类单元测试

测试自定义异常类的功能。
"""

from __future__ import annotations

import pytest

from app.core.exceptions import (
    BaseAppException,
    InvalidConfigError,
    LLMServiceError,
    MissingConfigError,
)


class TestBaseAppException:
    """测试BaseAppException基类"""

    def test_init_with_message_only(self):
        """测试仅使用消息初始化"""
        exc = BaseAppException("测试错误")
        assert exc.message == "测试错误"
        assert exc.details == {}

    def test_init_with_message_and_details(self):
        """测试使用消息和详情初始化"""
        details = {"key": "value", "number": 123}
        exc = BaseAppException("测试错误", details)
        assert exc.message == "测试错误"
        assert exc.details == details

    def test_to_dict(self):
        """测试转换为字典"""
        exc = BaseAppException("测试错误", {"key": "value"})
        result = exc.to_dict()
        assert result["error"] == "BaseAppException"
        assert result["message"] == "测试错误"
        assert result["details"] == {"key": "value"}


class TestMissingConfigError:
    """测试MissingConfigError异常"""

    def test_init_with_config_name(self):
        """测试使用配置名初始化"""
        exc = MissingConfigError("QWEN_API_KEY")
        assert "QWEN_API_KEY" in exc.message
        assert exc.details["config_name"] == "QWEN_API_KEY"

    def test_init_with_hint(self):
        """测试使用提示信息初始化"""
        exc = MissingConfigError("QWEN_API_KEY", "请在.env文件中配置")
        assert "请在.env文件中配置" in exc.message
        assert exc.details["hint"] == "请在.env文件中配置"


class TestInvalidConfigError:
    """测试InvalidConfigError异常"""

    def test_init(self):
        """测试初始化"""
        exc = InvalidConfigError("PORT", "端口号无效", {"value": 70000})
        assert "PORT" in exc.message
        assert "端口号无效" in exc.message
        assert exc.details["config_name"] == "PORT"
        assert exc.details["reason"] == "端口号无效"
        assert exc.details["value"] == 70000


class TestLLMServiceError:
    """测试LLMServiceError异常"""

    def test_init(self):
        """测试初始化"""
        exc = LLMServiceError("Qwen", "API调用超时", {"model": "qwen-plus"})
        assert "Qwen" in exc.message
        assert "API调用超时" in exc.message
        assert exc.details["service_name"] == "Qwen"
        assert exc.details["model"] == "qwen-plus"
