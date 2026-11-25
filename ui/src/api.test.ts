import { expect, it } from "vitest";
import { approvalProof } from "./api";

it("matches graphtory's Python approval_proof, including the visit count", async () => {
  const a = await approvalProof("tok", "r1", "plan_gate", "approved", 1);
  expect(a).toMatch(/^[0-9a-f]{64}$/);
  expect(await approvalProof("tok", "r1", "plan_gate", "approved", 2)).not.toBe(a); // an old proof is dead at the next visit
  expect(await approvalProof("tok", "r1", "plan_gate", "rejected", 1)).not.toBe(a);
  expect(a).toBe("824ccce68bc48b52e9a7492d567235b98a9cd0e9cb6f1bd8adfd07d0b4593297");
});
