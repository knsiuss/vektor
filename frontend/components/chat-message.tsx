"use client";

import { memo, useEffect, useId, useState } from "react";
import Markdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import SyntaxHighlighter from "react-syntax-highlighter";
import { atomOneDark } from "react-syntax-highlighter/dist/esm/styles/hljs";

import { sourceBadgeCount } from "@/lib/sources";
import type { Citation, Connection, GroundingReport, ToolCall } from "@/lib/types";

import { Brain, Check, ChevronDown, CircleAlert, Copy, FileText, LoaderCircle, Settings2, ShieldAlert, ThumbsDown, ThumbsUp, VektorLogo } from "./icons";
import { InlineApprovalCard } from "./inline-approval-card";
import { McpAppFrame } from "./mcp-app-frame";

function CodeBlock({ language, value }: { language?: string; value: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className="code-block">
      <div className="code-toolbar">
        <span>{language || "code"}</span>
        <button onClick={copy} aria-label={copied ? "Code copied" : "Copy code"}>
          {copied ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <SyntaxHighlighter
        language={language}
        style={atomOneDark}
        customStyle={{ margin: 0, padding: "20px", background: "transparent", fontSize: "13px" }}
        wrapLongLines
      >
        {value}
      </SyntaxHighlighter>
    </div>
  );
}

function MermaidDiagram({ value }: { value: string }) {
  const reactId = useId().replace(/:/g, "");
  const [svg, setSvg] = useState<string>("");
  const [error, setError] = useState<boolean>(false);
  const [showCode, setShowCode] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);

  useEffect(() => {
    let cancelled = false;
    async function renderDiagram() {
      try {
        const mermaid = (await import("mermaid")).default;
        const isDark = document.documentElement.dataset.theme === "dark";
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: isDark ? "dark" : "neutral",
        });
        const { svg: rendered } = await mermaid.render(`vektor-mermaid-${reactId}`, value);
        if (!cancelled) {
          setSvg(rendered);
          setError(false);
        }
      } catch {
        if (!cancelled) setError(true);
      }
    }
    void renderDiagram();
    return () => {
      cancelled = true;
    };
  }, [reactId, value]);

  async function copy() {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  if (error && !svg) {
    return <CodeBlock language="mermaid" value={value} />;
  }

  return (
    <div className="mermaid-card">
      <div className="code-toolbar">
        <span>mermaid</span>
        <div className="mermaid-actions">
          <button type="button" onClick={() => setShowCode((v) => !v)}>
            {showCode ? "Diagram" : "Code"}
          </button>
          <button type="button" onClick={copy} aria-label={copied ? "Code copied" : "Copy diagram source"}>
            {copied ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
      {showCode ? (
        <pre className="mermaid-source">{value}</pre>
      ) : (
        <div
          className="mermaid-canvas"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      )}
    </div>
  );
}

function SvgPreview({ value }: { value: string }) {
  const [showCode, setShowCode] = useState(false);
  const [copied, setCopied] = useState(false);
  // An <img> data URL never executes scripts baked into the SVG, unlike innerHTML.
  const src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(value)}`;

  async function copy() {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className="mermaid-card svg-card">
      <div className="code-toolbar">
        <span>svg</span>
        <div className="mermaid-actions">
          <button type="button" onClick={() => setShowCode((current) => !current)}>
            {showCode ? "Preview" : "Code"}
          </button>
          <button type="button" onClick={copy} aria-label={copied ? "Code copied" : "Copy SVG"}>
            {copied ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
      {showCode ? (
        <pre className="mermaid-source">{value}</pre>
      ) : (
        <div className="svg-canvas">
          <img src={src} alt="Rendered SVG output" />
        </div>
      )}
    </div>
  );
}

function StreamingCode({ value }: { value: string }) {
  // No syntax highlighting while the block is still arriving: re-highlighting a growing
  // file every frame is what made long code answers feel laggy.
  return (
    <div className="code-block is-streaming">
      <pre className="streaming-code">{value}</pre>
    </div>
  );
}

function preprocessMarkdown(raw: string): string {
  // Normalize \[...\] and \(...\) outside fenced code blocks so remark-math renders them.
  const segments = raw.split(/(```[\s\S]*?```)/g);
  return segments
    .map((segment, idx) => {
      if (idx % 2 === 1) return segment;
      return segment
        .replace(/\\\[([\s\S]*?)\\\]/g, (_m, inner: string) => `\n$$\n${inner.trim()}\n$$\n`)
        .replace(/\\\((.+?)\\\)/g, (_m, inner: string) => `$${inner.trim()}$`);
    })
    .join("");
}

function ToolTrace({ tool }: { tool: ToolCall }) {
  return (
    <details className={`tool-trace ${tool.status}`}>
      <summary>
        <Settings2 size={15} aria-hidden="true" />
        <span>{tool.status === "blocked" ? "Blocked" : tool.status === "error" ? "Failed" : "Executed"} <code>{tool.tool_name}</code></span>
        <span className={`status-word ${tool.status}`}>{tool.status}</span>
        <ChevronDown size={15} className="details-chevron" aria-hidden="true" />
      </summary>
      <div className="tool-details">
        <h4>Input arguments</h4>
        <pre>{JSON.stringify(tool.arguments, null, 2)}</pre>
        <h4>Tool response</h4>
        <pre>{tool.output}</pre>
      </div>
    </details>
  );
}

function ReasoningTrace({ reasoning, streaming = false }: { reasoning: string; streaming?: boolean }) {
  return (
    <details className="reasoning-trace" open={streaming}>
      <summary>
        <Brain size={15} aria-hidden="true" />
        <span>{streaming ? "Thinking..." : "Thought process"}</span>
        <span className="status-word reasoning">{streaming ? "live" : "thinking"}</span>
        <ChevronDown size={15} className="details-chevron" aria-hidden="true" />
      </summary>
      <div className="reasoning-details">{reasoning}</div>
    </details>
  );
}

function GroundingWarnings({ grounding }: { grounding: GroundingReport }) {
  // "No citations" and ungrounded words are normal for general answers and code; only a
  // citation that points at nothing is a real problem worth interrupting the reader for.
  if (grounding.invalid_citations.length === 0) return null;

  return (
    <div className="grounding-banner" role="status">
      <CircleAlert size={18} aria-hidden="true" />
      <div>
        <strong>Grounding verification notice</strong>
        <ul>
          <li>
            Invalid citation index referenced:{" "}
            {grounding.invalid_citations.map((idx) => `[${idx}]`).join(", ")}.
          </li>
        </ul>
      </div>
    </div>
  );
}

function MessageContentView({ content, streaming = false }: { content: string; streaming?: boolean }) {
  const normalized = preprocessMarkdown(content);
  return (
    <Markdown
      remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[rehypeKatex]}
      components={{
        pre({ children }) { return <>{children}</>; },
        table({ children }) {
          return (
            <div className="markdown-table-wrap">
              <table>{children}</table>
            </div>
          );
        },
        code({ className, children, ...props }) {
          const language = /language-([\w-]+)/.exec(className || "")?.[1]?.toLowerCase();
          const value = String(children).replace(/\n$/, "");
          if (language === "mermaid") return <MermaidDiagram value={value} />;
          // While the answer is still arriving, show the code being typed; render it once
          // the fence is complete, so the preview does not flicker through broken frames.
          if (language === "svg") {
            return streaming ? <StreamingCode value={value} /> : <SvgPreview value={value} />;
          }
          if (language || value.includes("\n")) {
            return streaming ? (
              <StreamingCode value={value} />
            ) : (
              <CodeBlock language={language} value={value} />
            );
          }
          return <code className={className} {...props}>{children}</code>;
        },
        a({ children, ...props }) { return <a {...props} target="_blank" rel="noreferrer">{children}</a>; },
      }}
    >
      {normalized}
    </Markdown>
  );
}

// History messages keep the same content string; skip re-parsing them while the live turn
// rerenders every animation frame.
export const MessageContent = memo(MessageContentView);

export function ChatMessage({
  message,
  onApprove,
  onCancel,
  onFeedback,
  actionPending,
  streaming = false,
  connection,
  onWidgetMessage,
  onWidgetState,
  onChooseOption,
  onShowSources,
}: {
  message: {
    id: string;
    role: "user" | "assistant";
    content: string;
    model: string | null;
    citations?: unknown[];
    toolCalls?: unknown[];
    grounding?: GroundingReport | null;
    reasoning?: string | null;
    status?: "answer" | "clarify" | "unknown" | null;
    clarify_options?: string[] | null;
    error?: boolean;
    usage?: { cached_tokens?: number; total_tokens?: number } | null;
    created_at: string;
  };
  onApprove: (message: string) => void;
  onCancel: () => void;
  onFeedback?: (messageId: string, rating: "up" | "down") => void;
  actionPending: boolean;
  /** True while this answer is still being written: hides actions that need a finished answer. */
  streaming?: boolean;
  connection?: Connection;
  onWidgetMessage?: (text: string) => void;
  onWidgetState?: (callId: string, state: unknown) => void;
  /** Clarification options are sent as the next user message. */
  onChooseOption?: (text: string) => void;
  /** Open the sources panel for this answer. */
  onShowSources?: (messageId: string) => void;
}) {
  const [rating, setRating] = useState<"up" | "down" | null>(null);

  if (message.role === "user") {
    return <article className="user-message"><div className="user-bubble">{message.content}</div></article>;
  }

  if (message.error) {
    return (
      <article className="assistant-message error-message" role="alert">
        <div className="assistant-avatar"><CircleAlert size={17} aria-hidden="true" /></div>
        <div className="assistant-content">
          <div className="message-author">Vektor <span>Request failed</span></div>
          <div className="error-bubble">
            <p>{message.content}</p>
            <span className="error-hint">Your message was sent, but the provider returned no answer. Try again in a moment.</span>
          </div>
        </div>
      </article>
    );
  }

  if (message.status === "clarify" && !streaming) {
    const options = message.clarify_options ?? [];
    return (
      <article className="assistant-message clarify-message">
        <div className="assistant-avatar"><VektorLogo size={24} /></div>
        <div className="assistant-content">
          <div className="message-author">Vektor <span>needs one detail</span></div>
          <div className="clarify-card">
            <p className="clarify-question">{message.content}</p>
            {options.length > 0 && (
              <div className="clarify-options" role="group" aria-label="Suggested answers">
                {options.map((option) => (
                  <button
                    type="button"
                    key={option}
                    onClick={() => onChooseOption?.(option)}
                    disabled={actionPending}
                  >
                    {option}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </article>
    );
  }

function formatArguments(args: Record<string, unknown> | undefined): string {
  if (!args || Object.keys(args).length === 0) return "no arguments";
  const text = JSON.stringify(args, null, 2);
  return text.length > 400 ? `${text.slice(0, 400)}…` : text;
}

  const blockedTools = streaming ? [] : (message.toolCalls as ToolCall[] | undefined)?.filter((tool) => tool.status === "blocked") ?? [];
  const inlineApprovals = connection ? blockedTools.filter((tool) => Boolean(tool.approval_id)) : [];
  const legacyBlocked = blockedTools.filter((tool) => !connection || !tool.approval_id);
  const chooseRating = (next: "up" | "down") => {
    setRating(next);
    onFeedback?.(message.id, next);
  };
  return (
    <article className="assistant-message">
      <div className="assistant-avatar"><VektorLogo size={24} /></div>
      <div className="assistant-content">
        <div className="message-author">
          Vektor <span>{message.model || "Operations assistant"}</span>
          {message.status === "unknown" && <span className="msg-meta-pill">No data found</span>}
          {message.model === "grounded-gate" && (
            <span className="msg-meta-pill">Grounded refusal</span>
          )}
          {message.usage?.cached_tokens ? (
            <span className="msg-meta-pill">
              Cache hit: {message.usage.cached_tokens} tok
            </span>
          ) : null}
        </div>
        {(message.toolCalls as ToolCall[] | undefined)?.map((tool) => <ToolTrace key={tool.call_id} tool={tool} />)}
        {connection &&
          (message.toolCalls as ToolCall[] | undefined)
            ?.filter((tool) => Boolean(tool.ui_resource_uri))
            .map((tool) => (
              <McpAppFrame
                key={`widget-${tool.call_id}`}
                tool={tool}
                connection={connection}
                onSendMessage={onWidgetMessage}
                onWidgetState={onWidgetState}
              />
            ))}
        {connection &&
          inlineApprovals.map((tool) => (
            <InlineApprovalCard
              key={`approval-${tool.call_id}`}
              tool={tool}
              connection={connection}
            />
          ))}
        {legacyBlocked.length > 0 && (
          <div className="approval-banner" role="alert">
            <ShieldAlert size={21} aria-hidden="true" />
            <div>
              <strong>{legacyBlocked.map((tool) => tool.tool_name).join(", ")} requires approval</strong>
              <p>This tool can change your infrastructure. Approving repeats this instruction and allows every mutating tool in the new turn.</p>
              <ul className="approval-preview">
                {legacyBlocked.map((tool) => (
                  <li key={tool.call_id}>
                    <code>{tool.tool_name}</code>
                    <pre>{formatArguments(tool.arguments)}</pre>
                  </li>
                ))}
              </ul>
              <div className="approval-actions">
                <button className="button danger" onClick={() => onApprove(message.content)} disabled={actionPending}>
                  {actionPending ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : null}
                  Approve and run
                </button>
                <button className="button secondary" onClick={onCancel} disabled={actionPending}>Cancel</button>
              </div>
            </div>
          </div>
        )}
        {!streaming && message.grounding && <GroundingWarnings grounding={message.grounding} />}
        {message.reasoning ? <ReasoningTrace reasoning={message.reasoning} streaming={streaming} /> : null}
        <div className={streaming ? "markdown is-streaming" : "markdown"}>
          <MessageContent content={message.content} streaming={streaming} />
        </div>
        {!streaming && (message.citations as Citation[] | undefined)?.length ? (
          <button
            type="button"
            className="sources-trigger"
            onClick={() => onShowSources?.(message.id)}
          >
            <FileText size={15} aria-hidden="true" />
            Sources
            {sourceBadgeCount(message.citations as Citation[], message.grounding) > 0 ? (
              <span className="sources-trigger-count">
                {sourceBadgeCount(message.citations as Citation[], message.grounding)}
              </span>
            ) : null}
          </button>
        ) : null}
        {onFeedback && !streaming && (
          <div className="feedback-row" aria-label="Response feedback">
            <button
              type="button"
              className={`feedback-btn ${rating === "up" ? "is-active" : ""}`}
              aria-label="Helpful response"
              aria-pressed={rating === "up"}
              onClick={() => chooseRating("up")}
            >
              <ThumbsUp size={14} aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`feedback-btn ${rating === "down" ? "is-active" : ""}`}
              aria-label="Unhelpful response"
              aria-pressed={rating === "down"}
              onClick={() => chooseRating("down")}
            >
              <ThumbsDown size={14} aria-hidden="true" />
            </button>
          </div>
        )}
      </div>
    </article>
  );
}

export function PendingMessage({ status }: { status?: string | null }) {
  // The backend words its progress as "Searching knowledge base..."; the dots already say "working".
  const label = status ? status.replace(/(?:\.{2,}|\u2026)\s*$/, "") : "Thinking";
  return (
    <div className="assistant-message pending-message" role="status" aria-live="polite">
      <div className="assistant-avatar"><VektorLogo size={24} /></div>
      <div className="pending-copy">
        <span className="thinking-dots" aria-hidden="true"><i /><i /><i /></span>
        <span className="thinking-label">{label}</span>
      </div>
    </div>
  );
}
