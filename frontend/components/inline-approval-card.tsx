"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import type { Connection, ToolCall } from "@/lib/types";

import { Check, LoaderCircle, ShieldAlert } from "./icons";

export function InlineApprovalCard({
  tool,
  connection,
}: {
  tool: ToolCall;
  connection: Connection;
}) {
  const [state, setState] = useState<"pending" | "running" | "executed" | "rejected" | "error">("pending");
  const [detail, setDetail] = useState<string | null>(null);
  const approvalId = tool.approval_id;

  if (!approvalId) return null;

  const formattedArgs = JSON.stringify(tool.arguments ?? {}, null, 2);

  async function approveAndRun() {
    if (!approvalId || state === "running") return;
    setState("running");
    setDetail(null);
    try {
      await api(`approvals/${encodeURIComponent(approvalId)}/decision`, connection, {
        method: "POST",
        body: { decision: "approved" },
      });
      await api(`approvals/${encodeURIComponent(approvalId)}/execute`, connection, {
        method: "POST",
      });
      setState("executed");
      setDetail("Action approved and executed.");
    } catch (cause) {
      setState("error");
      setDetail(cause instanceof Error ? cause.message : "Approval execution failed.");
    }
  }

  async function rejectAction() {
    if (!approvalId || state === "running") return;
    setState("running");
    setDetail(null);
    try {
      await api(`approvals/${encodeURIComponent(approvalId)}/decision`, connection, {
        method: "POST",
        body: { decision: "rejected" },
      });
      setState("rejected");
      setDetail("Action rejected.");
    } catch (cause) {
      setState("error");
      setDetail(cause instanceof Error ? cause.message : "Could not reject approval.");
    }
  }

  return (
    <div className="approval-banner" role="region" aria-label={`Approval for ${tool.tool_name}`}>
      <ShieldAlert size={20} aria-hidden="true" />
      <div style={{ flex: 1 }}>
        <strong>{tool.tool_name} requires administrator approval</strong>
        <pre style={{ margin: "6px 0 10px", fontSize: 12, overflowX: "auto" }}>
          {formattedArgs.length > 400 ? `${formattedArgs.slice(0, 400)}...` : formattedArgs}
        </pre>
        {state === "pending" || state === "error" ? (
          <div className="approval-actions">
            <button type="button" className="button danger" onClick={() => void approveAndRun()}>
              Approve &amp; Run
            </button>
            <button type="button" className="button secondary" onClick={() => void rejectAction()}>
              Reject
            </button>
          </div>
        ) : state === "running" ? (
          <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            <LoaderCircle size={15} className="spin" aria-hidden="true" />
            <span>Executing approved action...</span>
          </div>
        ) : (
          <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            <Check size={15} aria-hidden="true" />
            <span>{detail}</span>
          </div>
        )}
        {state === "error" && detail && (
          <p style={{ marginTop: 8, color: "var(--color-danger)", fontSize: 12 }}>{detail}</p>
        )}
      </div>
    </div>
  );
}
