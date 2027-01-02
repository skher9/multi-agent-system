import { describe, expect, it } from "vitest";

import { testsFrom } from "@/lib/runs/tests";
import { event } from "@/test/events";

const API = "http://localhost:8000"; // NEXT_PUBLIC_API_URL's default

const testCase = (title: string, video: unknown) => ({
  criterion: 1,
  title,
  steps: ["Open /"],
  expected: "A heading",
  passed: true,
  seconds: 2,
  video,
  error: "",
});

describe("testsFrom", () => {
  it("is empty until QA has tested", () => {
    expect(testsFrom([event(1, "step", { text: "Cloning" })])).toEqual([]);
  });

  it("reads the latest QA pass", () => {
    const first = event(1, "step", { tests: [testCase("Old", "")] });
    const latest = event(2, "step", { tests: [testCase("New", "")] });
    expect(testsFrom([first, latest]).map((t) => t.title)).toEqual(["New"]);
  });

  it("plays only recordings served by our own API", () => {
    const tests = testsFrom([
      event(1, "step", {
        tests: [
          testCase("Ours", `${API}/recordings/abc/1.webm`),
          testCase("Elsewhere", "https://evil.example/recordings/abc/1.webm"),
          testCase("Not a recording", `${API}/runs`),
          testCase("Not text", 42),
        ],
      }),
    ]);
    expect(tests.map((t) => t.video)).toEqual([`${API}/recordings/abc/1.webm`, "", "", ""]);
  });

  it("puts the replay's recording paths on the API's address", () => {
    const [test] = testsFrom([
      event(1, "step", { tests: [testCase("Replay", "/recordings/abc/1.webm")] }),
    ]);
    expect(test?.video).toBe(`${API}/recordings/abc/1.webm`);
  });

  it("keeps a case the browser tests didn't verify", () => {
    const unverified = { ...testCase("Unverified", ""), passed: null };
    expect(testsFrom([event(1, "step", { tests: [unverified] })])[0]?.passed).toBeNull();
  });

  it("skips entries that aren't test cases", () => {
    expect(
      testsFrom([event(1, "step", { tests: [null, { title: 3 }, testCase("Real", "")] })]),
    ).toHaveLength(1);
  });
});
