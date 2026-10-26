# Pahunch

Pahunch is a learning-oriented, full-stack public-benefits portal. Citizens can discover schemes, check profile-based eligibility, review document checklists, and continue to an official scheme website to apply. Pahunch does not collect documents or track government applications. It also includes a transparent, rules-based scheme assistant.

## Run locally

Requirements: Node.js 20+, npm, and Python 3.10+.

1. Install frontend dependencies: `npm install`
2. Install API dependencies: `python -m pip install -r requirements.txt`
3. Start both the API and portal together: `npm run dev`. Vite waits for the API health endpoint before it starts, so the browser cannot send requests before the backend is ready.
4. Open the URL printed by Vite (usually `http://localhost:5173`). The API is available at `http://127.0.0.1:8000`.

Stop any separately running Vite/API terminals before starting `npm run dev`; the combined command owns both services and reports startup errors in the same terminal. When using Neon, the API can take a little time to initialize; the frontend waits up to two minutes. If the health endpoint still does not respond, the combined command stops and prints the API startup error instead of opening a broken frontend. Press **Ctrl+C** to stop both services together.

Demo account (local SQLite mode only): **demo@pahunch.in** / **Pahunch123!**

Interactive API docs are at `http://localhost:8000/api/v1/docs`. With no `DATABASE_URL`, the API uses local SQLite, creates `backend/data/pahunch.db`, and seeds example schemes and the demo account.

## Use Neon for the database (keep the app running locally)

Neon hosts the PostgreSQL database only. The React website and FastAPI backend still run on your computer, just as in the local setup above.

