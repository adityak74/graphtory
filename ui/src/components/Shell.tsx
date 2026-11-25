import { useQuery } from "@tanstack/react-query";
import { Link, Outlet } from "@tanstack/react-router";
import { LayoutGrid, TriangleAlert } from "lucide-react";
import { runsQuery } from "../api";
import { kindOf } from "./StatusBadge";

export function Shell() {
  const { data: runs, isError } = useQuery(runsQuery);
  return (
    <div className="shell">
      <header className="top">
        <strong>Graphtory</strong>
        <span className="dim">live board · refreshes every 2s</span>
      </header>
      {isError && (
        <div className="banner" role="alert">
          <TriangleAlert size={16} aria-hidden /> Can't reach the Graphtory server. Retrying…
        </div>
      )}
      <div className="body">
        <nav className="runs" aria-label="Runs">
          <Link to="/" className="run" activeOptions={{ exact: true }} activeProps={{ className: "run active" }}>
            <span className="run-title">
              <LayoutGrid size={14} aria-hidden />
              <span>Dashboard</span>
            </span>
            <small>all runs, live</small>
          </Link>
          {runs?.length === 0 && <p className="dim pad">No runs yet.</p>}
          {runs
            ?.slice()
            .reverse()
            .map((r) => {
              const { cls, Icon } = kindOf(r.status);
              return (
                <Link key={r.run_id} to="/runs/$runId" params={{ runId: r.run_id }} className="run" activeProps={{ className: "run active" }}>
                  <span className={`run-title ${cls}`}>
                    <Icon size={14} aria-hidden />
                    <span>{r.title}</span>
                  </span>
                  <small>
                    {r.run_id} · {r.status}
                  </small>
                </Link>
              );
            })}
        </nav>
        <main>
          <Outlet />
          <footer className="credit">
            Status orb by <a href="https://rareui.com" target="_blank" rel="noreferrer">Rare UI</a>
          </footer>
        </main>
      </div>
    </div>
  );
}
