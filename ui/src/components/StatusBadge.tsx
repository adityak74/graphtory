import { Circle, CircleCheck, CircleX, Clock, LoaderCircle, PauseCircle } from "lucide-react";

const KIND: Record<string, { cls: string; label: string; Icon: typeof Circle }> = {
  pass: { cls: "ok", label: "pass", Icon: CircleCheck },
  approved: { cls: "ok", label: "approved", Icon: CircleCheck },
  fail: { cls: "bad", label: "fail", Icon: CircleX },
  rejected: { cls: "bad", label: "rejected", Icon: CircleX },
  killed: { cls: "bad", label: "killed", Icon: CircleX },
  running: { cls: "run", label: "running", Icon: LoaderCircle },
  waiting: { cls: "wait", label: "waiting", Icon: Clock },
  paused: { cls: "pause", label: "paused", Icon: PauseCircle },
  pending: { cls: "idle", label: "pending", Icon: Circle },
};

/** Hex for canvas/WebGL users (the CSS tokens carry the same hues). */
export const ORB_HEX: Record<string, string> = { ok: "#34d399", run: "#34d399", bad: "#f87171", wait: "#94a3b8", pause: "#94a3b8", idle: "#94a3b8" };

/** Running swirls fast, waiting drifts, finished settles. */
export const ORB_SPEED: Record<string, number> = { run: 5, wait: 1.5, pause: 0.6, ok: 0.5, bad: 0.5, idle: 0.5 };

export const kindOf = (state: string) => KIND[state] ?? KIND.pending;

/** State is shown by icon and word as well as colour. */
export function StatusBadge({ state }: { state: string }) {
  const { cls, label, Icon } = kindOf(state);
  return (
    <span className={`badge ${cls}`}>
      <Icon size={14} aria-hidden className={state === "running" ? "spin" : undefined} />
      {label}
    </span>
  );
}
