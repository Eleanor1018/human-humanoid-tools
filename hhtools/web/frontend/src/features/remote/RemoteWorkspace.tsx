import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";

import { ApiError } from "@/lib/api";
import { LocaleProvider, useLocale, useLocaleText } from "@/LocaleProvider";
import { storedLocale, storeLocale, type WorkspaceLocale } from "@/localization";
import {
  API,
  PAGE,
  createClient,
  replayId,
  type RemoteCatalog,
  type RemoteClient,
  type RemoteJob,
} from "./client";
import {
  IconAlertCircle,
  IconChevronLeft,
  IconChevronRight,
  IconCube,
  IconEye,
  IconEyeOff,
  IconGlobe,
  IconLock,
  IconLogOut,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconX,
} from "./icons";
import { JobDetails, JobSummary, Status } from "./JobDetails";
import { NewJob } from "./NewJob";
import {
  formatShortTime,
  jobMatchesFilter,
  kindName,
  type StatusFilter,
} from "./remoteUi";
import StreamView from "./StreamView";
import { startApplication } from "./streamClient";
import { RtcPlayer } from "./RtcPlayer";

interface Session {
  readonly client: RemoteClient;
  readonly catalog: RemoteCatalog;
}

const DESKTOP_MEDIA = "(min-width: 860px)";

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return Boolean(target.closest("dialog"));
}

