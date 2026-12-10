# Pahunch

Pahunch is a learning-oriented, full-stack public-benefits portal. Citizens can discover schemes, check profile-based eligibility, review document checklists, and continue to an official scheme website to apply. Pahunch does not collect documents or track government applications. It includes a multilingual AI voice-and-text guide that can propose profile updates and offer a consent-based volunteer request.

## Run locally

Requirements: Node.js 20+, npm, and Python 3.12+ available on your `PATH`.

1. Install frontend dependencies: `npm install`
2. Install API dependencies: `python -m pip install -r requirements.txt`
3. Start both the API and portal together: `npm run dev`. Vite waits for the API health endpoint before it starts, so the browser cannot send requests before the backend is ready.
4. Open the URL printed by Vite (usually `http://localhost:5173`). The API is available at `http://127.0.0.1:8000`.

Stop any separately running Vite/API terminals before starting `npm run dev`; the combined command owns both services and reports startup errors in the same terminal. When using Neon, the API can take a little time to initialize; the frontend waits up to two minutes. If the health endpoint still does not respond, the combined command stops and prints the API startup error instead of opening a broken frontend. Press **Ctrl+C** to stop both services together.

Demo account (local SQLite mode only): **demo@pahunch.in** / **Pahunch123!**

Interactive API docs are at `http://localhost:8000/api/v1/docs`. With no `DATABASE_URL`, the API uses local SQLite, creates `backend/data/pahunch.db`, and seeds example schemes and the demo account.

### Run with Docker

The [Dockerfile](./Dockerfile) builds the React frontend and serves it from FastAPI in the same container.

1. Configure `.env` with a persistent PostgreSQL `DATABASE_URL` and a private `PAHUNCH_JWT_SECRET` as described below. Docker containers do not retain SQLite data when replaced.
2. Build and run from the project directory:

   ```sh
   docker build -t pahunch .
   docker run --rm --env-file .env -p 10000:10000 -e PORT=10000 pahunch
   ```

3. Open `http://localhost:10000`. The API health check is at `/api/v1/health`.

### Deploy to Render

The repository includes [render.yaml](./render.yaml) for a Docker-based Render web service. To deploy, push this repository to GitHub, create a **Blueprint** in the Render dashboard, and select the repository. During setup, provide `DATABASE_URL` using a persistent PostgreSQL database such as Neon; do not use SQLite for a hosted deployment. Render generates `PAHUNCH_JWT_SECRET`. `PAHUNCH_GEMINI_API_KEY` is required for structured scheme extraction from scraped pages; add it in the service's **Environment** settings. The Sarvam key is optional. After the first deployment, use the `onrender.com` service URL to open Pahunch; Render checks `/api/v1/health`.

I have not deployed the service from this workspace: Render account access and a configured PostgreSQL connection are required. Keep database and API credentials in Render's environment settings, never in the repository.

## Use Neon for the database (keep the app running locally)

Neon hosts the PostgreSQL database only. The React website and FastAPI backend still run on your computer, just as in the local setup above.

