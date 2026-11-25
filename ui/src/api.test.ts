import { expect, it } from "vitest";
import { approvalProof } from "./api";

it("matches graphtory's Python approval_proof", async () => {
  expect(await approvalProof("tok", "r1", "plan_gate", "approved")).toBe("7c54e6360a49bcefd331cbadde46e0c72380b2433ce751c38588a36987385609");
  expect(await approvalProof("tok", "r1", "plan_gate", "rejected")).not.toBe("7c54e6360a49bcefd331cbadde46e0c72380b2433ce751c38588a36987385609");
});
