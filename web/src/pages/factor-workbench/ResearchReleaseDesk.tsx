import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { request } from "../../api/client";
import ResearchEvidenceViews from "./ResearchEvidenceViews";
import "./research-release.css";

type Surface = "daily" | "agent";
type Decision = "approve" | "pause" | "revoke";
type PermissionState = "unapproved" | "approved" | "paused" | "revoked";
type ReleaseEvent = { action: string; at: string; actor: string; reason?: string | null; surface?: string | null };
type HistoricalSource = { path: string; locator: string };

export type ResearchRelease = {
  id: string;
  version: string;
  title: string;
  stage: string;
  stage_label: string;
  next_step: string;
  mechanism: string;
  universe: string;
  benchmark: string;
  expected: string;
  actual: string;
  verdict?: string | null;
  verdict_label?: string | null;
  limits: string[];
  historical_sources: HistoricalSource[];
  permissions: Record<Surface, boolean>;
  permission_states: Record<Surface, PermissionState>;
  approval_eligible: boolean;
  revision: number;
  history: ReleaseEvent[];
};

type ReleaseFeed = { items: ResearchRelease[]; approval_ready: boolean };
type Filter = "all" | "pending" | "revoked";
type DecisionRequest = {
  item: ResearchRelease;
  surface: Surface;
  decision: Decision;
  requestId: string;
};

export const releaseQueryKey = ["research-releases"];
const releaseQuery = [...releaseQueryKey, "research"];
const surfaces: Surface[] = ["daily", "agent"];
const surfaceText = {
  daily: { title: "日常看板使用", detail: "允许这个版本进入日常看盘和提醒。" },
  agent: { title: "全部 AI 助手共用", detail: "允许所有接入的 AI 助手把这个版本作为日常判断依据。" },
};
const decisionText = { approve: "批准", pause: "暂停", revoke: "撤回" };
const permissionText = { unapproved: "未批准", approved: "已批准", paused: "已暂停", revoked: "已撤回" };
const eventText: Record<string, string> = {
  imported: "登记已有研究",
  create: "登记研究版本",
  lock_plan: "锁定研究计划",
  record_test: "记录历史验证",
  record_review: "记录证据审阅",
  record_forward: "记录后续观察",
  request_approval: "提交本人确认",
  approve: "本人批准",
  pause: "本人暂停",
  revoke: "本人撤回",
};
const releaseStages = [
  { label: "提案", events: ["imported", "create", "preflight"] },
  { label: "锁定方案", events: ["lock_plan"] },
  { label: "历史检验", events: ["record_test"] },
  { label: "独立复核", events: ["record_review"] },
  { label: "前向观察", events: ["record_forward"] },
  { label: "本人审批", events: ["request_approval", "approve", "pause", "revoke"] },
];
const permissionStates = Object.keys(permissionText);
const beijingTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

const object = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === "object" && !Array.isArray(value));
const releaseKey = (item: ResearchRelease) => JSON.stringify([item.id, item.version]);

export function researchReleaseHref(id: string, version: string, showEvidence = false): string {
  const params = new URLSearchParams({ wb: "progress", release: id, releaseVersion: version });
  if (showEvidence) params.set("releaseEvidence", "open");
  return `/factors?${params}#rr-title`;
}

function isResearchRelease(value: unknown): value is ResearchRelease {
  if (!object(value)) return false;
  const { permissions, permission_states: states, limits, history, revision } = value;
  return ["id", "version", "title", "stage", "stage_label", "next_step", "mechanism", "universe", "benchmark", "expected", "actual"]
    .every(field => typeof value[field] === "string")
    && Boolean(value.id && value.version && value.title)
    && (value.verdict == null || typeof value.verdict === "string")
    && (value.verdict_label == null || typeof value.verdict_label === "string")
    && typeof value.approval_eligible === "boolean"
    && typeof revision === "number" && Number.isInteger(revision) && revision >= 0
    && object(permissions) && object(states)
    && surfaces.every(surface => typeof permissions[surface] === "boolean" && permissionStates.includes(String(states[surface])))
    && Array.isArray(limits) && limits.every(limit => typeof limit === "string")
    && Array.isArray(value.historical_sources) && value.historical_sources.every(source => object(source)
      && typeof source.path === "string" && typeof source.locator === "string")
    && Array.isArray(history) && history.every(event => object(event)
      && typeof event.action === "string" && typeof event.at === "string" && typeof event.actor === "string"
      && (event.reason == null || typeof event.reason === "string")
      && (event.surface == null || typeof event.surface === "string"));
}