function Workbench({
  client,
  catalog,
  toggleLocale,
  onSignOut,
  onStream,
}: Session & {
  readonly toggleLocale: () => void;
  readonly onSignOut: () => void;
  readonly onStream: () => void;
}) {
  const t = useLocaleText();
  const locale = useLocale();
  const [jobs, setJobs] = useState<RemoteJob[]>([]);
  const [page, setPage] = useState(0);
  const [more, setMore] = useState(false);
  const [selected, setSelected] = useState<RemoteJob>();
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [creating, setCreating] = useState(false);

  // Local navigation & filter state
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [kindFilter, setKindFilter] = useState("all");
  const [mobilePane, setMobilePane] = useState<"list" | "detail">("list");

  const [preset, setPreset] = useState(false);
  const [desktop, setDesktop] = useState(() => matchMedia(DESKTOP_MEDIA).matches);
  useEffect(() => {
    const media = matchMedia(DESKTOP_MEDIA);
    const update = () => setDesktop(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);

  const searchRef = useRef<HTMLInputElement>(null);
  const selectedId = selected?.id;
  const currentSelection = useRef(selectedId);
  currentSelection.current = selectedId;
  const canCreate = catalog.tasks.some((task) => task.assets.length > 0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function poll() {
      try {
        const result = await client.list(page, signal);
        const current = result.jobs.slice(0, PAGE);
        if (signal.aborted) return;
        setJobs(current);
        setMore(result.jobs.length > PAGE);
        setFailed(false);
        const id = currentSelection.current;
        const visible = id ? current.find((job) => job.id === id) : current[0];
        if (!id || visible) {
          setSelected(visible);
        } else {
          // A busy queue can move a selected run off the current page.
          try {
            const job = await client.get(id, signal);
            if (!signal.aborted && currentSelection.current === id) setSelected(job);
          } catch (error) {
            if (signal.aborted || currentSelection.current !== id) return;
            if (error instanceof ApiError && error.status === 404) setSelected(current[0]);
            else setFailed(true);
          }
        }
      } catch {
        if (!signal.aborted) setFailed(true);
      } finally {
        if (!signal.aborted) {
          setLoading(false);
          timer = window.setTimeout(poll, document.hidden ? 15000 : 4000);
        }
      }
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [client, page, revision]);

  // Global search focus shortcut: Cmd/Ctrl+K or '/'
  useEffect(() => {
    function onKeyDown(e: globalThis.KeyboardEvent) {
      if (creating) return;
      const isCmdK = (e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "k";
      const isSlash = !e.metaKey && !e.ctrlKey && !e.altKey && e.key === "/" && !isTypingTarget(e.target);
      if (!isCmdK && !isSlash) return;
      if (isCmdK && e.target instanceof HTMLElement && e.target.closest("dialog")) return;
      e.preventDefault();
      if (!window.matchMedia(DESKTOP_MEDIA).matches) {
        setMobilePane("list");
        requestAnimationFrame(() => {
          searchRef.current?.focus();
          searchRef.current?.select();
        });
      } else {
        searchRef.current?.focus();
        searchRef.current?.select();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [creating]);

  const availableKinds = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const task of catalog.tasks) {
      if (!seen.has(task.kind)) {
        seen.add(task.kind);
        list.push(task.kind);
      }
    }
    for (const job of jobs) {
      if (!seen.has(job.kind)) {
        seen.add(job.kind);
        list.push(job.kind);
      }
    }
    if (kindFilter !== "all" && !seen.has(kindFilter)) {
      list.push(kindFilter);
    }
    return list;
  }, [catalog.tasks, jobs, kindFilter]);

  const visibleJobs = useMemo(
    () => jobs.filter((job) => jobMatchesFilter(job, statusFilter, kindFilter, query, t)),
    [jobs, statusFilter, kindFilter, query, t],
  );

  const hasFilter = query.trim().length > 0 || statusFilter !== "all" || kindFilter !== "all";

  function refresh() {
    setLoading(true);
    setRevision((r) => r + 1);
  }

  function resetFilters() {
    setQuery("");
    setStatusFilter("all");
    setKindFilter("all");
  }

  function changePage(next: number) {
    setJobs([]);
    setPreset(false);
    setSelected(undefined);
    setPage(next);
    setMobilePane("list");
    refresh();
  }

  function select(job: RemoteJob) {
    setPreset(false);
    setSelected(job);
    setMobilePane("detail");
  }

  function created(job: RemoteJob) {
    setCreating(false);
    setPage(0);
    setJobs((old) => [job, ...old.filter((entry) => entry.id !== job.id)].slice(0, PAGE));
    if (!jobMatchesFilter(job, statusFilter, kindFilter, query, t)) {
      resetFilters();
    }
    setPreset(false);
    setSelected(job);
    setMobilePane("detail");
    refresh();
  }

  function handleJobChanged(entry: RemoteJob) {
    setSelected((current) => (current?.id === entry.id ? entry : current));
    setJobs((list) => list.map((item) => (item.id === entry.id ? entry : item)));
    refresh();
  }

  function handleListKeyDown(e: KeyboardEvent<HTMLUListElement>) {
    if (!visibleJobs.length) return;
    const rows = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>("[data-job-row]"));
    if (!rows.length) return;
    const active = document.activeElement;
    const currentIndex = rows.findIndex((row) => row === active);
    let nextIndex = -1;

    switch (e.key) {
      case "ArrowDown":
        nextIndex = currentIndex < 0 ? 0 : Math.min(rows.length - 1, currentIndex + 1);
        break;
      case "ArrowUp":
        nextIndex = currentIndex < 0 ? rows.length - 1 : Math.max(0, currentIndex - 1);
        break;
      case "Home":
        nextIndex = 0;
        break;
      case "End":
        nextIndex = rows.length - 1;
        break;
      default:
        return;
    }

    e.preventDefault();
    const targetRow = rows[nextIndex];
    const targetJob = visibleJobs[nextIndex];
    targetRow.focus();
    targetRow.scrollIntoView({ block: "nearest" });
    if (targetJob && window.matchMedia(DESKTOP_MEDIA).matches) {
      setPreset(false);
      setSelected(targetJob);
    }
  }

  const statusOptions: readonly { readonly id: StatusFilter; readonly label: string }[] = [
    { id: "all", label: t("All", "全部") },
    { id: "active", label: t("Active", "进行中") },
    { id: "done", label: t("Done", "已完成") },
    { id: "issues", label: t("Issues", "异常") },
  ];

  const countText = hasFilter
    ? `${visibleJobs.length} / ${jobs.length}`
    : jobs.length === 1
      ? t("1 job", "1 个任务")
      : t(`${jobs.length} jobs`, `${jobs.length} 个任务`);

  const jobScene = replayId(catalog, selected);
  const showPlayer = catalog.rtc && (desktop || mobilePane === "detail")
    && (jobScene || preset || (!loading && !selected));

  return (
    <div className="rm-workbench" data-mobile-pane={mobilePane}>
      <aside className="rm-sidebar" aria-label={t("Jobs", "任务")}>
        <header className="rm-sidebar-header">
          <div className="rm-sidebar-identity">
            <img width="29" height="29" alt="" src="./icons/hhtools-motion.svg" />
            <div className="rm-project-meta">
              <h1 className="rm-project-name" title={catalog.project}>{catalog.project}</h1>
              {catalog.subject && (
                <p className="rm-project-subject" title={catalog.subject}>{catalog.subject}</p>
              )}
            </div>
          </div>
          <div className="rm-sidebar-mobile-actions">
            <button
              type="button"
              className="rm-icon-btn"
              onClick={refresh}
              aria-label={t("Refresh", "刷新")}
              title={t("Refresh", "刷新")}
            >
              <IconRefresh size={16} className={loading ? "rm-spin" : undefined} />
            </button>
            <button
              type="button"
              className="rm-btn rm-btn-primary rm-new-btn"
              disabled={!canCreate}
              onClick={() => setCreating(true)}
              aria-label={t("New job", "新建任务")}
              title={t("New job", "新建任务")}
            >
              <IconPlus size={15} />
              <span className="rm-btn-label">{t("New", "新建")}</span>
            </button>
            <button
              type="button"
              className="rm-btn rm-btn-ghost rm-locale-btn"
              onClick={toggleLocale}
              aria-label={t("Switch to Chinese", "切换到英文")}
              title={t("中文", "EN")}
            >
              <IconGlobe size={15} className="rm-locale-icon" />
              <span>{t("中文", "EN")}</span>
            </button>
            <button
              type="button"
              className="rm-icon-btn"
              onClick={onSignOut}
              aria-label={t("Sign out", "退出")}
              title={t("Sign out", "退出")}
            >
              <IconLogOut size={16} />
            </button>
          </div>
        </header>

        <div className="rm-sidebar-controls">
          <div className="rm-search-wrap">
            <IconSearch size={14} className="rm-search-icon" />
            <input
              ref={searchRef}
              type="search"
              className="rm-search-input"
              value={query}
              onChange={(e) => setQuery(e.currentTarget.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape" && query) {
                  e.preventDefault();
                  setQuery("");
                }
              }}
              placeholder={t("Search", "搜索")}
              aria-label={t("Search jobs", "搜索任务")}
              autoComplete="off"
              spellCheck={false}
            />
            {query && (
              <button
                type="button"
                className="rm-search-clear"
                onClick={() => {
                  setQuery("");
                  searchRef.current?.focus();
                }}
                aria-label={t("Clear search", "清除搜索")}
              >
                <IconX size={11} />
              </button>
            )}
          </div>

          <div className="rm-segmented" role="group" aria-label={t("Status filter", "按状态筛选")}>
            {statusOptions.map((option) => (
              <button
                key={option.id}
                type="button"
                className="rm-segment"
                aria-pressed={statusFilter === option.id}
                onClick={() => setStatusFilter(option.id)}
              >
                {option.label}
              </button>
            ))}
          </div>

          {availableKinds.length > 1 && (
            <select
              className="rm-select rm-kind-select"
              value={kindFilter}
              onChange={(e) => setKindFilter(e.currentTarget.value)}
              aria-label={t("Type filter", "按类型筛选")}
            >
              <option value="all">{t("All types", "全部类型")}</option>
              {availableKinds.map((kind) => (
                <option key={kind} value={kind}>
                  {kindName(kind, t)}
                </option>
              ))}
            </select>
          )}
        </div>

        {failed && (
          <div role="alert" className="rm-alert rm-alert--warn rm-sidebar-alert">
            <span className="rm-sidebar-alert-text">
              <IconAlertCircle size={15} />
              <span>{t("Refresh failed", "刷新失败")}</span>
            </span>
            <button type="button" className="rm-btn rm-btn-ghost rm-sidebar-retry" onClick={refresh}>
              {t("Retry", "重试")}
            </button>
          </div>
        )}

        <div className="rm-job-list-wrap">
          {jobs.length === 0 ? (
            !failed && (
              <div className="rm-sidebar-empty">
                {loading ? (
                  <>
                    <span className="rm-spinner" aria-hidden="true" />
                    <span>{t("Loading…", "加载中…")}</span>
                  </>
                ) : (
                  <>
                    <span>{t("No jobs", "暂无任务")}</span>
                    {catalog.rtc && (
                      <button
                        type="button"
                        className="rm-btn rm-empty-replay-btn"
                        onClick={() => setMobilePane("detail")}
                      >
                        <IconCube size={15} />
                        <span>{t("Replay", "回放")}</span>
                      </button>
                    )}
                  </>
                )}
              </div>
            )
          ) : visibleJobs.length === 0 ? (
            <div className="rm-sidebar-empty">
              <span>{t("No matching jobs", "无匹配任务")}</span>
              <button type="button" className="rm-btn rm-btn-ghost" onClick={resetFilters}>
                {t("Reset", "重置")}
              </button>
            </div>
          ) : (
            <ul
              className="rm-job-list"
              aria-label={t("Job list", "任务列表")}
              onKeyDown={handleListKeyDown}
            >
              {visibleJobs.map((job) => {
                const isSelected = selectedId === job.id;
                const activeRun = job.status === "running" || job.status === "cancelling";
                const pct = Math.max(0, Math.min(100, job.progress * 100));
                return (
                  <li key={job.id}>
                    <button
                      type="button"
                      data-job-row={job.id}
                      className="rm-job-row"
                      aria-current={isSelected ? "true" : undefined}
                      aria-pressed={isSelected}
                      onClick={() => select(job)}
                    >
                      <div className="rm-job-row-top">
                        <span className="rm-job-title">
                          {kindName(job.kind, t)} · {job.asset_id}
                        </span>
                        <Status job={job} compact />
                      </div>
                      <div className="rm-job-row-meta">
                        <span className="rm-job-time">{formatShortTime(job.created_at, locale)}</span>
                        <span className="rm-job-id">{job.id.slice(0, 8)}</span>
                      </div>
                      {activeRun && (
                        <div className="rm-row-progress">
                          <div className="rm-row-progress-track">
                            <div
                              className={
                                job.status === "cancelling"
                                  ? "rm-row-progress-fill rm-row-progress-fill--cancelling"
                                  : "rm-row-progress-fill"
                              }
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span
                            className={
                              job.status === "cancelling"
                                ? "rm-row-progress-pct rm-row-progress-pct--cancelling"
                                : "rm-row-progress-pct"
                            }
                          >
                            {Math.round(pct)}%
                          </span>
                        </div>
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <footer className="rm-sidebar-footer">
          {!desktop && Boolean(catalog.applications?.length) && (
            <button type="button" className="rm-btn" onClick={onStream}>
              {t("Stream", "串流")}
            </button>
          )}
          <span className="rm-sidebar-count">{countText}</span>
          {(page > 0 || more) && (
            <div className="rm-pagination">
              <button
                type="button"
                className="rm-icon-btn rm-page-btn"
                disabled={page === 0 || loading}
                onClick={() => changePage(page - 1)}
                aria-label={t("Previous page", "上一页")}
                title={t("Previous", "上一页")}
              >
                <IconChevronLeft size={15} />
              </button>
              <span className="rm-page-num" aria-label={t(`Page ${page + 1}`, `第 ${page + 1} 页`)}>
                {page + 1}
              </span>
              <button
                type="button"
                className="rm-icon-btn rm-page-btn"
                disabled={!more || loading}
                onClick={() => changePage(page + 1)}
                aria-label={t("Next page", "下一页")}
                title={t("Next", "下一页")}
              >
                <IconChevronRight size={15} />
              </button>
            </div>
          )}
        </footer>
      </aside>

      <main className="rm-main">
        <header className="rm-toolbar">
          <div className="rm-toolbar-left">
            <button
              type="button"
              className="rm-btn rm-btn-ghost rm-mobile-back"
              onClick={() => setMobilePane("list")}
            >
              <IconChevronLeft size={17} />
              <span>{t("Jobs", "任务")}</span>
            </button>
            <span className="rm-toolbar-title">HHTools</span>
          </div>

          <div className="rm-toolbar-actions">
            {Boolean(catalog.applications?.length) && (
              <button type="button" className="rm-btn" onClick={onStream}>
                {t("Stream", "串流")}
              </button>
            )}
            {catalog.rtc && selected && !jobScene && (
              <button
                type="button"
                className="rm-icon-btn"
                onClick={() => setPreset(!preset)}
                aria-label={t("Scenes", "场景")}
                title={t("Scenes", "场景")}
                aria-pressed={preset}
              >
                <IconCube size={17} />
              </button>
            )}
            <button
              type="button"
              className="rm-icon-btn"
              onClick={refresh}
              aria-label={t("Refresh", "刷新")}
              title={t("Refresh", "刷新")}
            >
              <IconRefresh size={16} className={loading ? "rm-spin" : undefined} />
            </button>

            <button
              type="button"
              className="rm-btn rm-btn-primary rm-new-btn"
              disabled={!canCreate}
              onClick={() => setCreating(true)}
              aria-label={t("New job", "新建任务")}
              title={t("New job", "新建任务")}
            >
              <IconPlus size={15} />
              <span className="rm-btn-label">{t("New", "新建")}</span>
            </button>

            <span className="rm-toolbar-sep" aria-hidden="true" />

            <button
              type="button"
              className="rm-btn rm-btn-ghost rm-locale-btn"
              onClick={toggleLocale}
              aria-label={t("Switch to Chinese", "切换到英文")}
              title={t("中文", "EN")}
            >
              <IconGlobe size={15} className="rm-locale-icon" />
              <span>{t("中文", "EN")}</span>
            </button>

            <button
              type="button"
              className="rm-btn rm-btn-ghost rm-signout-btn"
              onClick={onSignOut}
              aria-label={t("Sign out", "退出")}
              title={t("Sign out", "退出")}
            >
              <IconLogOut size={15} />
              <span className="rm-btn-label">{t("Sign out", "退出")}</span>
            </button>
          </div>
        </header>

        <div className="rm-main-scroll">
          <div className="rm-main-content">
            {selected && <JobSummary job={selected} />}

            {showPlayer && (
              <section className="rm-stage-band" aria-label={t("Motion replay", "动作回放")}>
                <RtcPlayer
                  locale={locale}
                  fetcher={client.authorized}
                  baseUrl={API + "/rtc"}
                  jobScene={jobScene}
                  jobLabel={selected?.asset_id}
                />
              </section>
            )}

            {selected && (
              <JobDetails
                key={selected.id}
                job={selected}
                client={client}
                downloads={catalog.downloads ?? []}
                onChanged={handleJobChanged}
              />
            )}

            {!selected && !catalog.rtc && (
              <div className="rm-main-empty">
                <p>{t("Select a job", "选择任务")}</p>
              </div>
            )}
          </div>
        </div>
      </main>

      {creating && (
        <NewJob
          catalog={catalog}
          client={client}
          onCreated={created}
          onClose={() => setCreating(false)}
        />
      )}
    </div>
  );
}

function WorkspaceShell({ toggleLocale }: { readonly toggleLocale: () => void }) {
  const t = useLocaleText();
  const locale = useLocale();
  const [streaming, setStreaming] = useState(false);
  const [session, setSession] = useState<Session>();
  const current = useRef<RemoteClient | null>(null);
  const [busy, setBusy] = useState(false);
  const [showToken, setShowToken] = useState(false);
  const [error, setError] = useState<"credentials" | "network" | "expired">();

  useEffect(() => () => current.current?.close(), []);

  function signOut() {
    current.current?.close();
    current.current = null;
    setStreaming(false);
    setSession(undefined);
    setError(undefined);
    setShowToken(false);
  }

  async function signIn(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = e.currentTarget;
    const token = String(new FormData(form).get("token") || "").trim();
    form.reset();
    setShowToken(false);
    if (!/^[A-Za-z0-9_-]{32,256}$/.test(token)) {
      setError("credentials");
      return;
    }
    setError(undefined);
    setBusy(true);
    const client = createClient(token, () => {
      if (current.current === client) {
        signOut();
        setError("expired");
      }
    });
    current.current = client;
    try {
      const catalog = await client.catalog();
      if (current.current === client) setSession({ client, catalog });
    } catch (err) {
      client.close();
      if (current.current === client) current.current = null;
      setError(
        err instanceof ApiError && [401, 403].includes(err.status)
          ? "credentials"
          : "network",
      );
    } finally {
      setBusy(false);
    }
  }

  if (session && streaming && session.catalog.applications?.length) {
    return <StreamView
      instances={session.catalog.applications}
      locale={locale}
      start={(id, video, fail) => startApplication(session.client.authorized, id, video, fail)}
      onBack={() => setStreaming(false)}
    />;
  }
  if (session) {
    return (
      <Workbench
        onStream={() => setStreaming(true)}
        client={session.client}
        catalog={session.catalog}
        toggleLocale={toggleLocale}
        onSignOut={signOut}
      />
    );
  }

  const errorMessage =
    error === "credentials"
      ? t("Invalid token", "令牌无效")
      : error === "expired"
        ? t("Session expired", "会话已过期")
        : error === "network"
          ? t("Connection failed", "连接失败")
          : null;

  return (
    <div className="rm-login-page">
      <div className="rm-login-topbar">
        <button
          type="button"
          className="rm-btn rm-btn-ghost rm-locale-btn"
          onClick={toggleLocale}
          aria-label={t("Switch to Chinese", "切换到英文")}
        >
          <IconGlobe size={15} />
          <span>{t("中文", "EN")}</span>
        </button>
      </div>

      <main className="rm-login-main">
        <div className="rm-login-stack">
          <div className="rm-login-brand">
            <img width="82" height="82" alt="" src="./icons/hhtools-motion.svg" />
            <h1 className="rm-login-title">HHTools</h1>
          </div>

          <form className="rm-login-form" onSubmit={signIn} autoComplete="off">
            <div className="rm-login-field">
              <label className="rm-login-label" htmlFor="rm-token-input">
                {t("Access token", "访问令牌")}
              </label>
              <div className="rm-token-wrap">
                <IconLock size={15} className="rm-token-lead" />
                <input
                  id="rm-token-input"
                  className="rm-input rm-token-input"
                  type={showToken ? "text" : "password"}
                  name="token"
                  required
                  disabled={busy}
                  autoComplete="off"
                  spellCheck={false}
                  autoCapitalize="none"
                  autoFocus
                />
                <button
                  type="button"
                  className="rm-icon-btn rm-token-toggle"
                  disabled={busy}
                  onClick={() => setShowToken((visible) => !visible)}
                  aria-label={
                    showToken
                      ? t("Hide token", "隐藏令牌")
                      : t("Show token", "显示令牌")
                  }
                  aria-pressed={showToken}
                >
                  {showToken ? <IconEyeOff size={16} /> : <IconEye size={16} />}
                </button>
              </div>
            </div>

            {errorMessage && (
              <div role="alert" className="rm-alert">
                <IconAlertCircle size={16} />
                <span>{errorMessage}</span>
              </div>
            )}

            <button
              type="submit"
              className="rm-btn rm-btn-primary rm-login-submit"
              disabled={busy}
            >
              {busy ? (
                <>
                  <span className="rm-spinner" aria-hidden="true" />
                  <span>{t("Signing in…", "登录中…")}</span>
                </>
              ) : (
                t("Sign in", "登录")
              )}
            </button>
          </form>
        </div>
      </main>
    </div>
  );
}

export function RemoteWorkspace() {
  const [locale, setLocale] = useState<WorkspaceLocale>(() =>
    storedLocale(window.localStorage, navigator.languages),
  );

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  function toggleLocale() {
    const next: WorkspaceLocale = locale === "en" ? "zh-CN" : "en";
    storeLocale(window.localStorage, next);
    setLocale(next);
  }

  return (
    <LocaleProvider locale={locale}>
      <WorkspaceShell toggleLocale={toggleLocale} />
    </LocaleProvider>
  );
}
