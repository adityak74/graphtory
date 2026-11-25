import { queryOptions } from "@tanstack/react-query";

export type Signal = { id: string; description: string; command: string; timeout_s: number };
export type PlanNode = { id: string; kind: string; prompt: string; judge: boolean; locked: boolean; signals: Signal[] };
export type PlanEdge = { src: string; dst: string; when: string; max_loops: number | null };
export type RunSummary = { run_id: string; title: string; status: string };
export type RunEvent = { seq: number; type: string; node_id: string | null; data: Record<string, unknown> };
export type RunView = {
  run_id: string;
  status: string;
  plan: { title: string; nodes: PlanNode[]; edges: PlanEdge[] };
  states: Record<string, string>;
  outputs: Record<string, string>;
  events: RunEvent[];
};

const POLL_MS = 2000;
export const DONE = new Set(["pass", "approved"]);
export const FINISHED = new Set(["pass", "fail", "killed"]);

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  return res.json() as Promise<T>;
}

export const runsQuery = queryOptions({
  queryKey: ["runs"],
  queryFn: () => get<RunSummary[]>("/api/runs"),
  refetchInterval: POLL_MS,
});

// a finished run cannot change, so it stops polling
export const runQuery = (id: string) =>
  queryOptions({
    queryKey: ["run", id],
    queryFn: () => get<RunView>(`/api/runs/${encodeURIComponent(id)}`),
    refetchInterval: (q) => (q.state.data && FINISHED.has(q.state.data.status) ? false : POLL_MS),
  });
