const KIND: Record<string, { cls: string; label: string }> = {
  pass: { cls: "ok", label: "Pass" },
  approved: { cls: "ok", label: "Approved" },
  fail: { cls: "bad", label: "Fail" },
  rejected: { cls: "bad", label: "Rejected" },
  killed: { cls: "bad", label: "Killed" },
  running: { cls: "run", label: "Running" },
  waiting: { cls: "wait", label: "Waiting" },
  paused: { cls: "pause", label: "Paused" },
  pending: { cls: "idle", label: "Pending" },
};

export const kindOf = (state: string) => KIND[state] ?? KIND.pending;

/** The signature: a status dot and a word. The dot pulses only while the thing is live. */
export function StatusBadge({ state }: { state: string }) {
  const { cls, label } = kindOf(state);
  return (
    <span className={`status ${cls}`}>
      <i className="dot" aria-hidden />
      {label}
    </span>
  );
}
