"use client";

import { useState } from "react";

import { formatDate } from "@/lib/format";
import { splitCitations, type IndexedCitation } from "@/lib/sources";
import type { Citation, GroundingReport } from "@/lib/types";

import { ChevronDown, FileText, X } from "./icons";

function safeHttpUrl(raw?: string | null): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.toString();
    return null;
  } catch {
    return null;
  }
}

function SourceRow({ citation, index }: IndexedCitation) {
  const safeUrl = citation.kind === "web" ? safeHttpUrl(citation.url) : null;
  const host = safeUrl ? new URL(safeUrl).hostname.replace(/^www\./, "") : "";
  return (
    <details className="citation source-row">
      <summary>
        <span className="citation-index">[{index}]</span>
        <FileText size={15} aria-hidden="true" />
        {safeUrl ? (
          <a href={safeUrl} target="_blank" rel="noopener noreferrer">
            {citation.document_title}
          </a>
        ) : (
          <span className="source-title">{citation.document_title}</span>
        )}
        {safeUrl ? (
          <span className="match-score web-source">
            {host}
            {citation.retrieved_at ? ` · ${formatDate(citation.retrieved_at)}` : ""}
          </span>
        ) : (
          <span className="match-score">{Math.round(citation.score * 100)}%</span>
        )}
      </summary>
      <div className="citation-content">
        <p>{citation.content}</p>
        <span>{safeUrl ? "Fetched page" : `Chunk ${citation.chunk_index + 1}`}</span>
      </div>
    </details>
  );
}

/**
 * Right-hand sources drawer for the selected answer.
 *
 * Data-driven on purpose: every row comes from the persisted citations plus the grounding
 * report, so the panel never invents a source the answer did not use.
 */
export function SourcesPanel({
  citations,
  grounding,
  onClose,
}: {
  citations: Citation[];
  grounding?: GroundingReport | null;
  onClose: () => void;
}) {
  const [showUncited, setShowUncited] = useState(false);
  const { cited, uncited, hasGroundingData } = splitCitations(citations, grounding);
  const subtitle = hasGroundingData
    ? `${cited.length} cited${uncited.length > 0 ? ` · ${uncited.length} unused` : ""}`
    : `${cited.length} retrieved`;

  return (
    <aside className="sources-panel" aria-label="Sources for this answer">
      <header className="sources-panel-head">
        <div>
          <strong>Sources</strong>
          <small>{subtitle}</small>
        </div>
        <button type="button" className="sources-close" onClick={onClose} aria-label="Close sources">
          <X size={16} aria-hidden="true" />
        </button>
      </header>

      {cited.length > 0 ? (
        <div className="sources-list">
          {cited.map((entry) => (
            <SourceRow key={`${entry.citation.document_id}-${entry.citation.chunk_index}`} {...entry} />
          ))}
        </div>
      ) : (
        <p className="sources-note">
          {hasGroundingData
            ? "This answer did not cite any retrieved document."
            : "No cited sources were stored for this answer."}
        </p>
      )}

      {uncited.length > 0 && (
        <div className="sources-uncited">
          <button
            type="button"
            className="sources-toggle"
            aria-expanded={showUncited}
            onClick={() => setShowUncited((value) => !value)}
          >
            {showUncited ? "Hide retrieved but unused" : `Show ${uncited.length} retrieved but unused`}
            <ChevronDown size={14} aria-hidden="true" className={showUncited ? "is-open" : ""} />
          </button>
          {showUncited && (
            <div className="sources-list">
              {uncited.map((entry) => (
                <SourceRow key={`${entry.citation.document_id}-${entry.citation.chunk_index}`} {...entry} />
              ))}
            </div>
          )}
        </div>
      )}
    </aside>
  );
}