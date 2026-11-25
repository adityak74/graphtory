import { createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { Dashboard } from "./components/Dashboard";
import { RunPage } from "./components/RunPage";
import { Shell } from "./components/Shell";

const rootRoute = createRootRoute({ component: Shell });

const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: Dashboard });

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
