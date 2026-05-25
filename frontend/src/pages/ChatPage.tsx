import { useEffect, useMemo, useRef, useState } from "react";

import {
  askQuestion,
  askQuestionStream,
  clearChatSessionMessages,
  deleteChatSession,
  getCollections,
  getChatSessionMessages,
  listChatSessions,
  type ChatAskResponse,
  type FavoriteCollection,
  type ChatHit,
  type ChatMessageItem,
  type ChatSessionItem,
} from "../api";

type Message = {
  role: "user" | "assistant";
  content: string;
  hits: ChatHit[];
};

const LIST_LINE_RE = /^(\d+[.)、]|[-*•])\s+/;
const FOLLOW_UP_ACTIONS = [
  "具体讲什么？",
  "提炼 3 个要点",
  "有哪些可执行建议？",
  "这条内容适合解决什么问题？",
];

type Props = {
  activeCollectionId: string;
};

function normalizeAssistantBlocks(content: string): string[] {
  const normalized = content.replace(/\r\n/g, "\n").trim();
  if (!normalized) {
    return [];
  }

  return normalized
    .split(/\n{2,}/)
    .map((block) => block.trim())
    .filter(Boolean);
}

function normalizeAssistantParagraph(block: string): string {
  const lines = block
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  if (lines.length === 0) {
    return "";
  }

  const isList = lines.every((line) => LIST_LINE_RE.test(line));
  if (isList) {
    return lines.join("\n");
  }

  return lines.join(" ");
}

