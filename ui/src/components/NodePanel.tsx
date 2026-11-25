import { Check, Copy } from "lucide-react";
import { useState } from "react";
import type { RunView } from "../api";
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
        {done ? <Check size={14} /> : <Copy size={14} />}
      </button>
    </div>
  );
}

export function NodePanel({ run, nodeId }: { run: RunView; nodeId?: string }) {
  const node = run.plan.nodes.find((n) => n.id === nodeId);
  if (!node) {
    return (
      <section className="card">
        <h3>Node</h3>
        <p className="dim">Select a node in the graph to see its latest output.</p>
      </section>
    );
  }
  const state = run.states[node.id] ?? "pending";
  return (
    <section className="card" aria-live="polite">
      <h3>{node.id}</h3>
      <div className="meta">
        <StatusBadge state={state} />
        <span className="dim">{node.kind}</span>
      </div>
      {state === "waiting" && (
        <>
          <p className="dim">Waiting for a human. Approve from a terminal:</p>
          <CopyCommand text={`graphtory approve ${run.run_id} ${node.id} --user NAME`} />
        </>
      )}
      {node.signals.length > 0 && (
        <>
          <p className="dim">PASS signal (runs on the host, not in the agent):</p>
          {node.signals.map((s) => (
            <CopyCommand key={s.id} text={s.command} />
          ))}
        </>
      )}
      <h4>Latest output</h4>
      <pre>{run.outputs[node.id] ?? "(no output yet)"}</pre>
      {node.prompt && (
        <details>
          <summary>Prompt</summary>
          <pre>{node.prompt}</pre>
        </details>
      )}
    </section>
  );
}
