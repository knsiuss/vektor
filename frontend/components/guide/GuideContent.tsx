"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type Lang = "id" | "en";

const QUICK_LINKS = [
  { href: "/widgets", labelId: "Buka Web Widgets", labelEn: "Open Web Widgets" },
  { href: "/channels", labelId: "Buka Channels", labelEn: "Open Channels" },
  { href: "/inbox", labelId: "Buka Live Inbox", labelEn: "Open Live Inbox" },
  { href: "/evals", labelId: "Buka Evals & Audit", labelEn: "Open Evals & Audit" },
];

export function GuideContent() {
  const [lang, setLang] = useState<Lang>("id");
  const [markdown, setMarkdown] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetch(`/guides/guide.${lang}.md`)
      .then((res) => (res.ok ? res.text() : "# Guide not found"))
      .then((text) => {
        if (active) setMarkdown(text);
      })
      .catch(() => {
        if (active) setMarkdown("# Failed to load guide");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [lang]);

  return (
    <div className="ops-stack">
      <div className="ops-row" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
          {QUICK_LINKS.map((item) => (
            <Link key={item.href} href={item.href} className="ops-back">
              {lang === "id" ? item.labelId : item.labelEn}
            </Link>
          ))}
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            onClick={() => setLang("id")}
            className={`ops-tab ${lang === "id" ? "is-active" : ""}`}
          >
            Bahasa Indonesia
          </button>
          <button
            type="button"
            onClick={() => setLang("en")}
            className={`ops-tab ${lang === "en" ? "is-active" : ""}`}
          >
            English
          </button>
        </div>
      </div>

      <article className="ops-card ops-md">
        {loading ? (
          <p className="ops-metric-label">Loading guide...</p>
        ) : (
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{markdown}</ReactMarkdown>
        )}
      </article>
    </div>
  );
}
