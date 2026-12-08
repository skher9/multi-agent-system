import { describe, expect, it } from "vitest";

import { AGENTS, agentTone } from "@/lib/agents";

describe("agentTone", () => {
  it("finds an agent's colour by its backend role or its name", () => {
    expect(agentTone("ticket_reader")).toBe("butter");
    expect(agentTone("qa")).toBe("sky");
    expect(agentTone("reviewer")).toBe("rose");
  });

  it("leaves anything else plain", () => {
    expect(agentTone("run")).toBe("plain");
  });

  it("gives every agent its own colour", () => {
    expect(new Set(AGENTS.map((agent) => agent.tone)).size).toBe(AGENTS.length);
  });
});
