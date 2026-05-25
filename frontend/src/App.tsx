import { useEffect, useState } from "react";

import { getLoginStatus, logoutLogin, startLogin, type LoginStatus } from "./api";
import ChatPage from "./pages/ChatPage";
import FavoritesPage from "./pages/FavoritesPage";
import LoginPage from "./pages/LoginPage";

type View = "home" | "workspace";
type ThemeMode = "night" | "day";
const BLOG_FAVICON_URL = "https://liuchen-img-1331566382.cos.ap-beijing.myqcloud.com/icon/favicon.png?imageSlim";

export default function App() {
  const [view, setView] = useState<View>("home");
  const [bootstrapping, setBootstrapping] = useState(true);
  const [status, setStatus] = useState<LoginStatus>({ status: "idle", message: "" });
  const [loadingLogin, setLoadingLogin] = useState(false);
  const [loadingLogout, setLoadingLogout] = useState(false);
  const [loginError, setLoginError] = useState("");
  const [globalWarning, setGlobalWarning] = useState("");
  const [activeCollectionId, setActiveCollectionId] = useState("all");
  const [themeMode, setThemeMode] = useState<ThemeMode>(() => {
    const saved = window.localStorage.getItem("theme_mode");
    return saved === "day" ? "day" : "night";
  });

  const refreshStatus = async () => {
    try {
      const data = await getLoginStatus();
      setStatus(data);
      if (data.status === "logged_in") {
        setView("workspace");
      }
    } catch (err) {
      setLoginError((err as Error).message);
    }
  };

  useEffect(() => {
    let disposed = false;
    void (async () => {
      try {
        await refreshStatus();
      } finally {
        if (!disposed) {
          setBootstrapping(false);
        }
      }
    })();

    return () => {
      disposed = true;
    };
  }, []);

  useEffect(() => {
    if (status.status !== "pending") {
      return;
    }
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") {
        return;
      }
      void refreshStatus();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [status.status]);

  useEffect(() => {
    document.body.classList.toggle("theme-day", themeMode === "day");
    window.localStorage.setItem("theme_mode", themeMode);
  }, [themeMode]);

  useEffect(() => {
    if (view !== "workspace" && globalWarning) {
      setGlobalWarning("");
    }
  }, [view, globalWarning]);

  const onLogout = async () => {
    setLoginError("");
    setLoadingLogout(true);
    try {
      await logoutLogin();
      setView("home");
      await refreshStatus();
    } catch (err) {
      setLoginError((err as Error).message);
    } finally {
      setLoadingLogout(false);
    }
  };

  const onStartLogin = async () => {
    setLoginError("");
    setLoadingLogin(true);
    try {
      await startLogin();
      await refreshStatus();
    } catch (err) {
      setLoginError((err as Error).message);
    } finally {
      setLoadingLogin(false);
    }
  };

  return (
    <div className="bm-root">
      <header className="bm-topbar">
        <div className="brand">
          <div className="brand-icon" aria-hidden="true">
            <span className="brand-icon-orbit" />
            <img className="brand-icon-core" src={BLOG_FAVICON_URL} alt="" />
          </div>
          <div className="brand-copy">
            <h1>Douyin-RAG</h1>
            <p className="brand-subtitle">个人知识库工程化实践</p>
          </div>
        </div>

        <div className="theme-center">
          <button
            className="theme-icon-btn"
            onClick={() => setThemeMode((value) => (value === "night" ? "day" : "night"))}
            aria-label={themeMode === "night" ? "切换到白天模式" : "切换到夜晚模式"}
            title={themeMode === "night" ? "切换到白天模式" : "切换到夜晚模式"}
          >
            <i
              className={`anzhiyufont ${themeMode === "night" ? "anzhiyu-icon-moon" : "anzhiyu-icon-circle-half-stroke"}`}
              aria-hidden="true"
            />
          </button>
        </div>

        <div className="top-actions">
          <button className={view === "home" ? "ghost active" : "ghost"} onClick={() => setView("home")}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-house-chimney" aria-hidden="true" />
              首页概览
            </span>
          </button>
          <button className={view === "workspace" ? "ghost active" : "ghost"} onClick={() => setView("workspace")}>
            <span className="btn-label">
              <i className="btn-icon anzhiyufont anzhiyu-icon-cube" aria-hidden="true" />
              知识工作台
            </span>
          </button>
          {status.status === "logged_in" ? (
            <>
              <span className="login-chip">账号已连接</span>
              <button className="ghost" onClick={() => void onLogout()} disabled={loadingLogout}>
                <span className="btn-label">
                  <i className="btn-icon anzhiyufont anzhiyu-icon-xmark" aria-hidden="true" />
                  {loadingLogout ? "断开中..." : "断开连接"}
                </span>
              </button>
            </>
          ) : (
            <button className="primary" onClick={() => void onStartLogin()} disabled={loadingLogin}>
              <span className="btn-label">
                <i className="btn-icon anzhiyufont anzhiyu-icon-link" aria-hidden="true" />
                {loadingLogin ? "连接中..." : "连接抖音账号"}
              </span>
            </button>
          )}
        </div>
      </header>

      {globalWarning ? (
        <div className="global-alert" role="status" aria-live="polite">
          <i className="anzhiyufont anzhiyu-icon-triangle-exclamation" aria-hidden="true" />
          <span>{globalWarning}</span>
        </div>
      ) : null}

      <main className="bm-main">
        {bootstrapping ? (
          <section className="workspace-card app-loading-card">
            <div className="app-loading-spinner" aria-hidden="true" />
            <h2>正在初始化工作台</h2>
            <p className="muted">读取登录状态与最近任务，稍候即可进入项目面板。</p>
          </section>
        ) : view === "home" ? (
          <LoginPage
            status={status}
            loading={loadingLogin}
            error={loginError}
            onStartLogin={onStartLogin}
            onOpenWorkspace={() => setView("workspace")}
          />
        ) : (
          <section className="workspace-grid">
            <FavoritesPage
              activeCollectionId={activeCollectionId}
              onActiveCollectionChange={setActiveCollectionId}
              onGlobalWarningChange={setGlobalWarning}
            />
            <ChatPage activeCollectionId={activeCollectionId} />
          </section>
        )}
      </main>

      <footer className="bm-footer">Douyin-RAG © 2026 · 面向个人知识工程与 AI 检索问答</footer>
    </div>
  );
}
