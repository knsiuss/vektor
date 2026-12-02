# Vektor Complete Setup Guide (English)

Vektor connects a single **Knowledge Base (RAG)** to multiple channels (**Web Widget, Telegram, WhatsApp, Discord**) with a **Live Inbox**, **Human Handover**, **PII Redaction**, and **Golden Q&A Evals**.

---

## 0. Prerequisites

1. **Upload Knowledge Base:** Open **Settings → Knowledge** and upload your SOPs, FAQs, catalogs, or internal guides. All channels share this grounded knowledge source.
2. **Public HTTPS URL (for Webhooks):** When testing locally, expose your backend with an HTTPS tunnel:
   ```bash
   cloudflared tunnel --url http://localhost:8000
   ```
3. **Token Encryption:** Set `KMS_MASTER_KEY` in production `.env` so all bot tokens are envelope-encrypted with AES-GCM at rest.

---

## 1. Web Chatbot Widget (`/widgets`)

Embed a public chat bubble on any website or app without requiring visitors to log in.

1. Open `/widgets` and enter a **Widget Name**, **Welcome Message**, and **Allowed Domains** (comma-separated, e.g. `localhost, yoursite.com, *.yoursite.com`).
2. Click **Create Widget** to get your Public Key (`vwk_...`) and `<script>` snippet.
3. Paste the `<script>` right before the closing `</body>` tag:
   ```html
   <script src="https://app.yoursite.com/widget.js" data-widget-key="vwk_xxx" async></script>
   ```

> **Built-in Security:** Unlisted origins receive `403 Forbidden`, IP rate limiting is enforced, and sensitive PII (**Email, Phone, IDs, Credit Cards**) is automatically redacted before reaching external LLMs.

---

## 2. Omnichannel Bots (`/channels`)

| Channel | Quick Setup Steps |
| --- | --- |
| **Telegram** | Message `@BotFather` → `/newbot` → copy Bot Token → paste in `/channels` → enter Public HTTPS URL → click **Auto-Setup Webhook**. |
| **WhatsApp Cloud API (Official)** | Copy `Phone Number ID` & `Permanent Access Token` from Meta Developers → create connector in `/channels` → set Webhook URL & Verify Token in Meta Webhooks (subscribe to `messages`). |
| **WhatsApp QR Bridge (WAHA)** | Run `docker run -it -p 3001:3000 devlikeapro/waha` → scan QR in WAHA dashboard → enter Bridge URL in `/channels` → point WAHA webhooks to Vektor's Webhook URL. |
| **Discord Bot** | Copy `Application Public Key` from Discord Developer Portal → create connector in `/channels` → paste Webhook URL as **Interactions Endpoint URL** (Ed25519 + PING verified automatically). |

---

## 3. Live Inbox, Handover & 1-Click Promote to KB (`/inbox`)

- **Real-Time SSE:** Incoming messages from Telegram, WhatsApp, and Discord stream live without page refresh.
- **Assign to Me:** Claim a session so your team knows who is handling the customer.
- **Take Over (Human Handover):** Pause AI auto-replies and respond manually directly to the customer's channel. After **2 consecutive `unknown` replies**, Vektor automatically escalates to Human Handover.
- **1-Click Promote to KB:** Click **Simpan ke KB** under any human agent reply to index that Q&A pair directly into your Knowledge Base (*closed-loop learning*).
- **Action Approvals:** Bot-drafted write actions queue in Action Approvals and only execute after an admin clicks **Approve → Execute**.

---

## 4. Evals & Knowledge Audit (`/evals`)

1. Add critical test questions with **Expected Facts** and **Forbidden Claims** in the *Golden Q&A Eval Suite*.
2. Click **Run Eval** before publishing prompt, model, or document changes to verify your `pass_rate`.
3. Check **Knowledge Freshness & Conflict Audit** regularly to update stale documents (`>90 days`) and resolve conflicting titles/policies.

---

## Quick Troubleshooting

- **Bot stopped replying on WA/Telegram?** Check `/inbox` — if *Human Handover* is active, click **Kembalikan ke AI**.
- **Web Widget returns `403`?** Ensure the site domain (or `localhost` in dev) is listed in *Allowed Domains*.
- **Webhook rejected (`401`/`403`)?** Confirm your public HTTPS URL is reachable and Verify Token / Public Key / Secret match.