export async function loadResearchReleases(signal?: AbortSignal, surface: "research" | "daily" = "research"): Promise<ReleaseFeed> {
  const value = await request<unknown>(`/research-releases?surface=${surface}`, { signal, cache: "no-store" });
  if (!object(value) || typeof value.approval_ready !== "boolean" || !Array.isArray(value.items)
    || !value.items.every(isResearchRelease) || new Set(value.items.map(releaseKey)).size !== value.items.length) {
    throw new Error("研究版本资料不完整。");
  }
  return { items: value.items, approval_ready: value.approval_ready };
}

export function availableDecisions(item: ResearchRelease, surface: Surface): Decision[] {
  if (item.stage === "superseded") return [];
  switch (item.permission_states[surface]) {
    case "unapproved": return item.approval_eligible ? ["approve"] : [];
    case "approved": return ["pause", "revoke"];
    case "paused": return item.approval_eligible ? ["approve", "revoke"] : ["revoke"];
    case "revoked": return [];
  }
}

export function filterReleases(items: ResearchRelease[], filter: Filter): ResearchRelease[] {
  if (filter === "pending") {
    return items.filter(item => surfaces.some(surface =>
      item.permission_states[surface] === "unapproved" && availableDecisions(item, surface).includes("approve")));
  }
  if (filter === "revoked") return items.filter(item => surfaces.some(surface => item.permission_states[surface] === "revoked"));
  return items;
}

export async function recordResearchDecision(input: DecisionRequest, reason: string): Promise<ResearchRelease> {
  const { item, surface, decision, requestId } = input;
  if (!availableDecisions(item, surface).includes(decision)) throw new Error("当前状态不支持这项操作。");
  const path = `/research-releases/${encodeURIComponent(item.id)}/${encodeURIComponent(item.version)}/decision`;
  const result = await request<unknown>(path, {
    method: "POST",
    body: JSON.stringify({
      surface, decision, expected_revision: item.revision, request_id: requestId,
      reason: reason.trim() || `本人${decisionText[decision]}${surfaceText[surface].title}`,
    }),
  });
  if (!object(result) || !isResearchRelease(result.item) || releaseKey(result.item) !== releaseKey(item)) {
    throw new Error("操作回执未能核对。");
  }
  return result.item;
}

function DecisionDialog({ input, busy, error, onCancel, onConfirm }: {
  input: DecisionRequest;
  busy: boolean;
  error: string;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  const title = decisionText[input.decision];
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!busy) onConfirm(String(new FormData(event.currentTarget).get("reason") || ""));
  };
  return <dialog ref={ref} className="rr-dialog" aria-labelledby="rr-confirm-title"
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <form onSubmit={submit} aria-busy={busy}>
      <h4 id="rr-confirm-title">确认{title}当前用途</h4>
      <dl className="rr-confirm-target">
        <div><dt>对象</dt><dd>{input.item.title}</dd></div>
        <div><dt>版本</dt><dd>{input.item.version}</dd></div>
        <div><dt>用途</dt><dd>{surfaceText[input.surface].title}</dd></div>
      </dl>
      <p>{input.decision === "revoke" ? "这个版本的该项用途撤回后，要用新版本才能重新申请。" : "这次只改变以上用途。"}</p>
      <label className="rr-reason"><span>说明（可选）</span><textarea name="reason" rows={2} minLength={2} maxLength={240} disabled={busy} /></label>
      <p className="rr-muted">确认后由本机系统核验身份。</p>
      {error && <p className="rr-message rr-message-warn" role="alert">{error}</p>}
      <div className="rr-dialog-actions">
        <button type="button" onClick={onCancel} disabled={busy} autoFocus>取消</button>
        <button type="submit" className="rr-primary" disabled={busy}>{busy ? "等待本机认证…" : `确认${title}并认证`}</button>
      </div>
    </form>
  </dialog>;
}

function ReleaseHistory({ events }: { events: ReleaseEvent[] }) {
  if (!events.length) return null;
  return <details className="rr-history">
    <summary>查看版本记录</summary>
    <ol>{[...events].reverse().map(renderEvent)}</ol>
  </details>;
}

function renderEvent(event: ReleaseEvent, index: number) {
  const date = new Date(event.at);
  const visibleTime = /^\d{4}-\d{2}-\d{2}$/.test(event.at) ? event.at
    : Number.isNaN(date.getTime()) ? "时间待核" : beijingTime.format(date);
  const purpose = event.surface === "daily" || event.surface === "agent" ? surfaceText[event.surface].title : "";
  return <li key={`${event.at}-${index}`}><time dateTime={event.at}>{visibleTime}</time>
    <span>{eventText[event.action] || "状态更新"}{purpose && ` · ${purpose}`}{event.reason && ` · ${event.reason}`}</span>
  </li>;
}

