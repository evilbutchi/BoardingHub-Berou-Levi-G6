# BoardingHub

A Room, Tenant, and Billing Management System for a student boarding house.
**Phase 1** delivered project setup and the **Account Feature**. **Phase 2** added the core feature: **Monthly Billing and Payment Recording**. **Phase 3** hardened it: validation, access control, data integrity, error pages and automated tests. **Final increment (this phase)** deploys it online.

**🌐 Live site: https://boardinghub.onrender.com**
Hosted on Render (free plan) with a Supabase PostgreSQL database, deployed from the `main` branch. The free plan sleeps after about 15 minutes without visitors, so the first visit can take up to a minute to load.

**Repository:** https://github.com/evilbutchi/BoardingHub-Berou-Levi-G6

![Tests](https://github.com/evilbutchi/BoardingHub-Berou-Levi-G6/actions/workflows/tests.yml/badge.svg)

**Stack:** Django (backend + templates), PostgreSQL / Supabase. No SQLite.

## Test accounts

One account per role, on the live site and after `python manage.py seed_demo`. These are test passwords only.

| Role | Username | Password | What to try |
|---|---|---|---|
| Landlord | `demo_landlord` | `Demo-Pass-1234` | Rooms, contracts, all bills, record payments |
| Caretaker | `demo_caretaker` | `Demo-Pass-1234` | Record utility readings (generates bills) |
| Tenant | `demo_tenant` | `Demo-Pass-1234` | Own room, bills and payment history (Room 101) |
| Tenant | `demo_tenant2` | `Demo-Pass-1234` | Tenant without a room (blocked-access checks) |

Sample data: rooms 101–103, one active contract for `demo_tenant` in Room 101 that started two months before the data was loaded, and two monthly bills (the first paid in full).

## Roles

| Role | Created by | Dashboard |
|------|-----------|-----------|
| Landlord | `createsuperuser` (automatically a Landlord) | `/dashboard/landlord/` |
| Caretaker | Landlord, via **Accounts → Add caretaker** | `/dashboard/caretaker/` |
| Tenant | Self-registration at `/register/` | `/dashboard/tenant/` |

Public registration only ever creates Tenants, so nobody can sign themselves up as a Landlord.

## Account Feature

- **Registration:** required fields, email format, unique username and email (case-insensitive), password confirmation, Django password validators. Passwords are hashed (PBKDF2).
- **Login / Logout:** clear error on bad credentials, POST-only logout that ends the session.
- **Protected pages:** `@login_required` / `role_required`; logged-out users are sent to the login page.
- **Role dashboards:** each role lands on its own dashboard with its own navigation. Opening another role's dashboard URL redirects back with an error message.
- **Profile:** view and edit your own name, email, contact number and photo. There is no user id in the profile URLs, so you can only reach your own.

## Core Feature: Monthly Billing and Payment Recording

BoardingHub exists to answer one question every month: *what does each tenant owe, and have they paid?* The core feature takes that from a room contract all the way to a recorded payment.

**How it flows**

1. **Landlord** adds rooms and creates a **contract** (tenant, room, monthly rate, deposit, start date). The room is then occupied.
2. **Caretaker** records each room's electricity and water meter once a month (**utility reading**). Saving it **generates the bill**: rent + electricity + water.
3. **Landlord** records **payments** against the bill (several partial payments are allowed). The bill is labelled **Unpaid**, **Partial**, **Paid** or **Overdue**.
4. **Tenant** sees only their own room, bills and payment history.

**Who can do what**

| | Landlord | Caretaker | Tenant |
|---|---|---|---|
| Rooms (add / edit / delete) | yes | | |
| Contracts (create / edit / end / delete) | yes | | own, read only |
| Utility readings | all | own | |
| Bills | all | | own, read only |
| Payments (record / edit / delete) | yes | | own, read only |

**Billing rules**

- A room has at most one active contract, and a tenant has at most one (enforced in the form and by database constraints).
- A room's meter is one chain: each reading's "previous" value is carried over from the room's last reading and can't be typed over. The current value can't be lower than the previous one.
- One reading and one bill per contract per month, in later months only, never for a month that hasn't started and never outside the contract period.
- Bill = monthly rate + electricity (kWh × rate) + water (m³ × rate). Rates and rent are copied onto the bill, so later changes don't rewrite old bills.
- Bills are due on the 10th of the following month. Rates and due day come from `.env` (`ELECTRICITY_RATE_PER_KWH`, `WATER_RATE_PER_CUBIC_METER`, `BILL_DUE_DAY`); invalid values stop the server with a clear error, and the landlord dashboard shows the rates in force.
- A payment must be more than zero, can't be dated in the future or before the contract started, and can't exceed the remaining balance.
- A new contract can't end in the past. Editing a contract can't move its dates outside months that already have readings.
- Only the latest reading of a room can be edited or deleted, and not once a payment exists against its bill. Contracts and rooms with history can't be deleted; end the contract instead.

**Data model** (all stored in PostgreSQL): `Room` ← `Contract` (→ tenant `User`) ← `UtilityReading` (→ recorder `User`) ← `Bill` ← `Payment` (→ recorder `User`). Every record keeps a foreign key to the user who created it.

## Deployment (Render + Supabase)

These are the steps used to deploy the live site.

**1. Production settings in the code** (branch `deploy/production-settings`)
- `DEBUG` is read from the environment and is `False` on Render. Users see the custom 404/500 pages, never Django debug pages.
- `SECRET_KEY` and the database credentials are environment variables on Render only, never in the code.
- `RENDER_EXTERNAL_HOSTNAME` (set by Render) is added to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` automatically. `USE_HTTPS=True` turns on the HTTPS redirect, secure cookies and HSTS, and trusts Render's `X-Forwarded-Proto` header.
- Static files (CSS) are collected into `staticfiles/` and served by **WhiteNoise**.
- **gunicorn** is the production server instead of `runserver`.

**2. Build and start configuration** (branch `deploy/render-config`)
- `build.sh` runs on every deploy: `pip install -r requirements.txt`, `collectstatic`, `migrate` (applies all migrations to Supabase), `seed_demo` (test accounts and sample data; safe to re-run) and `check --deploy`.
- `render.yaml` (Render Blueprint) defines a free Python web service from `main`, started with `gunicorn config.wsgi:application --workers 2 --timeout 120`.

**3. Database (Supabase)**
- In Supabase, click **Connect**, choose **Type: URI** and **Method: Session pooler**. Render's free plan cannot use the IPv6-only direct connection.
- From that URI take the host (`aws-0-<region>.pooler.supabase.com`), port `5432`, database `postgres`, user `postgres.<project-ref>` and the database password.

**4. Render**
1. Sign in to https://render.com with GitHub and allow access to this repository.
2. **New + → Blueprint**, select this repository. Render reads `render.yaml`.
3. Enter the secret values: `DB_HOST`, `DB_USER`, `DB_PASSWORD`. The rest come from `render.yaml`: `DEBUG=False`, `USE_HTTPS=True`, `DB_PORT=5432`, `DB_NAME=postgres`, `DB_SSLMODE=require`, `PYTHON_VERSION=3.12.8`, the billing rates and a generated `SECRET_KEY`.
4. **Apply**. The build log ends with `Demo data ready` and `Your service is live`.
5. Every merge into `main` redeploys automatically.

**5. Checks after deploying** (in a private window)
- https://boardinghub.onrender.com loads over HTTPS with styling.
- Log in with each test account. Record a reading as the caretaker and a payment as the landlord.
- An invalid URL such as https://boardinghub.onrender.com/billing/bills/999999/ shows the custom **Page not found** page.

**Known limitation:** the free Render plan has no permanent disk, so uploaded profile photos are removed when the service restarts or redeploys. All other data is stored in Supabase and is kept.

## Setup

1. **Clone and create a virtual environment**
   ```bash
   git clone https://github.com/evilbutchi/BoardingHub-Berou-Levi-G6.git
   cd BoardingHub-Berou-Levi-G6
   python -m venv venv
   venv\Scripts\activate          # Windows
   # source venv/bin/activate     # macOS / Linux
   pip install -r requirements.txt
   ```

2. **Create the database** (PostgreSQL)
   ```sql
   CREATE DATABASE boardinghub;
   ```
   For Supabase, use the connection details from *Project Settings → Database* instead.

3. **Configure `.env`**
   ```bash
   copy .env.example .env         # Windows
   # cp .env.example .env         # macOS / Linux
   ```
   Fill in `SECRET_KEY` and the `DB_*` values. For Supabase set `DB_SSLMODE=require`.
   Generate a key with:
   ```bash
   python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
   ```

4. **Migrate and create the Landlord account**
   ```bash
   python manage.py migrate
   python manage.py createsuperuser
   python manage.py runserver
   ```
   Open http://127.0.0.1:8000/.

5. **(Optional) Load demo data**
   ```bash
   python manage.py seed_demo
   ```
   Creates `demo_landlord`, `demo_caretaker`, `demo_tenant` and `demo_tenant2`, three rooms, one contract and two sample bills. All use the password `Demo-Pass-1234`. The live site runs this on every deploy to provide the test accounts.

## Running the tests

The tests need the same `.env` and PostgreSQL database as the app. Django creates and removes a temporary `test_boardinghub` database, so your PostgreSQL user needs permission to create databases (the default `postgres` user has it).

```bash
# activate your virtual environment first
python manage.py test                          # all tests (accounts + billing)
python manage.py test billing                  # core feature only
python manage.py test billing.tests.test_hardening   # PD3 hardening tests only
python manage.py test --verbosity 2            # list every test as it runs
```

A run ends with `OK` when everything passes. The same suite runs automatically on GitHub (**Actions → Tests**) for every pull request into `develop` or `main`, against a fresh PostgreSQL 16 database.

| Test file | What it covers |
|---|---|
| `accounts/tests.py` | Registration, login/logout, role dashboards, profile |
| `billing/tests/test_billing.py` | Rooms, contracts, readings, bills, payments, role scoping, demo data |
| `billing/tests/test_hardening.py` | PD3: valid/invalid input, login required, blocked access to other users' records, 404/500/CSRF pages, delete confirmation, locking and constraints, `.env` validation |

## Project layout

```
config/       project settings and root URLs
accounts/     custom User model, forms, views, decorators, tests
billing/      rooms, contracts, readings, bills, payments (models, forms, views, services, tests/)
.github/      GitHub Actions workflow that runs the tests
build.sh      Render build script (install, collectstatic, migrate, seed demo data)
render.yaml   Render Blueprint for the web service
docs/         PD2 completion report, PD3 hardening report and final SRS/SDD
templates/    base layout, account pages and billing pages
static/css/   stylesheet
```

## Security and hardening (PD3)

- **Secrets:** `SECRET_KEY`, database credentials and `DEBUG` come from `.env` only (`.env` is git-ignored). `DEBUG` is off unless `.env` turns it on.
- **Error pages:** custom 400, 403, 404, 500 and CSRF-failure pages; no Django debug or traceback pages with `DEBUG=False`. Unknown or invalid ids return the 404 page (`get_object_or_404`, `<int:pk>` URLs).
- **Access control:** every core-feature view requires login and checks the role in the view (`role_required`), not only in the templates. Tenants only see their own contract and bills (another tenant's bill id returns 404); caretakers can only change readings they recorded.
- **Forms:** server-side validation on every form, CSRF token on every POST form, clear success and error messages, redirect after every successful POST.
- **Deletes:** delete and "end contract" open a confirmation page; data only changes on POST.
- **Integrity:** database constraints (unique, check, partial unique), `on_delete=PROTECT` on every foreign key so billing history can't be lost, multi-step saves in `transaction.atomic()`, and row locks on the room/bill while a reading or payment is validated so simultaneous submissions can't fork the meter chain or overpay.
- **Queries:** Django ORM only (no raw SQL), no `|safe` on any output; list pages use `select_related` / `prefetch_related`.
- **Cookies:** HttpOnly session cookie, 8-hour sessions, clickjacking protection; set `USE_HTTPS=True` in production for secure cookies, HTTPS redirect and HSTS.
- Uploaded profile photos go to `media/` (git-ignored) and are limited to 2 MB.

## Branching

`main` holds stable code only. Work is merged through pull requests: work branch → `develop` → `main`. Merged branches are kept.

PD2:
- `feature/rooms-contracts`: rooms and contracts
- `feature/billing-payments`: utility readings, bills and payments

PD3:
- `fix/iss-01-ci-test-verification`: GitHub Actions test workflow on PostgreSQL (ISS-01)
- `fix/iss-02-billing-settings-validation`: validated billing settings from `.env` (ISS-02)
- `hardening/error-pages-and-security`: custom error pages, security settings, no `|safe`
- `hardening/data-integrity`: row locks, race handling, business rules, constraints, query fixes
- `hardening/delete-confirmation`: confirmation page before delete / end actions
- `test/core-feature-hardening-tests`: PD3 test suite
- `docs/pd3-readme`, `docs/pd3-report`: README and the PD3 report

Final increment:
- `deploy/production-settings`: WhiteNoise, gunicorn, Render host, HTTPS behind the proxy, media serving
- `deploy/render-config`: `build.sh` and `render.yaml`
- `docs/final-readme`: deployment link, test accounts and deployment steps
- `docs/final-srs`: final SRS/SDD
