import type { Citation, GroundingReport, Message } from "./types";

export type IndexedCitation = { citation: Citation; index: number };

export type CitationSplit = {
  /** Chunks the answer actually referenced with [n]. */
  cited: IndexedCitation[];
  /** Retrieved chunks the answer never referenced. */
  uncited: IndexedCitation[];
  /** False for older answers stored before grounding reports existed. */
  hasGroundingData: boolean;
};

/**
 * Decide which retrieved chunks may be presented as sources.
 *
 * Grounding indices are 1-based and follow the order chunks were sent to the model. When a
 * report exists but lists no cited index, the answer used none of them: those chunks stay
 * behind an explicit toggle so an unrelated document never looks like a source.
 */
export function splitCitations(
  citations: Citation[],
  grounding?: GroundingReport | null,
): CitationSplit {
  const indexed = citations.map((citation, position) => ({ citation, index: position + 1 }));
  if (!grounding) {
    return { cited: indexed, uncited: [], hasGroundingData: false };
  }

  const citedIndices = new Set(grounding.cited_indices);
  return {
    cited: indexed.filter(({ index }) => citedIndices.has(index)),
    uncited: indexed.filter(({ index }) => !citedIndices.has(index)),
    hasGroundingData: true,
  };
}

/** Number shown on a message's "Sources" button; cited sources when that is known. */
export function sourceBadgeCount(
  citations: Citation[],
  grounding?: GroundingReport | null,
): number {
  const split = splitCitations(citations, grounding);
  return split.hasGroundingData ? split.cited.length : split.uncited.length + split.cited.length;
}

/** Id of the newest answer that has anything to show in the sources panel. */
export function latestCitedMessageId(
  messages: Pick<Message, "id" | "role" | "citations">[],
): string | null {
  for (let position = messages.length - 1; position >= 0; position -= 1) {
    const message = messages[position];
    if (message.role === "assistant" && (message.citations?.length ?? 0) > 0) {
      return message.id;
    }
  }
  return null;
}