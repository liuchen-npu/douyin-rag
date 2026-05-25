# Douyin-RAG

这是一个个人版“抖音收藏夹 RAG 知识库”示例工程的公开、可复现版本。项目通过本地浏览器会话连接抖音账号，手动同步收藏夹，转写音频、切块并写入本地向量库（Chroma），并提供带来源证据的问答体验。

![douyin-rag](https://liuchen-img-1331566382.cos.ap-beijing.myqcloud.com/cover/douyin-rag.png?imageSlim)

## 核心功能

- 本地化媒体处理：仅保留音频并进行 ASR 转写（可选远端 LLM）。
- 入库流水线：音频下载 → ASR 转写 → 文本清洗与切块 → 嵌入写入 Chroma（向量库）。
- 混合检索：向量检索（Chroma）+ SQLite FTS，提高召回与证据可追溯性。
- 流式问答：支持流式返回 LLM 输出并携带来源片段链接。
- 可视化状态：任务队列与入库进度面板，便于监控与重试。

## 技术栈

- 前端：React + Vite + TypeScript
- 后端：FastAPI + SQLAlchemy + SQLite
- 向量库：ChromaDB（本地持久化）
- ASR：faster-whisper（本地优先）
- 嵌入/LLM：Qwen 兼容 API 或本地 embedding（示例：BAAI/bge-small-zh-v1.5）
- 打包与开发：Docker Compose、uv、npm

## 仓库结构

```text
douyin-rag-pro/
  backend/
    app/              # FastAPI 应用与路由
    scripts/          # 辅助脚本（如 rebuild_storage.py）
    sql/              # 可选的 SQL 引导脚本
    tests/            # 后端测试
    .env.example      # 后端配置示例
  frontend/
    src/              # React 前端
    .env.example      # 前端配置示例
  docker-compose.yml
  README.md
```

## 先决条件

- Python 3.12
- Node.js 20+ 与 npm
- ffmpeg（已加入 `PATH` 或通过 `FFMPEG_PATH` 指定）
- Chromium/Chrome（Playwright）
- 可选：Qwen 兼容的 API Key（远端 LLM/Embedding）

## 快速开始（开发模式）

1) 安装后端依赖（示例使用 `uv`）

```powershell
$env:UV_CACHE_DIR="E:\code\douyin_rag\.uv-cache"
uv sync --project backend --python 3.12
```

2) 安装 Playwright 浏览器（可选自定义浏览器存放位置）

```powershell
$env:UV_CACHE_DIR="E:\code\douyin_rag\.uv-cache"
$env:PLAYWRIGHT_BROWSERS_PATH="E:\code\douyin_rag\backend\storage\playwright-browsers"
uv run --project backend playwright install chromium
```

3) 配置 `ffmpeg`（Windows 推荐从 gyan.dev 下载 `ffmpeg-git-essentials.7z` 并把 bin 加入 PATH）

4) 复制并编辑后端环境变量文件

```powershell
Copy-Item backend\.env.example backend\.env
# 编辑 backend/.env，至少设置：QWEN_API_KEY、QWEN_BASE_URL、QWEN_CHAT_MODEL
```

部分重要配置示例：

```env
EMBEDDING_PROVIDER=local
LOCAL_EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
PLAYWRIGHT_HEADLESS=false
# QWEN_API_KEY=your_api_key_here  # 当使用远端服务时需要
```

5) 启动后端（热重载）

```powershell
$env:UV_CACHE_DIR="E:\code\douyin_rag\.uv-cache"
uv run --project backend uvicorn app.main:app --reload --host 0.0.0.0 --port 8000 --app-dir backend
```

6) 启动前端

```bash
cd frontend
npm install
npm run dev
# 打开 http://localhost:5173
```

## 常用命令

- 清库并重建（SQLite + Chroma）：

```powershell
uv run --project backend python backend/scripts/rebuild_storage.py
```

- 运行后端测试：

```powershell
cd backend
uv run python -m pytest tests/integration/api/test_health.py -q
```

## 重要 API 一览

- `POST /auth/douyin/login/start` — 启动扫码登录（Playwright 打开会话）
- `GET /auth/douyin/login/status` — 查询登录状态
- `POST /favorites/sync` — 同步收藏夹（触发抓取）
- `GET /favorites/collections` — 列出收藏夹
- `GET /favorites/collections/{collection_id}/videos` — 列出收藏夹内视频（支持分页）
- `POST /knowledge/sync` — 启动入库任务（将媒体写入向量库）
- `GET /knowledge/sync/{task_id}` — 查询入库任务状态
- `GET /knowledge/stats` — 查看知识库统计
- `POST /chat/ask` — 问答接口
- `POST /chat/ask/stream` — 流式问答

## 设计要点与注意事项

- 抓取优先使用抖音收藏夹 API（收藏夹列表 + 收藏夹视频列表），不依赖全页 DOM 抓取作为主流程。
- 同步与入库均为手动触发，避免自动轮询导致存储膨胀。
- 媒体链路以“仅音频”为主，默认不保留完整视频以节省磁盘。

## Docker（可选）

1. 先创建 `backend/.env`，填写必要的环境变量。
2. 在项目根目录执行：

```powershell
docker compose up --build
```

容器运行时的数据会存放于 `backend/storage/`（该目录已在 .gitignore 中忽略）。


