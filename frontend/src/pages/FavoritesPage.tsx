import { useEffect, useMemo, useState } from "react";

import {
  cleanupInvalidFavorites,
  createKnowledgeSync,
  deleteKnowledgeTasks,
  getCollections,
  getCollectionVideos,
  getLoginStatus,
  getKnowledgeStats,
  getKnowledgeTask,
  getKnowledgeTasks,
  retryFailedKnowledgeTask,
  startLogin,
  syncFavorites,
  type LoginStatus,
  type FavoriteCollection,
  type FavoriteVideo,
  type KnowledgeStats,
  type SyncTask,
} from "../api";

const VIDEO_STATUS_LABELS: Record<string, string> = {
  pending: "等待处理",
  processing: "处理中",
  running: "处理中",
  retry_scheduled: "等待重试",
  success: "已入库",
  skipped: "已跳过",
  failed: "失败",
};

const TASK_STATUS_LABELS: Record<string, string> = {
  pending: "等待处理",
  processing: "处理中",
  running: "处理中",
  retry_scheduled: "等待重试",
  success: "已完成",
  skipped: "已跳过",
  failed: "执行失败",
};

const ACTIVE_TASK_STATUSES = new Set(["pending", "processing", "running", "retry_scheduled"]);
const TASK_FETCH_LIMIT = 500;
const TASK_PAGE_SIZE = 8;
const TASK_ERROR_MAX_CHARS = 180;
const NON_AUDIO_TASK_HINT = "该条内容不满足音频转写格式（图文/纯图片），系统已自动跳过。";
const STALE_COOKIE_HINT = "抖音登录态已过期，请在右上角先断开并重新连接账号，再重试任务。";
const NETWORK_RETRY_HINT = "网络或服务暂时不可用，请稍后重试。";
const LEGACY_TASK_SUMMARY_RE = /Processed\s+(\d+)\s+videos,\s*reused\s+(\d+),\s*skipped\s+(\d+)/i;
const VIDEO_STATUS_FILTERS = ["all", "success", "skipped", "failed", "pending"] as const;
const ANSI_ESCAPE_RE = /\u001b\[[0-9;]*m/g;
const RETRY_PAYLOAD_PREFIX = "__retry_ids__:";
const LOGIN_POLL_INTERVAL_MS = 2000;
const LOGIN_POLL_MAX_ROUNDS = 15;
type VideoStatusFilter = (typeof VIDEO_STATUS_FILTERS)[number];

type Props = {
  activeCollectionId: string;
  onActiveCollectionChange: (collectionId: string) => void;
  onGlobalWarningChange?: (warning: string) => void;
};

function mergeTasksById(current: SyncTask[], incoming: SyncTask[]): SyncTask[] {
  const byId = new Map<number, SyncTask>();
  for (const task of current) {
    byId.set(task.id, task);
  }
  for (const task of incoming) {
    byId.set(task.id, task);
  }
  return Array.from(byId.values()).sort((left, right) => right.id - left.id);
}

function summarizeVideoError(errorMsg: string): string {
  return errorMsg.replace(/\s+/g, " ").trim().slice(0, 180);
}

function sanitizeErrorText(errorMsg: string): string {
  return errorMsg
    .replace(ANSI_ESCAPE_RE, "")
    .replace(/\[\d{1,2}(;\d{1,2})*m/gi, "")
    .replace(/\u0000/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function summarizeTaskError(errorMsg: string): string {
  const normalized = sanitizeErrorText(errorMsg)
    .replace(/^downloaderror:\s*/i, "")
    .replace(/\[(douyin|downloaderror)\]\s*/gi, "")
    .trim();
  if (normalized.length <= TASK_ERROR_MAX_CHARS) {
    return normalized;
  }
  return `${normalized.slice(0, TASK_ERROR_MAX_CHARS)}...`;
}

function isNonAudioTaskError(errorMsg: string): boolean {
  const text = errorMsg.toLowerCase();
  return (
    text.includes("no chunks generated from transcript") ||
    text.includes("no audio stream") ||
    text.includes("does not contain any stream") ||
    text.includes("matches no streams") ||
    text.includes("background image") ||
    text.includes("image post") ||
    text.includes("图文") ||
    text.includes("背景图")
  );
}

function stripLegacyVideoIdPrefix(errorMsg: string): string {
  return errorMsg.replace(/^\d{10,}:\s*/, "").trim();
}

function isStaleCookieError(errorMsg: string): boolean {
  const text = sanitizeErrorText(errorMsg).toLowerCase();
  return (
    text.includes("douyin cookies are stale") ||
    text.includes("fresh cookies are needed") ||
    text.includes("fresh cookies (not necessarily logged in) are needed") ||
    text.includes("yt-dlp retry failed after cookie refresh failure") ||
    text.includes("cookie refresh failure") ||
    /fresh cookies.*are needed/.test(text) ||
    text.includes("re-login from /auth/douyin/login/start") ||
    text.includes("cookies are stale even after refresh")
  );
}

function isTransientNetworkError(errorMsg: string): boolean {
  const text = sanitizeErrorText(errorMsg).toLowerCase();
  return (
    text.includes("timeout") ||
    text.includes("timed out") ||
    text.includes("connection") ||
    text.includes("network") ||
    text.includes("econn")
  );
}

function extractCoreTaskError(errorMsg: string): string {
  const normalized = sanitizeErrorText(stripLegacyVideoIdPrefix(errorMsg));
  const colonIndex = normalized.indexOf(":");
  if (colonIndex <= 0) {
    return normalized;
  }

  const prefix = normalized.slice(0, colonIndex).trim();
  const suffix = normalized.slice(colonIndex + 1).trim();
  if (!suffix) {
    return normalized;
  }

  const lowerSuffix = suffix.toLowerCase();
  const looksLikeTechnicalSuffix =
    lowerSuffix.includes("douyin cookies are stale") ||
    lowerSuffix.includes("fresh cookies") ||
    lowerSuffix.includes("timeout") ||
    lowerSuffix.includes("network") ||
    lowerSuffix.includes("no chunks generated") ||
    lowerSuffix.includes("no audio") ||
    lowerSuffix.includes("failed") ||
    lowerSuffix.includes("detail=");

  if (prefix.length > 18 && looksLikeTechnicalSuffix) {
    return suffix;
  }

  return normalized;
}

function parseTaskErrors(errorMsg: string): Array<{ raw: string; short: string; friendly: boolean }> {
  const trimmed = (errorMsg || "").trim();
  if (!trimmed || trimmed.startsWith(RETRY_PAYLOAD_PREFIX)) {
    return [];
  }

  const parsed = errorMsg
    .split("\n")
    .map((item) => item.trim())
    .filter(Boolean)
    .map((item) => {
      const cleaned = extractCoreTaskError(item);
      if (isNonAudioTaskError(cleaned)) {
        return { raw: cleaned, short: NON_AUDIO_TASK_HINT, friendly: true };
      }
      if (isStaleCookieError(cleaned)) {
        return { raw: cleaned, short: STALE_COOKIE_HINT, friendly: true };
      }
      if (isTransientNetworkError(cleaned)) {
        return { raw: cleaned, short: NETWORK_RETRY_HINT, friendly: true };
      }
      return { raw: cleaned, short: summarizeTaskError(cleaned), friendly: false };
    });

  const deduped = new Map<string, { raw: string; short: string; friendly: boolean }>();
  for (const item of parsed) {
    if (!deduped.has(item.short)) {
      deduped.set(item.short, item);
    }
  }

  return Array.from(deduped.values()).slice(0, 4);
}

function getTaskProgress(task: SyncTask): number {
  if (task.progress_total <= 0) {
    const status = getTaskDisplayStatus(task);
    return status === "success" || status === "skipped" ? 100 : 0;
  }
  return Math.max(0, Math.min(100, Math.round((task.progress_done / task.progress_total) * 100)));
}

function getTaskDisplayStatus(task: SyncTask): string {
  const status = (task.status || "").trim().toLowerCase();
  if (status !== "success") {
    return status;
  }

  const raw = task.message || "";
  const looksLikeAllSkipped = /入库\s*0/.test(raw) && /跳过\s*[1-9]\d*/.test(raw) && !/失败\s*[1-9]\d*/.test(raw);
  if (looksLikeAllSkipped) {
    return "skipped";
  }

  const legacyAllSkipped =
    /Processed\s+0\s+videos/i.test(raw) &&
    /skipped\s+[1-9]\d*/i.test(raw) &&
    !/failed\s+[1-9]\d*/i.test(raw);
  if (legacyAllSkipped) {
    return "skipped";
  }

  return status;
}

function formatTaskStatus(task: SyncTask): string {
  const status = getTaskDisplayStatus(task);
  return TASK_STATUS_LABELS[status] ?? status;
}

function formatTaskStep(task: SyncTask): string {
  const status = getTaskDisplayStatus(task);
  if (status === "success" || status === "skipped") {
    return "已完成";
  }
  if (status === "failed") {
    return "执行结束";
  }

  const step = (task.step || "").trim().toLowerCase();
  const labels: Record<string, string> = {
    queued: "队列中",
    loading: "加载中",
    processing: "处理中",
    retry_scheduled: "等待重试",
    recovered_after_restart: "重启恢复",
    missing_collection: "收藏夹缺失",
    done: "已完成",
  };
  return labels[step] ?? (step || "处理中");
}

function formatTaskName(task: SyncTask): string {
  const name = task.task_name?.trim();
  if (name) {
    return name.replace(/^知识入库\s*[·\-]\s*/u, "").trim() || `任务 #${task.id}`;
  }
  return `任务 #${task.id}`;
}

function formatTaskMessage(task: SyncTask): string {
  const raw = task.message?.trim();
  if (!raw) {
    return "";
  }

  const legacyMatch = raw.match(LEGACY_TASK_SUMMARY_RE);
  if (legacyMatch) {
    const okCount = Number.parseInt(legacyMatch[1], 10) || 0;
    const reusedCount = Number.parseInt(legacyMatch[2], 10) || 0;
    const skippedCount = Number.parseInt(legacyMatch[3], 10) || 0;
    const skipSuffix = skippedCount > 0 ? `（其中 ${skippedCount} 条内容不满足音频转写格式，如图文/纯图片）` : "";
    return `处理完成：入库 ${okCount}，复用 ${reusedCount}，跳过 ${skippedCount}${skipSuffix}`;
  }

  return raw.replace(/No chunks generated from transcript/gi, NON_AUDIO_TASK_HINT);
}

function resolveVideoDisplay(video: FavoriteVideo): { status: string; errorMsg: string; friendly: boolean } {
  const rawStatus = (video.status || "pending").trim().toLowerCase();
  const rawError = (video.error_msg || "").trim();
  const normalizedError = extractCoreTaskError(rawError);

  if ((rawStatus === "failed" || rawStatus === "error") && isNonAudioTaskError(rawError)) {
    return {
      status: "skipped",
      errorMsg: NON_AUDIO_TASK_HINT,
      friendly: true,
    };
  }

  if ((rawStatus === "failed" || rawStatus === "error") && isStaleCookieError(rawError)) {
    return {
      status: "failed",
      errorMsg: STALE_COOKIE_HINT,
      friendly: true,
    };
  }

  if ((rawStatus === "failed" || rawStatus === "error") && isTransientNetworkError(rawError)) {
    return {
      status: "failed",
      errorMsg: NETWORK_RETRY_HINT,
      friendly: true,
    };
  }

  if (rawStatus === "skipped") {
    if (!rawError || isNonAudioTaskError(rawError)) {
      return {
        status: "skipped",
        errorMsg: NON_AUDIO_TASK_HINT,
        friendly: true,
      };
    }
    return {
      status: "skipped",
      errorMsg: rawError,
      friendly: true,
    };
  }

  return {
    status: rawStatus,
    errorMsg: normalizedError,
    friendly: false,
  };
}

function formatTaskCollection(task: SyncTask): string {
  const title = task.collection_title?.trim();
  if (title) {
    return title;
  }
  const id = task.collection_id?.trim();
  if (id) {
    return id;
  }
  return "未知收藏夹";
}

function formatDateTime(value: string | null): string {
  if (!value) {
    return "";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return date.toLocaleString();
}

function formatPercent(value: number): string {
  const clamped = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
  return `${Math.round(clamped * 100)}%`;
}

function formatTaskSuccessRate(stats: KnowledgeStats): string {
  const finished = Number(stats.task_success || 0) + Number(stats.task_failed || 0);
  if (finished <= 0) {
    return "—";
  }
  return formatPercent(stats.task_success_rate);
}

function formatTaskSuccessMeta(stats: KnowledgeStats): string {
  const finished = Number(stats.task_success || 0) + Number(stats.task_failed || 0);
  if (finished <= 0) {
    return `暂无已完成任务，当前运行中 ${stats.task_active}`;
  }
  return `成功 ${stats.task_success} / 失败 ${stats.task_failed} / 运行中 ${stats.task_active}`;
}

function resolveGlobalWarning(tasks: SyncTask[], videos: FavoriteVideo[], pageError: string): string {
  if (isStaleCookieError(pageError || "")) {
    return STALE_COOKIE_HINT;
  }

  for (const task of tasks) {
    if ((task.status || "").trim().toLowerCase() !== "failed") {
      continue;
    }
    if (isStaleCookieError(task.error_msg || "")) {
      return `检测到登录态过期，影响任务“${formatTaskName(task)}”。请先断开并重新连接账号后重试。`;
    }
  }

  const staleCookieVideos = videos.filter((video) => isStaleCookieError(video.error_msg || ""));
  if (staleCookieVideos.length > 0) {
    return `检测到 ${staleCookieVideos.length} 条内容受登录态过期影响，请先断开并重新连接账号后再重试。`;
  }

  return "";
}

export default function FavoritesPage({ activeCollectionId, onActiveCollectionChange, onGlobalWarningChange }: Props) {
  const [collections, setCollections] = useState<FavoriteCollection[]>([]);
  const [videos, setVideos] = useState<FavoriteVideo[]>([]);
  const [page, setPage] = useState(1);
  const [size] = useState(12);
  const [total, setTotal] = useState(0);
  const [tasks, setTasks] = useState<SyncTask[]>([]);
  const [taskPage, setTaskPage] = useState(1);
  const [selectedTaskIds, setSelectedTaskIds] = useState<number[]>([]);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [cleaningInvalid, setCleaningInvalid] = useState(false);
  const [deletingTasks, setDeletingTasks] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [error, setError] = useState("");
  const [stats, setStats] = useState<KnowledgeStats | null>(null);
  const [statsError, setStatsError] = useState("");
  const [videoStatusFilter, setVideoStatusFilter] = useState<VideoStatusFilter>("all");
  const [videoKeyword, setVideoKeyword] = useState("");
  const [debouncedVideoKeyword, setDebouncedVideoKeyword] = useState("");
  const [retryingTaskId, setRetryingTaskId] = useState<number | null>(null);
  const [reconnectingLogin, setReconnectingLogin] = useState(false);
  const [lastSyncSummary, setLastSyncSummary] = useState("");

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedVideoKeyword(videoKeyword);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [videoKeyword]);

  const loadCollections = async () => {
    const res = await getCollections();
    setCollections(res.items);
    if (!res.items.find((item) => item.collection_id === activeCollectionId) && res.items.length > 0) {
      onActiveCollectionChange(res.items[0].collection_id);
    }
  };

  const loadVideos = async (
    collectionId = activeCollectionId,
    currentPage = page,
    statusFilter = videoStatusFilter,
    keywordFilter = debouncedVideoKeyword,
  ) => {
    const res = await getCollectionVideos(collectionId, currentPage, size, {
      status: statusFilter,
      keyword: keywordFilter,
    });
    setVideos(res.items);
    setTotal(res.total);
  };

  const loadTasks = async () => {
    const res = await getKnowledgeTasks(TASK_FETCH_LIMIT);
    setTasks(res.tasks);
  };

  const loadStats = async () => {
    const res = await getKnowledgeStats();
    setStats(res);
    setStatsError("");
  };

  useEffect(() => {
    const maxPage = Math.max(1, Math.ceil(tasks.length / TASK_PAGE_SIZE));
    setTaskPage((prev) => Math.min(prev, maxPage));
  }, [tasks]);

  useEffect(() => {
    const maxPage = Math.max(1, Math.ceil(total / size));
    if (page > maxPage) {
      setPage(maxPage);
    }
  }, [total, size, page]);

  useEffect(() => {
    const idSet = new Set(tasks.map((task) => task.id));
    setSelectedTaskIds((prev) => prev.filter((id) => idSet.has(id)));
  }, [tasks]);

  useEffect(() => {
    if (!onGlobalWarningChange) {
      return;
    }
    onGlobalWarningChange(resolveGlobalWarning(tasks, videos, error));
  }, [tasks, videos, error, onGlobalWarningChange]);

  useEffect(() => {
    if (!onGlobalWarningChange) {
      return;
    }
    return () => onGlobalWarningChange("");
  }, [onGlobalWarningChange]);

  const refreshLocal = async () => {
    setError("");
    setLoading(true);
    try {
      await Promise.all([loadCollections(), loadVideos(), loadTasks(), loadStats()]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshLocal();
  }, []);

  useEffect(() => {
    void (async () => {
      setError("");
      setLoading(true);
      try {
        await loadVideos(activeCollectionId, page, videoStatusFilter, debouncedVideoKeyword);
      } catch (err) {
        setError((err as Error).message);
      } finally {
        setLoading(false);
      }
    })();
  }, [activeCollectionId, page, videoStatusFilter, debouncedVideoKeyword]);

  useEffect(() => {
    const activeTasks = tasks.filter((task) => ACTIVE_TASK_STATUSES.has(task.status));
    if (activeTasks.length === 0) {
      return;
    }

    const timer = window.setInterval(async () => {
      if (document.visibilityState !== "visible") {
        return;
      }

      const updates = await Promise.all(
        activeTasks.map(async (task) => {
          const next = await getKnowledgeTask(task.id).catch(() => task);
          return [task.id, next] as const;
        }),
      );
      const byId = new Map<number, SyncTask>(updates);
      setTasks((prev) => prev.map((task) => byId.get(task.id) ?? task));
      await loadVideos().catch(() => null);
      await loadStats().catch((err) => setStatsError((err as Error).message));
    }, 5000);

    return () => window.clearInterval(timer);
  }, [tasks, activeCollectionId, page, videoStatusFilter, debouncedVideoKeyword]);

  const onSync = async () => {
    setError("");
    setSyncing(true);
    try {
      const result = await syncFavorites();
      setLastSyncSummary(
        `已同步：收藏夹 ${result.collections_total}，视频 ${result.videos_total}，新增 ${result.added_videos}，移除 ${result.removed_videos}`,
      );
      setPage(1);
      await refreshLocal();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSyncing(false);
    }
  };

  const onIngestCollection = async () => {
    setError("");
    setIngesting(true);
    try {
      const payload = activeCollectionId === "all" ? [] : [activeCollectionId];
      const data = await createKnowledgeSync(payload);
      setTasks((prev) => mergeTasksById(prev, data.tasks));
      setTaskPage(1);
      await loadTasks().catch(() => null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setIngesting(false);
    }
  };

  const onCleanupInvalidVideos = async () => {
    const confirmed = window.confirm("将清理当前收藏范围内已判定为失效（删除/隐藏/私密）的视频，是否继续？");
    if (!confirmed) {
      return;
    }

    setError("");
    setCleaningInvalid(true);
    try {
      const targetCollectionId = activeCollectionId === "all" ? "all" : activeCollectionId;
      const result = await cleanupInvalidFavorites(targetCollectionId);
      setLastSyncSummary(
        `已清理失效视频关系 ${result.removed_relations} 条，移除缓存 ${result.removed_orphan_videos} 条`,
      );
      setPage(1);
      await refreshLocal();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCleaningInvalid(false);
    }
  };

  const toggleTaskSelected = (taskId: number) => {
    setSelectedTaskIds((prev) => {
      if (prev.includes(taskId)) {
        return prev.filter((id) => id !== taskId);
      }
      return [...prev, taskId];
    });
  };

  const selectAllVisibleTasks = (checked: boolean, ids: number[]) => {
    setSelectedTaskIds((prev) => {
      const set = new Set(prev);
      for (const id of ids) {
        if (checked) {
          set.add(id);
        } else {
          set.delete(id);
        }
      }
      return Array.from(set);
    });
  };

  const selectAllTasks = () => {
    setSelectedTaskIds(tasks.map((task) => task.id));
  };

  const clearTaskSelection = () => {
    setSelectedTaskIds([]);
  };

  const onDeleteSelectedTasks = async () => {
    if (selectedTaskIds.length === 0) {
      setError("请先勾选要删除的任务。");
      return;
    }
    const confirmed = window.confirm(`确认删除已选中的 ${selectedTaskIds.length} 条任务吗？`);
    if (!confirmed) {
      return;
    }

    setError("");
    setDeletingTasks(true);
    try {
      const result = await deleteKnowledgeTasks({ task_ids: selectedTaskIds });
      setLastSyncSummary(
        `任务删除完成：请求 ${result.requested}，已删除 ${result.deleted}，执行中跳过 ${result.skipped_active}`,
      );
      clearTaskSelection();
      await loadTasks();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setDeletingTasks(false);
    }
  };

  const onDeleteAllTasks = async () => {
    const confirmed = window.confirm("确认删除全部任务记录吗？执行中的任务会自动跳过，等待队列可直接删除。");
    if (!confirmed) {
      return;
    }

    setError("");
    setDeletingTasks(true);
    try {
      const result = await deleteKnowledgeTasks({ delete_all: true });
      setLastSyncSummary(
        `任务删除完成：请求 ${result.requested}，已删除 ${result.deleted}，执行中跳过 ${result.skipped_active}`,
      );
      clearTaskSelection();
      await loadTasks();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setDeletingTasks(false);
    }
  };

  const onRetryFailedTask = async (task: SyncTask) => {
    setError("");
    setRetryingTaskId(task.id);
    try {
      const result = await retryFailedKnowledgeTask(task.id);
      setTasks((prev) => mergeTasksById(prev, result.tasks));
      const createdTask = result.tasks[0];
      if (createdTask?.message) {
        setLastSyncSummary(`已创建重试任务：${createdTask.message}`);
      } else {
        setLastSyncSummary(`已创建重试任务，来源任务 #${task.id}`);
      }
      setTaskPage(1);
      await Promise.all([
        loadTasks().catch(() => null),
        loadStats().catch((err) => setStatsError((err as Error).message)),
        loadVideos().catch(() => null),
      ]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setRetryingTaskId(null);
    }
  };

  const pageCount = Math.max(1, Math.ceil(total / size));
  const taskPageCount = Math.max(1, Math.ceil(tasks.length / TASK_PAGE_SIZE));
  const visibleTasks = tasks.slice((taskPage - 1) * TASK_PAGE_SIZE, taskPage * TASK_PAGE_SIZE);
  const visibleTaskIds = visibleTasks.map((task) => task.id);
  const allVisibleSelected = visibleTaskIds.length > 0 && visibleTaskIds.every((id) => selectedTaskIds.includes(id));
  const allTasksSelected = tasks.length > 0 && tasks.every((task) => selectedTaskIds.includes(task.id));
  const currentCollection = useMemo(
    () => collections.find((item) => item.collection_id === activeCollectionId),
    [collections, activeCollectionId],
  );
  const shouldShowOverlapTags = activeCollectionId === "all";
  const staleCookieVideoCount = useMemo(
    () => videos.filter((video) => isStaleCookieError(video.error_msg || "")).length,
    [videos],
  );
  const networkIssueVideoCount = useMemo(
    () => videos.filter((video) => isTransientNetworkError(video.error_msg || "")).length,
    [videos],
  );
  const onFocusFailedVideos = () => {
    setPage(1);
    setVideoStatusFilter("failed");
  };

  const waitForLoginCompletion = async (): Promise<LoginStatus["status"] | "timeout"> => {
    for (let round = 0; round < LOGIN_POLL_MAX_ROUNDS; round += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, LOGIN_POLL_INTERVAL_MS));
      const status = await getLoginStatus();
      if (status.status === "logged_in" || status.status === "failed") {
        return status.status;
      }
    }
    return "timeout";
  };

  const onQuickReconnectLogin = async () => {
    setError("");
    setReconnectingLogin(true);
    try {
      const result = await startLogin();
      if (result.message) {
        setLastSyncSummary(result.message);
      }

      const loginResult = await waitForLoginCompletion();
      if (loginResult === "logged_in") {
        setLastSyncSummary("账号已重新连接，正在刷新失败状态...");
        await refreshLocal();
        setLastSyncSummary("账号已重新连接。你可以继续重试失败内容。");
        return;
      }

      if (loginResult === "failed") {
        setError("登录流程未完成，请重试“一键重连账号”或使用顶部连接按钮。");
        return;
      }

      setLastSyncSummary("已拉起重连流程，请在弹出的登录窗口完成操作后点击“我已重连，刷新状态”。");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setReconnectingLogin(false);
    }
  };

  return (
    <section className="workspace-card favorites-card">
      <div className="card-head">
        <div>
          <h2>内容采集中心</h2>
          <p>
            当前范围：{currentCollection?.title ?? "全部收藏"} · {total} 条内容
          </p>
        </div>
        <div className="card-actions favorites-card-actions">
          <button className="ghost" onClick={() => void onSync()} disabled={syncing}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-rotate-right" aria-hidden="true" />
              {syncing ? "同步中..." : "同步收藏"}
            </span>
          </button>
          <button className="ghost" onClick={() => void onCleanupInvalidVideos()} disabled={cleaningInvalid || loading}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
              {cleaningInvalid ? "清理中..." : "失效清理"}
            </span>
          </button>
          <button className="primary" onClick={() => void onIngestCollection()} disabled={ingesting || loading}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-gear" aria-hidden="true" />
              {ingesting ? "处理中..." : "启动内容处理"}
            </span>
          </button>
        </div>
      </div>

      {collections.length > 0 ? (
        <div className="collection-list">
          {collections.map((collection) => (
            <button
              key={collection.collection_id}
              className={collection.collection_id === activeCollectionId ? "collection-chip active" : "collection-chip"}
              onClick={() => {
                setPage(1);
                onActiveCollectionChange(collection.collection_id);
              }}
            >
              {collection.title} ({collection.item_count})
            </button>
          ))}
        </div>
      ) : null}

      {lastSyncSummary ? <p className="muted">{lastSyncSummary}</p> : null}
      {error ? <p className="error">{error}</p> : null}
      {statsError ? <p className="error">统计数据加载失败：{statsError}</p> : null}

      {staleCookieVideoCount > 0 ? (
        <div className="ux-fix-banner" role="status" aria-live="polite">
          <div>
            <strong>检测到登录态过期</strong>
            <p>当前页有 {staleCookieVideoCount} 条内容因登录态失效而失败。可直接点击“一键重连账号”，完成后刷新或重试失败任务。</p>
          </div>
          <div className="ux-fix-actions">
            <button className="primary" type="button" onClick={() => void onQuickReconnectLogin()} disabled={reconnectingLogin || loading}>
              {reconnectingLogin ? "正在拉起重连..." : "一键重连账号"}
            </button>
            <button className="ghost" type="button" onClick={onFocusFailedVideos}>
              仅看失败内容
            </button>
            <button className="ghost" type="button" onClick={() => void refreshLocal()} disabled={loading}>
              {loading ? "刷新中..." : "我已重连，刷新状态"}
            </button>
          </div>
        </div>
      ) : null}

      {staleCookieVideoCount === 0 && networkIssueVideoCount > 0 ? (
        <div className="ux-fix-banner ux-fix-banner-soft" role="status" aria-live="polite">
          <div>
            <strong>检测到网络波动</strong>
            <p>当前页有 {networkIssueVideoCount} 条内容受网络波动影响，建议稍后重试失败任务。</p>
          </div>
          <div className="ux-fix-actions">
            <button className="ghost" type="button" onClick={onFocusFailedVideos}>
              查看失败内容
            </button>
          </div>
        </div>
      ) : null}

      {stats ? (
        <div className="knowledge-metrics-grid">
          <article className="knowledge-metric-card">
            <span>采集收藏夹</span>
            <strong>{stats.total_collections}</strong>
            <small>当前可用收藏分组</small>
          </article>
          <article className="knowledge-metric-card">
            <span>可处理视频</span>
            <strong>{stats.total_videos}</strong>
            <small>去重后内容规模</small>
          </article>
          <article className="knowledge-metric-card">
            <span>处理覆盖率</span>
            <strong>{formatPercent(stats.process_coverage_rate)}</strong>
            <small>已完成处理 {stats.processed_videos} 条</small>
          </article>
          <article className="knowledge-metric-card">
            <span>可预期跳过</span>
            <strong>{stats.skipped_videos}</strong>
            <small>图文/纯图片等无音频内容</small>
          </article>
          <article className="knowledge-metric-card">
            <span>切片总量</span>
            <strong>{stats.total_chunks}</strong>
            <small>用于检索问答的语义片段</small>
          </article>
          <article className="knowledge-metric-card">
            <span>任务成功率</span>
            <strong>{formatTaskSuccessRate(stats)}</strong>
            <small>{formatTaskSuccessMeta(stats)}</small>
          </article>
        </div>
      ) : null}

      <div className="favorite-toolbar">
        <input
          className="favorite-search-input"
          type="search"
          placeholder="按标题或作者筛选（按筛选结果分页）"
          value={videoKeyword}
          onChange={(event) => {
            setPage(1);
            setVideoKeyword(event.target.value);
          }}
        />
        <div className="favorite-status-filter" role="tablist" aria-label="视频状态筛选">
          {VIDEO_STATUS_FILTERS.map((status) => {
            const label =
              status === "all"
                ? "全部"
                : VIDEO_STATUS_LABELS[status] ?? status;
            const active = videoStatusFilter === status;
            return (
              <button
                key={status}
                type="button"
                className={active ? "collection-chip active" : "collection-chip"}
                onClick={() => {
                  setPage(1);
                  setVideoStatusFilter(status);
                }}
              >
                {label}
              </button>
            );
          })}
        </div>
        <p className="muted">当前页展示 {videos.length} 条（筛选后共 {total} 条）</p>
      </div>

      <div className="favorite-list">
        {videos.map((video) => {
          const display = resolveVideoDisplay(video);
          const showVideoMessage = display.errorMsg.length > 0;
          return (
          <article key={`${video.collection_id}-${video.platform_item_id}`} className="favorite-item">
            <div className="favorite-row no-checkbox">
              <div className="favorite-body">
                <strong>{video.title}</strong>
                <span>{video.author || "未知作者"}</span>
              </div>
              <span className={`status-pill status-${display.status}`}>{VIDEO_STATUS_LABELS[display.status] ?? display.status}</span>
            </div>

            {shouldShowOverlapTags && video.collection_titles.length > 0 ? (
              <div className="favorite-collections">
                <span className="favorite-collections-label">所属收藏夹</span>
                {video.collection_titles.map((title) => (
                  <span key={`${video.platform_item_id}-${title}`} className="favorite-collection-tag">
                    {title}
                  </span>
                ))}
              </div>
            ) : null}

            <div className="favorite-meta">
              <a href={video.url} target="_blank" rel="noreferrer">
                打开原视频
              </a>
              {video.retry_count > 0 ? <span>已重试 {video.retry_count} 次</span> : null}
              {video.processed_at ? <span>最近处理：{formatDateTime(video.processed_at)}</span> : null}
            </div>

            {showVideoMessage ? (
              <div className={display.friendly ? "video-info-box" : "video-error-box"}>
                <strong>{display.friendly ? "处理说明" : "失败原因"}</strong>
                <p>{display.friendly ? display.errorMsg : summarizeVideoError(display.errorMsg)}</p>
              </div>
            ) : null}
          </article>
        );})}
        {videos.length === 0 && total === 0 ? <p className="muted">暂无收藏数据，请先点击“同步最新收藏”。</p> : null}
        {videos.length === 0 && total > 0 ? <p className="muted">当前页没有数据，请切换到上一页查看。</p> : null}
      </div>

      <div className="card-foot">
        <div className="pager">
          <button onClick={() => setPage((value) => Math.max(1, value - 1))} disabled={page <= 1}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-left" aria-hidden="true" />
              上一页
            </span>
          </button>
          <span>
            第 {page} / {pageCount} 页
          </span>
          <button onClick={() => setPage((value) => Math.min(pageCount, value + 1))} disabled={page >= pageCount}>
            <span className="btn-label">
              下一页
              <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-right" aria-hidden="true" />
            </span>
          </button>
        </div>
      </div>

      <div className="task-board">
        <div className="task-board-head">
          <strong>任务管理中心</strong>
          <button className="ghost" onClick={() => void loadTasks()}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-rotate-right" aria-hidden="true" />
              刷新列表
            </span>
          </button>
        </div>
        <div className="task-board-actions">
          <div className="task-board-actions-group">
            <label className="task-select-all">
              <input
                type="checkbox"
                checked={allVisibleSelected}
                onChange={(event) => selectAllVisibleTasks(event.target.checked, visibleTaskIds)}
              />
              全选本页
            </label>
            <button className="ghost" onClick={selectAllTasks} disabled={tasks.length === 0 || allTasksSelected || deletingTasks}>
              <span className="btn-label">
                <i className="btn-icon anzhiyufont anzhiyu-icon-bars" aria-hidden="true" />
                全选全部
              </span>
            </button>
            <button className="ghost" onClick={clearTaskSelection} disabled={selectedTaskIds.length === 0 || deletingTasks}>
              <span className="btn-label">
                <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                取消选择
              </span>
            </button>
          </div>
          <div className="task-board-actions-group task-board-actions-danger">
            <button className="ghost danger-soft" onClick={() => void onDeleteSelectedTasks()} disabled={selectedTaskIds.length === 0 || deletingTasks}>
              <span className="btn-label">
                <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                {deletingTasks ? "删除中..." : `删除选中 (${selectedTaskIds.length})`}
              </span>
            </button>
            <button className="ghost danger-soft" onClick={() => void onDeleteAllTasks()} disabled={tasks.length === 0 || deletingTasks}>
              <span className="btn-label">
                <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                删除全部
              </span>
            </button>
          </div>
          <span className="task-selected-badge" aria-live="polite">
            已选 {selectedTaskIds.length} 项
          </span>
        </div>
        {tasks.length === 0 ? (
          <p className="muted">还没有任务记录。</p>
        ) : (
          <>
            <div className="task-board-list">
              {visibleTasks.map((task) => {
                const taskDisplayStatus = getTaskDisplayStatus(task);
                const taskErrors = parseTaskErrors(task.error_msg);
                const showFriendlyBox = taskErrors.length > 0 && taskErrors.every((item) => item.friendly);
                const canRetryFailedTask = taskDisplayStatus === "failed";
                return (
                <article key={task.id} className="task-card">
                  <div className="task-card-head">
                    <div>
                      <label className="task-select-item">
                        <input
                          type="checkbox"
                          checked={selectedTaskIds.includes(task.id)}
                          onChange={() => toggleTaskSelected(task.id)}
                        />
                      </label>
                      <strong>{formatTaskName(task)}</strong>
                      <span className={`status-pill status-${taskDisplayStatus}`}>{formatTaskStatus(task)}</span>
                    </div>
                    <span className="task-step">{formatTaskStep(task)}</span>
                  </div>

                  <div className="task-progress-row">
                    <div className="task-progress-bar">
                      <span style={{ width: `${getTaskProgress(task)}%` }} />
                    </div>
                    <span>
                      {task.progress_done}/{task.progress_total}
                    </span>
                  </div>

                  <div className="task-meta-lines">
                    <p className="muted task-meta-line">来源收藏夹：{formatTaskCollection(task)}</p>
                    {task.created_at ? (
                      <p className="muted task-meta-line">任务创建：{formatDateTime(task.created_at)}</p>
                    ) : null}
                  </div>
                  {task.message ? <p className="task-message">{formatTaskMessage(task)}</p> : null}

                  {canRetryFailedTask ? (
                    <div className="task-inline-actions">
                      <button
                        className="ghost"
                        type="button"
                        onClick={() => void onRetryFailedTask(task)}
                        disabled={retryingTaskId !== null}
                      >
                        <span className="btn-label">
                          <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-rotate-right" aria-hidden="true" />
                          {retryingTaskId === task.id ? "重试中..." : "重试失败项"}
                        </span>
                      </button>
                    </div>
                  ) : null}

                  {taskErrors.length > 0 ? (
                    <div className={showFriendlyBox ? "task-info-box" : "task-error-box"}>
                      <strong>{showFriendlyBox ? "处理说明" : "错误详情"}</strong>
                      {taskErrors.map((item, index) => (
                        <p key={`${task.id}-${index}`} title={item.raw}>
                          {item.short}
                        </p>
                      ))}
                    </div>
                  ) : null}
                </article>
              );})}
            </div>

            <div className="task-board-foot">
              <button onClick={() => setTaskPage((value) => Math.max(1, value - 1))} disabled={taskPage <= 1}>
                <span className="btn-label">
                  <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-left" aria-hidden="true" />
                  上一页
                </span>
              </button>
              <span>
                第 {taskPage} / {taskPageCount} 页
              </span>
              <button
                onClick={() => setTaskPage((value) => Math.min(taskPageCount, value + 1))}
                disabled={taskPage >= taskPageCount}
              >
                <span className="btn-label">
                  下一页
                  <i className="btn-icon anzhiyufont anzhiyu-icon-arrow-right" aria-hidden="true" />
                </span>
              </button>
            </div>
          </>
        )}
        {tasks.length >= TASK_FETCH_LIMIT ? (
          <p className="muted">为保证页面性能，当前仅展示最近 {TASK_FETCH_LIMIT} 条任务记录。</p>
        ) : null}
      </div>
    </section>
  );
}

