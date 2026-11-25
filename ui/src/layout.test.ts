import { describe, expect, it } from "vitest";
import type { PlanEdge, PlanNode } from "./api";
import { layout } from "./layout";

const node = (id: string): PlanNode => ({ id, kind: "custom", prompt: "", judge: false, locked: false, signals: [] });
const edge = (src: string, dst: string, max_loops: number | null = null): PlanEdge => ({ src, dst, when: "always", max_loops });

describe("layout", () => {
  const nodes = ["a", "b", "c"].map(node);

  it("stacks forward edges in layers and never overlaps nodes", () => {
    const l = layout(nodes, [edge("a", "b"), edge("b", "c")]);
    expect(l.pos.a.y).toBeLessThan(l.pos.b.y);
    expect(l.pos.b.y).toBeLessThan(l.pos.c.y);
    expect(new Set(Object.values(l.pos).map((p) => `${p.x},${p.y}`)).size).toBe(3);
  });

  it("keeps loop-back edges out of the layering and gives each its own arc", () => {
    const fwd = [edge("a", "b"), edge("b", "c")];
    const l = layout(nodes, [...fwd, edge("c", "a", 2), edge("c", "b", 3)]);
    expect(l.pos.a.y).toBeLessThan(l.pos.c.y); // a back edge to `a` did not push `a` below `c`
    expect(l.loops).toHaveLength(2);
    expect(l.loops[0].offset).not.toBe(l.loops[1].offset);
    expect(l.width).toBeGreaterThan(layout(nodes, fwd).width);
  });

  it("puts siblings in the same layer side by side", () => {
    const l = layout(nodes, [edge("a", "b"), edge("a", "c")]);
    expect(l.pos.b.y).toBe(l.pos.c.y);
    expect(l.pos.b.x).not.toBe(l.pos.c.x);
  });

  it("ignores edges that name unknown nodes", () => {
    expect(() => layout(nodes, [edge("a", "ghost"), edge("ghost", "b", 2)])).not.toThrow();
  });
});
