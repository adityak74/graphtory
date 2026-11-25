import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { DONE, FINISHED, runQuery, runsQuery, type RunView } from "../api";
import { Graph } from "./Graph";
import { StatusBadge } from "./StatusBadge";

const MAX = 24; // ponytail: newest 24 runs; paginate when someone has more than that

const progress = (run?: RunView) =>
  run ? `${run.plan.nodes.filter((n) => DONE.has(run.states[n.id] ?? "")).length} of ${run.plan.nodes.length} steps` : "";

export function Dashboard() {
  const { data: runs, isPending } = useQuery(runsQuery);
  const shown = (runs ?? []).slice().reverse().slice(0, MAX);
  const views = useQueries({ queries: shown.map((r) => runQuery(r.run_id)) });
  const view = (id: string) => views[shown.findIndex((r) => r.run_id === id)]?.data;

  if (isPending) return <p className="dim">Loading</p>;
  if (!shown.length) {
    return (
      <div className="empty">
        <h1>No runs yet</h1>
        <p>
          Start one with <code>graphtory run</code> or <code>graphtory plan</code> and it appears here as soon as it starts
        </p>
      </div>
    );
  }
  const live = shown.filter((r) => !FINISHED.has(r.status));
  const done = shown.filter((r) => FINISHED.has(r.status));
  return (
    <div className="page">
      <div className="head">
        <h1>Runs</h1>
        <div className="meta">
          {live.length} live, {done.length} finished
        </div>
      </div>
      {!!live.length && (
        <div className="grid">
          {live.map((r) => {
            const run = view(r.run_id);
            return (
              <Link key={r.run_id} to="/runs/$runId" params={{ runId: r.run_id }} className="card tile">
                <div className="row">
                  <strong>{r.title}</strong>
                  <StatusBadge state={r.status} />
                </div>
                <div className="sub small">
                  <code>{r.run_id}</code> {progress(run) && `· ${progress(run)}`}
                </div>
                {run ? <Graph run={run} /> : <p className="dim">Loading</p>}
              </Link>
            );
          })}
        </div>
      )}
      {!!done.length && (
        <div className="section">
          <h2>Finished</h2>
          <div className="list">
            {done.map((r) => (
              <Link key={r.run_id} to="/runs/$runId" params={{ runId: r.run_id }} className="item">
                <span className="t">{r.title}</span>
                <StatusBadge state={r.status} />
                <span className="r">{progress(view(r.run_id))}</span>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
