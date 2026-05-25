"""
Pytest配置和通用fixtures

本模块提供测试所需的通用fixtures，包括测试数据库、测试客户端和Mock对象。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# 设置测试环境变量
os.environ["TESTING"] = "true"
os.environ["QWEN_API_KEY"] = "test-api-key"
os.environ["QWEN_BASE_URL"] = "https://test.api.com"
os.environ["QWEN_CHAT_MODEL"] = "test-model"
os.environ["EMBEDDING_PROVIDER"] = "local"


@pytest.fixture(scope="session")
def test_db_path() -> Generator[Path, None, None]:
    """
    创建临时测试数据库路径

    Yields:
        临时数据库文件路径
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        yield db_path


@pytest.fixture(scope="function")
def test_session(test_db_path: Path) -> Generator[Session, None, None]:
    """
    创建测试数据库会话

    每个测试函数使用独立的数据库会话，测试结束后自动清理。

    Args:
        test_db_path: 测试数据库路径

    Yields:
        SQLAlchemy会话对象
    """
    from app.db.base import Base

    # 创建测试数据库引擎
    engine = create_engine(f"sqlite:///{test_db_path}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    # 创建所有表
    Base.metadata.create_all(bind=engine)

    # 创建会话
    session = TestingSessionLocal()

    try:
        yield session
    finally:
        session.close()
        # 清理所有表
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture(scope="function")
def client(test_session: Session) -> Generator[TestClient, None, None]:
    """
    创建测试客户端

    提供FastAPI测试客户端，用于API测试。

    Args:
        test_session: 测试数据库会话

    Yields:
        FastAPI测试客户端
    """
    from app.main import app
    from app.db.session import get_db

    # 覆盖数据库依赖
    def override_get_db():
        try:
            yield test_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    # 清理依赖覆盖
    app.dependency_overrides.clear()


@pytest.fixture
def sample_video_data() -> dict:
    """
    提供示例视频数据

    Returns:
        示例视频数据字典
    """
    return {
        "video_id": "test_video_123",
        "title": "测试视频标题",
        "description": "这是一个测试视频的描述",
        "author": "测试作者",
        "duration": 120,
        "collection_id": "test_collection_1",
        "collection_name": "测试收藏夹",
    }


@pytest.fixture
def sample_chunk_data() -> dict:
    """
    提供示例文本块数据

    Returns:
        示例文本块数据字典
    """
    return {
        "chunk_id": "test_chunk_123",
        "video_id": "test_video_123",
        "text": "这是测试文本内容，用于验证检索功能。",
        "start_time": 0.0,
        "end_time": 30.0,
        "metadata": {
            "title": "测试视频标题",
            "author": "测试作者",
        },
    }


@pytest.fixture
def sample_chat_message() -> dict:
    """
    提供示例聊天消息数据

    Returns:
        示例聊天消息数据字典
    """
    return {
        "session_id": "test_session_123",
        "role": "user",
        "content": "这是一个测试问题",
    }
