# GEO Intelligence Platform

A multi-tenant **Generative Engine Optimization (GEO)** SaaS web application built with **Python 3.13, Django 5.2, PostgreSQL, Redis, Celery, Google Gemini, OpenAI, and optional Google Search Console / Business Profile integrations** that helps businesses monitor, understand, and improve their visibility across AI-generated answers and Google Search.

> **Important Measurement Disclosure:** AI visibility monitoring performs **controlled, API-based checks** on customer-configured benchmark questions using Google Gemini (`google-genai` Google Search grounding) and, when enabled by Admin, OpenAI Responses API (`web_search`). It does **not** access private end-user Gemini or ChatGPT conversations and does **not** measure global real-world prompt volume.

---

## Table of Contents

- [1. Project Overview](#1-project-overview)
- [2. Features and Modules](#2-features-and-modules)
  - [Customer Portal (6 Sections + Account Links)](#customer-portal-6-sections--account-links)
  - [Admin Portal (6 Grouped Sections)](#admin-portal-6-grouped-sections)
- [3. Technology Stack](#3-technology-stack)
- [4. Project Architecture](#4-project-architecture)
  - [Folder Structure](#folder-structure)
  - [Django Application Responsibilities](#django-application-responsibilities)
  - [Background Task & Scheduling Architecture](#background-task--scheduling-architecture)
- [5. Installation and Local Setup](#5-installation-and-local-setup)
  - [Prerequisites](#prerequisites)
  - [Step-by-Step Setup (Windows PowerShell & Linux/macOS)](#step-by-step-setup-windows-powershell--linuxmacos)
  - [Alternative Setup: Docker Compose](#alternative-setup-docker-compose)
  - [Common Troubleshooting](#common-troubleshooting)
- [6. Environment Variable Configuration](#6-environment-variable-configuration)
- [7. Mock Mode and Live AI Mode](#7-mock-mode-and-live-ai-mode)
- [8. Google Integrations](#8-google-integrations)
  - [Google Search Console (Optional, Read-Only)](#google-search-console-optional-read-only)
  - [Google Business Profile (Optional, Approval-Gated, Read-Only)](#google-business-profile-optional-approval-gated-read-only)
- [9. Subscription and AI Credit System](#9-subscription-and-ai-credit-system)
- [10. Testing Instructions](#10-testing-instructions)
- [11. Deployment and Operational Notes](#11-deployment-and-operational-notes)
- [12. Current Limitations and Integration Status](#12-current-limitations-and-integration-status)
- [13. Additional Documentation](#13-additional-documentation)

---

## 1. Project Overview

### What It Does

The **GEO Intelligence Platform** enables businesses and platform operators to measure how AI search assistants **mention, recommend, and cite** a brand alongside optional **Google Search Console** and **Google Business Profile** insights—then turn identified visibility gaps into structured growth tasks, editable content drafts, and downloadable monthly PDF reports.

### Customer Problems It Solves

- **AI Search Blind Spot:** Traditional SEO rank trackers do not show whether Gemini or ChatGPT mentions a business, recommends it positively, or cites its website URL.
- **Unreliable Citation Counting:** Web-search APIs return both URLs explicitly cited in the answer and background URLs consulted during search. This platform stores and reports them **separately** so citation metrics stay honest.
- **Disconnected Actionability:** Visibility metrics alone do not tell a business owner what to publish or update next. The Growth Plan links stored evidence directly to recommendations, tasks, editable drafts, and before-and-after progress checks.
- **Commercial Control Without Payment-Gateway Lock-In:** Operators can manage manual B2B subscriptions, partial/full offline payments, provider availability, internal AI spend budgets, and customer AI Answer Credits from one Admin Portal.

### Core Customer Workflow

**Monitor → Understand → Identify Opportunities → Take Action → Measure Progress.**

1. **Monitor:** Add business details, services, aliases, competitors, and benchmark questions, then run scheduled or on-demand visibility checks (snapshots are auto-versioned on each run).
2. **Understand:** Review AI Visibility metrics, full stored answers, competitor Share of Voice, explicitly cited vs. retrieved-only sources, and optional Google Search insights—kept strictly separated by source with no misleading blended score.
3. **Identify Opportunities:** Inspect competitor-gap questions, low-citation pages, and evidence-linked recommendations generated from stored monitoring and Google data.
4. **Take Action:** Accept tasks inside the Growth Plan, generate editable content drafts (FAQ, service page, meta tags, GBP checklist), or ask questions in the AI Growth Assistant.
5. **Measure Progress:** Track subsequent monitoring runs and post-completion Google metrics, and generate monthly PDF reports.

### Target Customers & Roles

- **Target Customers:** Local businesses, multi-location SMBs, clinics, service brands, and marketing teams monitoring their visibility in AI-assisted search and Google Search.
- **Two Application Roles (no Super Admin role):**
  - **Customer (`role=customer`):** Manages only their own businesses, visibility checks, Google connections, Growth Plan, reports, and read-only Plan & Credits views.
  - **Admin (`role=admin`):** Operates `/admin-portal/` for access approvals, customers, plans, manual subscriptions/payments, AI provider activation, credit rates, internal AI costs/budgets, Google integration config, read-only monitoring oversight, operational reports, and audit logs.

---

## 2. Features and Modules

### Customer Portal (6 Sections + Account Links)

Navigation is consolidated into **six top-level sidebar sections** (`templates/base.html`) plus account links:

| Section | Main Route(s) | Implemented Capabilities |
|---|---|---|
| **1. Overview** | `/` | Separate source cards for Gemini AI Visibility and Google Search performance (plus GBP when enabled/connected), latest trends, top recommended actions, and demo-mode banner when `AI_PROVIDER_MODE=mock`. |
| **2. AI Visibility** | `/visibility/<business_id>/` | Four-tab unified workspace (`?tab=questions`, `competitors`, `sources`, `schedule`) plus **Run Visibility Check** modal with credit preview: |
| ↳ *Questions & Answers* | `?tab=questions`, `/<business_id>/runs/<run_id>/questions/<prompt_id>/` | Add, edit, search, filter, pause/resume, or delete benchmark questions; generate questions (AI-assisted or validated template fallback); inspect full stored AI answers with mention/recommendation evidence, explicit citations, and retrieved-only sources. Active questions are automatically snapshotted as a `PromptSetVersion` on every run. |
| ↳ *Competitors* | `?tab=competitors`, `/businesses/<business_id>/competitors/` | Add/edit/remove tracked competitors; compare mention rates, recommendation rates, Share of Voice, and gap questions where competitors appear without the customer's business. |
| ↳ *Cited Sources* | `?tab=sources` | Summarizes `customer`, `competitor`, and `external` explicit citations separately from consulted/retrieved-only sources, with most-cited URLs and paginated source log. |
| ↳ *Schedule & History* | `?tab=schedule`, `/monitoring/<business_id>/runs/<run_id>/` | Configure automated monitoring (**Daily**, **Every 3 Days**, or **Weekly** within plan limits, with local timezone & time window); inspect run history and live HTMX run progress/credit summary. |
| **3. Google Insights** | `/integrations/google/gsc/<business_id>/dashboard/` | Optional read-only dashboards (0 AI Answer Credits consumed): **Google Search** (Search Console `overall` web metrics and `generativeAi` AI Overviews & AI Mode metrics, kept distinct), **Local Business Profile** (shown when Admin enables GBP), and **Connections** (`/integrations/google/connections/<business_id>/`) for OAuth connect/disconnect and property/location mapping. |
| **4. Growth Plan** | `/growth/<business_id>/plan/` | Three-tab workspace (`Action Plan`, `AI Assistant`, `Progress`): |
| ↳ *Action Plan (Goals, Recommendations, Tasks & Drafts)* | `/growth/<business_id>/plan/`, `/tasks/<task_id>/`, `/drafts/<draft_id>/edit/` | Collapsible measured baseline vs. proposed **Goals & Targets** (accept/reject/edit); generate **30-day / 90-day** recommendations; accept recommendations into tasks (`To Do`, `In Progress`, `Completed`, `Dismissed`); generate and edit **content drafts** (FAQ, service page, meta tags, GBP checklist) with customer approval flag and notes. |
| ↳ *AI Growth Assistant* | `/growth/<business_id>/assistant/` | Conversational Q&A grounded strictly in stored business data (Gemini when live & enabled, otherwise local stored-data evidence engine) with starter prompts and source attribution. |
| ↳ *Before-and-After Progress* | `/growth/<business_id>/progress/` | Captures baseline snapshots and compares completed tasks against subsequent monitoring runs and post-completion GSC/GBP rows separately by data source, with a natural-variation disclaimer. |
| **5. Reports** | `/reports/<business_id>/` | Generate, preview, and download **Monthly PDF Reports** (gated by `monthly_pdf_reports` plan entitlement) compiled from stored monitoring runs, inline SVG charts, optional GSC/GBP summaries, and completed Growth tasks, plus email delivery status tracking. |
| **6. Businesses & Setup** | `/businesses/` | Multi-business switcher and CRUD (enforcing plan business limits), business profile details, **Services**, **Brand Aliases**, and onboarding checklist. |

**Account Links (Customer Sidebar Footer):**
- **Plan & Credits** (`/accounts/subscription/` & `/accounts/ai-credits/`): Read-only view of account-wide and business-specific subscriptions, limits, payment/outstanding balance status, AI Answer Credit balance, and credit transaction ledger. Internal provider USD/INR costs are never shown to customers.
- **Settings** (`/accounts/settings/`): Update name, email, company, contact number, and timezone.
- **Sign Out** (`/accounts/logout/`): Ends session via POST with CSRF protection.

> **Onboarding Flow:** By default (`PUBLIC_REGISTRATION_ENABLED=False`), `/accounts/register/` redirects to **Request Access** (`/accounts/request-access/`). After Admin approval, the customer receives a single-use, expiring activation link (`/accounts/activate/<token>/`, default 72 hours) to set their password and sign in.

### Admin Portal (6 Grouped Sections)

Accessible exclusively to `role=admin` users at `/admin-portal/` (`templates/admin_portal/base.html`):

| Group | Sub-Tabs / Routes | Implemented Capabilities |
|---|---|---|
| **1. Admin Dashboard** | `/admin-portal/` | Live KPI cards (customers, businesses, active/expired subscriptions, pending payments, monitoring runs, provider usage) and Chart.js operational trends. |
| **2. Customers** | `Customer Directory` (`/customers/`), `Access Requests` (`/customers/requests/`) | Search/filter/create/edit/activate/deactivate customers; review pending **Access Requests**, approve with plan + billing cycle provisioning, reject, or resend activation links. |
| **3. Plans & Billing** | `Subscriptions` (`/subscriptions/`), `Plans` (`/plans/`), `Manual Payments` (`/payments/`) | Configure plans (limits, platforms, monitoring frequency, monthly AI Answer Credits, report/analytics toggles); manually assign account-wide or business-specific subscriptions (`Monthly`/`Annual`/`Custom`); renew, upgrade, downgrade, deactivate; record manual payments (`Bank Transfer`, `Cash`, `UPI`, `Other`), partial payments, overdue/cancelled statuses with full immutable history. |
| **4. AI Operations** | `Providers` (`/ai-usage/provider-management/`), `AI Answer Credits` (`/ai-credits/`), `Usage & Costs` (`/ai-usage/`), `Budgets & Pricing` (`/ai-usage/budgets/`, `/ai-usage/pricing/`) | Enable/disable Gemini or OpenAI globally (`AIProviderSetting`); manage customer credit balances, immutable credit transactions, provider credit rates, and manual credit adjustments; track internal USD (and display-only INR) API usage logs, provider breakdowns, per-customer costs, budget thresholds, emergency disable switches, cost alerts, pricing rules, and formula-safe CSV exports. |
| **5. Integrations & Monitoring** | `Google Integrations` (`/google-integrations/`), `Monitoring Oversight` (`/monitoring/`) | Configure Google OAuth Client ID/Secret (encrypted at rest), global GSC/GBP enable toggles, GBP API approval checklist/status, lookback days, sync cooldown, and aggregate sync health (Admin **cannot** view customer GSC queries/URLs or GBP metrics inside the Admin Portal); read-only monitoring run and execution oversight. |
| **6. Reports & Audit** | `Admin Reports` (`/reports/`), `Audit Log` (`/audit-log/`) | 9 filterable operational reports with formula-safe CSV export (registrations, active/expiring subscriptions, received revenue, outstanding balances, plan distribution, customer usage, AI API consumption, failed executions) and immutable `AdminAuditLog`. |

Also includes **Profile & Settings** (`/admin-portal/settings/`) and **Sign Out**.

---

## 3. Technology Stack

All versions match `requirements.txt`, `Dockerfile`, and template asset tags:

| Layer | Technology & Version | Purpose |
|---|---|---|
| Language | **Python 3.13** | Backend services, AI integrations, analytics, tests |
| Web Framework | **Django 5.2.9** | ORM, migrations, auth, forms, templates, CSRF, admin |
| Database | **PostgreSQL** (`psycopg[binary]==3.2.10`; Docker image `postgres:16-alpine`) | Primary relational store, JSONB payloads, row-level locking (`SELECT FOR UPDATE`), ledgers (optional SQLite toggle for quick local experiments) |
| Cache / Broker | **Redis** (`redis==5.3.1`; Docker image `redis:7-alpine`) | Celery broker, result backend, and production Django cache/rate-limit store |
| Background Tasks | **Celery 5.5.3** + **django-celery-beat 2.8.1** | Async monitoring runs, retries, recovery, credit reconciliation, daily Google syncs, monthly PDFs, email outbox retries |
| Frontend UI | **HTML, CSS, JavaScript, Bootstrap 5.3.3, Bootstrap Icons 1.11.3, HTMX 2.0.4** | Responsive Customer & Admin portals, modals, live progress polling |
| Charts | **Chart.js 4.4.8** | Interactive trend, platform comparison, revenue, and distribution charts |
| AI Provider — Gemini | **google-genai 1.36.0** | Primary launch provider (Google Search grounding + Growth/question helpers) |
| AI Provider — OpenAI | **openai 1.99.9** | Optional provider (Responses API + `web_search`; disabled by default) |
| PDF Generation | **WeasyPrint 65.1** | Renders HTML/CSS + inline SVG charts into downloadable Monthly PDF Reports |
| Serving & Static Files | **Gunicorn 23.0.0** + **WhiteNoise 6.9.0** | WSGI app server and compressed manifest static asset serving |
| Configuration | **python-dotenv 1.1.1** | Loads local `.env` into Django settings |
| Automated Testing | **pytest 8.4.1**, **pytest-django 4.11.1** | Unit, integration, isolation, ledger, Google/Growth mock, and regression tests |
| Containers | **Docker & Docker Compose** | Optional multi-service stack (`db`, `redis`, `web`, `celery_worker`, `celery_beat`) |

> *Note on runtime dependencies:* `apps/google_integrations/token_crypto.py` uses `cryptography` (Fernet), `integrations/google_*.py` use `requests`, and `zoneinfo` uses `tzdata` on Windows. These are currently satisfied transitively when installing `requirements.txt` in this environment.

---

## 4. Project Architecture

### Folder Structure

```text
GEO/
├── manage.py                         # Django CLI entry point
├── requirements.txt                  # Pinned Python dependencies
├── pytest.ini                        # Pytest config (DJANGO_SETTINGS_MODULE=config.settings)
├── .env.example                      # Safe env-variable template (copy to .env)
├── .gitignore                        # Excludes .env, .venv, DBs, media, staticfiles, logs, zips
├── Dockerfile                        # Python 3.13-slim image with PostgreSQL & WeasyPrint libs
├── docker-compose.yml                # db, redis, web, celery_worker, celery_beat
├── README.md                         # Project documentation (this file)
├── docs/customer-guide/              # Illustrated Customer Product Guide (PDF, DOCX, screenshots)
│
├── config/                           # Project configuration & cross-cutting utilities
│   ├── settings.py                   # Django, DB, Redis/Celery Beat, AI, Google, email, security guards
│   ├── urls.py                       # Root URL router mounting all apps
│   ├── celery.py                     # Celery app & task autodiscovery
│   ├── logging_utils.py              # Secret-redacting log filter
│   ├── rate_limit.py                 # Cache-backed IP/user rate limiter
│   └── wsgi.py / asgi.py             # Deployment entry points
│
├── integrations/                     # External API & mock provider adapters
│   ├── base_provider.py              # Abstract BaseAIProvider, ProviderResult, CitationItem, UsageInfo
│   ├── gemini_provider.py            # google-genai + Search grounding
│   ├── openai_provider.py            # OpenAI Responses API + web_search
│   ├── mock_provider.py              # Deterministic local mock provider (zero API cost)
│   ├── provider_factory.py           # Selects mock vs. live provider by AI_PROVIDER_MODE
│   ├── google_oauth.py               # Google OAuth 2.0 URL, token exchange, refresh & revoke client
│   ├── google_search_console.py      # GSC sites & searchanalytics client (overall + generativeAi)
│   └── google_business_profile.py    # Read-only GBP accounts, locations, metrics & keywords client
│
├── apps/                             # 10 Django domain applications
│   ├── accounts/                     # Auth, roles, Request Access, activation tokens, plan resolver
│   ├── businesses/                   # Business profiles, services, aliases, competitors, mixins
│   ├── prompts/                      # Benchmark questions, auto-versioning, question generator
│   ├── monitoring/                   # Runs, executions, analyzers, cost tracking, provider activation
│   ├── dashboard/                    # Overview & unified 4-tab AI Visibility workspace
│   ├── google_integrations/          # Encrypted OAuth tokens, GSC/GBP syncs, daily metrics & views
│   ├── growth/                       # Growth Assistant, targets, roadmaps, tasks, drafts, progress
│   ├── reports/                      # 13-section PDF report builder, SVG charts, WeasyPrint, outbox
│   ├── subscriptions/                # Plans, manual subs/payments, immutable credit ledger, audit log
│   └── admin_portal/                 # Dedicated 6-section Admin Portal views & forms
│
├── templates/                        # Django HTML templates (Bootstrap 5 + HTMX + Chart.js)
│   ├── base.html, auth_base.html
│   ├── accounts/ (7)                 # login, register, request_access, activate_account, settings, subscription, ai_credits
│   ├── admin_portal/ (40)            # base, _subtabs_*.html, customers, access_requests, plans, billing, ai_*, google_integrations, reports, audit_log
│   ├── businesses/ (5)               # list, form, detail, competitor_list, competitor_form
│   ├── components/ (7)               # business_selector, confirm_modal, demo_banner, forbidden, messages, pagination, run_visibility_modal
│   ├── dashboard/ (3)                # overview, visibility, question_detail
│   ├── google_integrations/ (5)      # connections, gsc_dashboard, gbp_dashboard, select_gsc_property, select_gbp_location
│   ├── growth/ (7)                   # _growth_nav, plan, assistant, target_edit, task_detail, draft_edit, progress
│   ├── monitoring/ (2)               # run_detail, run_progress_partial
│   ├── prompts/ (3)                  # list, form, question_row_partial
│   └── reports/ (3)                  # list, detail, pdf_report
│
├── static/
│   ├── css/app.css                   # Responsive sidebar, card, badge & layout styles
│   └── js/                           # dashboard.js, admin_dashboard.js
│
├── fixtures/                         # Sanitized local demo payloads (zero real customer data)
│   ├── demo_hospital_hyderabad.json
│   ├── gemini_sample_response.json
│   └── openai_sample_response.json
│
└── tests/                            # 23 pytest modules + local mock HTTP servers
    ├── conftest.py
    ├── mock_servers/                 # Local mock Gemini & OpenAI HTTP servers
    └── test_*.py                     # Functional, security, credit, cost, Google, Growth & regression tests
```

### Django Application Responsibilities

| App | Migrations | Key Models & Services |
|---|---|---|
| `apps/accounts` | 5 (`0001` → `0005`) | `User` (`admin`/`customer`), `CustomerProfile`, `AccessRequest`, `AccountActivationToken`; role guards (`permissions.py`), plan/limit resolver (`plans.py`), management command `create_admin`. |
| `apps/businesses` | 1 (`0001`) | `Business`, `BusinessService`, `BrandAlias`, `Competitor`; tenant ownership mixins (`mixins.py`), active-business context processor (`context_processors.py`), URL/domain validators. |
| `apps/prompts` | 1 (`0001`) | `GeoPrompt`, `PromptSetVersion`; AI-assisted + template question generator (`services/question_generator.py`). |
| `apps/monitoring` | 13 (`0001` → `0013`) | `MonitoringSchedule`, `MonitoringRun`, `ProviderExecution`, `AIResponse`, `Citation`, `BrandMention`, `WeeklyMetric`, `ProviderPricing`, `PlatformBudgetConfig`, `AIProviderSetting`, `CostAlert`, `APIUsageLog`; services for brand/citation analysis, visibility KPIs, orchestration, cost tracking, and provider availability; management command `seed_demo_data`. |
| `apps/dashboard` | 0 | Customer `Overview` (`/`), unified 4-tab `AI Visibility` workspace (`/visibility/<id>/`), business switcher, and answer inspection detail view. |
| `apps/google_integrations` | 1 (`0001`) | `GoogleIntegrationConfig`, `GoogleOAuthConnection`, `GoogleOAuthState`, `GoogleIntegrationAuditLog`, `GoogleSyncLog`, `SearchConsolePropertyMapping`, `SearchConsoleDailyMetric`, `SearchConsoleDimensionRow`, `BusinessProfileLocationMapping`, `BusinessProfileDailyMetric`, `BusinessProfileKeywordMetric`; Fernet token encryption (`token_crypto.py`), OAuth/GSC/GBP sync services, and daily Celery tasks. |
| `apps/growth` | 1 (`0001`) | `GrowthAssistantThread`, `GrowthAssistantMessage`, `GrowthTarget`, `GrowthRoadmap`, `GrowthTask`, `TaskContentDraft`; evidence context builder, Gemini-first helper with local fallback (`ai_engine.py`), assistant, target, roadmap, content-draft, and progress services. |
| `apps/reports` | 3 (`0001` → `0003`) | `MonthlyReport`; report payload builder (`report_builder.py`), inline SVG charts (`chart_svg.py`), WeasyPrint renderer (`pdf_generator.py`), 3-phase email outbox (`email_delivery.py`), and scheduled/retry tasks. |
| `apps/subscriptions` | 7 (`0001` → `0007`) | `SubscriptionPlan`, `CustomerSubscription`, `SubscriptionPayment`, `SubscriptionHistory`, `PaymentHistory`, `AdminAuditLog`, `ProviderCreditRate`, `CreditBalance`, immutable `CreditTransaction`; manual billing services (`services.py`) and row-locked credit engine (`credit_services.py`). |
| `apps/admin_portal` | 0 | Dedicated Admin UI (`views.py`, `ai_usage_views.py`, `credit_views.py`, `google_integration_views.py`, `forms.py`, `urls.py`). |

### Background Task & Scheduling Architecture

Celery Beat (`django_celery_beat.schedulers:DatabaseScheduler`) triggers **7 periodic tasks** configured in `config/settings.py`:

| Beat Schedule Key | Task | Schedule | Purpose |
|---|---|---|---|
| `weekly-geo-monitoring-dispatch` | `apps.monitoring.tasks.run_scheduled_weekly_monitoring` | Hourly (`minute=0`) | Dispatches due Daily / 3-Day / Weekly monitoring runs |
| `recover-stale-monitoring-executions` | `apps.monitoring.tasks.recover_stale_monitoring_executions` | Every 15 min | Recovers abandoned executions and missing metrics |
| `reconcile-credit-periods-and-balances` | `apps.monitoring.tasks.reconcile_credit_periods_and_balances` | Hourly (`minute=15`) | Idempotent credit period grants, expiries & abandoned reservation release |
| `monthly-geo-pdf-reports` | `apps.reports.tasks.generate_scheduled_monthly_reports` | 1st of month, `02:30` | Generates monthly PDF reports for entitled active plans |
| `retry-pending-report-emails` | `apps.reports.tasks.retry_pending_report_emails` | Every 2 hours (`minute=45`) | Retries failed or unclaimed report emails |
| `sync-google-search-console-daily` | `apps.google_integrations.tasks.sync_all_active_gsc_mappings` | Daily, `04:20` | Incremental GSC sync (0 AI Answer Credits) |
| `sync-google-business-profile-daily` | `apps.google_integrations.tasks.sync_all_active_gbp_mappings` | Daily, `04:40` | Read-only GBP sync (0 AI Answer Credits) |

Key Celery settings in `config/settings.py`: `CELERY_ACCEPT_CONTENT=["json"]`, `CELERY_TIMEZONE=TIME_ZONE`, `CELERY_TASK_TRACK_STARTED=True`, `CELERY_TASK_ACKS_LATE=True`, `CELERY_WORKER_PREFETCH_MULTIPLIER=1`.

---

## 5. Installation and Local Setup

### Prerequisites

- **Git** (`git --version`)
- **Python 3.13** (`py -3.13 --version` on Windows; `python3.13 --version` on Linux/macOS)
- **PostgreSQL 16+** (default recommended database; running locally or via Docker)
- **Redis 7+** (required for Celery worker/Beat and background monitoring runs)
- **WeasyPrint native runtime** (GTK3/Pango/Cairo DLLs or standalone WeasyPrint binary on Windows for PDF reports)

### Step-by-Step Setup (Windows PowerShell & Linux/macOS)

#### 1. Clone the repository
```bash
git clone https://github.com/Netha002/GEO.git
cd GEO
```

#### 2. Create and activate a Python virtual environment
**Windows (PowerShell):**
```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
```
**Linux / macOS:**
```bash
python3.13 -m venv .venv
source .venv/bin/activate
```

#### 3. Install dependencies
```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

#### 4. Configure environment variables
**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```
**Linux / macOS:**
```bash
cp .env.example .env
```
Generate a secret key and update `.env` (`DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, etc.):
```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"
```
Keep `AI_PROVIDER_MODE=mock` for free local development and leave API keys blank until ready for live testing.

#### 5. Configure PostgreSQL
Start PostgreSQL, then create the database and role in `psql`:
```sql
CREATE DATABASE geo_intelligence;
CREATE USER geo_user WITH PASSWORD 'replace-with-your-local-password';
ALTER ROLE geo_user SET client_encoding TO 'utf8';
ALTER ROLE geo_user SET default_transaction_isolation TO 'read committed';
ALTER ROLE geo_user SET timezone TO 'Asia/Kolkata';
GRANT ALL PRIVILEGES ON DATABASE geo_intelligence TO geo_user;
\c geo_intelligence
GRANT ALL ON SCHEMA public TO geo_user;
\q
```
Update `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT` in `.env` to match your PostgreSQL instance.

*(Optional quick experiment without PostgreSQL: set `USE_SQLITE_FOR_LOCAL=True` in `.env`. PostgreSQL is strongly recommended for parity with row-level locking and constraints.)*

#### 6. Configure Redis
Start Redis locally (Linux: `sudo systemctl start redis-server`; macOS: `brew services start redis`; Windows: WSL2 Redis or Docker `docker run -d --name geo-redis -p 6379:6379 redis:7-alpine`), then verify:
```bash
redis-cli ping
# Expected: PONG
```
Or check via `.venv`:
```bash
python -c "import redis; print(redis.Redis.from_url('redis://localhost:6379/0').ping())"
```

#### 7. Run database migrations and checks
```bash
python manage.py migrate
python manage.py check
```
Migrations automatically seed:
- Default subscription plans (`Starter`, `Growth`, `Agency`) via `subscriptions/migrations/0002`.
- Placeholder AI pricing rules & `PlatformBudgetConfig` via `monitoring/migrations/0007`.
- Default provider activation (`gemini` enabled, `openai` disabled) via `monitoring/migrations/0011`.
- Sample placeholder credit rates & plan allowances via `subscriptions/migrations/0006`.

#### 8. Create the initial Admin account
```bash
python manage.py create_admin --username admin --email admin@example.com --first-name Platform --last-name Admin
```
*(Non-interactive alternative using an env var name, never a raw password argument:)*
```powershell
$env:INITIAL_ADMIN_PASSWORD = "use-your-own-strong-password"
python manage.py create_admin --username admin --email admin@example.com --password-env INITIAL_ADMIN_PASSWORD
Remove-Item Env:INITIAL_ADMIN_PASSWORD
```
*(Note: `python manage.py seed_demo_data` exists for development-only sample data, blocked when `DJANGO_ENV=production` or `DEBUG=False`, but currently requires both providers enabled—see [Section 12](#12-current-limitations-and-integration-status).)*

#### 9. Start the Django server
```bash
python manage.py runserver
```
Key local URLs:
- **Customer Portal:** `http://127.0.0.1:8000/`
- **Login:** `http://127.0.0.1:8000/accounts/login/`
- **Request Access:** `http://127.0.0.1:8000/accounts/request-access/` (`/accounts/register/` redirects here when `PUBLIC_REGISTRATION_ENABLED=False`)
- **Admin Portal:** `http://127.0.0.1:8000/admin-portal/`
- **Django Admin:** `http://127.0.0.1:8000/admin/`

#### 10. Start Celery worker and Celery Beat
Open two additional terminals with `.venv` activated:

**Terminal 2 — Celery Worker**
- **Windows (PowerShell — `--pool=solo` is required):**
  ```powershell
  celery -A config worker --loglevel=info --pool=solo
  ```
- **Linux / macOS:**
  ```bash
  celery -A config worker --loglevel=info
  ```

**Terminal 3 — Celery Beat**
```bash
celery -A config beat --loglevel=info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

### Alternative Setup: Docker Compose

```bash
cp .env.example .env
# Edit .env (set DJANGO_SECRET_KEY, POSTGRES_PASSWORD, and optional GOOGLE_TOKEN_ENCRYPTION_KEY)
docker compose up --build
```
In a second terminal:
```bash
docker compose exec web python manage.py create_admin --username admin --email admin@example.com
```
Inside Docker, `docker-compose.yml` automatically sets `POSTGRES_HOST=db` and Redis URLs to `redis://redis:6379/0` (broker) and `/1` (result backend).

### Common Troubleshooting

| Issue | Resolution |
|---|---|
| PowerShell blocks `.venv\Scripts\Activate.ps1` | Run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once. |
| `PostgreSQL connection refused` | Confirm the PostgreSQL service is running and `POSTGRES_PORT` in `.env` matches your server. |
| `Celery worker not picking up tasks` | Confirm Redis is running (`redis-cli ping`), `.env` matches across terminals, and on Windows use `--pool=solo`. |
| `WeasyPrint / PDF DLL error` on Windows | Install the GTK3 runtime **or** set `WEASYPRINT_BINARY` in `.env` to the official WeasyPrint standalone `.exe`. |
| `google_integrations.W001` warning | Generate a Fernet key and set `GOOGLE_TOKEN_ENCRYPTION_KEY` identically across web, worker, and beat. |
| `No changes detected` vs. migration conflicts | Check `python manage.py showmigrations` and apply cleanly with `python manage.py migrate`. |

---

## 6. Environment Variable Configuration

All variables below are read directly in `config/settings.py` (and `apps/reports/services/pdf_generator.py` / `tests/test_live_api_optional.py`). Copy `.env.example` to `.env` and **never commit `.env` or real secrets**.

### Required / Core Configuration

| Variable | Default in Code | Required? | Description |
|---|---|---|---|
| `DJANGO_ENV` *(alias: `ENVIRONMENT`)* | `development` | Prod: Yes | `development` or `production`. Production enforces `DJANGO_DEBUG=False`, strong secret key, non-default DB password, and `GOOGLE_TOKEN_ENCRYPTION_KEY`. |
| `DJANGO_SECRET_KEY` | dev placeholder (when `DEBUG=True`) | **Yes** (≥32 chars if `not DEBUG`) | Cryptographic signing key (`secrets.token_urlsafe(50)`). |
| `DJANGO_DEBUG` | `True` (dev) / `False` (prod) | Prod: `False` | Must be `False` when `DJANGO_ENV=production`. |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Prod: Yes | Comma-separated allowed hostnames. |
| `CSRF_TRUSTED_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | Prod: Yes | Comma-separated HTTPS/HTTP origins for CSRF validation. |
| `TIME_ZONE` | `Asia/Kolkata` | Recommended | Default IANA timezone for Django & Celery Beat. |
| `LOG_LEVEL` | `INFO` | No | Console logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `POSTGRES_DB` | `geo_intelligence` | Yes (PG) | PostgreSQL database name. |
| `POSTGRES_USER` | `geo_user` | Yes (PG) | PostgreSQL role. |
| `POSTGRES_PASSWORD` | `geo_dev_password` | **Prod: Yes** | Must be changed from default in production. |
| `POSTGRES_HOST` | `localhost` | Yes (PG) | PostgreSQL host (`db` inside Docker Compose). |
| `POSTGRES_PORT` | `5432` | Yes (PG) | PostgreSQL port. |
| `USE_SQLITE_FOR_LOCAL` | `False` | No | Set `True` only for quick local experiments without PostgreSQL. |
| `REDIS_URL` | `redis://localhost:6379/0` | Yes (Celery/Prod) | Redis connection URL (also fallback for broker and prod cache). |
| `CELERY_BROKER_URL` | `REDIS_URL` | Yes (Celery) | Celery task broker URL. |
| `CELERY_RESULT_BACKEND` | `redis://localhost:6379/1` | Yes (Celery) | Celery task result backend URL. |
| `CACHE_URL` | *(empty)* | No | Optional dedicated Redis cache URL; if unset in prod, `REDIS_URL` is used (`LocMemCache` in dev). |
| `RATE_LIMIT_ENABLED` | `True` | No | Toggles cache-backed rate limiting (`config/rate_limit.py`). |

### AI Provider & Monitoring Configuration

| Variable | Default in Code | Required? | Description |
|---|---|---|---|
| `AI_PROVIDER_MODE` | `mock` | Yes | `mock` (free local simulated fixtures) or `live` (real API calls). |
| `GEMINI_API_KEY` | *(empty)* | Live Gemini only | Google Gemini API key (env-only; never stored in DB). |
| `GEMINI_MODEL` | `gemini-2.5-flash` | No | Gemini model identifier. |
| `GEMINI_BASE_URL` | *(empty)* | No | Optional custom/mock base URL (e.g., local test server). |
| `GEMINI_TIMEOUT_SECONDS` | `60` | No | Request timeout for Gemini monitoring calls. |
| `OPENAI_API_KEY` | *(empty)* | Live OpenAI only | OpenAI API key (env-only; provider disabled by default in DB). |
| `OPENAI_MODEL` | `gpt-4o-mini` | No | OpenAI model identifier. |
| `OPENAI_BASE_URL` | *(empty)* | No | Optional custom/mock base URL (e.g., local test server). |
| `OPENAI_TIMEOUT_SECONDS` | `60` | No | Request timeout for OpenAI monitoring calls. |
| `OPENAI_REQUIRE_WEB_SEARCH` | `True` | No | Require `web_search` tool execution on OpenAI responses. |
| `MAX_MONITORING_RETRIES` | `2` | No | Default max retry count per provider execution. |
| `MONITORING_RATE_LIMIT_DELAY_SECONDS` | `1.0` | No | Delay between retries/executions to reduce rate-limit spikes. |
| `CALCULATION_METHODOLOGY_VERSION` | `1.1.0` | No | Stored version tag on calculated visibility metrics. |
| `RUN_LIVE_AI_TESTS` | `False` | No | Enables paid tests in `tests/test_live_api_optional.py`. |

### Optional Google Integrations, Onboarding, Email & PDF

| Variable | Default in Code | Required? | Description |
|---|---|---|---|
| `GOOGLE_OAUTH_CLIENT_ID` | *(empty)* | Optional | Google Cloud OAuth 2.0 Client ID (can also be configured in Admin Portal). |
| `GOOGLE_OAUTH_CLIENT_SECRET` | *(empty)* | Optional | Google Cloud OAuth 2.0 Client Secret (encrypted in DB if saved via Admin Portal). |
| `GOOGLE_TOKEN_ENCRYPTION_KEY` | *(empty)* | **Prod: Error if unset** | Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`). Must match identically across web, worker, and beat. |
| `GOOGLE_OAUTH_REDIRECT_BASE_URL` | *(empty)* | Optional | Fixed callback origin behind reverse proxies (e.g., `https://app.example.com`). |
| `EMAIL_BACKEND` | `...console.EmailBackend` | Prod: SMTP | Prints emails to console in dev; set `django.core.mail.backends.smtp.EmailBackend` in prod. |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | `""` / `587` / `""` / `""` | SMTP only | Outgoing SMTP credentials (env-only). |
| `EMAIL_USE_TLS` / `EMAIL_USE_SSL` / `EMAIL_TIMEOUT` | `True` / `False` / `30` | SMTP only | SMTP transport security & timeout. |
| `DEFAULT_FROM_EMAIL` | `noreply@geointelligence.local` | Prod: Yes | Sender address for activation and report emails. |
| `SITE_BASE_URL` | `http://localhost:8000` | Prod: Yes | Base URL embedded in activation links and emails. |
| `PUBLIC_REGISTRATION_ENABLED` | `False` | No | Keep `False` for Request Access → Admin approval → single-use activation link. |
| `ACCOUNT_ACTIVATION_TOKEN_HOURS` | `72` | No | Expiration window for account activation links. |
| `ALLOW_LEGACY_UNASSIGNED_FALLBACK` | `False` | No | Keep `False` so unassigned customers do not silently receive paid plan access. |
| `WEASYPRINT_BINARY` | *(empty)* | Windows opt. | Optional path to standalone WeasyPrint executable if GTK3 DLLs aren't installed. |

---

## 7. Mock Mode and Live AI Mode

> **Warning:** Simulated responses generated in **Mock Mode** (`AI_PROVIDER_MODE=mock`) are **not** genuine Gemini or OpenAI search results. Never present mock metrics or answers to paying customers as real AI visibility data.

### Running Without Spending API Credits (Mock Mode)

- Set `AI_PROVIDER_MODE=mock` in `.env` (default in `.env.example`).
- `integrations/provider_factory.py` returns `MockAIProvider`, producing deterministic sample answers, mentions, citations, and usage metadata using zero API calls and requiring no API keys.
- Customer views display a clear **Demo / Preview Mode** banner and label mock runs (`is_mock=True`, `Simulated / Mock`).
- Functional tests also include local mock HTTP servers in `tests/mock_servers/` (`mock_gemini_server.py` and `mock_openai_server.py`) that exercise provider HTTP parsing via `GEMINI_BASE_URL` / `OPENAI_BASE_URL`.
- **Growth Plan in Mock Mode:** `apps/growth/services/ai_engine.py` skips external Gemini calls and uses the stored-data local evidence engine (`evidence_local`).

### Configuring Live Gemini Mode

1. Set `AI_PROVIDER_MODE=live` and provide a valid `GEMINI_API_KEY` (and `GEMINI_MODEL`, default `gemini-2.5-flash`) in `.env`.
2. Restart Django, Celery worker, and Celery Beat so every process loads the same environment.
3. In **Admin Portal → AI Operations → Providers**, verify **Google Gemini** is enabled (enabled by default by `monitoring/migrations/0011_seed_provider_settings.py`).
4. **Replace placeholder pricing & credit rates before paid live monitoring:**
   - Migrations seed **placeholder** `ProviderPricing` rows at `$0.000000` (`is_placeholder=True`, `monitoring/migrations/0007`) and **illustrative** `ProviderCreditRate` rows (`is_placeholder=True`, `subscriptions/migrations/0006`).
   - In **Admin Portal → AI Operations → Budgets & Pricing**, enter verified contract USD per-million-token & search rates so internal spend tracking and USD budget caps reflect real costs.
   - In **Admin Portal → AI Operations → AI Answer Credits → Rates**, replace illustrative rates with your commercial rates (non-placeholder rates are enforced for live readiness in `provider_availability.py`).
   - Configure monthly USD budget caps, warning/critical thresholds, and emergency disable switches.

### OpenAI Status & Future Activation

- **OpenAI is fully integrated (`integrations/openai_provider.py`, Responses API + `web_search`) and intentionally disabled by default** (`AIProviderSetting.is_enabled=False`) for the Gemini-first launch.
- When disabled, OpenAI is hidden from customer monitoring selection.
- To enable later: add `OPENAI_API_KEY` and `OPENAI_MODEL` to `.env`, configure verified non-placeholder OpenAI `ProviderPricing` and `ProviderCreditRate` rows in Admin Portal, then toggle **OpenAI** on under **Admin Portal → AI Operations → Providers**.

---

## 8. Google Integrations

Both Google integrations are **optional**, read-only inside this platform's dashboards, **consume 0 AI Answer Credits**, and enforce a strict privacy boundary: **Admin Portal manages OAuth credentials, toggles, approval flags, and aggregate sync health only—never customer queries, URLs, or GBP metrics.**

### Google Search Console (Optional, Read-Only)

- **Required OAuth Scope:** `https://www.googleapis.com/auth/webmasters.readonly` (read-only).
- **Setup:** Create Google Cloud OAuth 2.0 credentials (Web Application), enable the Google Search Console API, set the redirect URI to `<origin>/integrations/google/oauth/gsc/callback/`, and configure `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, and `GOOGLE_TOKEN_ENCRYPTION_KEY` in `.env` (or save credentials encrypted via **Admin Portal → Integrations & Monitoring → Google Integrations**).
- **Customer Workflow:** Go to **Google Insights → Connections**, authorize Google, and select a verified Search Console property (`SearchConsolePropertyMapping`).
- **Reporting:** Fetches daily `web` metrics across both `scope="overall"` and `scope="generativeAi"` (AI Overviews & AI Mode when Google returns data) plus top queries/pages/countries/devices (`SearchConsoleDailyMetric`, `SearchConsoleDimensionRow`).
- **Sync Behavior:** Manual "Sync Now" plus daily Celery Beat task `sync-google-search-console-daily` (`04:20`).
- **Verification Status:** Implemented and **mock-HTTP tested only**; live OAuth and live Search Console API sync have **not** been verified against production Google credentials (see [Section 12](#12-current-limitations-and-integration-status)).

### Google Business Profile (Optional, Approval-Gated, Read-Only)

- **External Prerequisite:** Requires **Google Business Profile API access approval** for your Google Cloud project before live usage.
- **OAuth Permission Disclosure:** Uses `https://www.googleapis.com/auth/business.manage` because Google requires this scope for Business Profile API access; however, **this application performs strictly read-only GET/list/metric calls** and never edits listings, posts, or reviews.
- **Approval-Gated Activation:** Disabled by default (`gbp_enabled=False`, approval pending) in `GoogleIntegrationConfig`. Customers see an activation-pending status until Admin completes the prerequisite checklist, marks GBP approved, and enables it.
- **Sync Behavior:** Manual sync plus daily Celery Beat task `sync-google-business-profile-daily` (`04:40`), storing daily performance and monthly search keyword metrics (`BusinessProfileDailyMetric`, `BusinessProfileKeywordMetric`).
- **Verification Status:** Implemented and **mock-HTTP tested only**; blocked externally pending Google GBP API approval.

---

## 9. Subscription and AI Credit System

- **Manual Plans & Billing (No Payment Gateway):** Admins manage `SubscriptionPlan` definitions (seeded defaults: `Starter` 100 cr/mo, `Growth` 1,000 cr/mo, `Agency` 5,000 cr/mo), manually assign **account-wide** or **business-specific** `CustomerSubscription` records, and record offline `SubscriptionPayment` entries (`Pending`, `Partially Paid`, `Paid`, `Overdue`, `Cancelled`). Only confirmed `is_received=True` non-cancelled payments count toward collected revenue (`Outstanding = Subscription Amount − Confirmed Received Payments`).
- **Entitlement Resolution (`apps/accounts/plans.py`):** Business-specific active subscriptions take precedence over account-wide subscriptions. Unassigned customers receive no silent paid entitlements when `ALLOW_LEGACY_UNASSIGNED_FALLBACK=False`.
- **AI Answer Credits (Customer-Facing):**
  - Managed via row-locked periods (`CreditBalance`) and an immutable append-only ledger (`CreditTransaction`) in `apps/subscriptions/credit_services.py`.
  - Lifecycle per monitoring run: **Reserve** credits upfront before queueing → **Consume** per usable delivered answer → **Release** credits for failed/aborted/unrecoverable executions.
  - Plan renewals, transitions, and hourly Beat reconciliation (`reconcile-credit-periods-and-balances`) handle credit period grants, expiries, and abandoned reservations.
  - Customers view remaining balance, expiry, and transaction history under **Plan & Credits** (`/accounts/ai-credits/`).
- **Internal Provider Costs (Admin-Only):**
  - Tracked separately in `APIUsageLog`, `ProviderPricing`, `PlatformBudgetConfig`, and `CostAlert` via `apps/monitoring/services/cost_tracking.py`.
  - Authoritative costs are stored in **USD** (8 decimal places); INR conversion is presentation-only using `PlatformBudgetConfig.usd_to_inr_rate`.
  - Internal provider USD/INR costs, margins, and platform budget figures are **strictly separated** from customer-facing AI Answer Credits.

---

## 10. Testing Instructions

The test suite lives in `tests/` (**23 test modules**, configured via `pytest.ini` with `DJANGO_SETTINGS_MODULE=config.settings`). By default, tests run in mock mode with **zero real AI API calls**.

### Run the Full Suite (PostgreSQL Recommended)

Ensure PostgreSQL is running and `.env` points to a test-capable PostgreSQL role (with DB creation permission), then run:

```bash
# Django system checks & migration consistency
python manage.py check
python manage.py makemigrations --check --dry-run

# Full pytest suite (mocked — zero API spend)
pytest
```

### Targeted Test Commands

```bash
# Accounts, Request Access, activation & tenant isolation
pytest tests/test_accounts_and_isolation.py

# AI Answer Credits & immutable ledger
pytest tests/test_ai_answer_credits.py

# Internal AI cost tracking, pricing & budgets
pytest tests/test_ai_cost_tracking.py

# Provider activation & Gemini-first gating
pytest tests/test_provider_activation.py

# Phase 0 launch blockers & Phase 1–2 simplification
pytest tests/test_phase0_launch_blockers.py tests/test_phase1_phase2_simplification.py

# Google Search Console & Business Profile (mocked HTTP)
pytest tests/test_google_search_console.py tests/test_google_business_profile.py

# Growth Plan, Assistant, Tasks, Drafts & Progress
pytest tests/test_growth_center_and_admin.py

# Monitoring, Celery tasks & scheduling
pytest tests/test_monitoring_and_scheduling.py

# PDF reports & email outbox delivery
pytest tests/test_reports_and_pdf.py

# Stability & rate limiting
pytest tests/test_stability_and_rate_limits.py
```

Quick SQLite run when PostgreSQL isn't running locally (does **not** validate PostgreSQL row-locking or `inet`/column-length constraints):
```powershell
# Windows PowerShell
$env:USE_SQLITE_FOR_LOCAL="True"; pytest; Remove-Item Env:USE_SQLITE_FOR_LOCAL
```

### Testing Celery & Local Mock Servers

- Start Redis + Celery worker (`--pool=solo` on Windows) + Celery Beat (Section 5, Steps 6 & 10) and trigger a run in `AI_PROVIDER_MODE=mock` to verify end-to-end queuing and HTMX progress.
- To test HTTP provider parsing locally without real API keys, run `tests/mock_servers/mock_gemini_server.py` or `tests/mock_servers/mock_openai_server.py` and point `GEMINI_BASE_URL` / `OPENAI_BASE_URL` at them.

### Browser & Optional Live API Tests

- **Optional browser testing:** Playwright is not pinned in `requirements.txt`. Install separately (`pip install playwright && playwright install chromium`) and run against a local isolated server (`AI_PROVIDER_MODE=mock`).
- **Optional live API smoke tests** *(consumes real provider credits; disabled by default)*:
  ```powershell
  $env:RUN_LIVE_AI_TESTS="True"
  pytest tests/test_live_api_optional.py
  Remove-Item Env:RUN_LIVE_AI_TESTS
  ```

### Verified Test Status

- **Test collection (`2026-12-30`):** `136 tests collected` via `python -m pytest --collect-only -q`.
- **Full PostgreSQL 16 run (`2026-12-27`, isolated ephemeral `postgres:16-alpine` + `redis:7-alpine`):** `134 passed, 2 skipped, 2 warnings` in `276.54s`.
  - The 2 skipped tests are `tests/test_live_api_optional.py::test_live_openai_web_search` and `::test_live_gemini_google_search_grounding` (skipped because `RUN_LIVE_AI_TESTS=False`).

---

## 11. Deployment and Operational Notes

### Production Requirements (Implemented Guards + Operator Setup)

1. **Environment & Secrets:** Set `DJANGO_ENV=production`, `DJANGO_DEBUG=False`, a unique random `DJANGO_SECRET_KEY` (≥32 chars), strong non-default `POSTGRES_PASSWORD`, explicit `DJANGO_ALLOWED_HOSTS`, and HTTPS `CSRF_TRUSTED_ORIGINS`. Startup intentionally fails if production guards are violated (`config/settings.py`).
2. **HTTPS & Security Headers:** Behind TLS termination (Nginx/Caddy/load balancer), enable `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, and `SECURE_HSTS_SECONDS` (automatic when `DEBUG=False`). Review `python manage.py check --deploy` before launch (`SECURE_SSL_REDIRECT` and `SECURE_HSTS_PRELOAD` are not forced in `settings.py`).
3. **Google Token Encryption Key:** Generate a persistent Fernet key and set `GOOGLE_TOKEN_ENCRYPTION_KEY` identically on **all** web, Celery worker, and Celery Beat processes. Production system check raises `google_integrations.E001` if unset. Losing or rotating this key without re-encryption invalidates stored OAuth tokens.
4. **PostgreSQL Migrations & Backups:** Run `python manage.py migrate --noinput` on every release and maintain automated daily PostgreSQL backups (including `subscriptions`, `monitoring`, `google_integrations`, `growth`, `reports`, and `django_celery_beat` tables).
5. **Redis, Celery Worker & Beat:** Supervise **exactly one** Celery Beat instance (`DatabaseScheduler`) alongside Celery workers with Redis persistence and a `noeviction` memory policy so queued tasks are not dropped.
6. **Static Files & Media:** Run `python manage.py collectstatic --noinput` (served via WhiteNoise `CompressedManifestStaticFilesStorage`). Back up `MEDIA_ROOT` for generated PDF reports (`reports/tenant_<id>/...`).
7. **SMTP Email Delivery:** Switch `EMAIL_BACKEND` to `django.core.mail.backends.smtp.EmailBackend` with provider credentials and verified SPF/DKIM/DMARC records for `DEFAULT_FROM_EMAIL`, and set `SITE_BASE_URL` to your HTTPS production domain.
8. **AI Provider Pricing, Credit Rates & Budgets:** Before switching `AI_PROVIDER_MODE=live`, replace all placeholder pricing (`monitoring/migrations/0007`) and credit rates (`subscriptions/migrations/0006`) in Admin Portal, set `PlatformBudgetConfig` USD caps, and configure alerts.
9. **Logging & Monitoring:** Application logs emit structured console output filtered by `config/logging_utils.py` (`SecretRedactionFilter`). Aggregate container logs, alert on HTTP 500s, Celery failures, stale executions, and `CostAlert` events.

---

## 12. Current Limitations and Integration Status

This table transparently separates what is **implemented and mock/locally tested** from what still requires **live external credentials, production verification, or follow-up engineering fixes** before public launch:

| Area / Integration | Current Status | Details & Required Next Step |
|---|---|---|
| **Google Gemini (`AI_PROVIDER_MODE=live`)** | **Not live-verified** (mock-tested) | Mock responses and local HTTP mock server pass tests. Live `google_search` grounding end-to-end verification (including Vertex redirect URL resolution/length, Gemini 2.5 thinking-part filtering & token billing, real cost reconciliation, and retry behavior) is still required before commercial launch. |
| **OpenAI (`web_search`)** | **Integrated, disabled by default** | `AIProviderSetting.is_enabled=False` via migration `0011`. Live verification skipped (`OPENAI_API_KEY` not configured, `RUN_LIVE_AI_TESTS=False`). Enable only after adding key, commercial rates, and live staging tests. |
| **Google Search Console OAuth & API** | **Not live-verified** (mock-tested) | OAuth flow, property mapping, and daily sync (`overall` + `generativeAi`) are implemented and tested with mocked HTTP only. Live OAuth consent, real domain sync, token refresh/revocation, and production Admin settings save verification are still pending. |
| **Google Business Profile API** | **Externally blocked (approval pending)** | Implemented as read-only and gated behind Admin approval status. Requires Google Cloud GBP API approval before activation; mock-tested only. |
| **Celery & Redis (Production)** | **Locally verified only** | Verified locally and in ephemeral Docker PostgreSQL 16 / Redis 7 containers. Production worker supervision, Redis `noeviction`/persistence, task time limits, and DST schedule transitions have not yet been verified in production. |
| **SMTP Email Delivery** | **Not live-verified** | Activation links and monthly report emails were verified with Django console/file-based email backends. Real production SMTP delivery, deliverability (SPF/DKIM/DMARC), and outbox retry behavior under real SMTP outages are not yet verified. |
| **Sample Data Command (`seed_demo_data`)** | **Known caveat** | `seed_demo_data` attempts monitoring with default plan settings while migration `0011` disables OpenAI by default; adjust enabled providers or create test records via Admin/UI when seeding locally. |
| **Placeholder Rates & Pre-Launch QA** | **Action required before live billing** | Seeded `ProviderPricing` (`$0.00`) and `ProviderCreditRate` rows are marked `is_placeholder=True` and must be replaced before live commercial billing. Complete a full staging audit (including live APIs, concurrency, mobile responsive layout, and security checks) prior to public launch. |

---

## 13. Additional Documentation

- **Customer Product Guide (PDF):** [docs/customer-guide/GEO_Intelligence_Platform_Product_Guide.pdf](docs/customer-guide/GEO_Intelligence_Platform_Product_Guide.pdf)
- **Customer Product Guide (DOCX):** [docs/customer-guide/GEO_Intelligence_Platform_Product_Guide.docx](docs/customer-guide/GEO_Intelligence_Platform_Product_Guide.docx)
- **Customer Journey Diagram & Screenshots:** `docs/customer-guide/customer_journey_diagram.png` and `docs/customer-guide/screenshots/` (illustrative product walkthrough screenshots)
