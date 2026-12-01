import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  loadResearchReleases,
  releaseQueryKey,
  researchReleaseHref,
  type ResearchRelease,
} from "../pages/factor-workbench/ResearchReleaseDesk";

export function dailyResearchVersions(items: ResearchRelease[]) {
  return items.filter(item => item.permissions.daily === true && item.permission_states.daily === "approved");
}

export default function ResearchReleaseDaily() {
  const query = useQuery({
    queryKey: [...releaseQueryKey, "daily"],
    queryFn: ({ signal }) => loadResearchReleases(signal, "daily"),
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: 30_000,
    retry: false,
  });
  const fresh = query.isSuccess && query.isFetchedAfterMount;
  const versions = fresh ? dailyResearchVersions(query.data.items) : [];
  if (!versions.length) {
    const status = query.isError ? "暂时无法核对研究展示权限" : fresh ? "暂无本人批准展示的研究" : "正在核对研究展示权限";
    return <p className="wb-card rr-daily">{status} · <Link to="/factors?wb=progress#rr-title">查看研究进度</Link></p>;
  }

  return <section className="wb-card rr-daily" aria-label="可供日常参考的研究">
    <div className="wb-card-head"><h2>已批准供日常参考的研究</h2></div>
    <ul>{versions.map(item => <li key={`${item.id}:${item.version}`}>
      <div>
        <strong>{item.title}</strong> <span className="wb-card-sub">版本 {item.version}</span>
        <p>{item.actual}</p>
      </div>
      <Link to={researchReleaseHref(item.id, item.version)} className="wb-btn">看研究依据</Link>
    </li>)}</ul>
  </section>;
}
