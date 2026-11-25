import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { approvalProof, configQuery, decide, type RunView } from "../api";
import { StatusBadge } from "./StatusBadge";

function CopyCommand({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className="cmd">
      <code>{text}</code>
      <button
        type="button"
        className="icon"
        aria-label="Copy command"
        onClick={() => navigator.clipboard?.writeText(text).then(() => (setDone(true), setTimeout(() => setDone(false), 1500)))}
      >
        {done ? <Check size={16} strokeWidth={1.5} /> : <Copy size={16} strokeWidth={1.5} />}
      </button>
    </div>
  );
}

const store = (k: string, v?: string) => {
  try {
    if (v !== undefined) localStorage.setItem(k, v);
    return localStorage.getItem(k) ?? "";
  } catch {
    return "";
  }
};

/** The board's one write: approve or reject a waiting gate. The workflow checks the proof and the requester again. */
function GateActions({ runId, node, n }: { runId: string; node: string; n: number }) {
  const qc = useQueryClient();
  const { data: cfg } = useQuery(configQuery);
  const [user, setUser] = useState(() => store("gt-user"));
  const [token, setToken] = useState(""); // memory only, never stored
  const [reason, setReason] = useState("");
  const send = useMutation({
    mutationFn: async (decision: "approve" | "reject") => {
      store("gt-user", user);
      const proof = cfg?.auth ? await approvalProof(token, runId, node, decision === "approve" ? "approved" : "rejected", n) : "";
      await decide(runId, node, { decision, user, proof, reason });
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });
  const ready = /^[A-Za-z0-9_.-]{1,64}$/.test(user) && (!cfg?.auth || token !== "");
  return (
    <form className="gate" onSubmit={(e) => e.preventDefault()}>
      <label>
        Your name
        <input value={user} onChange={(e) => setUser(e.target.value)} autoComplete="username" placeholder="bob" />
      </label>
      {cfg?.auth && (
        <label>
          Approver token
          <input type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" placeholder="from graphtory approver-add" />
        </label>
      )}
      <label>
        Reason if rejecting
        <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
      </label>
      <div className="actions">
        <button type="button" className="btn primary" disabled={!ready || send.isPending} onClick={() => send.mutate("approve")}>
          Approve
        </button>
        <button type="button" className="btn" disabled={!ready || send.isPending} onClick={() => send.mutate("reject")}>
          Reject
        </button>
      </div>
      {send.isSuccess && <p className="dim">Sent. The result shows in Events; a bad proof or your own request appears as <code>gate_ignored</code></p>}
      {send.isError && <p className="err" role="alert">{send.error.message}</p>}
    </form>
  );
}

export function NodePanel({ run, nodeId }: { run: RunView; nodeId?: string }) {
  const node = run.plan.nodes.find((n) => n.id === nodeId);
  if (!node) {
    return (
      <section className="card">
        <h2>Node</h2>
        <p className="dim">Select a node in the graph to see its latest output</p>
      </section>
    );
  }
  const state = run.states[node.id] ?? "pending";
  return (
    <section className="card node" aria-live="polite">
      <h2>{node.id}</h2>
      <div className="meta">
        <StatusBadge state={state} />
        <span className="dim">{node.kind}</span>
      </div>
      {state === "waiting" && (
        <>
          <p className="dim">Waiting for approval</p>
          <GateActions runId={run.run_id} node={node.id} n={run.events.filter((e) => e.type === "gate_waiting" && e.node_id === node.id).length} />
          <details>
            <summary>Or from a terminal</summary>
            <CopyCommand text={`graphtory approve ${run.run_id} ${node.id} --user NAME`} />
          </details>
        </>
      )}
      {node.signals.length > 0 && (
        <>
          <h3>Pass signal, runs on the host and not in the agent</h3>
          {node.signals.map((s) => (
            <CopyCommand key={s.id} text={s.command} />
          ))}
        </>
      )}
      <h3>Latest output</h3>
      <pre className="out">{run.outputs[node.id] ?? "No output yet"}</pre>
      {node.prompt && (
        <details>
          <summary>Prompt</summary>
          <pre>{node.prompt}</pre>
        </details>
      )}
    </section>
  );
}
