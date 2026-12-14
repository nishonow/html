# MercyMed Staff CMS

An individual Staff CMS side panel built on top of the **untouched** MercyMed clinic website (AUCA COM360 Final Project).
Staff edit the **real website** directly: by clicking (0 AI tokens) or by typing plain-English / Russian / Kyrgyz requests (Antigravity SDK).
Every edit is a live **Preview** first. Nothing goes live until a human clicks **Approve & Save**.

## Quick Start (one line, live AI)

From the repo root (`c:\auca\html`), in PowerShell:

```powershell
final-project\.venv\Scripts\python.exe final-project\app.py
```

Then open in Chrome (do **not** double-click `index.html`; always use the `http://127.0.0.1:8000` link):

| What | URL |
|---|---|
| Staff CMS | http://127.0.0.1:8000/cms.html (or `/cms`) |
| Normal visitor site | http://127.0.0.1:8000/ (or click the exit icon in the CMS) |

First time on a new computer:

```powershell
cd final-project
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

`python app.py --offline` runs the same CMS with fixed rules and no AI key (0 tokens), useful for testing.

## 8 editable sections

| Tab | What staff can change | Safety checks |
|---|---|---|
| Hours | opening-hours rows, open/closed | blocks fake times like `27:00`, close before open |
| Contact | phone, WhatsApp, email, Instagram, addresses, base price | valid phone / email / digits, positive price |
| Team | doctor cards (names, roles, bio, languages, photo, order) | name and role required, years 0-60, known photos only |
| Services | titles, descriptions, prices, audience, bookable | blocks negative or non-numeric prices |
| FAQ | questions and answers | question and answer required |
| News | home-page updates with dates | title, text and `YYYY-MM-DD` date required |
| Orgs | corporate / school / embassy cards | title and description required |
| Promo | top announcement banner text, button, link, on/off | blocks `javascript:` links |

Every text has RU, KY and EN versions. The CMS follows the website's own language switcher.

## How it works

- Click any blue-outlined area on the website, or use the tabs in the sidebar. Direct edits cost **0 AI tokens**.
- **Ask AI in Plain English** (top of the sidebar) uses the Antigravity SDK with 9 safe Python tools. Built-in file, shell and web tools are switched off. The AI can only change the in-memory preview.
- The footer shows the unsaved changes with **Restore**, **Cancel** and **Approve & Save**. Only the human click saves.
- Toasts confirm save / undo / cancel. **Restore** opens a confirmation popup.
- Undo (20 steps), drag the sidebar edge to resize, hide the editor to see the visitor view, Desktop / Mobile (390px) preview switch.
- Approved content is stored in `cms_data.json`. `app.py` serves `js/data.js` with that content layered on top, so the team's site files are never edited.

## Files

| File | Purpose |
|---|---|
| `cms.html` | the ONE CMS panel file (Lessons 1-11 HTML tags only) |
| `cms.css` | the ONE CMS stylesheet (Flexbox + box model only) |
| `app.py` | Flask server, Antigravity SDK agent, validators, key fallback and spending cap |
| `requirements.txt` | `flask`, `google-antigravity` |
| everything else | the team's MercyMed website, unchanged |

## API keys and cost protection

Keys live **only** in a `.env` file (git-ignored) or in Render's Environment Variables. They are never written in code and never committed.

| Variable | Meaning |
|---|---|
| `GEMINI_API_FREE` | tried **first** on every request, model `gemini-3.1-flash-lite` |
| `GEMINI_API_PAID` | optional backup, used **only** if the free key fails, model `gemini-2.5-flash-lite` |
| `MAX_PAID_CALLS` | daily cap on paid calls (default `30`), so the paid key cannot drain money |
| `MAX_AI_CALLS_PER_MIN` | rate limit (default `8`) |
| `CMS_PASSWORD` | optional staff password required to save |

Example `.env` (keep it out of git):

```
GEMINI_API_FREE=your-free-key
GEMINI_API_PAID=your-paid-key
```

## Deploy on Render.com (free)

GitHub Pages cannot run Python, and Vercel's filesystem is read-only (so `Approve & Save` would fail). Use Render:

1. render.com -> Sign in with GitHub -> **New + -> Web Service** (not Static Site).
2. Pick the repo. Language **Python 3**, branch `main`, Root Directory `final-project`.
3. Build: `pip install -r requirements.txt` | Start: `python app.py` | Instance: **Free**.
4. Environment Variables: `GEMINI_API_FREE`, optional `GEMINI_API_PAID`, `MAX_PAID_CALLS=30`, optional `CMS_PASSWORD`.
5. Deploy, then open `https://<your-app>.onrender.com/cms.html`.

Render's free disk resets on every deploy, so saved edits return to the original site after a redeploy.
