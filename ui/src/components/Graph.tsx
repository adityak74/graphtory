import type { RunView } from "../api";
import { layout, NODE_H, NODE_W } from "../layout";
import { kindOf } from "./StatusBadge";

/** Without onSelect it is a static thumbnail (the dashboard tile around it is the link). */
export function Graph({ run, selected, onSelect }: { run: RunView; selected?: string; onSelect?: (id: string) => void }) {
  const { nodes, edges } = run.plan;
  const l = layout(nodes, edges);
  const forward = edges.filter((e) => e.max_loops == null && l.pos[e.src] && l.pos[e.dst]);

  return (
    <svg
      className={onSelect ? "graph" : "graph mini"}
      viewBox={`0 0 ${l.width} ${l.height}`}
      width={onSelect ? l.width : undefined}
      role={onSelect ? "group" : "img"}
      aria-label={onSelect ? "Task graph" : `${run.plan.title} graph`}
    >
      {forward.map((e) => {
        const a = l.pos[e.src];
        const b = l.pos[e.dst];
        return (
          <g key={`${e.src}-${e.dst}-${e.when}`}>
            <path className="edge" d={`M ${a.x + NODE_W / 2} ${a.y + NODE_H} L ${b.x + NODE_W / 2} ${b.y}`} />
            {e.when !== "always" && (
              <text className="elabel" x={(a.x + b.x) / 2 + NODE_W / 2 + 8} y={(a.y + NODE_H + b.y) / 2 + 4}>
                {e.when}
              </text>
            )}
          </g>
        );
      })}
      {l.loops.map(({ edge: e, offset }) => {
        const a = l.pos[e.src];
        const b = l.pos[e.dst];
        const x = Math.max(a.x, b.x) + NODE_W;
        const ay = a.y + NODE_H / 2;
        const by = b.y + NODE_H / 2;
        return (
          <g key={`${e.src}-${e.dst}-${e.when}`}>
            <path className="edge loop" d={`M ${a.x + NODE_W} ${ay} C ${x + offset} ${ay}, ${x + offset} ${by}, ${b.x + NODE_W} ${by}`} />
            <text className="elabel" x={x + offset * 0.75 + 8} y={(ay + by) / 2 + 4}>
              {e.when} ×{e.max_loops}
            </text>
          </g>
        );
      })}
      {nodes.map((n) => {
        const p = l.pos[n.id];
        const state = run.states[n.id] ?? "pending";
        const { cls, label } = kindOf(state);
        const go = () => onSelect?.(n.id);
        return (
          <g
            key={n.id}
            className={`gnode ${cls}${selected === n.id ? " sel" : ""}`}
            {...(onSelect && {
              role: "button",
              tabIndex: 0,
              "aria-pressed": selected === n.id,
              "aria-label": `${n.id}, ${label}`,
              onClick: go,
              onKeyDown: (ev: React.KeyboardEvent) => (ev.key === "Enter" || ev.key === " ") && (ev.preventDefault(), go()),
            })}
          >
            <rect x={p.x} y={p.y} width={NODE_W} height={NODE_H} rx={8} />
            <text className="nid" x={p.x + 16} y={p.y + 21}>
              {n.id}
            </text>
            <text className="nstate" x={p.x + 16} y={p.y + 38}>
              {label}
              {n.judge ? " · judge" : ""}
            </text>
            <circle cx={p.x + NODE_W - 16} cy={p.y + NODE_H / 2} r={4} />
          </g>
        );
      })}
    </svg>
  );
}
