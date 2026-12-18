# MercyMed Staff CMS

An editor that lets MercyMed clinic staff update their website without code: by **clicking** (0 AI tokens) or by **asking AI in plain English**. Every change is a **preview** until a person clicks **Approve & Save**.

> AUCA COM360 Final Project. The team's MercyMed website is kept **100% untouched**.

## Try it

| What | Link |
|---|---|
| Staff CMS | https://final-49mg.onrender.com/cms |
| Website | https://final-49mg.onrender.com/ |
| Staff password | `mercymed` |

> The free server sleeps when unused. The first visit can take up to 1 minute.

## How to use it

1. Open the Staff CMS and enter the password.
2. Click any **blue-bordered** part of the website, or type a request in **Ask AI**:
   - `Set Saturday 10:00 to 14:00`
   - `Add Dr. Timur as Dentist`
3. Check the preview, then click **Approve & Save** (publish) or **Cancel** (discard).

## 8 editable sections

| Tab | What is blocked |
|---|---|
| Hours | fake times like `27:00`, closing before opening |
| Contact | wrong phone or email, negative price |
| Team | missing name or role |
| Services | negative or non-number prices |
| FAQ | empty question or answer |
| News | missing title, wrong date |
| Orgs | missing title or description |
| Promo | unsafe `javascript:` links |

In every section, code like `<script>` is blocked. All checks run in Python on the server.

## Safety

- The AI **cannot save**. Only a person clicking **Approve & Save** can.
- The AI can only use 9 small Python tools. All other tools are switched off.
- AI edits go through the same checks as manual edits.

## Settings (`.env` or Render Environment)

| Variable | What it is |
|---|---|
| `GEMINI_API_FREE` | Gemini API key (tried first) |
| `GEMINI_API_PAID` | Optional backup key, used only if the free key fails |
| `MAX_PAID_CALLS` | Max paid AI calls per day, default `30`, so it can't cost much |
| `CMS_PASSWORD` | Staff password (`mercymed`) |
| `SUPABASE_URL`, `SUPABASE_KEY` | Supabase database, so saved edits are never lost |

Keys are never put on GitHub.

## Run locally

```
cd final-project
python -m venv .venv
.venv\Scripts\activate          (Mac: source .venv/bin/activate)
pip install -r requirements.txt
python app.py                   (or: python app.py --offline  for no AI key, 0 tokens)
```

Open http://127.0.0.1:8000/cms

## Files

| File | What it is |
|---|---|
| `cms.html` | the editor panel (Lessons 1–11 HTML only) |
| `cms.css` | the editor styles (Flexbox + box model only) |
| `app.py` | Python server: AI, checks, Supabase saving |
| `requirements.txt` | `flask`, `google-antigravity` |
| everything else | the team's MercyMed website, unchanged |
