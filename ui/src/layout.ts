import type { PlanEdge, PlanNode } from "./api";

export const NODE_W = 176;
export const NODE_H = 48;
const GAP_Y = 24;
const GAP_X = 32;
const ARC = 48;

export type Layout = {
  pos: Record<string, { x: number; y: number }>;
  width: number;
  height: number;
  loops: { edge: PlanEdge; offset: number }[];
};

/** Layers = longest path over forward edges; capped loop-back edges are drawn as arcs on the right. */
export function layout(nodes: PlanNode[], edges: PlanEdge[]): Layout {
  const depth: Record<string, number> = {};
  nodes.forEach((n) => (depth[n.id] = 0));
  const forward = edges.filter((e) => e.max_loops == null && e.src in depth && e.dst in depth);
  for (let i = 0; i < nodes.length; i++) forward.forEach((e) => (depth[e.dst] = Math.max(depth[e.dst], depth[e.src] + 1)));

  const row: Record<number, number> = {};
  const pos: Layout["pos"] = {};
  nodes.forEach((n) => {
    const d = depth[n.id];
    const i = (row[d] = (row[d] ?? -1) + 1);
    pos[n.id] = { x: 16 + i * (NODE_W + GAP_X), y: 16 + d * (NODE_H + GAP_Y) };
  });

  const loops = edges
    .filter((e) => e.max_loops != null && pos[e.src] && pos[e.dst])
    .map((edge, i) => ({ edge, offset: 40 + ARC * i }));
  const xs = Object.values(pos).map((p) => p.x);
  const ys = Object.values(pos).map((p) => p.y);
  return {
    pos,
    width: Math.max(...xs) + NODE_W + 40 + (loops.length ? ARC * loops.length + 90 : 0),
    height: Math.max(...ys) + NODE_H + 16,
    loops,
  };
}
