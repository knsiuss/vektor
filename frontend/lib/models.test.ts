import { describe, expect, it } from "vitest";

import {
  cleanModelName,
  configuredModelOption,
  filterModels,
  formatContextLength,
  shortModelName,
} from "./models";
import type { ProviderModel } from "./types";

const model = (overrides: Partial<ProviderModel>): ProviderModel => ({
  id: "vendor/model",
  name: "Vendor Model",
  context_length: null,
  ...overrides,
});

describe("filterModels", () => {
  const models = [
    model({ id: "liquid/lfm", name: "Liquid LFM" }),
    model({ id: "openai/gpt-4o", name: "GPT-4o" }),
    model({ id: "meta/llama", name: "Llama" }),
  ];

  it("searches id and display name case-insensitively", () => {
    expect(filterModels(models, "gpt").map((item) => item.id)).toEqual(["openai/gpt-4o"]);
    expect(filterModels(models, "LLAMA").map((item) => item.id)).toEqual(["meta/llama"]);
  });

  it("shows everything when the query is empty", () => {
    expect(filterModels(models, "")).toHaveLength(3);
    expect(filterModels(models, "   ")).toHaveLength(3);
  });

  it("returns an empty list when nothing matches", () => {
    expect(filterModels(models, "nope")).toHaveLength(0);
  });
});

describe("configuredModelOption", () => {
  it("keeps the configured id instead of substituting another provider's list", () => {
    expect(configuredModelOption("mistral-large-latest")).toEqual([
      { id: "mistral-large-latest", name: "mistral-large-latest", context_length: null },
    ]);
  });

  it("returns nothing when no model is configured", () => {
    expect(configuredModelOption(null)).toEqual([]);
  });
});

describe("formatContextLength", () => {
  it("abbreviates thousands and millions", () => {
    expect(formatContextLength(128000)).toBe("128k");
    expect(formatContextLength(2_000_000)).toBe("2M");
    expect(formatContextLength(null)).toBe("—");
  });
});

describe("cleanModelName", () => {
  it("drops a vendor prefix that repeats the id vendor", () => {
    expect(
      cleanModelName({
        id: "anthropic/claude-fable-5.2",
        name: "Anthropic: Claude Fable 5.2",
        context_length: null,
      }),
    ).toBe("Claude Fable 5.2");
  });

  it("keeps names without a vendor prefix intact", () => {
    expect(
      cleanModelName({
        id: "gemini-2.0-flash",
        name: "gemini-2.0-flash",
        context_length: null,
      }),
    ).toBe("gemini-2.0-flash");
  });
});

describe("shortModelName", () => {
  it("drops the vendor prefix and the free suffix", () => {
    expect(shortModelName("liquid/lfm-3-1.7b:free")).toBe("lfm-3-1.7b");
    expect(shortModelName("anthropic/claude-sonnet-5.5")).toBe("claude-sonnet-5.5");
    expect(shortModelName(null)).toBe("");
  });
});
