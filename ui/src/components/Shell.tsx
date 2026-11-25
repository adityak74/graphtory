import { useQuery } from "@tanstack/react-query";
import { Link, Outlet } from "@tanstack/react-router";
import { LayoutGrid, TriangleAlert } from "lucide-react";
import { runsQuery } from "../api";
import { kindOf } from "./StatusBadge";

export function Shell() {
  const { data: runs, isError } = useQuery(runsQuery);
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">Graphtory</div>
        <Link to="/" className="nav" activeOptions={{ exact: true }} activeProps={{ className: "nav active" }}>
          <LayoutGrid size={16} strokeWidth={1.5} aria-hidden />
          <span className="t">Runs</span>
        </Link>
        {!!runs?.length && <div className="navlabel">Recent</div>}
        {runs
          ?.slice()
          .reverse()
          .map((r) => (
            <Link key={r.run_id} to="/runs/$runId" params={{ runId: r.run_id }} className="nav" activeProps={{ className: "nav active" }}>
              <span className={`status ${kindOf(r.status).cls}`} title={r.status}>
                <i className="dot" aria-hidden />
              </span>
              <span className="t">{r.title}</span>
            </Link>
          ))}
        <div className="navlabel faint small" style={{ marginTop: "auto" }}>
          Refreshes every 2 seconds
        </div>
      </aside>
      <div style={{ minWidth: 0 }}>
        {isError && (
          <div className="banner" role="alert">
            <TriangleAlert size={16} strokeWidth={1.5} aria-hidden /> Can't reach the Graphtory server. Retrying
          </div>
        )}
        <main className="main">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
