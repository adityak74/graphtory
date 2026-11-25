import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { DONE, runQuery } from "../api";
import FluidOrb from "@/components/ui/fluid-orb";
import { EventsTable } from "./EventsTable";
import { Graph } from "./Graph";
import { NodePanel } from "./NodePanel";
import { kindOf, ORB_HEX, ORB_SPEED, StatusBadge } from "./StatusBadge";

const route = getRouteApi("/runs/$runId");

export function RunPage() {
  const { runId } = route.useParams();
  const { node } = route.useSearch();
  const navigate = route.useNavigate();
  const { data: run, isPending, isError } = useQuery(runQuery(runId));

  if (isPending) return <p className="dim pad">Loading…</p>;
  if (isError || !run) {
    return (
      <div className="empty">
        <h2>Run not found</h2>
        <p>
          <code>{runId}</code> is not in this projection.
        </p>
      </div>
    );
  }
  const total = run.plan.nodes.length;
  const done = run.plan.nodes.filter((n) => DONE.has(run.states[n.id] ?? "")).length;
  return (
    <div className="run-page">
      <div className="head">
        <FluidOrb size={72} speed={ORB_SPEED[kindOf(run.status).cls] ?? 1} color={ORB_HEX[kindOf(run.status).cls]} aria-hidden className="orb" />
        <div className="title">
          <h2>{run.plan.title}</h2>
          <div className="meta">
            <StatusBadge state={run.status} />
            <code>{run.run_id}</code>
            <span className="dim">
              {done} of {total} nodes done
            </span>
          </div>
        </div>
        <div className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done} aria-label="Nodes done">
          <span style={{ width: `${(done / total) * 100}%` }} />
        </div>
      </div>
      <div className="cols">
        <section className="card">
          <h3>Graph</h3>
          <div className="scroll">
            <Graph run={run} selected={node} onSelect={(id) => navigate({ search: { node: id }, replace: true })} />
          </div>
        </section>
        <div className="stack">
          <NodePanel run={run} nodeId={node} />
          <EventsTable events={run.events} />
        </div>
      </div>
    </div>
  );
}