function currentReleaseStep(item: ResearchRelease): [number, string] {
  switch (item.stage) {
    case "idea": return [1, "待锁定"];
    case "plan_locked": return [2, "待检验"];
    case "tested": return item.verdict === "PASSED_STAGE"
      ? [3, item.history.some(event => event.action === "record_review") ? "待再核对" : "待复核"]
      : [2, item.verdict_label || "待核对结果"];
    case "reviewed": return [4, item.history.some(event => event.action === "record_forward") ? "已有观察记录" : "待观察"];
    case "forward": return [5, "待提交"];
    case "awaiting_approval": return [5, item.approval_eligible ? "待本人确认" : "待核对证据"];
    case "released": return [5, "有用途已批准"];
    case "paused": return [5, "已暂停"];
    case "revoked": return [5, "已撤回"];
    default: return [-1, ""];
  }
}

function ReleaseStageStrip({ item }: { item: ResearchRelease }) {
  const [current, currentStatus] = currentReleaseStep(item);
  return <ol className="rr-stage-strip" aria-label="版本推进阶段">
    {releaseStages.map(({ label, events }, index) => {
      const active = index === current;
      const recorded = index === 0 || (current === -1
        ? item.history.some(event => events.includes(event.action))
        : index < current);
      const status = active ? `当前 · ${currentStatus}` : recorded
        ? (index === 0 ? "已登记" : "已记录")
        : (current === -1 ? "未记录" : "未到此步");
      return <li key={label} aria-current={active ? "step" : undefined} data-recorded={recorded}>
        <strong>{label}</strong><span>{status}</span>
      </li>;
    })}
  </ol>;
}

