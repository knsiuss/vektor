# Panduan Lengkap Setup Vektor (Bahasa Indonesia)

Vektor menghubungkan satu **Knowledge Base (RAG)** ke berbagai channel sekaligus (**Web Widget, Telegram, WhatsApp, Discord**) dengan **Live Inbox**, **Human Handover**, **PII Redaction**, dan **Golden Q&A Evals**.

---

## 0. Persiapan Awal

1. **Upload Knowledge Base:** Buka **Settings → Knowledge**, lalu upload SOP, FAQ, katalog, atau panduan perusahaan kamu. Semua bot akan menjawab berdasarkan dokumen ini.
2. **URL HTTPS Publik (untuk Webhook):** Jika testing dari lokal, ekspos backend memakai tunnel HTTPS:
   ```bash
   cloudflared tunnel --url http://localhost:8000
   ```
3. **Enkripsi Token:** Pastikan `KMS_MASTER_KEY` terisi di `.env` production agar seluruh token bot dienkripsi AES-GCM di database.

---

## 1. Web Chatbot Widget (`/widgets`)

Pasang bubble chat publik di website/aplikasi tanpa mewajibkan pengunjung login.

1. Buka `/widgets`, isi **Nama Widget**, **Pesan Sambutan**, dan **Allowed Domains** (pisahkan koma, mis. `localhost, domainmu.com, *.domainmu.com`).
2. Klik **Buat Widget** untuk mendapatkan Public Key (`vwk_...`) dan potongan `<script>`.
3. Tempel potongan `<script>` tepat sebelum tag `</body>` di website kamu:
   ```html
   <script src="https://app.domainmu.com/widget.js" data-widget-key="vwk_xxx" async></script>
   ```

> **Keamanan otomatis:** Origin di luar allowlist otomatis ditolak (`403`), rate limit aktif per IP, dan data sensitif (**Email, No. HP, NIK, Kartu**) otomatis disensor oleh `PIIScrubber` sebelum dikirim ke LLM.

---

## 2. Omnichannel Bots (`/channels`)

| Channel | Cara Setup Singkat |
| --- | --- |
| **Telegram** | Chat `@BotFather` → `/newbot` → salin Bot Token → tempel di `/channels` → isi Public HTTPS URL → klik **Auto-Setup Webhook**. |
| **WhatsApp Cloud API (Resmi)** | Ambil `Phone Number ID` & `Permanent Access Token` di Meta Developers → buat connector di `/channels` → tempel Webhook URL & Verify Token di Meta Webhooks (subscribe `messages`). |
| **WhatsApp Scan QR (WAHA)** | Jalankan `docker run -it -p 3001:3000 devlikeapro/waha` → scan QR di dashboard WAHA → masukkan Bridge URL di `/channels` → arahkan webhook WAHA ke URL Vektor. |
| **Discord Bot** | Salin `Application Public Key` dari Discord Developer Portal → buat connector di `/channels` → tempel Webhook URL sebagai **Interactions Endpoint URL** (verifikasi Ed25519 & PING otomatis). |

---

## 3. Live Inbox, Handover & 1-Klik Simpan ke KB (`/inbox`)

- **Real-Time SSE:** Pesan baru dari Telegram, WhatsApp, dan Discord masuk otomatis tanpa perlu refresh.
- **Assign to Me:** Tandai sesi agar tim tahu CS mana yang sedang menangani customer tersebut.
- **Take Over (Human Handover):** Hentikan balasan AI sementara dan balas manual langsung dari dashboard. Jika AI gagal menjawab (`unknown`) **2x berturut-turut**, mode handover aktif otomatis.
- **1-Klik Simpan ke KB:** Klik **Simpan ke KB** di bawah balasan manual admin agar pasangan pertanyaan & jawaban langsung terindeks ke Knowledge Base (*closed-loop learning*).
- **Action Approvals:** Aksi tulis (*write actions*) dari bot ditahan di antrean dan hanya berjalan setelah admin klik **Approve → Execute**.

---

## 4. Evals & Knowledge Audit (`/evals`)

1. Tambahkan pertanyaan kritis beserta **Fakta Wajib** dan **Klaim Terlarang** di *Golden Q&A Eval Suite*.
2. Klik **Run Eval** sebelum merilis perubahan prompt, model, atau dokumen untuk memastikan skor `pass_rate` tetap tinggi.
3. Pantau **Knowledge Freshness & Conflict Audit** untuk memperbarui dokumen basi (`>90 hari`) atau menyelesaikan dokumen yang berpotensi konflik.

---

## Troubleshooting Cepat

- **Bot diam di WA/Telegram?** Cek `/inbox` — jika sedang dalam mode *Human Handover*, klik **Kembalikan ke AI**.
- **Web Widget error `403`?** Pastikan domain website (termasuk `localhost`) terdaftar di *Allowed Domains*.
- **Webhook ditolak (`401`/`403`)?** Pastikan URL publik HTTPS aktif dan Verify Token / Public Key / Secret cocok.