1. Sign in to [Neon](https://console.neon.tech/) and open your project.
2. Choose **Connect**, select the database/branch, and copy the **pooled connection string**. Keep this string private.
3. In the project folder, make a copy of `.env.example` named `.env`.
4. Open `.env` in Notepad. Paste the Neon connection string after `DATABASE_URL=`. Generate a secret in PowerShell with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and paste its output after `PAHUNCH_JWT_SECRET=`.
5. Save `.env`. Do not send it to anyone, upload it to GitHub, or put these values into frontend code. `.env` is excluded from Git.
6. In a PowerShell window opened in the project folder, install/update packages with `python -m pip install -r requirements.txt`. Start the API using `python -m uvicorn backend.main:app --reload`.
7. In a second PowerShell window in the project folder, run `npm run dev`, then open the local address printed by Vite (usually `http://localhost:5173`).
8. Register a new account in Pahunch. When `DATABASE_URL` points to Neon, accounts and eligibility profiles are stored in Neon. The API creates the PostgreSQL tables and seeds the example schemes on first start. Hosted database mode does not create the public demo login.

If you want to return to local SQLite, remove or blank `DATABASE_URL` in `.env` and restart the API. Changing databases does not automatically copy accounts or profiles from SQLite to Neon. Keep Neon credentials private and use Neon's backup/restore features before important database changes.

### Account signup

New accounts can sign in immediately; Pahunch validates email format but does not send verification emails or confirm inbox ownership. Configure independent anti-abuse and identity checks before operating a public production service.

### Live translation and voice assistant

The interface supports English, Hindi, and Punjabi. Hindi and Punjabi text is translated on demand by Sarvam AI rather than loaded from a bundled translation dictionary. To enable it, create a Sarvam API key from the [Sarvam dashboard](https://indus.sarvam.ai/key-management), copy `.env.example` to `.env`, set `PAHUNCH_SARVAM_API_KEY`, and restart the API. The key stays on the backend. Without it, untranslated interface text remains in English and the AI/voice assistant reports that the service is not configured.

The assistant can transcribe a short voice recording, answer in the selected language, and suggest profile details it heard. It shows proposed changes for review and saves them only after the user confirms. If someone asks about completing a scheme form, it can offer to connect them with an approved volunteer; a request is created only after the citizen chooses a scheme and explicitly consents to sharing their name, email, and message. A volunteer provides guidance only and cannot fill or submit a government application.

Before using the assistant, the user must opt in to sending their chat and relevant eligibility profile details to Sarvam AI. A separate voice recording is uploaded to Sarvam only when the user chooses the microphone and consents. Pahunch does not save voice recordings. Do not speak or type passwords, OTPs, Aadhaar numbers, or bank details. Review Sarvam's terms, pricing, and data-retention policy before enabling the API for a public deployment. The assistant does not submit forms or make official eligibility decisions.

### Tables created in Neon

On startup, Pahunch creates `users`, `profiles`, `schemes`, `volunteer_applications`, `help_requests`, and `help_messages` in the selected Neon database. `users` holds login accounts; `profiles` holds one eligibility profile per user; `schemes` holds the searchable programme catalogue and document checklists; `volunteer_applications` stores requests for volunteer access; `help_requests` stores citizen requests for personal guidance; and `help_messages` stores private messages exchanged by the citizen and their assigned volunteer. A `LEFT JOIN` of `users` and `profiles` powers the admin-only profiles table in the app.

Older versions of Pahunch created `applications`, `application_events`, and `application_documents`. This version no longer creates, reads, or writes those tables. If they already exist in your Neon database, they are left untouched so existing records are not deleted automatically; any previously uploaded files remain there until the database owner chooses to remove them.

### Promote an account to administrator

New accounts are citizens by default. First create the account using the website. Then, in Neon's **SQL Editor**, run this query after replacing the email with the account to promote:

```sql
UPDATE users SET role = 'admin' WHERE email = 'your-admin-email@example.com';
```

The app reads the account role from the database on refresh. Admins see a distinct **Administrator account** label and dedicated **Review queue**, **Scheme management**, and **Volunteer applications** navigation; they do not need to complete a citizen eligibility profile to use these tools. If an account was just promoted but still shows **Citizen account**, confirm that the SQL ran against the same Neon project, branch, and database used by `DATABASE_URL`, then sign out and sign back in. The API checks the database role on every protected admin request; citizens cannot view the profiles table or add/edit/delete schemes.

For local SQLite development, promote the local demo account from PowerShell in the project folder with `python -c 'import sqlite3; db=sqlite3.connect("backend/data/pahunch.db"); db.execute("UPDATE users SET role=? WHERE email=?", ("admin","demo@pahunch.in")); db.commit(); db.close()'`, then sign out and back in. The local demo account is intentionally the only pre-created account; use a separate citizen account when testing the public experience.

The admin form accepts the scheme's official application website URL, department, benefit, eligibility limits (age, income, state, category, and gender), and required-document checklist. Add a verified government or authorized scheme portal URL where a citizen can continue the application process. Scheme changes invalidate the in-memory catalogue cache, and the new criteria are immediately used for eligibility matching. Editing a published scheme returns it to draft and removes it from the citizen catalogue until a fresh review. Deleting a published scheme deactivates it so it disappears from both the citizen catalogue and the normal admin list while preserving history and help-request references; administrators can view archived records with `GET /api/v1/admin/schemes?status=inactive`. Unpublished schemes are deleted.

### Volunteer application guidance

Citizens can request volunteer guidance from a scheme's detail view, their eligibility profile, or the AI assistant when it offers help. Each request records a structured help topic, the citizen's preferred language, a short description, and consent to share their name, account email, scheme, topic, language, and message with the assigned volunteer. The preferred language is shown to volunteers so they can decide whether they can assist; assignment does not yet guarantee a language match. When approved volunteers are available, Pahunch assigns new and queued requests one at a time to the volunteer with the fewest active requests, so load remains as even as possible without interrupting existing conversations. Ties are resolved consistently by volunteer account ID. The volunteer desk summarizes active, waiting, and completed requests. The assigned volunteer and citizen can message each other inside Pahunch while the request is active; WebSocket updates deliver new messages live, with a five-second REST refresh fallback if the connection drops. Only those two participants can read or send messages; completing a request closes the chat for new messages but keeps its history available to both participants. Live broadcasts are held in API-process memory, so run one API worker or add shared pub/sub before scaling the backend across multiple workers. After completion, the citizen can submit one 1–5 rating with an optional comment; only the citizen who made the request can submit feedback. Contact details are shared only after consent. If no other approved volunteer is available, the request remains queued. Citizens can delete any of their help requests from the profile, including requests already assigned to a volunteer. Citizens can apply to **Become a volunteer** from the sidebar; after applying, that sidebar entry changes to an application-status link and duplicate pending applications are rejected. Administrator approval is required before volunteer requests are assigned. Admins should independently verify identity and suitability before granting access; Pahunch does not run background checks or collect identity-document uploads. Applicants can check status from the same sidebar entry.

Volunteers provide guidance only: they must not ask for passwords, one-time codes, or uploaded identity documents, and they cannot submit a government application for a citizen. The **Open official website** link remains the place to review current rules and apply. Pahunch cannot confirm submission or track government application status. Eligibility results and checklists are guidance and must be verified with the official authority.

### Document checklist and applying

Scheme details show the documents to prepare; Pahunch has no document upload or application submission form. The government/authorized portal handles the documents and application. Users should use that official portal's confirmation and tracking instructions.

### Scheme catalogue sources and review status

The catalogue is **not a complete list of Indian government schemes**. It contains six illustrative examples seeded in `backend/main.py` and 36 additional national-programme candidates in `backend/national_schemes.json`, for 42 starter records in total. The candidates span agriculture, business, education, energy, healthcare, housing, insurance, livelihoods, and social welfare, and include links to government or authorized programme portals. Only administrator-approved, published records appear in the citizen directory; new candidates are drafts until reviewed. Pahunch uses approved-domain web scraping to discover additional candidates: registered webpages can expose same-host scheme links and PDFs, while sitemap sources can enumerate matching official URLs. Citizens see national schemes (records with no state restriction) and schemes scoped to their profile state; a Punjab profile also matches the `PB` state code. The same regional filter is applied to scheme details, eligibility results, and volunteer-help scheme choices. The dashboard's potential matches require at least one structured profile criterion to match and no known criterion to conflict; schemes with unknown criteria alone are not presented as matches.

The 20 candidates are inserted as **admin-review drafts** at backend startup. They are not visible in the citizen scheme directory until an administrator reviews and publishes them. Seeding is idempotent and does not overwrite an existing record or admin edit. Their application-window status is deliberately conservative: three are marked seasonal and 17 have no verified general intake date; none is claimed to be open. "Seasonal" does not mean applications are currently open. Check each linked portal and current local/state rules before publishing or relying on a record. Eligibility notes identify criteria that Pahunch's profile cannot evaluate, and document prompts may direct the user to confirm the current official checklist rather than claiming an exact list.

The scheme detail view lists only scheme-specific document/checklist entries stored for that scheme. If none are verified, it says so and directs users to the official portal instead of showing generic document suggestions. PM Surya Ghar's portal registration steps identify a registered consumer mobile number, utility consumer account number, and consumer profile details; these are portal information fields, not a claim that those items must be uploaded as documents. The PMUY and PM Vishwakarma draft records include checklists taken from their official FAQs ([PMUY](https://pmuy.gov.in/faq.html), [PM Vishwakarma](https://pmvishwakarma.gov.in/Home/FAQ)); reviewers should re-check current rules before publishing. Startup only migrates these checklists when the database still contains the original placeholder text, leaving administrator-edited records unchanged.

For ongoing catalogue growth, use official open-data/API feeds where a department provides them. Treat any feed or permitted scraper output as an **untrusted candidate**, save its source URL and retrieval time, and send it to the admin review queue. Never publish based only on scraped text: a reviewer must open the official source and verify the current eligibility, benefit, dates, documents, and application URL. Respect portal terms, robots guidance, rate limits, and copyright; avoid scraping login-protected or personal-data pages. Pahunch does not scrape myScheme; its terms prohibit automated bots unless expressly authorized in writing. Editing a published scheme moves it back to draft until it is reviewed again.

Admins can register official webpages, PDFs, API endpoints, or sitemaps in **Scheme management → Web scraping**. The initial source list includes India.gov.in schemes, the National Government Services Portal, the National Scholarship Portal, and registered scheme websites. The source must use HTTPS and a government/programme host approved by Pahunch. Page discovery stays on the same host, checks `robots.txt`, follows at most five redirects only after validating each destination, rejects private-network addresses, and limits responses to 1 MB. Pahunch does not automate myScheme because its terms require written permission for bots; only set `PAHUNCH_MYSCHEME_AUTHORIZED=true` if that written authorization has been obtained. Set `PAHUNCH_GEMINI_API_KEY` in the deployment environment to extract structured scheme details; without it, source retrieval can run but no AI-extracted candidate is created. Evidence quotations are checked against the source text and unsupported values are removed. Every scraped candidate stays pending for human review and is never automatically published; use the separate **Review queue** page to approve or reject drafts. Admin-triggered scans run in the background so the request does not time out during a long scan; the admin page polls scan status and refreshes the candidate queue when it completes. A scan first establishes or updates the source fingerprint and extracts up to 12 documents or linked pages per source. Set `PAHUNCH_SCHEME_CHECK_INTERVAL_HOURS=0` to disable the in-process source schedule; for multi-worker deployments run a single scheduled scan instead of duplicate workers.

The source monitor runs its first content check about one minute after API startup, then every 168 hours by default. The separate **Scan sources now** action in **Scheme management → Web scraping** runs the registered webpage/PDF crawler and adds findings to the review queue; it does not wait for the full scan inside the browser request. Both paths only request HTTPS URLs on approved government domains (`.gov.in`, `.nic.in`) and the explicitly approved `maandhan.in` / `mudra.org.in` roots; they follow at most five redirects after validating each destination, accept responses up to 1 MB, and reject hosts that resolve to private network addresses. The content monitor stores a fingerprint and check status—not a replacement scheme description. A changed page or a failed check is shown in the admin panel; a changed-page flag clears after an admin publishes the reviewed scheme. Set `PAHUNCH_SCHEME_CHECK_INTERVAL_HOURS=0` to disable the in-process schedules. For a multi-worker deployment, disable them and schedule a single weekly run of `python -m backend.scheme_source_monitor` from the project directory instead, so workers do not duplicate checks. Expiry handling remains a separate daily archival job; expired entries are marked inactive/closed rather than hard-deleted.

Published schemes with an application deadline are automatically moved to inactive and marked closed after that date, through a daily check. Records are archived rather than permanently deleted so audit history and existing help-request references remain intact. Missing deadlines are not inferred from page content.

Admins can batch-load a JSON array from **Scheme management → Import JSON dataset** (up to 100 entries per file and 2 MB). Each entry uses the scheme form's fields, with an optional stable `id`; the supplied `national_schemes.json` is an example. New records are always drafts, invalid records reject the batch, and IDs already in the database are skipped without overwriting admin changes. This makes approved datasets or reviewed scraper exports quick to load without trusting or auto-publishing them.

### Autofill on official application portals

A normal website cannot safely fill forms on another origin (for example, a government portal) because browsers enforce cross-origin isolation. Do not put personal details into URL query strings or silently inject them into third-party pages. A future autofill feature should be a separately installed browser extension with narrowly allowlisted official domains, user opt-in, a preview/confirm step for each fill, minimal permissions, and no automatic submission. Never store or autofill passwords, one-time codes, Aadhaar numbers, or bank credentials. The current Pahunch profile only contains eligibility information, so it is not sufficient for official-form autofill; collect any additional contact fields only when necessary and with explicit consent.

The six original examples are PM-KISAN, Ayushman Bharat PM-JAY, PM Awas Yojana – Urban, Sukanya Samriddhi Yojana, the National Scholarship Portal, and Pradhan Mantri MUDRA Yojana. They are seeded as admin-review drafts, just like imported candidates, and are not shown to citizens until reviewed and approved. Their descriptions, benefits, eligibility, document lists, and destinations are illustrative and should be checked against current official rules before approval. Scheme fields are never automatically refreshed from government sources; the monitor only flags visible-text changes for an admin.

## What is included

- React + Vite responsive portal with overview, searchable scheme directory, eligibility profile, document checklists, official-site links, and assistant.
- English, Hindi, and Punjabi interface options with bundled Hindi/Punjabi translations for the core interface and on-demand Sarvam translation for public scheme text. Personalized eligibility details stay in the browser and are not sent for translation.
- A voice-and-text AI guide with Sarvam speech transcription, multilingual answers, user-confirmed profile suggestions, and consent-based volunteer-help requests.
- FastAPI REST API under `/api/v1` with OpenAPI docs, pagination, filtering, sorting, validation, and resource-appropriate HTTP errors.
- SQLite (local) or Neon PostgreSQL (database hosting only) relational schema for users, profiles, and schemes, with foreign keys, constraints, and indexes.
- PBKDF2 password hashing, expiring signed JWT bearer tokens, citizen/admin role checks, and a basic in-memory per-IP rate limit.
- Profile-based eligibility matching, document checklists, and direct links to official scheme websites; all application submission occurs outside Pahunch.
- Short-lived in-memory cache for scheme catalogue results. The cache is intentionally small and process-local for the single-instance teaching setup.
- API tests cover authentication, scheme search and eligibility, profile updates, translation service integration, voice-assistant consent and structured suggestions, scheme checklist and external-site details, admin permissions and scheme management, and hosted database safeguards.

## API examples

Authenticate with `POST /api/v1/auth/login`; send the returned token as `Authorization: Bearer <token>`.

- `GET /api/v1/schemes?q=health&category=Healthcare&page=1&page_size=12&sort=featured`
- `GET /api/v1/eligibility`
- `GET` / `PUT /api/v1/profile`
- `POST /api/v1/assistant/chat`

The API does not provide application submission, document upload, or application tracking endpoints. Scheme and profile updates use appropriate POST/PUT operations; missing resources return 404, invalid data returns 422, and unauthenticated requests return 401.

## Run the API tests

```sh
python -m unittest discover -s tests -v
```

The API tests use a temporary SQLite database, so they do not change the local demo database. They cover volunteer access approval, consent-gated requests, participant-only volunteer chat, claiming and contact privacy, and removing referenced schemes from public listings.

## Curriculum map and design choices

- **REST/API design:** versioned resource URLs, GET/POST/PUT/PATCH, idempotent profile replacement, status/error conventions, query filters, sort, pagination, Pydantic validation, and generated OpenAPI docs. The current login is a first-party demo flow; OAuth 2.0 authorization-code and client-credentials integrations can be added when an identity provider or service client is selected.
- **Database design:** normalized SQLite/PostgreSQL tables with PK/FK constraints, indexes, and parameterized queries. SQL is a good fit for citizen profiles and scheme eligibility rules. A document store could suit flexible scheme metadata, Redis could hold shared cache/rate-limit state, and Cassandra is not justified for this demo's access patterns. The current schema bootstrap is idempotent; a production rollout should use versioned migrations.
- **Auth/security:** signed, expiring JWTs, salted PBKDF2 password hashes, citizen/admin role checks, request validation, and rate limiting. This demo sends bearer tokens from the browser. For production, replace the development JWT secret, use HTTPS and secure HttpOnly cookies or a managed identity provider, and add CSRF protection if cookie authentication is enabled.
- **Scaling/caching:** the scheme catalogue uses a short TTL cache-aside pattern, with in-process rate limiting. These are single-process teaching implementations, not shared infrastructure. Admin scheme changes explicitly invalidate the catalogue cache. A multi-worker deployment should use Redis for shared cache/rate-limit state, a reverse proxy/load balancer such as NGINX, database read replicas where needed, and a CDN for static assets.
- **Frontend:** React components, JSX, hooks, local state, asynchronous `fetch` calls, loading/error states, and responsive CSS Grid/Flexbox. Semantic forms, labels, keyboard focus styles, status announcements, and reduced-motion support are included. React Query/Redux are deliberately not added for this small client; they become useful as shared client state and background revalidation needs grow.
- **Testing/docs:** API behavior is exercised with automated FastAPI tests, and interactive Swagger/OpenAPI docs are available at `/api/v1/docs`.

## Important demo limitations

Scheme data is illustrative, eligibility results are indicative (not an official decision), and AI replies or machine translations can be inaccurate. Verify scheme details, translated requirements, and application links with the relevant government department before relying on them. Pahunch does not receive applications or know their status. The included local demo credentials, in-memory rate limiter/cache, and SQLite database are not production settings. Admin role promotion is performed by an authorized database operator, and admin endpoints are RBAC-protected. Keep Neon credentials, the JWT secret, and the Sarvam API key in the ignored backend `.env` file; never include secrets in frontend code or commit them.
