import { useEffect, useState } from "react";
import FundForwardLedgerPanel from "../../components/FundForwardLedgerPanel";
import SemiconductorCycleCard from "../../components/SemiconductorCycleCard";
import { MacroSignalRelationPanel } from "../../components/SignalRelationDrawer";
import type { ResearchRelease } from "./ResearchReleaseDesk";
import { sourceHref } from "./metrics";

const repairReport = "docs/experiments/factor-process-repair-2026-12-01.md";
const fundStudy = "docs/experiments/fund-selection-final-exam-2024-2026-2026-11-25.md";

function HistoricalSourceLinks({ item }: { item: ResearchRelease }) {
  const sources = item.historical_sources.flatMap(source => {
    const href = source.path.endsWith(".md") ? sourceHref(source.path) : null;
    return href ? [{ href, label: source.locator }] : [];
  });
  if (item.version === "v1") {
    if (["cn6-full-lit", "breadth-funding-conflict", "fund-selection-forward", "semiconductor-capital-cycle"].includes(item.id)) {
      sources.push({ href: sourceHref(repairReport)!, label: "查看证据核查与更正" });
    }
    if (item.id === "fund-selection-forward") {
      sources.push({ href: sourceHref(fundStudy)!, label: "查看选基方法与历史检验" });
    }
  }
  const links = [...new Map(sources.map(source => [source.href, source])).values()];
  return links.length > 0 && <ul>{links.map(source => <li key={source.href}><a href={source.href}>{source.label}</a></li>)}</ul>;
}

function SignalRelationsResearch() {
  const [focus, setFocus] = useState("breadth_cn_extreme_low");
  return <>
    <p className="rr-muted">以下是现行读数的关系说明。原验证期间和可用范围见上方报告。</p>
    <label className="rr-filter"><span>查看现行关系</span>
      <select value={focus} onChange={event => setFocus(event.target.value)}>
        <option value="breadth_cn_extreme_low">全市场涨跌广度</option>
        <option value="funding_cn_extreme_cold">融资参与程度</option>
      </select>
    </label>
    <MacroSignalRelationPanel focusKey={focus} />
  </>;
}

export default function ResearchEvidenceViews({ item, startOpen }: { item: ResearchRelease; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen);
  useEffect(() => { if (startOpen) setOpen(true); }, [startOpen]);
  const pilot = item.version === "v1" ? item.id : "";
  const isFund = pilot === "fund-selection-forward";
  const isSemi = pilot === "semiconductor-capital-cycle";
  const isConflict = pilot === "breadth-funding-conflict";
  const hasReports = item.historical_sources.some(source => source.path.endsWith(".md"));
  if (!hasReports && !isFund && !isSemi && !isConflict) return null;

  const summary = isFund ? "查看基金分析与固定名单账本"
    : isSemi ? "查看行业走势、产能与估值图"
    : isConflict ? "查看历史对比与现行读数关系"
    : "查看历史表现与更正依据";
  return <details className="rr-evidence" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{summary}</summary>
    {open && <div className="rr-evidence-body">
      <HistoricalSourceLinks item={item} />
      {isFund && <FundForwardLedgerPanel readOnly />}
      {isSemi && <>
        <p className="rr-muted">当前曲线为修订值。逐次发布从2022年8月才可核。</p>
        <SemiconductorCycleCard />
      </>}
      {isConflict && <SignalRelationsResearch />}
    </div>}
  </details>;
}
