from __future__ import annotations

"""后台任务 worker 管理器：异步队列消费与失败重试。"""

import asyncio
import logging

from app.core.config import get_settings
from app.services.knowledge_service import knowledge_service

logger = logging.getLogger(__name__)
settings = get_settings()


class SyncWorkerManager:
    def __init__(self) -> None:
        # 任务队列里存放 sync_task_id
        """
        功能：初始化 SyncWorkerManager 的实例状态。
        参数：
        - 无。
        返回值：
        - None：构造函数不返回业务值。
        """
        self.queue: asyncio.Queue[int] = asyncio.Queue()
        self.tasks: list[asyncio.Task[None]] = []
        self.enqueued_ids: set[int] = set()
        self.active_workers: set[int] = set()
        self.running = False

    async def start(self) -> None:
        """
        功能：执行 SyncWorkerManager.start 的核心业务逻辑。
        参数：
        - 无。
        返回值：
        - None：函数处理结果。
        """
        if self.running:
            return
        self.running = True
        recovered_ids = await asyncio.to_thread(knowledge_service.recover_unfinished_task_ids)
        for task_id in recovered_ids:
            await self.enqueue(task_id)
        for idx in range(settings.task_worker_concurrency):
            task = asyncio.create_task(self._worker_loop(idx + 1))
            self.tasks.append(task)
        logger.info(
            "Sync worker started with concurrency=%s recovered=%s",
            settings.task_worker_concurrency,
            len(recovered_ids),
        )

    async def stop(self) -> None:
        """
        功能：执行 SyncWorkerManager.stop 的核心业务逻辑。
        参数：
        - 无。
        返回值：
        - None：函数处理结果。
        """
        self.running = False
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        self.enqueued_ids.clear()
        self.active_workers.clear()

    async def enqueue(self, task_id: int) -> None:
        """
        功能：执行 SyncWorkerManager.enqueue 的核心业务逻辑。
        参数：
        - task_id：输入参数。
        返回值：
        - None：函数处理结果。
        """
        if task_id in self.enqueued_ids:
            return
        self.enqueued_ids.add(task_id)
        await self.queue.put(task_id)

    async def _worker_loop(self, worker_idx: int) -> None:
        """
        功能：执行 SyncWorkerManager._worker_loop 的内部处理逻辑。
        参数：
        - worker_idx：输入参数。
        返回值：
        - None：函数处理结果。
        """
        while self.running:
            task_id = await self.queue.get()
            status = ""
            needs_requeue = False
            self.active_workers.add(worker_idx)
            try:
                logger.info("Worker-%s processing sync task %s", worker_idx, task_id)
                # 任务处理是 CPU/IO 混合逻辑，放到线程池避免阻塞事件循环
                status = await asyncio.to_thread(knowledge_service.process_task, task_id)
                if status == "pending":
                    needs_requeue = True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Worker-%s crashed while processing task %s", worker_idx, task_id)
            finally:
                self.active_workers.discard(worker_idx)
                self.enqueued_ids.discard(task_id)
                self.queue.task_done()
                if needs_requeue and self.running:
                    await asyncio.sleep(1)
                    await self.enqueue(task_id)

    def get_runtime_snapshot(self) -> dict[str, int | bool]:
        """
        Lightweight queue/runtime state for observability endpoints.
        """
        return {
            "queue_depth": self.queue.qsize(),
            "unique_enqueued": len(self.enqueued_ids),
            "workers_running": len(self.active_workers),
            "worker_concurrency": settings.task_worker_concurrency,
            "manager_running": self.running,
        }


worker_manager = SyncWorkerManager()
