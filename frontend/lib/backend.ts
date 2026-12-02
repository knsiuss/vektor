type BackendRequest = {
  path: string[];
  method: string;
  baseUrl: string | null;
  apiKey: string | null;
  allowedOrigins?: string;
  defaultBaseUrl?: string;
};

type ResolvedRequest = { url: string; apiKey?: string } | { error: string };

const routes: Record<string, string[]> = {
  chat: ["POST"],
  "chat/stream": ["POST"],
  conversations: ["GET"],
  "conversations/:id": ["GET", "DELETE"],
  "conversations/:id/compact": ["POST"],
  "knowledge/documents": ["GET"],
  "knowledge/documents/upload": ["POST"],
  "knowledge/documents/:id": ["DELETE"],
  "knowledge/documents/:id/visibility": ["PATCH"],
  "knowledge/documents/:id/grants": ["GET", "POST"],
  "knowledge/documents/:id/grants/:gid": ["DELETE"],
  "knowledge/documents/:id/reindex": ["POST"],
  "knowledge/audit": ["GET"],
  "knowledge/search": ["POST"],
  usage: ["GET"],
  "usage/timeseries": ["GET"],
  "usage/breakdown": ["GET"],
  "usage/feedback": ["GET"],
  "usage/budget": ["GET"],
  me: ["GET"],
  providers: ["GET", "POST"],
  "providers/models": ["POST"],
  "providers/test": ["POST"],
  "providers/api-key": ["DELETE"],
  "providers/profiles": ["GET", "POST"],
  "providers/profiles/:id": ["DELETE"],
  "providers/profiles/:id/models": ["POST"],
  keys: ["GET", "POST"],
  "keys/:id": ["DELETE"],
  "keys/:id/rotate": ["POST"],
  "tenant/policy": ["GET", "PUT"],
  "credits/balance": ["GET"],
  "credits/grant": ["POST"],
  workflows: ["GET", "POST"],
  "workflows/runs": ["GET"],
  "workflows/:id": ["DELETE"],
  "workflows/:id/runs": ["POST"],
  "workflows/runs/:id/approve": ["POST"],
  "mcp/resources": ["GET"],
  "mcp/tools/call": ["POST"],
  "mcp/servers": ["GET", "POST"],
  "mcp/servers/:id": ["DELETE"],
  "mcp/servers/:id/test": ["POST"],
  channels: ["GET", "POST"],
  "channels/analytics": ["GET"],
  "channels/:id": ["DELETE"],
  "channels/:id/telegram/setup": ["POST"],
  widgets: ["GET", "POST"],
  "widgets/:id": ["PATCH", "DELETE"],
  "inbox/sessions": ["GET"],
  "inbox/stream": ["GET"],
  "inbox/sessions/:id/messages": ["GET"],
  "inbox/sessions/:id/reply": ["POST"],
  "inbox/sessions/:id/handover": ["PATCH"],
  "inbox/sessions/:id/assign": ["PATCH"],
  "inbox/sessions/:id/messages/:mid/promote-kb": ["POST"],
  "evals/cases": ["GET", "POST"],
  "evals/cases/:id": ["DELETE"],
  "evals/run": ["POST"],
  "evals/from-feedback/:id": ["POST"],
  approvals: ["GET", "POST"],
  "approvals/:id/decision": ["POST"],
  "approvals/:id/execute": ["POST"],
  "artifacts/:id/evidence/:eid": ["GET"],
  health: ["GET"],
  prompts: ["GET"],
  "prompts/:id": ["PUT", "DELETE"],
  "auth/providers": ["GET"],
  "auth/me": ["GET"],
  "auth/logout": ["POST"],
  "auth/:id/start": ["GET"],
  "auth/:id/callback": ["GET"],
  orgs: ["GET", "POST"],
  "orgs/:id/members": ["POST"],
  "orgs/:id/members/:uid": ["DELETE"],
};

/** Hosts that mean "the machine the browser runs on" (loopback + unspecified + IPv4-mapped). */
export function isLoopbackHost(hostname: string): boolean {
  let host = hostname.toLowerCase().replace(/\.$/, "").replace(/^\[|\]$/g, "");
  if (host.startsWith("::ffff:")) host = host.slice(7);
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  if (host === "::1" || host === "0:0:0:0:0:0:0:1" || host === "::" || host === "0:0:0:0:0:0:0:0") {
    return true;
  }
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!v4) return false;
  const a = Number(v4[1]);
  return a === 127 || a === 0;
}

export function buildBackendRequest(input: BackendRequest): ResolvedRequest {
  const resource = input.path.join("/");
  let matchedIds: string[] = [];
  const match = Object.keys(routes).find((route) => {
    const routeParts = route.split("/");
    if (routeParts.length !== input.path.length) return false;
    const captured: string[] = [];
    const ok = routeParts.every((part, index) => {
      if (part.startsWith(":")) {
        captured.push(input.path[index]);
        return true;
      }
      return part === input.path[index];
    });
    if (ok) matchedIds = captured;
    return ok;
  });

  const isUuid = (val: string) => /^[a-f\d-]{36}$/i.test(val);
  const isProviderSlug = (val: string) => /^[a-z]{1,32}$/i.test(val);
  const isEvidenceSlug = (val: string) => /^[a-z0-9_-]{1,64}$/i.test(val);
  const isGrantId = (val: string) => /^[a-zA-Z0-9_.:@-]{1,128}$/.test(val);
  const idsValid = matchedIds.every((val, idx) => {
    if (isUuid(val)) return true;
    if (match?.startsWith("auth/") || match?.startsWith("prompts/")) return isProviderSlug(val);
    if (match?.startsWith("artifacts/") && idx === 1) return isEvidenceSlug(val);
    if (match === "knowledge/documents/:id/grants/:gid" && idx === 1) return isGrantId(val);
    if (match === "orgs/:id/members/:uid" && idx === 1) return isGrantId(val);
    return false;
  });
  if (
    !match ||
    !idsValid ||
    !routes[match].includes(input.method) ||
    input.path.some((part) => !part || part === "." || part === "..")
  ) {
    return { error: "This backend endpoint is not available to the frontend." };
  }

  let url: URL;
  try {
    url = new URL(input.baseUrl || input.defaultBaseUrl || "http://127.0.0.1:8000");
  } catch {
    return { error: "Enter a valid backend URL." };
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    return { error: "Backend URL must use HTTP or HTTPS." };
  }
  if (url.username || url.password || url.search || url.hash) {
    return { error: "Backend URL must not contain credentials, a query, or a fragment." };
  }

  const allowed = (input.allowedOrigins ?? "")
    .split(",")
    .map((origin) => origin.trim())
    .filter(Boolean);
  const localDefault = new URL(input.defaultBaseUrl || "http://127.0.0.1:8000").origin;
  if (url.origin !== localDefault && !allowed.includes(url.origin)) {
    return { error: "This backend origin is not allowed by the frontend server." };
  }

  const basePath = url.pathname.replace(/\/$/, "");
  url.pathname = `${basePath}/api/v1/${resource}`.replace(/\/+/g, "/");
  return { url: url.toString(), ...(input.apiKey ? { apiKey: input.apiKey } : {}) };
}
