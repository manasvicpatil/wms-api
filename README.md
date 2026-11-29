# Warehouse Management System — API

Django REST Framework backend for the warehouse take-home. The UI, the main
documentation (`DESIGN.md`, `AI_USAGE.md`) and the Playwright suite live in the
UI repository: **https://github.com/manasvicpatil/wms-ui**.

## Runtime

- **Python 3.11 – 3.13** (developed and tested on 3.13). Django 5.1, DRF 3.17.
- Local database: **SQLite**, file path from `SQLITE_PATH` (default `./db.sqlite3`).
- Hosted database: PostgreSQL via `DATABASE_URL` (see "Deployment").

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export SQLITE_PATH=$PWD/local.sqlite3
# Demo account credentials — use your own disposable values (12-128 chars, no spaces)
export EVAL_ADMIN_USERNAME=demo_admin         EVAL_ADMIN_PASSWORD=<choose-one>
export EVAL_AUDITOR_USERNAME=demo_auditor     EVAL_AUDITOR_PASSWORD=<choose-one>
export EVAL_TECHNICIAN_USERNAME=demo_technician EVAL_TECHNICIAN_PASSWORD=<choose-one>

python manage.py migrate --noinput   # creates the 5x5 grid and SHUTTLE-01
python manage.py seed_demo           # demo accounts + 7 days of sample history
python manage.py runserver 127.0.0.1:8000 --noreload
```

Readiness probe: `GET /health/` → `200 {"status": "ok"}` (no authentication).

`evaluation.json` tells the evaluator to run `python manage.py seed_demo` and use
`/health/` as the ready path.

### Management commands

| Command | Effect |
| --- | --- |
| `migrate` | Schema plus structural data: 25 locations (A1 = transfer point) and one shuttle. Idempotent. |
| `seed_demo` | Creates **or updates** the three demo accounts from `EVAL_*` variables (skips any role whose password variable is missing — there is no default password). Seeds deterministic history **only when the database has no pallet records at all**; otherwise it changes no warehouse data. Safe to repeat. |
| `seed_demo --skip-history` | Accounts only. |
| `reset_demo --database <path> --yes-delete-warehouse-data` | **Destructive.** Deletes pallets and movements, then reseeds. Refuses unless the database is SQLite *and* `<path>` equals the active `SQLITE_PATH`. Users are kept. |

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `SQLITE_PATH` | `./db.sqlite3` | SQLite file (used when `DATABASE_URL` is unset). |
| `DATABASE_URL` | — | Postgres URL for hosted deployment. Takes precedence over `SQLITE_PATH`. |
| `DJANGO_SECRET_KEY` | dev key | **Required in production.** |
| `DJANGO_DEBUG` | `false` | Enables the browsable API. |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma separated. |
| `CORS_ALLOWED_ORIGINS` | localhost:5173/3000 | Comma separated UI origins. |
| `DJANGO_SECURE` | `false` | HTTPS redirect, HSTS, secure cookies (set `true` when hosted). |
| `TOKEN_TTL_HOURS` | `12` | Idle session expiry. |
| `LOGIN_THROTTLE_RATE` | `60/minute` | Per-IP login throttle. |
| `WMS_TIME_ZONE` | `UTC` | Where a "day" ends for the occupancy history. |
| `EVAL_*_USERNAME` / `EVAL_*_PASSWORD` | — | Demo accounts read by `seed_demo`. |

See `.env.example`. Never commit real passwords.

## Tests

```bash
python manage.py test        # 34 API tests: permissions, load/unload/hold rules, filters, profile, user admin, seed
```

## API summary

All endpoints except `/health/` and login require `Authorization: Bearer <token>`.
Errors share one shape: `{"detail": "...", "code": "...", "errors": {field: [...]}}`.

| Method & path | Roles | Notes |
| --- | --- | --- |
| `POST /api/auth/login/` | public | `{username, password}` → `{token, user}` |
| `POST /api/auth/logout/` | any | revokes this session's token |
| `GET/PATCH /api/auth/me/` | any | own profile: first/last name, email, avatar (data URL) |
| `POST /api/auth/change-password/` | any | `{current_password, new_password}`; other sessions signed out |
| `POST /api/auth/logout-all/` | any | revoke every session of this user |
| `GET /api/warehouse/` | any | 25 locations with pallet data + summary |
| `GET /api/pallets/?status=in_stock\|unloaded\|all&search=&location=&loaded_from=&loaded_to=` | any | inspection list (dates YYYY-MM-DD, inclusive) |
| `GET /api/pallets/<id>/` | any | pallet + its movement history |
| `POST /api/operations/load/` | technician, admin | `{pallet_number, barcode, product_name, quantity, location}` |
| `POST /api/operations/unload/` | technician, admin | `{location, pallet_id?}` — `pallet_id` guards against stale screens |
| `GET /api/movements/?kind=&search=&user=&location=&date_from=&date_to=&limit=` | any | operation log with filters |
| `GET /api/holds/?active=true` | any | location hold history / active holds |
| `POST /api/locations/<code>/hold/` | technician, admin | `{reason}`; empty storage locations only |
| `DELETE /api/locations/<code>/hold/` | technician, admin | release the hold |
| `GET /api/shuttle/` | any | identifier, status, battery from DB |
| `GET /api/dashboard/` | auditor, admin | counts, 7-day history, breakdowns |
| `GET /api/occupancy-history/?end=YYYY-MM-DD&days=7` | auditor, admin | any past week of daily occupancy / on hold / free, plus earliest data date |
| `GET/POST /api/users/` | admin | create auditor/technician |
| `PATCH/DELETE /api/users/<id>/` | admin | change role / remove access (deactivate) |
| `POST /api/users/<id>/set-password/` | admin | reset password, signs user out |

## Deployment (free tier)

Tested target: **Render** free web service + **Neon** free Postgres (no payment card).

- Build: `pip install -r requirements-deploy.txt && python manage.py collectstatic --noinput`
- Start: `python manage.py migrate --noinput && python manage.py seed_demo && gunicorn config.wsgi --bind 0.0.0.0:$PORT`
- Env: `DATABASE_URL` (Neon), `DJANGO_SECRET_KEY`, `DJANGO_SECURE=true`, `DJANGO_ALLOWED_HOSTS=<api-host>`,
  `CORS_ALLOWED_ORIGINS=https://<ui-host>`, and the six `EVAL_*` values holding the **hosted** passwords
  (set in the Render dashboard, never in the repo).

`render.yaml` describes the same service as a Blueprint.

### Local vs hosted differences

- SQLite locally, PostgreSQL hosted. Partial unique constraints (one pallet per location, unique in-stock
  pallet number/barcode) are enforced by both. `select_for_update` is a no-op on SQLite, where SQLite's
  database-level write lock serializes writers instead.
- Render's free web service sleeps after inactivity; the first request can take ~30–60 s (cold start).
- The hosted DB lives outside Render, so data survives restarts and redeploys.
