import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { DONE, FINISHED, runQuery, runsQuery } from "../api";
import { Graph } from "./Graph";
import { StatusBadge } from "./StatusBadge";

const MAX = 24; // ponytail: newest 24 runs; paginate when someone has more than that live

export function Dashboard() {
  const { data: runs, isPending } = useQuery(runsQuery);
  // live runs first, then the newest finished ones
  const shown = (runs ?? [])
    .slice()
    .reverse()
    .sort((a, b) => Number(FINISHED.has(a.status)) - Number(FINISHED.has(b.status)))
    .slice(0, MAX);
  const views = useQueries({ queries: shown.map((r) => runQuery(r.run_id)) });

  if (isPending) return <p className="dim pad">Loading…</p>;
  if (!shown.length) {
    return (
      <div className="empty">
        <h2>No runs yet</h2>
        <p>
          Start one with <code>graphtory run</code> or <code>graphtory plan</code>; it appears here as soon as it starts.
        </p>
      </div>
    );
  }
  const live = shown.filter((r) => !FINISHED.has(r.status)).length;
  return (
    <div>
      <div className="head">
        <div className="title">
          <h2>Dashboard</h2>
          <div className="meta dim">
            {live} live · {shown.length - live} finished
          </div>
        </div>
      </div>
      <div className="grid">
        {shown.map((r, i) => {
          const run = views[i]?.data;
          const done = run ? run.plan.nodes.filter((n) => DONE.has(run.states[n.id] ?? "")).length : 0;
          const total = run?.plan.nodes.length ?? 0;
          return (
            <Link key={r.run_id} to="/runs/$runId" params={{ runId: r.run_id }} className="card tile">
              <div className="row">
                <strong>{r.title}</strong>
                <StatusBadge state={r.status} />
              </div>
              <div className="dim small">
                <code>{r.run_id}</code> {run && `· ${done} of ${total} nodes`}
              </div>
              {run ? <Graph run={run} /> : <p className="dim pad">Loading…</p>}
            </Link>
          );
        })}
      </div>
    </div>
  );
}
