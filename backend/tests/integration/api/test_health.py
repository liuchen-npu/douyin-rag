"""
健康检查API集成测试

测试健康检查端点的功能。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


class TestHealthEndpoint:
    """测试健康检查端点"""

    def test_health_check_returns_ok(self, client: TestClient):
        """测试健康检查返回OK状态"""
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

    def test_health_check_response_format(self, client: TestClient):
        """测试健康检查响应格式"""
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "status" in data

    def test_dev_cors_allows_vite_fallback_port(self, client: TestClient):
        """测试Vite自动切换端口后仍允许跨域预检"""
        response = client.options(
            "/auth/douyin/login/start",
            headers={
                "Origin": "http://localhost:5174",
                "Access-Control-Request-Method": "POST",
            },
        )

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://localhost:5174"