1. Sign in to [Neon](https://console.neon.tech/) and open your project.
2. Choose **Connect**, select the database/branch, and copy the **pooled connection string**. Keep this string private.
3. In the project folder, make a copy of `.env.example` named `.env`.
4. Open `.env` in Notepad. Paste the Neon connection string after `DATABASE_URL=`. Generate a secret in PowerShell with `py -3.12 -c "import secrets; print(secrets.token_urlsafe(48))"` and paste its output after `PAHUNCH_JWT_SECRET=`.
5. Save `.env`. Do not send it to anyone, upload it to GitHub, or put these values into frontend code. `.env` is excluded from Git.
6. In a PowerShell window opened in the project folder, install/update packages with `py -3.12 -m pip install -r requirements.txt`. Start the API using `py -3.12 -m uvicorn backend.main:app --reload`.
7. In a second PowerShell window in the project folder, run `npm run dev`, then open the local address printed by Vite (usually `http://localhost:5173`).
8. Register a new account in Pahunch. When `DATABASE_URL` points to Neon, accounts and eligibility profiles are stored in Neon. The API creates the PostgreSQL tables and seeds the example schemes on first start. Hosted database mode does not create the public demo login.

If you want to return to local SQLite, remove or blank `DATABASE_URL` in `.env` and restart the API. Changing databases does not automatically copy accounts or profiles from SQLite to Neon. Keep Neon credentials private and use Neon's backup/restore features before important database changes.

### Verify account email with Gmail

New accounts must verify control of their email inbox before they can sign in. Registration requires Gmail SMTP settings; without them the API returns a clear configuration error instead of creating an unverified account.

1. In `.env`, set `PAHUNCH_SMTP_EMAIL` to the Gmail address that will send verification links.
2. Enable 2-Step Verification for that Google account, then create a Google **App Password**. Set it as `PAHUNCH_SMTP_APP_PASSWORD` (remove spaces). Do not use your ordinary Gmail password.
3. Set `PAHUNCH_PUBLIC_URL` to the exact origin where users open Pahunch. Keep `http://localhost:5173` for local use; set your deployed HTTPS origin for a deployed frontend.
4. Restart the API. Register with an inbox you can access and follow its verification link within 24 hours.

Keep all SMTP values in the private backend `.env`; never put them in frontend variables, source control, or chat. Email verification confirms mailbox access, not a person's legal identity. It does not reject a valid address solely because the provider is Gmail, Outlook, or another generic mailbox provider.

### Tables created in Neon

On startup, Pahunch creates `users`, `profiles`, `schemes`, `volunteer_applications`, and `help_requests` in the selected Neon database. `users` holds login accounts; `profiles` holds one eligibility profile per user; `schemes` holds the searchable programme catalogue and document checklists; `volunteer_applications` stores requests for volunteer access; and `help_requests` stores citizen requests for personal guidance. A `LEFT JOIN` of `users` and `profiles` powers the admin-only profiles table in the app.

Older versions of Pahunch created `applications`, `application_events`, and `application_documents`. This version no longer creates, reads, or writes those tables. If they already exist in your Neon database, they are left untouched so existing records are not deleted automatically; any previously uploaded files remain there until the database owner chooses to remove them.

### Promote an account to administrator

New accounts are citizens by default. First create the account using the website. Then, in Neon's **SQL Editor**, run this query after replacing the email with the account to promote:

```sql
UPDATE users SET role = 'admin' WHERE email = 'your-admin-email@example.com';
```

The app reads the account role from the database on refresh. Admins see a distinct **Administrator account** label and dedicated **Review queue**, **Scheme management**, and **Volunteer applications** navigation; they do not need to complete a citizen eligibility profile to use these tools. If an account was just promoted but still shows **Citizen account**, confirm that the SQL ran against the same Neon project, branch, and database used by `DATABASE_URL`, then sign out and sign back in. The API checks the database role on every protected admin request; citizens cannot view the profiles table or add/edit/delete schemes.

The admin form accepts the scheme's official application website URL, department, benefit, eligibility limits (age, income, state, category, and gender), and required-document checklist. Add a verified government or authorized scheme portal URL where a citizen can continue the application process. Scheme changes invalidate the in-memory catalogue cache, and the new criteria are immediately used for eligibility matching. Deleting a published scheme deactivates it so it disappears from both the citizen catalogue and the normal admin list while preserving history and help-request references; administrators can view archived records with `GET /api/v1/admin/schemes?status=inactive`. Unpublished schemes are deleted. The admin page supports adding and deleting schemes; the REST API also supports updating a scheme with `PUT /api/v1/admin/schemes/{scheme_id}`.

### Volunteer application guidance

Citizens can request volunteer guidance from a scheme's detail view or from the **Need help from a person?** form in their eligibility profile, even before completing that profile. The profile form requires citizens to actively select which published scheme they need help with, then asks for consent to share their name, account email, scheme, and message. When an approved, email-verified volunteer is available, Pahunch automatically assigns the request to the volunteer with the fewest active requests; if only one volunteer is approved, waiting open requests are also assigned to them when they open the **Volunteer desk** or when an admin approves them. The assigned volunteer sees the citizen's name and email (with consent), chosen scheme, and request details in their desk and can mark it complete. If no volunteer is available, the request remains queued. Citizens can delete any of their help requests from the profile, including requests already assigned to a volunteer. Volunteer/citizen chat is not available. Citizens can apply to **Become a volunteer** from the sidebar; after applying, that sidebar entry changes to an application-status link and duplicate pending applications are rejected. Administrator approval is required before volunteer requests are assigned. Applicants can check status from the same sidebar entry.

Volunteers provide guidance only: they must not ask for passwords, one-time codes, or uploaded identity documents, and they cannot submit a government application for a citizen. The **Open official website** link remains the place to review current rules and apply. Pahunch cannot confirm submission or track government application status. Eligibility results and checklists are guidance and must be verified with the official authority.

### Document checklist and applying

Scheme details show the documents to prepare; Pahunch has no document upload or application submission form. The government/authorized portal handles the documents and application. Users should use that official portal's confirmation and tracking instructions.

### Scheme catalogue sources and review status

The catalogue is **not a live feed and is not a complete list of Indian government schemes**. It contains six illustrative examples seeded in `backend/main.py` and 20 additional national-programme candidates in `backend/national_schemes.json`. The candidates span agriculture, business, education, energy, healthcare, housing, insurance, livelihoods, and social welfare, and include links to government or authorized programme portals.

The 20 candidates are inserted as **admin-review drafts** at backend startup. They are not visible in the citizen scheme directory until an administrator reviews and publishes them. Seeding is idempotent and does not overwrite an existing record or admin edit. Their application-window status is deliberately conservative: three are marked seasonal and 17 have no verified general intake date; none is claimed to be open. "Seasonal" does not mean applications are currently open. Check each linked portal and current local/state rules before publishing or relying on a record. Eligibility notes identify criteria that Pahunch's profile cannot evaluate, and document prompts may direct the user to confirm the current official checklist rather than claiming an exact list.

The six original examples are PM-KISAN, Ayushman Bharat PM-JAY, PM Awas Yojana – Urban, Sukanya Samriddhi Yojana, the National Scholarship Portal, and Pradhan Mantri MUDRA Yojana. Their descriptions, benefits, eligibility, document lists, and destinations are illustrative and should also be checked against current official rules. None of the catalogue entries are automatically refreshed from government sources.

## What is included

- React + Vite responsive portal with overview, searchable scheme directory, eligibility profile, document checklists, official-site links, and assistant.
- English, Hindi, Punjabi, and Himachali language options. The frontend loads maintained UI translation catalogs from `GET /api/v1/translations/{language}`; this is a project API, not automatic machine translation. Scheme names/content, departments, and administrator-entered text remain in their original language unless a catalog translation is available.
- The rules-based scheme guide accepts English, Hindi, Punjabi, and Himachali language codes and returns localized guidance; it is not a generative AI chat service.
- FastAPI REST API under `/api/v1` with OpenAPI docs, pagination, filtering, sorting, validation, and resource-appropriate HTTP errors.
- SQLite (local) or Neon PostgreSQL (database hosting only) relational schema for users, profiles, and schemes, with foreign keys, constraints, and indexes.
- PBKDF2 password hashing, expiring signed JWT bearer tokens, citizen/admin role checks, and a basic in-memory per-IP rate limit.
- Profile-based eligibility matching, document checklists, and direct links to official scheme websites; all application submission occurs outside Pahunch.
- Short-lived in-memory cache for scheme catalogue results. The cache is intentionally small and process-local for the single-instance teaching setup.
- API tests cover authentication, scheme search and eligibility, profile updates, translation catalogs, scheme checklist and external-site details, assistant responses, admin permissions and scheme management, and hosted database safeguards.

## API examples

Authenticate with `POST /api/v1/auth/login`; send the returned token as `Authorization: Bearer <token>`.

- `GET /api/v1/schemes?q=health&category=Healthcare&page=1&page_size=12&sort=featured`
- `GET /api/v1/eligibility`
- `GET` / `PUT /api/v1/profile`
- `POST /api/v1/assistant/chat`

The API does not provide application submission, document upload, or application tracking endpoints. Scheme and profile updates use appropriate POST/PUT operations; missing resources return 404, invalid data returns 422, and unauthenticated requests return 401.

## Run the API tests

```sh
py -3.12 -m unittest discover -s tests -v
```

The API tests use a temporary SQLite database, so they do not change the local demo database. They cover volunteer access approval, consent-gated requests, claiming and contact privacy, and removing referenced schemes from public listings.

## Curriculum map and design choices

- **REST/API design:** versioned resource URLs, GET/POST/PUT/PATCH, idempotent profile replacement, status/error conventions, query filters, sort, pagination, Pydantic validation, and generated OpenAPI docs. The current login is a first-party demo flow; OAuth 2.0 authorization-code and client-credentials integrations can be added when an identity provider or service client is selected.
- **Database design:** normalized SQLite/PostgreSQL tables with PK/FK constraints, indexes, and parameterized queries. SQL is a good fit for citizen profiles and scheme eligibility rules. A document store could suit flexible scheme metadata, Redis could hold shared cache/rate-limit state, and Cassandra is not justified for this demo's access patterns. The current schema bootstrap is idempotent; a production rollout should use versioned migrations.
- **Auth/security:** signed, expiring JWTs, salted PBKDF2 password hashes, citizen/admin role checks, request validation, and rate limiting. This demo sends bearer tokens from the browser. For production, replace the development JWT secret, use HTTPS and secure HttpOnly cookies or a managed identity provider, and add CSRF protection if cookie authentication is enabled.
- **Scaling/caching:** the scheme catalogue uses a short TTL cache-aside pattern, with in-process rate limiting. These are single-process teaching implementations, not shared infrastructure. Admin scheme changes explicitly invalidate the catalogue cache. A multi-worker deployment should use Redis for shared cache/rate-limit state, a reverse proxy/load balancer such as NGINX, database read replicas where needed, and a CDN for static assets.
- **Frontend:** React components, JSX, hooks, local state, asynchronous `fetch` calls, loading/error states, and responsive CSS Grid/Flexbox. Semantic forms, labels, keyboard focus styles, status announcements, and reduced-motion support are included. React Query/Redux are deliberately not added for this small client; they become useful as shared client state and background revalidation needs grow.
- **Testing/docs:** API behavior is exercised with automated FastAPI tests, and interactive Swagger/OpenAPI docs are available at `/api/v1/docs`.

## Important demo limitations

Scheme data is illustrative, eligibility results are indicative (not an official decision), and the assistant is a transparent rules-based demo—not a generative AI model. Verify scheme details and application links with the relevant government department before relying on them. Pahunch does not receive applications or know their status. The included local demo credentials, in-memory rate limiter/cache, and SQLite database are not production settings. Admin role promotion is performed by an authorized database operator, and admin endpoints are RBAC-protected. When using Neon, keep its connection string and the JWT secret in the ignored `.env` file; never include secrets in frontend code or commit them. The Hindi/English toggle translates built-in interface text; official scheme titles, catalogue data, and administrator-entered descriptions stay in their supplied language to avoid altering legal programme wording.
