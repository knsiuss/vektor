import { describe, expect, it } from "vitest";

import { latestCitedMessageId, sourceBadgeCount, splitCitations } from "./sources";
import type { Citation, GroundingReport } from "./types";

const citation = (overrides: Partial<Citation> = {}): Citation => ({
  document_id: "doc-1",
  document_title: "Runbook",
  chunk_index: 0,
  content: "Restart the replica first.",
  semantic_score: 0.5,
  lexical_score: 0.4,
  score: 0.48,
  ...overrides,
});

const report = (cited: number[]): GroundingReport => ({
  cited_indices: cited,
  invalid_citations: [],
  has_context_without_citations: cited.length === 0,
  ungrounded_tokens: [],
  warnings: [],
});

describe("splitCitations", () => {
  it("shows every retrieved chunk when the message predates grounding reports", () => {
    const citations = [citation(), citation({ chunk_index: 1 })];

    const split = splitCitations(citations, null);

    expect(split.hasGroundingData).toBe(false);
    expect(split.cited.map((entry) => entry.index)).toEqual([1, 2]);
    expect(split.uncited).toEqual([]);
  });

  it("never promotes an uncited chunk to a cited source", () => {
    // Exhaustive over every small citation set and every subset of cited indices.
    for (let length = 0; length <= 4; length += 1) {
      const citations = Array.from({ length }, (_, position) => citation({ chunk_index: position }));
      for (let mask = 0; mask < 1 << length; mask += 1) {
        const citedIndices = Array.from({ length }, (_, position) => position + 1).filter(
          (index) => (mask & (1 << (index - 1))) !== 0,
        );

        const split = splitCitations(citations, report(citedIndices));

        expect(split.cited.every((entry) => citedIndices.includes(entry.index))).toBe(true);
        if (citedIndices.length === 0) expect(split.cited).toEqual([]);
        expect([...split.cited, ...split.uncited].map((entry) => entry.index).sort((a, b) => a - b)).toEqual(
          Array.from({ length }, (_, position) => position + 1),
        );
      }
    }
  });

  it("ignores cited indices that point past the retrieved set", () => {
    const split = splitCitations([citation()], report([1, 9]));

    expect(split.cited.map((entry) => entry.index)).toEqual([1]);
    expect(split.uncited).toEqual([]);
  });
});

describe("sourceBadgeCount", () => {
  it("counts cited sources when grounding data exists", () => {
    expect(sourceBadgeCount([citation(), citation({ chunk_index: 1 })], report([2]))).toBe(1);
  });

  it("counts every chunk for messages without grounding data", () => {
    expect(sourceBadgeCount([citation(), citation({ chunk_index: 1 })], null)).toBe(2);
  });

  it("reports zero when nothing was cited", () => {
    expect(sourceBadgeCount([citation(), citation({ chunk_index: 1 })], report([]))).toBe(0);
  });
});

describe("latestCitedMessageId", () => {
  it("returns the newest assistant message that has citations", () => {
    const messages = [
      { id: "a1", role: "assistant" as const, citations: [citation()] },
      { id: "u1", role: "user" as const, citations: [] },
      { id: "a2", role: "assistant" as const, citations: [citation(), citation({ chunk_index: 1 })] },
      { id: "a3", role: "assistant" as const, citations: [] },
    ];

    expect(latestCitedMessageId(messages)).toBe("a2");
  });

  it("returns null when no answer carried citations", () => {
    expect(latestCitedMessageId([{ id: "a1", role: "assistant", citations: [] }])).toBeNull();
  });
});