"use client";

import { useParams } from "next/navigation";
import { FormEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import "@/app/ops.css";

interface WidgetConfig {
  name: string;
  welcome_message: string;
  theme: { primary_color?: string; position?: string };
}

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
}

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

function getVisitorToken(publicKey: string): string {
  const storageKey = `vektor_visitor_${publicKey}`;
  const existing = window.localStorage.getItem(storageKey);
  if (existing) return existing;
  const created = `vis_${crypto.randomUUID().replace(/-/g, "")}`;
  window.localStorage.setItem(storageKey, created);
  return created;
}

export default function EmbedWidgetPage() {
  const params = useParams<{ publicKey: string }>();
  const publicKey = params.publicKey;
  const [config, setConfig] = useState<WidgetConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!publicKey) return;
    fetch(`${API_BASE}/api/v1/public/widgets/${encodeURIComponent(publicKey)}/config`)
      .then(async (res) => {
        if (!res.ok) throw new Error("Widget unavailable");
        return (await res.json()) as WidgetConfig;
      })
      .then((data) => {
        setConfig(data);
        setMessages([{ id: "welcome", role: "assistant", content: data.welcome_message }]);
      })
      .catch(() => setError("Widget tidak tersedia atau domain tidak diizinkan."));
  }, [publicKey]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || loading || !publicKey) return;

    const userMsg: ChatMessage = { id: crypto.randomUUID(), role: "user", content: text };
    const assistantId = crypto.randomUUID();
    setMessages((prev) => [...prev, userMsg, { id: assistantId, role: "assistant", content: "" }]);
    setInput("");
    setLoading(true);

    try {
      const res = await fetch(
        `${API_BASE}/api/v1/public/widgets/${encodeURIComponent(publicKey)}/chat/stream`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: text, visitor_token: getVisitorToken(publicKey) }),
        },
      );
      if (!res.ok || !res.body) throw new Error("Failed to send message");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const raw = line.slice(5).trim();
          if (!raw || raw === "[DONE]") continue;
          try {
            const evt = JSON.parse(raw) as { delta?: string; content?: string };
            const chunk = evt.delta ?? evt.content ?? "";
            if (chunk) {
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, content: m.content + chunk } : m)),
              );
            }
          } catch {
            // Ignore non-JSON SSE frames
          }
        }
      }
    } catch {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId ? { ...m, content: "Maaf, terjadi gangguan. Silakan coba lagi." } : m,
        ),
      );
    } finally {
      setLoading(false);
    }
  }

  if (error) {
    return <div className="flex h-screen items-center justify-center p-4 text-sm text-red-600">{error}</div>;
  }

  const primaryColor = config?.theme?.primary_color ?? "#2563eb";

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100vh", background: "#fff", color: "#0f172a", fontFamily: "system-ui, sans-serif" }}>
      <header style={{ padding: "12px 16px", fontSize: 14, fontWeight: 600, color: "#fff", backgroundColor: primaryColor }}>
        {config?.name ?? "Assistant"}
      </header>
      <div style={{ flex: 1, overflowY: "auto", padding: 14, display: "flex", flexDirection: "column", gap: 10, fontSize: 13 }}>
        {messages.map((m) => (
          <div key={m.id} style={{ display: "flex", justifyContent: m.role === "user" ? "flex-end" : "flex-start" }}>
            <div
              className="ops-md-bubble"
              style={{
                maxWidth: "82%",
                borderRadius: 14,
                padding: "9px 13px",
                backgroundColor: m.role === "user" ? primaryColor : "#f1f5f9",
                color: m.role === "user" ? "#fff" : "#0f172a",
                lineHeight: 1.5,
              }}
            >
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.content || "..."}</ReactMarkdown>
            </div>
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <form onSubmit={handleSubmit} style={{ display: "flex", gap: 8, borderTop: "1px solid #e2e8f0", padding: 10 }}>
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Tulis pertanyaan..."
          style={{ flex: 1, borderRadius: 8, border: "1px solid #cbd5e1", padding: "8px 12px", fontSize: 13 }}
          disabled={loading}
        />
        <button
          type="submit"
          disabled={loading || !input.trim()}
          style={{ borderRadius: 8, border: "none", padding: "8px 14px", fontSize: 13, fontWeight: 600, color: "#fff", backgroundColor: primaryColor, cursor: "pointer", opacity: loading || !input.trim() ? 0.5 : 1 }}
        >
          Kirim
        </button>
      </form>
    </div>
  );
}
