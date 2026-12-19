import { useEffect, useRef, useState, type FormEvent } from "react";

import { Field, fieldClass } from "@/components/Field";
import { RefreshButton } from "@/components/RefreshButton";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { LocaleProvider, useLocale, useLocaleText } from "@/LocaleProvider";
import { storedLocale, storeLocale, type WorkspaceLocale } from "@/localization";
import {
  API, PAGE, createClient, replayId, type RemoteCatalog, type RemoteClient, type RemoteJob,
} from "./client";
import { heading, JobDetails, JobSummary, panel, Status } from "./JobDetails";
import { kindName, NewJob } from "./NewJob";
import { RtcPlayer } from "./RtcPlayer";

interface Session {
  client: RemoteClient;
  catalog: RemoteCatalog;
}

function Workbench({ client, catalog }: Session) {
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
  const details = useRef<HTMLDivElement>(null);
  const selectedId = selected?.id;
  const canCreate = catalog.tasks.some((task) => task.assets.length > 0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function refresh() {
      try {
        const result = await client.list(page, signal);
        const current = result.jobs.slice(0, PAGE);
        // A busy project may push a selected run onto another page.
        const active = selectedId
          ? current.find((job) => job.id === selectedId) ?? await client.get(selectedId, signal)
          : current[0];
        if (signal.aborted) return;
        setJobs(current);
        setSelected(active);
        setMore(result.jobs.length > PAGE);
        setFailed(false);
      } catch {
        if (!signal.aborted) setFailed(true);
      } finally {
        if (!signal.aborted) {
          setLoading(false);
          timer = window.setTimeout(refresh, document.hidden ? 15000 : 4000);
        }
      }
    }
    void refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [client, page, revision, selectedId]);

  function refresh() {
    setLoading(true);
    setRevision((r) => r + 1);
  }

  function changePage(next: number) {
    setJobs([]);
    setSelected(undefined);
    setPage(next);
    refresh();
  }

  function select(job: RemoteJob) {
    setSelected(job);
    if (window.matchMedia("(max-width: 767px)").matches) {
      requestAnimationFrame(() => details.current?.scrollIntoView({ block: "start" }));
    }
  }

  function created(job: RemoteJob) {
    setCreating(false);
    setPage(0);
    setJobs((old) => [job, ...old.filter((entry) => entry.id !== job.id)].slice(0, PAGE));
    select(job);
    refresh();
  }

  return (
    <main className="mx-auto grid w-full max-w-[1280px] gap-3 px-3 py-3 sm:px-6">
      <header className="flex min-w-0 items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <h1 className="text-lg font-semibold wrap-anywhere">{catalog.project}</h1>
          <p className="text-xs wrap-anywhere text-muted-foreground">{catalog.subject}</p>
        </div>
        <Button variant="primary" className="min-h-10 shrink-0 gap-2" disabled={!canCreate} onClick={() => setCreating(true)}>
          <span aria-hidden className="text-lg leading-none">+</span>{t("New job", "新建任务")}
        </Button>
      </header>
      {!canCreate && <p className="text-sm text-muted-foreground">{t("No tasks with assigned assets.", "没有已分配资产的任务。")}</p>}
      <div className="grid min-w-0 items-start gap-3 md:gap-4 md:grid-cols-[minmax(280px,0.8fr)_minmax(0,1.35fr)]">
        <section className={panel + " overflow-hidden"} aria-label={t("Jobs", "任务")}>
          <div className="flex items-center justify-between gap-2 border-b border-border-subtle px-4 py-1.5">
            <h2 className={heading}>{t("Jobs", "任务")}</h2>
            <RefreshButton label={t("Refresh jobs", "刷新任务")} className="size-9" busy={loading} onClick={refresh} />
          </div>
          {failed && (
            <p role="alert" className="bg-warning-muted px-4 py-2 text-xs text-warning">
              {t("Could not refresh. Retrying automatically.", "刷新失败，正在自动重试。")}
            </p>
          )}
          {!jobs.length && !failed && (
            <div className="grid min-h-36 place-items-center p-5 text-center text-sm text-muted-foreground">
              {loading ? t("Loading jobs…", "正在加载任务…") : t("No jobs yet", "暂无任务")}
            </div>
          )}
          <ul className="max-h-[20dvh] divide-y divide-border-subtle overflow-y-auto md:max-h-[calc(100dvh-250px)]">
            {jobs.map((job) => (
              <li key={job.id}>
                <button
                  type="button"
                  className="grid w-full cursor-pointer gap-1.5 border-l-[3px] border-transparent px-4 py-2.5 text-left hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-ring aria-pressed:border-primary aria-pressed:bg-accent"
                  aria-pressed={selectedId === job.id}
                  onClick={() => select(job)}
                >
                  <div className="flex min-w-0 items-center justify-between gap-2">
                    <span className="min-w-0 truncate text-sm font-medium">{kindName(job.kind, t)} · {job.asset_id}</span>
                    <Status job={job} />
                  </div>
                  <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground tabular-nums">
                    <span className="truncate">{new Date(job.created_at * 1000).toLocaleString(locale, {
                      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
                    })}</span>
                    <span className="truncate font-mono">{job.id.slice(0, 8)}</span>
                  </div>
                  {(job.status === "running" || job.status === "cancelling") && (
                    <div className="flex items-center gap-2">
                      <div className="h-1 flex-1 overflow-hidden rounded-full bg-border-subtle">
                        <div className="h-full rounded-full bg-primary" style={{ width: job.progress * 100 + "%" }} />
                      </div>
                      <span className="text-xs text-primary tabular-nums">{Math.round(job.progress * 100)}%</span>
                    </div>
                  )}
                </button>
              </li>
            ))}
          </ul>
          {(page > 0 || more) && (
            <div className="flex items-center justify-between gap-2 border-t border-border-subtle p-2">
              <Button disabled={!page || loading} onClick={() => changePage(page - 1)}>{t("Previous", "上一页")}</Button>
              <span className="text-xs tabular-nums">{page + 1}</span>
              <Button disabled={!more || loading} onClick={() => changePage(page + 1)}>{t("Next", "下一页")}</Button>
            </div>
          )}
        </section>
        <div ref={details} className={panel + " grid scroll-mt-2 divide-y divide-border-subtle empty:hidden"}>
          {selected && <JobSummary job={selected} />}
          {catalog.rtc && (
            <section className="min-w-0 p-3 sm:p-4" aria-label={t("Motion preview", "动作预览")}>
              <RtcPlayer
                locale={locale}
                fetcher={client.authorized}
                baseUrl={API + "/rtc"}
                jobScene={replayId(catalog, selected)}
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
              onChanged={(entry) => {
                setSelected((current) => current?.id === entry.id ? entry : current);
                setJobs((list) => list.map((item) => item.id === entry.id ? entry : item));
                refresh();
              }}
            />
          )}
        </div>
      </div>
      {creating && (
        <NewJob catalog={catalog} client={client} onCreated={created} onClose={() => setCreating(false)} />
      )}
    </main>
  );
}

