import type { LoginStatus } from "../api";

type Props = {
  status: LoginStatus;
  loading: boolean;
  error: string;
  onStartLogin: () => Promise<void>;
  onOpenWorkspace: () => void;
};

const LOGIN_STATUS_LABELS: Record<LoginStatus["status"], string> = {
  idle: "待连接",
  pending: "连接中",
  logged_in: "已连接",
  failed: "连接失败",
};

export default function LoginPage({ status, loading, error, onStartLogin, onOpenWorkspace }: Props) {
  return (
    <section className="hero-panel">
      <p className="hero-tag">
        <i className="anzhiyufont anzhiyu-icon-lightbulb hero-tag-icon" aria-hidden="true" />
        AI Knowledge System · Retrieval · Evidence · Workflow
      </p>
      <h2>Douyin-RAG</h2>
      <p className="hero-sub">
        将收藏内容自动沉淀为可检索、可问答、可追溯的个人知识库，覆盖同步、入库、检索与问答的完整流程。
      </p>

      <div className="status-line">
        <span className={`status-pill status-${status.status}`}>{LOGIN_STATUS_LABELS[status.status]}</span>
        <span>{status.message || "连接账号后即可开始同步与入库。"}</span>
      </div>

      <div className="hero-actions">
        <button className="primary" onClick={() => void onStartLogin()} disabled={loading}>
          <span className="btn-label">
            <i className="btn-icon anzhiyufont anzhiyu-icon-link" aria-hidden="true" />
            {loading ? "连接中..." : "连接抖音账号"}
          </span>
        </button>
        <button className="ghost" onClick={onOpenWorkspace}>
          <span className="btn-label">
            <i className="btn-icon anzhiyufont anzhiyu-icon-cube" aria-hidden="true" />
            进入知识工作台
          </span>
        </button>
      </div>

      <div className="hero-steps">
        <div>
          <strong>1</strong>
          <span>账号连接与收藏同步</span>
        </div>
        <div>
          <strong>2</strong>
          <span>音频转写与知识切片</span>
        </div>
        <div>
          <strong>3</strong>
          <span>向量检索与任务监控</span>
        </div>
        <div>
          <strong>4</strong>
          <span>追溯智能问答</span>
        </div>
      </div>

      {error ? <p className="error">{error}</p> : null}
    </section>
  );
}