function formatTimestamp(ms: number | null): string {
  if (ms === null || ms < 0) {
    return "--:--";
  }
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function buildEvidenceUrl(url: string, startMs: number | null): string {
  if (!url) {
    return "";
  }
  if (startMs === null || startMs < 0) {
    return url;
  }

  const seconds = Math.floor(startMs / 1000);
  try {
    const target = new URL(url);
    target.hash = `t=${seconds}`;
    return target.toString();
  } catch {
    const separator = url.includes("#") ? "&" : "#";
    return `${url}${separator}t=${seconds}`;
  }
}

export default function ChatPage({ activeCollectionId }: Props) {
  const [input, setInput] = useState("");
  const [sessionId, setSessionId] = useState<number | undefined>(undefined);
  const [messages, setMessages] = useState<Message[]>([]);
  const [sessions, setSessions] = useState<ChatSessionItem[]>([]);
  const [showSessions, setShowSessions] = useState(true);
  const [loading, setLoading] = useState(false);
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [activeCollectionName, setActiveCollectionName] = useState("全部收藏");
  const [error, setError] = useState("");

  const chatStreamRef = useRef<HTMLDivElement | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);

  const scopeIds = useMemo(
    () => (activeCollectionId === "all" ? ["all"] : [activeCollectionId]),
    [activeCollectionId],
  );

  const cancelActiveStream = () => {
    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
    }
  };

  const appendAssistantDelta = (delta: string) => {
    setMessages((prev) => {
      if (prev.length === 0) {
        return [{ role: "assistant", content: delta, hits: [] }];
      }
      const next = [...prev];
      const lastIndex = next.length - 1;
      if (next[lastIndex].role !== "assistant") {
        next.push({ role: "assistant", content: delta, hits: [] });
        return next;
      }
      next[lastIndex] = {
        ...next[lastIndex],
        content: `${next[lastIndex].content}${delta}`,
      };
      return next;
    });
  };

  const setAssistantTail = (content: string, hits: ChatHit[] = []) => {
    setMessages((prev) => {
      if (prev.length === 0) {
        return [{ role: "assistant", content, hits }];
      }
      const next = [...prev];
      const lastIndex = next.length - 1;
      if (next[lastIndex].role !== "assistant") {
        next.push({ role: "assistant", content, hits });
        return next;
      }
      next[lastIndex] = { ...next[lastIndex], content, hits: hits.length > 0 ? hits : next[lastIndex].hits };
      return next;
    });
  };

  const setAssistantHits = (hits: ChatHit[]) => {
    if (hits.length === 0) {
      return;
    }
    setMessages((prev) => {
      if (prev.length === 0) {
        return prev;
      }
      const next = [...prev];
      const lastIndex = next.length - 1;
      if (next[lastIndex].role !== "assistant") {
        return prev;
      }
      next[lastIndex] = { ...next[lastIndex], hits };
      return next;
    });
  };

  const loadSessions = async (autoOpenLatest = false) => {
    setLoadingSessions(true);
    try {
      const res = await listChatSessions(30);
      setSessions(res.items);
      if (autoOpenLatest && res.items.length > 0) {
        await onSelectSession(res.items[0].id);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoadingSessions(false);
    }
  };

  const onSelectSession = async (targetSessionId: number) => {
    cancelActiveStream();
    try {
      const res = await getChatSessionMessages(targetSessionId);
      const nextMessages: Message[] = res.items.map((item: ChatMessageItem) => ({
        role: item.role,
        content: item.content,
        hits: item.hits ?? [],
      }));
      setSessionId(targetSessionId);
      setMessages(nextMessages);
      setError("");
    } catch (err) {
      setError((err as Error).message);
    }
  };

  useEffect(() => {
    void loadSessions(true);
  }, []);

  useEffect(() => {
    if (!chatStreamRef.current) {
      return;
    }
    chatStreamRef.current.scrollTop = chatStreamRef.current.scrollHeight;
  }, [messages, loading]);

  useEffect(() => {
    return () => {
      cancelActiveStream();
    };
  }, []);

  useEffect(() => {
    let disposed = false;
    if (activeCollectionId === "all") {
      setActiveCollectionName("全部收藏");
      return () => {
        disposed = true;
      };
    }

    void (async () => {
      try {
        const response = await getCollections();
        if (disposed) {
          return;
        }
        const matched = response.items.find((item: FavoriteCollection) => item.collection_id === activeCollectionId);
        setActiveCollectionName(matched?.title || "当前收藏夹");
      } catch {
        if (!disposed) {
          setActiveCollectionName("当前收藏夹");
        }
      }
    })();

    return () => {
      disposed = true;
    };
  }, [activeCollectionId]);

  const onNewSession = () => {
    cancelActiveStream();
    setSessionId(undefined);
    setMessages([]);
    setError("");
  };

  const onDeleteSession = async () => {
    if (!sessionId) {
      return;
    }
    cancelActiveStream();
    try {
      await deleteChatSession(sessionId);
      onNewSession();
      await loadSessions(false);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const onClearMessages = async () => {
    if (!sessionId) {
      return;
    }
    cancelActiveStream();
    try {
      await clearChatSessionMessages(sessionId);
      setMessages([]);
      await loadSessions(false);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const onSubmit = async (overrideQuestion?: string) => {
    const question = (overrideQuestion ?? input).trim();
    if (!question) {
      return;
    }

    cancelActiveStream();

    if (!overrideQuestion) {
      setInput("");
    }
    setError("");
    setMessages((prev) => [...prev, { role: "user", content: question, hits: [] }, { role: "assistant", content: "", hits: [] }]);
    setLoading(true);

    const controller = new AbortController();
    streamAbortRef.current = controller;

    let streamMeta: ChatAskResponse | null = null;
    let hasDelta = false;

    try {
      await askQuestionStream(question, sessionId, scopeIds, {
        signal: controller.signal,
        onDelta: (delta) => {
          hasDelta = true;
          appendAssistantDelta(delta);
        },
        onMeta: (meta) => {
          streamMeta = meta;
          setSessionId(meta.session_id);
          setAssistantHits(meta.hits);
        },
      });

      if (!streamMeta && !hasDelta) {
        const fallback = await askQuestion(question, sessionId, scopeIds);
        setSessionId(fallback.session_id);
        setAssistantTail(fallback.answer, fallback.hits);
      }

      await loadSessions(false);
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }

      const streamError = (err as Error).message;
      if (!hasDelta) {
        try {
          const fallback = await askQuestion(question, sessionId, scopeIds);
          setSessionId(fallback.session_id);
          setAssistantTail(fallback.answer, fallback.hits);
          await loadSessions(false);
        } catch (fallbackErr) {
          setError((fallbackErr as Error).message || streamError);
          setAssistantTail("请求失败，请稍后重试。");
        }
      } else {
        setError(streamError);
      }
    } finally {
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
      }
      setLoading(false);
    }
  };

  const onStopGenerating = () => {
    if (!loading) {
      return;
    }
    cancelActiveStream();
    setLoading(false);
  };

  const canSubmit = input.trim().length > 0 && !loading;
  const showFollowUpActions = messages.some((message) => message.role === "assistant" && message.hits.length > 0);

  return (
    <section className="workspace-card chat-card">
      <div className="card-head">
        <div>
          <h2>智能问答中心</h2>
          <p>检索范围：{activeCollectionName}</p>
        </div>
        <div className="card-actions">
          <button className="ghost" onClick={() => setShowSessions((value) => !value)}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-bars" aria-hidden="true" />
              {showSessions ? "隐藏会话面板" : "显示会话面板"}
            </span>
          </button>
        </div>
      </div>

      <div className={showSessions ? "chat-layout" : "chat-layout chat-layout-solo"}>
        {showSessions ? (
          <aside className="chat-sessions">
            <div className="chat-sessions-head">
              <strong>历史会话</strong>
              <button className="ghost" onClick={onNewSession}>
                <span className="btn-label">
                  <i className="btn-icon anzhiyufont anzhiyu-icon-paper-plane" aria-hidden="true" />
                  新建会话
                </span>
              </button>
            </div>

            <div className="chat-session-list">
              {loadingSessions ? <p className="muted">加载中...</p> : null}
              {sessions.map((item) => (
                <button
                  key={item.id}
                  className={item.id === sessionId ? "chat-session-item active" : "chat-session-item"}
                  onClick={() => void onSelectSession(item.id)}
                >
                  <strong>{item.title || `会话 ${item.id}`}</strong>
                  <span>
                    {item.message_count} 条 · {item.last_message_at ? new Date(item.last_message_at).toLocaleString() : "暂无"}
                  </span>
                </button>
              ))}
              {!loadingSessions && sessions.length === 0 ? <p className="muted">暂无历史会话</p> : null}
            </div>

            <div className="chat-session-actions">
              <button className="ghost wide" onClick={() => void onClearMessages()} disabled={!sessionId}>
                <span className="btn-label">
                  <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                  清空会话消息
                </span>
              </button>
              <button className="ghost wide" onClick={() => void onDeleteSession()} disabled={!sessionId}>
                <span className="btn-label">
                  <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                  删除会话
                </span>
              </button>
            </div>
          </aside>
        ) : null}

        <div className="chat-main">
          <div ref={chatStreamRef} className="chat-stream">
            {messages.length === 0 ? (
              <div className="chat-item chat-assistant">
                <p>
                  你可以这样提问：
                  <br />
                  1. 这个收藏夹的核心主题与高频观点是什么？
                  <br />
                  2. 帮我按主题筛选出最值得复看的 5 条内容
                  <br />
                  3. 基于收藏内容生成一份可执行的行动清单
                </p>
              </div>
            ) : null}

            {messages.map((message, index) => (
              <div key={`${message.role}-${index}`} className={`chat-item chat-${message.role}`}>
                {message.role === "assistant" ? (
                  <div className="chat-rich">
                    {normalizeAssistantBlocks(message.content).map((block, blockIndex) => {
                      const paragraph = normalizeAssistantParagraph(block);
                      if (!paragraph) {
                        return null;
                      }

                      if (paragraph.includes("\n")) {
                        return (
                          <ul key={blockIndex} className="chat-rich-list">
                            {paragraph.split("\n").map((line, lineIndex) => (
                              <li key={`${blockIndex}-${lineIndex}`}>{line.replace(LIST_LINE_RE, "")}</li>
                            ))}
                          </ul>
                        );
                      }

                      return <p key={blockIndex}>{paragraph}</p>;
                    })}

                    {message.hits.length > 0 ? (
                      <div className="chat-evidence-list">
                        <strong>参考来源</strong>
                        {message.hits.map((hit, hitIndex) => {
                          const evidenceUrl = buildEvidenceUrl(hit.url, hit.start_ms);
                          const timeRange =
                            hit.start_ms !== null && hit.end_ms !== null
                              ? `${formatTimestamp(hit.start_ms)} - ${formatTimestamp(hit.end_ms)}`
                              : "来源片段";

                          if (!evidenceUrl) {
                            return (
                              <div key={`${hit.chunk_id}-${hit.start_ms ?? hitIndex}`} className="chat-evidence-card">
                                <span className="chat-evidence-time">{timeRange}</span>
                                <strong>{hit.title || hit.platform_item_id}</strong>
                              </div>
                            );
                          }

                          return (
                            <a
                              key={`${hit.chunk_id}-${hit.start_ms ?? hitIndex}`}
                              className="chat-evidence-card"
                              href={evidenceUrl}
                              target="_blank"
                              rel="noreferrer"
                              title="打开视频并尝试定位到该时间片段"
                            >
                              <span className="chat-evidence-time">{timeRange}</span>
                              <strong>{hit.title || hit.platform_item_id}</strong>
                              <span className="chat-evidence-action">打开视频并定位片段</span>
                            </a>
                          );
                        })}
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <p>{message.content}</p>
                )}
              </div>
            ))}
          </div>

          {error ? <p className="error">{error}</p> : null}
          {loading ? <p className="muted">正在流式生成中，你可以随时点击“停止生成”。</p> : null}

          {showFollowUpActions ? (
            <div className="chat-followup-actions" aria-label="追问建议">
              {FOLLOW_UP_ACTIONS.map((action) => (
                <button
                  key={action}
                  className="ghost"
                  onClick={() => void onSubmit(action)}
                  disabled={loading}
                >
                  {action}
                </button>
              ))}
            </div>
          ) : null}

          <div className="chat-input-row">
            <textarea
              className="chat-input"
              rows={3}
              placeholder="输入问题，Enter 发送，Shift+Enter 换行"
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  if (canSubmit) {
                    void onSubmit();
                  }
                }
              }}
            />
            <button
              className={loading ? "ghost" : "primary"}
              onClick={() => {
                if (loading) {
                  onStopGenerating();
                  return;
                }
                void onSubmit();
              }}
              disabled={!loading && !canSubmit}
            >
              <span className="btn-label">
                <i
                  className={`btn-icon anzhiyufont ${loading ? "anzhiyu-icon-xmark" : "anzhiyu-icon-paper-plane"}`}
                  aria-hidden="true"
                />
                {loading ? "停止生成" : "发送"}
              </span>
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}
