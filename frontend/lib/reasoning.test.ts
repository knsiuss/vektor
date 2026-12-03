import { describe, expect, it } from "vitest";

import { supportsReasoningEffort } from "./reasoning";

describe("supportsReasoningEffort", () => {
  it("accepts the reasoning model families the app sends effort for", () => {
    for (const model of [
      "openai/o3-mini",
      "o1",
      "openai/gpt-5",
      "deepseek-v4-1-flash-1017",
      "deepseek/deepseek-r1",
      "qwen/qwq-32b",
      "zai-glm-5-3-thinking",
    ]) {
      expect(supportsReasoningEffort(model), model).toBe(true);
    }
  });

  it("rejects models that do not take a reasoning effort", () => {
    for (const model of [
      "mistral-large-latest",
      "mistralai/mistral-vibe-cli-latest",
      "openai/gpt-oss-120b",
      "anthropic/claude-sonnet-5.5",
      "google/gemini-4-hydrogen",
      "liquid/lfm-3-1.7b:free",
      "codestral-2508",
    ]) {
      expect(supportsReasoningEffort(model), model).toBe(false);
    }
  });

  it("treats a missing model as unsupported", () => {
    expect(supportsReasoningEffort(null)).toBe(false);
    expect(supportsReasoningEffort(undefined)).toBe(false);
    expect(supportsReasoningEffort("")).toBe(false);
  });
});