export default function ResearchReleaseDesk() {
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const releases = useQuery({
    queryKey: releaseQuery, queryFn: ({ signal }) => loadResearchReleases(signal), retry: false,
  });
  const [filter, setFilter] = useState<Filter>("all");
  const [confirmation, setConfirmation] = useState<DecisionRequest | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const actionButton = useRef<HTMLButtonElement | null>(null);
  const visible = filterReleases(releases.data?.items ?? [], filter);
  const target = params.get("release");
  const version = params.get("releaseVersion");
  const linkedRelease = target && version ? releases.data?.items.find(entry => entry.id === target && entry.version === version) : null;
  const missingLink = Boolean(releases.isSuccess && target && version && !linkedRelease);
  const item = missingLink ? undefined : linkedRelease && visible.includes(linkedRelease) ? linkedRelease : visible[0];
  const canAuthenticate = Boolean(releases.data?.approval_ready && !releases.isError);

  function selectVersion(entry: ResearchRelease) {
    setParams(previous => {
      const next = new URLSearchParams(previous);
      next.set("release", entry.id);
      next.set("releaseVersion", entry.version);
      next.delete("releaseEvidence");
      return next;
    }, { replace: true });
  }

  function closeDialog() {
    setConfirmation(null);
    setError("");
    requestAnimationFrame(() => actionButton.current?.focus());
  }

  const update = useMutation({
    mutationFn: ({ input, reason }: { input: DecisionRequest; reason: string }) => recordResearchDecision(input, reason),
    onMutate: () => client.cancelQueries({ queryKey: releaseQuery }),
    onSuccess: (changed, { input }) => {
      client.setQueryData<ReleaseFeed>(releaseQuery, previous => previous && ({
        ...previous,
        items: previous.items.map(entry => releaseKey(entry) === releaseKey(changed) ? changed : entry),
      }));
      setNotice(`${changed.title} ${changed.version} · ${surfaceText[input.surface].title}已${decisionText[input.decision]}。`);
      closeDialog();
      void client.invalidateQueries({ queryKey: releaseQueryKey });
    },
    onError: (failure: Error & { status?: number }) => {
      if (failure.status === 409) {
        closeDialog();
        setNotice("版本或用途状态有变化。页面正在重新读取，请核对后再确认。");
        void client.invalidateQueries({ queryKey: releaseQuery });
        return;
      }
      if (failure.status === 401 || failure.status === 403) {
        setError("本机身份未通过核验。请在这台 Mac 上重试。");
      } else if (failure.status === 503) {
        setError("本机身份核验暂不可用。");
      } else {
        setError("暂时无法核对操作结果。可以重试，或取消后重新查看用途状态。");
      }
    },
  });

  return <section className="rr-desk" aria-labelledby="rr-title">
    <div className="rr-head">
      <div><h3 id="rr-title">研究版本与采用审批</h3><p>先对照预期和实测。日常看板与全部 AI 助手的使用许可由本人分开确认。</p></div>
      {Boolean(releases.data?.items.length) && <label className="rr-filter">
        <span>筛选版本</span>
        <select value={filter} onChange={event => setFilter(event.target.value as Filter)}>
          <option value="all">全部</option><option value="pending">待我确认</option><option value="revoked">有用途已撤回</option>
        </select>
      </label>}
    </div>
    {notice && <p className="rr-message" role="status">{notice}</p>}
    {releases.isPending && <p className="rr-message" role="status">正在读取研究版本…</p>}
    {releases.isError && <p className="rr-message rr-message-warn" role="alert">
      暂时无法核对版本和权限。 <button type="button" onClick={() => void releases.refetch()}>重新读取</button>
    </p>}
    {missingLink && <p className="rr-message rr-message-warn" role="alert">所选版本未能核对。 <button type="button" onClick={() => {
      setFilter("all");
      setParams(previous => {
        const next = new URLSearchParams(previous);
        ["release", "releaseVersion", "releaseEvidence"].forEach(key => next.delete(key));
        return next;
      }, { replace: true });
    }}>查看已登记版本</button></p>}
    {releases.isSuccess && !item && !missingLink && <p className="rr-message">
      {releases.data.items.length ? "这个筛选范围没有版本。" : "还没有登记需要审批的研究版本。"}
    </p>}
    {item && <div className="rr-body">
      <div className="rr-versions" aria-label="研究版本">
        {visible.map(entry => <button key={releaseKey(entry)} type="button" aria-pressed={releaseKey(item) === releaseKey(entry)}
          onClick={() => selectVersion(entry)}><strong>{entry.title}</strong><span>{entry.version} · {entry.stage_label}</span></button>)}
      </div>
      <article className="rr-record">
        <div className="rr-record-head"><div><h4>{item.title}</h4><p>版本 {item.version}</p></div><span className="rr-stage">{item.stage_label}</span></div>
        <ReleaseStageStrip item={item} />
        <p className="rr-next"><strong>下一步</strong> {item.next_step || "等待补充。"} </p>
        <dl className="rr-context">
          <div><dt>研究设想</dt><dd>{item.mechanism || "待记录"}</dd></div>
          <div><dt>适用范围</dt><dd>{item.universe || "待记录"}</dd></div>
          <div><dt>比较基准</dt><dd>{item.benchmark || "待记录"}</dd></div>
        </dl>
        <div className="rr-results">
          <section><h5>事先预期</h5><p>{item.expected || "待记录"}</p></section>
          <section><h5>实际观察</h5><p>{item.actual || "尚无实测结果"}</p></section>
        </div>
        {item.limits.length > 0 && <details className="rr-limits"><summary>限制与缺口</summary>
          <ul>{item.limits.map((limit, index) => <li key={index}>{limit}</li>)}</ul>
        </details>}
        <ResearchEvidenceViews key={releaseKey(item)} item={item} startOpen={item === linkedRelease && params.get("releaseEvidence") === "open"} />
        <div className="rr-permissions">
          {!canAuthenticate && surfaces.some(surface => availableDecisions(item, surface).length > 0)
            && <p className="rr-muted">本机身份核验就绪后可以确认用途。</p>}
          {surfaces.map(surface => {
            const state = item.permission_states[surface];
            return <section className="rr-permission" key={surface}>
              <div><h5>{surfaceText[surface].title}</h5><p>{surfaceText[surface].detail}</p></div>
              <div className="rr-permission-actions">
                <span className="rr-permission-state" data-active={item.permissions[surface]}>{state === "approved" && !item.permissions[surface] ? "已批准，当前停用" : permissionText[state]}</span>
                {availableDecisions(item, surface).map(decision => <button type="button" key={decision} disabled={!canAuthenticate || update.isPending}
                  aria-label={`${decisionText[decision]}${surfaceText[surface].title}`}
                  onClick={event => {
                    actionButton.current = event.currentTarget;
                    setError("");
                    setConfirmation({ item, surface, decision, requestId: crypto.randomUUID() });
                  }}>{state === "paused" && decision === "approve" ? "重新批准" : decisionText[decision]}</button>)}
              </div>
            </section>;
          })}
        </div>
        <ReleaseHistory events={item.history} />
      </article>
    </div>}
    {confirmation && <DecisionDialog key={confirmation.requestId} input={confirmation} busy={update.isPending} error={error}
      onCancel={closeDialog} onConfirm={reason => update.mutate({ input: confirmation, reason })} />}
  </section>;
}
