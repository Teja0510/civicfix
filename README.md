# CivicFix

CivicFix is a local, full-stack demonstration of a municipal complaint and service operations platform. It includes a responsive role-based browser app, a Flask JSON API, SQLite persistence, a deterministic complaint classifier, sample data, department assignment, SLA tracking, notifications, analytics, report export, and audit events.

The demonstration starts without an AI provider, email service, or external database. AI recommendations are labeled as fallback suggestions and do not make assignment or verification decisions.

## Requirements

- Python 3.10 or newer
- pip

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The app creates `civicfix.db` and an `uploads/` directory on first start. The server binds to localhost by default. Set `APP_PORT` to change the port.

## Demo accounts

All demo passwords are for local demonstration only.

| Role | Email | Password |
| --- | --- | --- |
| Citizen | `citizen@civicfix.demo` | `citizen` |
| Employee · Water Supply | `employee@civicfix.demo` | `employee` |
| Employee · Roads | `roads@civicfix.demo` | `employee` |
| Department head | `head@civicfix.demo` | `head` |
| Municipal administrator | `admin@civicfix.demo` | `admin` |
| System administrator | `sysadmin@civicfix.demo` | `admin` |

You can also register a new citizen account from the sign-in page. The seed dataset is fictional and initializes only when the database has no users. Delete the local SQLite database to restore a fresh demo dataset.

## Main workflows

1. Sign in as a citizen and submit an issue with location, contact details, category suggestion, and optional image attachments.
2. CivicFix creates a unique tracking number, stores a `UNDER_REVIEW` complaint, records a keyword-based category and priority recommendation, and notifies administrators.
3. The matching department's employees can see AI-suggested complaints in their review queue as read-only items. They do not count as assigned work until a department head or administrator approves an assignment. An approved assignment creates a task and demonstration SLA deadline (Critical 4h, High 24h, Medium 72h, Low 120h).
4. Department employees update work status, add internal notes, request cross-department support, attach evidence, and submit a resolution.
5. A department head verifies the resolution and closes the complaint. Citizens can leave a one-time rating or reopen a closed issue.
6. Administrators review workload, analytics, insights grounded in stored records, audit events, and filtered CSV reports.

## API

The API is served at `/api`. Authenticated requests use `Authorization: Bearer <token>`. List responses include pagination metadata where applicable and all responses use `{ "ok": true, "data": ... }` or `{ "ok": false, "error": { "message": ... } }`.

Key routes include:

- `POST /api/auth/login`, `POST /api/auth/register`, `POST /api/auth/logout`, `GET /api/auth/me`
- `GET|POST /api/complaints`, `GET /api/complaints/<id>`, `PATCH /api/complaints/<id>`
- `POST /api/complaints/<id>/analyze|assign|status|comments|evidence|support`
- `GET|POST /api/departments`, `GET|POST /api/users`, `PATCH /api/users/<id>`
- `GET|POST /api/tasks`, `PATCH /api/tasks/<id>`, `GET /api/support-requests`, `PATCH /api/support-requests/<id>`
- `GET /api/dashboard/summary`, `/api/dashboard/analytics`, `/api/insights`
- `GET /api/notifications`, `/api/reports`, `/api/reports.csv`, `/api/audit-logs`, `/api/health`

Use `GET /api/health` for a basic readiness response. Complaint lists accept `page`, `limit`, `q`, `status`, `priority`, `category`, and `department_id` filters. Report exports accept date and department filters.

## Checks

Run the acceptance-focused local checks with:

```powershell
python -m unittest discover -s tests -v
```

## Configuration and limitations

- `DATABASE_PATH` and `STORAGE_PATH` can point to local paths. `.env.example` is a safe reference; install `python-dotenv` separately if you want automatic `.env` loading, or set environment variables in the shell.
- Uploads are limited to 8 MB per request; complaint attachments accept JPG, JPEG, PNG, and WebP. Resolution evidence also accepts PDF.
- Timestamps are stored as UTC ISO-8601 values and formatted in the viewer's browser timezone.
- The SLA sweep runs idempotently when API traffic arrives, with a 45-second throttle. This keeps the single-process local demo dependency-free; production should move monitoring to a durable background worker.
- Demo SLA targets are examples, not official service commitments. Municipal working calendars, map-based jurisdiction, email/SMS delivery, PDF reports, and production object storage are not configured in this MVP.
- The classifier is deterministic keyword matching. Its scores are heuristic, its output requires staff review, and it does not use an external AI service.
- In-memory API pagination is backed by SQLite queries; larger production deployments should add database migrations, rate limiting, managed secrets/storage, backups, monitoring, and deployment hardening.
- Demo credentials are intentionally simple and must never be reused for a public deployment. Use HTTPS, a managed authentication service, rotated secrets, and production security review before exposing this application outside localhost.

## Render deployment

The `render.yaml` Blueprint configures the Flask web service, health check, and a 1 GB persistent disk mounted at `/var/data`; SQLite and uploads are both stored there. It runs one web instance because a local SQLite database must not be shared across multiple instances. Production mode disables the seeded demo accounts. During the first Render setup, set `INITIAL_ADMIN_EMAIL` and a unique `INITIAL_ADMIN_PASSWORD` of at least 16 characters in Render's secret prompts. The administrator is created on first boot. Do not use a demo password for this account.

The Blueprint uses Render's Starter web plan because Render does not provide persistent disks to free web services. Current published pricing lists the Starter web service at $7/month and disk at $0.25/GB/month; a 1 GB disk makes the listed base cost about $7.25/month before any applicable taxes or usage charges. Confirm the current price and get the account owner's approval before creating the service. The free web plan loses local files at restart, and Render's free Postgres expires after 30 days, so neither is configured for CivicFix's persistent demo data. See [Render pricing](https://render.com/pricing), [free plan limitations](https://render.com/docs/free), and [persistent disks](https://render.com/docs/disks).

To deploy after the Blueprint has been pushed to GitHub, sign in to Render, choose **New → Blueprint**, connect the public `Teja0510/civicfix` repository, review the paid web plan and disk, enter the initial administrator email and password in Render's prompts, and create the Blueprint. Render will show the public `onrender.com` URL when its first deploy finishes.
