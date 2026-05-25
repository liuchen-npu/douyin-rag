# Douyin-RAG

Douyin-RAG is a full-stack personal knowledge base for Douyin favorites. It connects to a Douyin account through a local browser session, syncs favorite videos, transcribes audio, chunks transcripts, builds a searchable vector/FTS index, and provides evidence-aware chat over the collected content.

This repository is a sanitized GitHub-ready version. It does not include local databases, browser login state, downloaded media, model caches, API keys, or personal documents.

## Features

- Douyin account connection with Playwright browser automation.
- Favorite collection sync and task tracking.
- Audio transcription pipeline powered by Faster Whisper.
- Hybrid retrieval with vector search and SQLite FTS.
- Streaming chat UI with source links back to video segments.
- Follow-up question handling that reuses recent evidence.
- Product-focused dashboard for knowledge base status and ingestion progress.
- FastAPI backend and Vite React frontend.

## Tech Stack

- Backend: FastAPI, SQLAlchemy, SQLite, ChromaDB, Playwright, yt-dlp, Faster Whisper.
- Retrieval: dense embeddings plus SQLite FTS and reciprocal-rank fusion.
- LLM/embedding API: Qwen-compatible OpenAI API endpoint.
- Frontend: React, TypeScript, Vite.
- Packaging: Docker Compose, uv, npm.

## Repository Layout

```text
douyin-rag-pro/
  backend/
    app/              # FastAPI application
    scripts/          # Utility and evaluation scripts
    sql/              # Optional SQL bootstrap files
    tests/            # Backend tests
    .env.example      # Public configuration template
    pyproject.toml
    uv.lock
  frontend/
    src/              # React application
    .env.example      # Public frontend configuration template
    package.json
  docker-compose.yml
  README.md
```

## Privacy Notes

Do not commit these files or folders:

- `backend/.env`
- `frontend/.env`
- `backend/storage/`
- `backend/.venv/`
- `frontend/node_modules/`
- `frontend/dist/`
- logs, coverage reports, local screenshots, or personal documents

The included `.gitignore` already excludes these paths.

## Prerequisites

- Python 3.12
- uv
- Node.js 20+
- npm
- FFmpeg available in `PATH` or configured through `FFMPEG_PATH`
- Chromium/Chrome for Playwright
- A Qwen-compatible API key if using remote LLM or embedding services

## Configuration

Create backend config:

```powershell
Copy-Item backend\.env.example backend\.env
```

Then edit `backend/.env`:

```env
QWEN_API_KEY=your_api_key_here
EMBEDDING_PROVIDER=qwen
PLAYWRIGHT_HEADLESS=false
```

For local embeddings, set:

```env
EMBEDDING_PROVIDER=local
LOCAL_EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
```

Create frontend config only if you need to override the backend URL:

```powershell
Copy-Item frontend\.env.example frontend\.env
```

Default frontend API base:

```env
VITE_API_BASE=http://127.0.0.1:8000
```

## Local Development

Start backend:

```powershell
cd backend
uv sync --extra dev
uv run python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Start frontend in another terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open:

```text
http://localhost:5173
```

If Vite falls back to another port, the backend development CORS regex allows local ports by default.

## Typical Workflow

1. Open the frontend.
2. Click "Connect Douyin Account".
3. Complete login in the opened browser window.
4. Sync favorite collections.
5. Start knowledge ingestion.
6. Ask questions in the chat page.
7. Open source links to inspect the referenced video segment.

## Tests

Backend smoke/integration tests:

```powershell
cd backend
uv run python -m pytest tests/integration/api/test_health.py -q
```

Frontend production build:

```powershell
cd frontend
npm run build
```

## Docker

Create `backend/.env` first, then:

```powershell
docker compose up --build
```

The Docker setup stores runtime data under `backend/storage/`, which is intentionally ignored by Git.

## License

Add your preferred license before publishing.

