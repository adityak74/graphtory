import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { DONE, runQuery } from "../api";
import { EventsTable } from "./EventsTable";
import { Graph } from "./Graph";
import { NodePanel } from "./NodePanel";
import { StatusBadge } from "./StatusBadge";

const route = getRouteApi("/runs/$runId");

export function RunPage() {
  const { runId } = route.useParams();
  const { node } = route.useSearch();
  const navigate = route.useNavigate();
  const { data: run, isPending, isError } = useQuery(runQuery(runId));

  if (isPending) return <p className="dim">Loading</p>;
  if (isError || !run) {
    return (
      <div className="empty">
        <h1>Run not found</h1>
        <p>
          <code>{runId}</code> is not in this projection
        </p>
      </div>
    );
  }
  const total = run.plan.nodes.length;
  const done = run.plan.nodes.filter((n) => DONE.has(run.states[n.id] ?? "")).length;
  return (
    <div className="page">
      <div className="head">
        <h1>{run.plan.title}</h1>
        <div className="meta">
          <StatusBadge state={run.status} />
          <code>{run.run_id}</code>
          <span>
            {done} of {total} steps done
          </span>
        </div>
      </div>
      <div className="cols">
        <section className="card">
          <h2>Graph</h2>
          <div className="scroll">
            <Graph run={run} selected={node} onSelect={(id) => navigate({ search: { node: id }, replace: true })} />
          </div>
        </section>
        <NodePanel run={run} nodeId={node} />
      </div>
      <div className="section">
        <EventsTable events={run.events} />
      </div>
    </div>
  );
}
