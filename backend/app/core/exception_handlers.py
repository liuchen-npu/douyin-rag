"""
全局异常处理器

本模块提供FastAPI全局异常处理器，统一处理应用异常并返回标准化的错误响应。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request, status
from fastapi.responses import JSONResponse

from app.core.exceptions import BaseAppException

logger = logging.getLogger(__name__)


async def app_exception_handler(request: Request, exc: BaseAppException) -> JSONResponse:
    """
    应用异常处理器

    统一处理所有BaseAppException子类异常，返回标准化的JSON错误响应。

    Args:
        request: FastAPI请求对象
        exc: 应用异常实例

    Returns:
        标准化的JSON错误响应

    Example:
        响应格式:
        {
            "error": "LLMServiceError",
            "message": "LLM服务 Qwen 调用失败: API调用超时",
            "details": {
                "service_name": "Qwen",
                "reason": "API调用超时",
                "model": "qwen-plus"
            }
        }
    """
    # 记录错误日志
    logger.error(
        f"应用异常: {exc.__class__.__name__} - {exc.message}",
        extra={
            "exception_type": exc.__class__.__name__,
            "exception_message": exc.message,
            "exception_details": exc.details,
            "request_path": request.url.path,
            "request_method": request.method,
        },
    )

    # 返回标准化错误响应
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=exc.to_dict(),
    )


async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    通用异常处理器

    处理未被捕获的通用异常，避免敏感信息泄露。

    Args:
        request: FastAPI请求对象
        exc: 异常实例

    Returns:
        通用错误响应
    """
    # 记录错误日志（包含完整堆栈信息）
    logger.exception(
        f"未处理的异常: {exc.__class__.__name__} - {str(exc)}",
        extra={
            "exception_type": exc.__class__.__name__,
            "request_path": request.url.path,
            "request_method": request.method,
        },
    )

    # 返回通用错误响应（不暴露内部细节）
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": "InternalServerError",
            "message": "服务器内部错误，请稍后重试",
            "details": {},
        },
    )


def register_exception_handlers(app: Any) -> None:
    """
    注册异常处理器到FastAPI应用

    将自定义异常处理器注册到FastAPI应用实例。

    Args:
        app: FastAPI应用实例

    Example:
        >>> from fastapi import FastAPI
        >>> app = FastAPI()
        >>> register_exception_handlers(app)
    """
    # 注册应用异常处理器
    app.add_exception_handler(BaseAppException, app_exception_handler)

    # 注册通用异常处理器（捕获所有未处理的异常）
    app.add_exception_handler(Exception, generic_exception_handler)

    logger.info("异常处理器已注册")
