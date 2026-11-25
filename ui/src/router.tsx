import { useQuery } from "@tanstack/react-query";
import { createRootRoute, createRoute, createRouter, Navigate } from "@tanstack/react-router";
import { runsQuery } from "./api";
import { RunPage } from "./components/RunPage";
import { Shell } from "./components/Shell";

const rootRoute = createRootRoute({ component: Shell });

function Latest() {
  const { data } = useQuery(runsQuery);
  const latest = data?.at(-1);
  if (latest) return <Navigate to="/runs/$runId" params={{ runId: latest.run_id }} replace />;
  return (
    <div className="empty">
      <h2>No runs yet</h2>
      <p>
        Start one with <code>graphtory run</code> or <code>graphtory plan</code>; it appears here as soon as it starts.
      </p>
    </div>
  );
}

const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: Latest });

const runRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/runs/$runId",
  // ?node=review deep-links a selected node
  validateSearch: (s: Record<string, unknown>): { node?: string } => ({ node: typeof s.node === "string" ? s.node : undefined }),
  component: RunPage,
});

export const router = createRouter({ routeTree: rootRoute.addChildren([indexRoute, runRoute]) });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