function WorkspaceShell({ toggleLocale }: { toggleLocale: () => void }) {
  const t = useLocaleText();
  const [session, setSession] = useState<Session>();
  const current = useRef<RemoteClient | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<"credentials" | "network" | "expired">();
  useEffect(() => () => current.current?.close(), []);

  function signOut() {
    current.current?.close();
    current.current = null;
    setSession(undefined);
    setError(undefined);
  }

  async function signIn(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = e.currentTarget;
    const token = String(new FormData(form).get("token") || "").trim();
    form.reset();
    if (!token) return;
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
      current.current = null;
      setError(err instanceof ApiError && [401, 403].includes(err.status) ? "credentials" : "network");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="h-dvh overflow-y-auto bg-background text-sm text-foreground">
      <header className="border-b border-border-subtle bg-surface">
        <div className="mx-auto flex min-h-14 max-w-[1280px] items-center gap-2 px-3 sm:px-6">
          <img className="size-6 object-contain" src="/hhtools-robot.svg" alt="" />
          <span className="text-base font-bold">HHTOOLS</span>
          <span className="border-l border-border pl-2 text-sm text-muted-foreground max-[365px]:sr-only">{t("Remote", "远程")}</span>
          <div className="flex-1" />
          <Button className="min-h-10 px-2" variant="ghost" onClick={toggleLocale}>{t("中文", "English")}</Button>
          {session && <Button className="min-h-10" onClick={signOut}>{t("Sign out", "退出")}</Button>}
        </div>
      </header>
      {session ? <Workbench {...session} /> : (
        <main className="mx-auto flex min-h-[calc(85dvh-56px)] max-w-[430px] items-center px-4 py-10">
          <form
            onSubmit={signIn}
            className={panel + " grid w-full gap-5 p-6 shadow-[0_4px_16px_rgba(2,18,46,0.04)] sm:p-8"}
            autoComplete="off"
          >
            <h1 className="text-xl font-semibold">{t("Remote workspace", "远程工作台")}</h1>
            <Field label={t("Access token", "访问令牌")}>
              <input
                className={fieldClass + " min-h-11 text-base"}
                type="password" name="token" required disabled={busy}
                autoComplete="off" spellCheck={false} autoCapitalize="none"
              />
            </Field>
            {error && (
              <p role="alert" className="text-sm text-danger">
                {error === "credentials" ? t("Invalid or expired user token.", "用户令牌无效或已过期。")
                  : error === "expired" ? t("Session expired. Sign in again.", "会话已过期，请重新登录。")
                  : t("Unable to reach the workspace.", "无法连接工作台。")}
              </p>
            )}
            <Button variant="primary" type="submit" disabled={busy} className="min-h-11 text-sm">
              {busy ? t("Signing in…", "正在登录…") : t("Sign in", "登录")}
            </Button>
            <p className="text-xs text-muted-foreground">{t("Reloading or signing out clears your token.", "刷新页面或退出会清除令牌。")}</p>
          </form>
        </main>
      )}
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
    const next = locale === "en" ? "zh-CN" : "en";
    storeLocale(window.localStorage, next);
    setLocale(next);
  }

  return (
    <LocaleProvider locale={locale}>
      <WorkspaceShell toggleLocale={toggleLocale} />
    </LocaleProvider>
  );
}
