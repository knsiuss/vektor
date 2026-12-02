"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";

import { api } from "@/lib/api";
import type { Connection, KnowledgeDocument } from "@/lib/types";

type GrantEntry = {
  id: string;
  document_id: string;
  grantee_id: string;
  granted_by: string;
  created_at: string;
};

export function KnowledgeSharingModal({
  doc,
  connection,
  onUpdated,
  onClose,
}: {
  doc: KnowledgeDocument;
  connection: Connection;
  onUpdated: () => Promise<void>;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const [visibility, setVisibility] = useState<"private" | "shared" | "tenant">(
    doc.visibility ?? "private",
  );
  const [grants, setGrants] = useState<GrantEntry[]>([]);
  const [grantee, setGrantee] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadGrants = useCallback(async () => {
    try {
      const list = await api<GrantEntry[]>(`knowledge/documents/${doc.id}/grants`, connection);
      setGrants(list);
    } catch {
      setGrants([]);
    }
  }, [doc.id, connection]);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    void loadGrants();
    return () => dialog.close();
  }, [loadGrants]);

  async function saveVisibility(next: "private" | "shared" | "tenant") {
    setBusy(true);
    setError(null);
    try {
      await api(`knowledge/documents/${doc.id}/visibility`, connection, {
        method: "PATCH",
        body: { visibility: next },
      });
      setVisibility(next);
      await onUpdated();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not update visibility.");
    } finally {
      setBusy(false);
    }
  }

  async function addGrant(e: React.FormEvent) {
    e.preventDefault();
    const id = grantee.trim();
    if (!id || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api(`knowledge/documents/${doc.id}/grants`, connection, {
        method: "POST",
        body: { grantee_id: id },
      });
      setGrantee("");
      setVisibility("shared");
      await Promise.all([loadGrants(), onUpdated()]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not add user grant.");
    } finally {
      setBusy(false);
    }
  }

  async function revokeGrant(granteeId: string) {
    setBusy(true);
    setError(null);
    try {
      await api(
        `knowledge/documents/${doc.id}/grants/${encodeURIComponent(granteeId)}`,
        connection,
        { method: "DELETE" },
      );
      await Promise.all([loadGrants(), onUpdated()]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not revoke grant.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={ref}
      className="confirm-dialog"
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
    >
      <h2 id={titleId}>Share &ldquo;{doc.title}&rdquo;</h2>
      <p style={{ marginBottom: 12 }}>Control who in your workspace can search this document.</p>

      <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
        {(["private", "shared", "tenant"] as const).map((mode) => (
          <button
            key={mode}
            type="button"
            disabled={busy}
            className={`button ${visibility === mode ? "primary" : "secondary"}`}
            onClick={() => void saveVisibility(mode)}
          >
            {mode === "private" ? "Private" : mode === "shared" ? "Shared" : "Entire Tenant"}
          </button>
        ))}
      </div>

      <form onSubmit={addGrant} style={{ display: "flex", gap: 8, marginBottom: 12 }}>
        <input
          type="text"
          value={grantee}
          onChange={(e) => setGrantee(e.target.value)}
          placeholder="User ID to grant access..."
          style={{ flex: 1, padding: "8px 10px", borderRadius: 8, border: "1px solid var(--color-border)" }}
        />
        <button type="submit" className="button primary" disabled={busy || !grantee.trim()}>
          Grant
        </button>
      </form>

      {grants.length > 0 && (
        <ul style={{ listStyle: "none", padding: 0, margin: "0 0 12px", display: "grid", gap: 6 }}>
          {grants.map((g) => (
            <li
              key={g.id}
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                fontSize: 13,
                padding: "6px 10px",
                borderRadius: 6,
                background: "var(--color-surface)",
              }}
            >
              <span>{g.grantee_id}</span>
              <button
                type="button"
                className="button secondary"
                disabled={busy}
                onClick={() => void revokeGrant(g.grantee_id)}
              >
                Revoke
              </button>
            </li>
          ))}
        </ul>
      )}

      {error && <p style={{ color: "var(--color-danger)", fontSize: 13 }}>{error}</p>}

      <div className="confirm-actions" style={{ marginTop: 14 }}>
        <button type="button" className="button secondary" onClick={onClose} disabled={busy}>
          Done
        </button>
      </div>
    </dialog>
  );
}
