# GEO Intelligence Platform

A **student-friendly, full-stack SaaS web application** built with **Python 3.13, Django 5.2, PostgreSQL, Redis, Celery, OpenAI, and Google Gemini** that helps businesses monitor and measure how AI search assistants mention, recommend, and cite their brand.

> **Important Measurement Disclosure:** This platform performs **controlled, API-based monitoring** on customer-approved benchmark questions using the OpenAI Responses API (`web_search`) and Google Gemini API (`google-genai` Google Search grounding). It does **not** access private ChatGPT or Gemini user conversations and does **not** measure global real-world user impressions.

---

## Table of Contents

1. [Project Introduction](#1-project-introduction)
2. [How the Application Works](#2-how-the-application-works)
3. [Implemented Modules & Functionality](#3-implemented-modules--functionality)
4. [Technology Stack](#4-technology-stack)
5. [Project Folder Structure](#5-project-folder-structure)
6. [Complete Local Setup Guide (Windows & VS Code)](#6-complete-local-setup-guide-windows--vs-code)
   - [Prerequisites](#prerequisites)
   - [Step 1 – Clone the Repository](#step-1--clone-the-repository)
   - [Step 2 – Create a Python Virtual Environment](#step-2--create-a-python-virtual-environment)
   - [Step 3 – Install Dependencies](#step-3--install-dependencies)
   - [Step 4 – Configure Environment Variables](#step-4--configure-environment-variables)
   - [Step 5 – Set Up PostgreSQL](#step-5--set-up-postgresql)
   - [Step 6 – Set Up Redis](#step-6--set-up-redis)
   - [Step 7 – Run Database Migrations](#step-7--run-database-migrations)
   - [Step 8 – Create the Initial Admin Account](#step-8--create-the-initial-admin-account)
   - [Step 9 – Run the Django Development Server](#step-9--run-the-django-development-server)
   - [Step 10 – Start Celery Worker and Celery Beat](#step-10--start-celery-worker-and-celery-beat)
   - [Step 11 – PDF Generation and Email Configuration](#step-11--pdf-generation-and-email-configuration)
   - [Step 12 – Run Automated Tests](#step-12--run-automated-tests)
   - [Step 13 – Troubleshooting](#step-13--troubleshooting)
7. [Alternative Setup: Docker Compose](#7-alternative-setup-docker-compose)
8. [Student Learning Guide](#8-student-learning-guide)
9. [Architecture & Security Rules](#9-architecture--security-rules)

---

## 1. Project Introduction

### What is GEO (Generative Engine Optimization)?

For years, businesses optimized their websites for traditional search engines like Google Search (**SEO** — Search Engine Optimization) to appear in "10 blue links." Today, more people ask AI assistants like **ChatGPT** and **Google Gemini** direct questions instead of clicking through multiple web pages.

**GEO (Generative Engine Optimization)** is the practice of improving how accurately, frequently, and favorably a business is **mentioned, recommended, and cited as a source** inside AI-generated answers.

### Why Businesses Need GEO Monitoring

When a user asks an AI tool *"Who is the best provider for X in my city?"*, the AI synthesizes a short list of recommendations and links. If a business is missing from that answer—or if competitors are recommended instead—the business loses potential customers without knowing why.

Traditional SEO tools track keyword rankings on Google, but they cannot tell a business:
- Whether ChatGPT or Gemini actually mentions its brand.
- Whether the AI **recommends** it positively, mentions it neutrally, or says something negative.
- Which **competitors** appear alongside or ahead of it.
- Whether its **website URL** is explicitly cited in the final answer vs. merely consulted during web search.

### What This Platform Solves

The **GEO Intelligence Platform** gives businesses a structured, repeatable way to:
1. Register their business profile, services, brand aliases, location, and competitors.
2. Create and approve versioned **benchmark questions** reflecting real customer queries.
3. Run scheduled or on-demand monitoring sweeps across **OpenAI** and **Google Gemini**.
4. Parse every AI response to extract **brand mentions**, **sentiment/recommendations**, **competitor mentions**, **explicit answer citations**, and **retrieved search sources** (kept strictly separate).
5. Compute **historical visibility metrics** and compare performance across platforms and weeks.
6. Generate **Monthly PDF Reports** (gated by subscription plan entitlements).
7. Manage customers, plans, manual subscriptions, manual payments, and platform operations through a dedicated **Admin Portal**.

### Real-World Example: Cardiology Hospital in Hyderabad

Imagine a hospital in Hyderabad called **Deccan Heart & Multispeciality Hospital** wants to know whether AI tools recommend it when patients ask:

> **"Which are the best cardiology hospitals in Hyderabad?"**

Using this platform:
1. The hospital registers its name, website URL, city (`Hyderabad`), state (`Telangana`), cardiology services, and brand aliases (e.g., short names or abbreviations).
2. It adds local competitors such as Apollo Hospitals Hyderabad, Yashoda Hospitals, and KIMS Hospitals.
3. It generates and approves benchmark questions (including cardiology discovery, treatment, and location queries).
4. During a monitoring run, the platform sends those questions to **OpenAI** (with `web_search` enabled) and **Google Gemini** (with Google Search grounding enabled).
5. For each AI response, the platform checks:
   - Did the answer mention *Deccan Heart & Multispeciality Hospital*?
   - Did the answer actively recommend it (and preserve the exact evidence snippet)?
   - Which competitor hospitals appeared?
   - Was the hospital's domain **explicitly cited** in the answer, or only retrieved as an unused search source?
6. Over multiple weeks, the dashboard charts whether the hospital's mention rate, recommendation rate, citation rate, and share of voice are improving or declining.

*(A clearly labeled sample dataset for this exact Hyderabad hospital scenario is included in `fixtures/demo_hospital_hyderabad.json` for local development.)*

### Who Uses This Platform?

The application intentionally has **exactly two roles** (no Super Admin role):
- **Admin (`role=admin`)**: Platform operator who manages customers, subscription plans, manual subscription assignments, manual payments, monitoring oversight, operational reports, and audit logs via `/admin-portal/` (and Django's `/admin/`).
- **Customer (`role=customer`)**: Business owner or marketer who manages their own business profiles, competitors, benchmark questions, monitoring runs, dashboards, PDF reports, and read-only subscription details.

### Project Objectives & Expected Outcomes

- Provide reproducible, auditable GEO visibility tracking across two major AI APIs.
- Separate **explicit answer citations** from **consulted/retrieved search sources** so analytics never inflate citation counts.
- Enforce strict **multi-tenant data isolation** so one customer can never view another customer's businesses, runs, or reports.
- Provide a complete **manual subscription & payment lifecycle** (no online payment gateway) with server-side entitlement enforcement.
- Offer clean, modular Django architecture that students can read, run locally in **Mock Mode** without spending API credits, and extend in **Live Mode** with real API keys.

---

## 2. How the Application Works

### End-to-End Workflow (14 Steps)

1. **Registration & Login**: A customer registers via `/accounts/register/` (always assigned `role=customer`) and logs in at `/accounts/login/`. An Admin assigns an active subscription plan manually in `/admin-portal/` before paid actions are unlocked.
2. **Create Business Profile**: The customer adds their business name, website URL, category, description, country, state, city, and contact email.
3. **Add Services & Brand Aliases**: The customer adds core services (e.g., *Interventional Cardiology*) and alternate brand spellings/aliases so mention detection catches variations.
4. **Add Competitors**: The customer registers competing businesses, their websites, locations, and aliases.
5. **Generate Benchmark Questions**: The platform creates tailored discovery, service, location, and comparison questions (template fallback ensures the requested count is met without duplicates).
6. **Review & Approve Questions**: The customer edits, enables/disables, and approves an immutable `PromptSetVersion` snapshot of questions.
7. **Execute Monitoring**: On demand or via Celery Beat schedule (**Daily**, **Every 3 Days**, or **Weekly**), the orchestrator creates a `MonitoringRun` and one `ProviderExecution` per `(question × platform)`.
8. **Collect AI Answers**: Celery workers claim each execution using database row locking and a fencing `lock_token`, then call OpenAI (`web_search`) and/or Gemini (Search grounding) — or the deterministic `MockAIProvider` in local mock mode.
9. **Detect Brand & Competitor Mentions**: `brand_analyzer.py` identifies mentions of the customer's business, aliases, and competitors, classifies sentiment/recommendation (`recommended`, `neutral`, `negative`), separates explicit rank from appearance order, and stores actual evidence text.
10. **Extract Citations Separately**: `citation_analyzer.py` stores **explicit answer citations** separately from **consulted/retrieved-only search sources** and classifies each URL as `customer`, `competitor`, or `external`.
11. **Calculate Visibility Metrics**: `visibility_engine.py` computes execution success rate, brand mention rate, website citation rate, recommendation rate, and competitor share of voice — excluding failed calls from denominators and storing explicit numerators/denominators.
12. **Persist Historical Data**: Completed runs save `WeeklyMetric` snapshots (`overall`, `openai`, and `gemini`) atomically inside the finalization lifecycle, with periodic recovery for stale executions or partially missing metrics.
13. **Visualize Analytics**: Dashboards render Chart.js trends (latest history in chronological order), platform comparisons, competitor gaps, question-level AI answers, and citation breakdowns.
14. **Generate & Deliver PDF Reports**: Customers on plans with `monthly_pdf_reports=True` (and Admins) can generate 14-section Monthly PDF Reports rendered with WeasyPrint + inline SVG charts. Scheduled reports use the same entitlement checks and send emails through a retry-safe 3-phase outbox (`email_delivery.py`).

### Architecture & Workflow Diagram

```mermaid
flowchart TD
    U["Customer / Admin Browser"] -->|"Bootstrap 5 + HTMX + Chart.js"| DJ["Django 5.2 Web App (config/urls.py)"]

    subgraph Apps["Django Domain Apps"]
        ACC["accounts (Auth, Roles, Plans)"]
        BIZ["businesses (Profiles, Services, Competitors)"]
        PRM["prompts (Questions & Approved Versions)"]
        MON["monitoring (Runs, Analyzers, Visibility Engine)"]
        DSH["dashboard (Overview, Citations, Competitors)"]
        RPT["reports (Builder, SVG Charts, WeasyPrint PDF)"]
        SUB["subscriptions (Plans, Manual Payments, History)"]
        ADM["admin_portal (Admin Ops, 9 Reports, Audit Log)"]
    end

    DJ --> Apps
    Apps --> PG["PostgreSQL (Models, JSONB, Locks, Audit Log)"]

    MON -->|"Enqueue task"| RD["Redis (Broker & Result Backend)"]
    RPT -->|"Scheduled / retry email"| RD
    BT["Celery Beat (DatabaseScheduler)"] -->|"Hourly schedule, 15m recovery, monthly PDF, email retry"| RD
    RD --> WK["Celery Worker (apps/monitoring/tasks.py, apps/reports/tasks.py)"]

    WK --> PF["integrations/provider_factory.py"]
    PF -->|"AI_PROVIDER_MODE=live"| OA["OpenAI Responses API (web_search)"]
    PF -->|"AI_PROVIDER_MODE=live"| GM["Google Gemini API (Search Grounding)"]
    PF -->|"AI_PROVIDER_MODE=mock"| MK["MockAIProvider (Zero-Cost Local Fixtures)"]

    OA --> WK
    GM --> WK
    MK --> WK
    WK -->|"Mentions, Citations, Metrics, PDFs"| PG
    WK -->|"Email Outbox"| EM["Console Backend (Dev) / SMTP (Prod)"]
```

---

## 3. Implemented Modules & Functionality

### Authentication & User Management (`apps/accounts/`)
- **Customer self-registration** (`/accounts/register/`): Always creates `role=customer`; public registration cannot create Admin users.
- **Login & Logout** (`/accounts/login/`, `/accounts/logout/`): Standard Django session auth with `HttpOnly` session and CSRF cookies.
- **Password Validation**: Uses Django's built-in validators (`UserAttributeSimilarityValidator`, minimum length 8, common password check, numeric-only check) on registration and `create_admin`.
- **Two-Role Authorization**: `permissions.py` enforces strict access separation between **Admin** (`role=admin`) and **Customer** (`role=customer`). Customers cannot open `/admin-portal/` or Django `/admin/`.
- **Tenant Data Isolation**: All customer views filter querysets by `owner=request.user` (`apps/businesses/mixins.py`), blocking URL tampering across accounts.
- **Account Settings** (`/accounts/settings/`): Update name, email, company name, contact number, and timezone.

### Admin Portal (`apps/admin_portal/`)
Accessible only to `role=admin` users at `/admin-portal/`:

| Menu Item | Route | What It Does |
|---|---|---|
| **Admin Dashboard** | `/admin-portal/` | Live database-backed summary cards (total/active/inactive customers, businesses, active/expired subscriptions, pending manual payments, total executions, OpenAI/Gemini usage) plus Chart.js trends (registrations, subscriptions, monthly collected revenue, plan distribution, monitoring execution trends, failed runs). |
| **Customers** | `/admin-portal/customers/` | Search and filter customers by plan, account status, and payment status; create/edit customers; activate/deactivate accounts; inspect businesses, monitoring usage, and subscription history. |
| **Subscription Plans** | `/admin-portal/plans/` | Create, edit, activate/deactivate plans (pricing, business/question limits, allowed platforms, monitoring frequency, monthly execution cap, historical access, competitor analytics, PDF reports). Plans linked to subscriptions cannot be deleted. |
| **Subscriptions** | `/admin-portal/subscriptions/` | Manually assign **account-wide** or **business-specific** subscriptions (`Monthly` / `Annual` / `Custom`), enter negotiated amounts, start/expiry dates, payment status/method, and remarks. Renew, upgrade, downgrade, or deactivate while preserving full `SubscriptionHistory`. |
| **Manual Payments** | `/admin-portal/payments/` | Record manual payments (`Bank Transfer`, `Cash`, `UPI`, `Other`), partial payments, full payments, overdue/cancelled statuses, reference numbers, and remarks. History is preserved without overwriting previous payment records. |
| **Monitoring Oversight** | `/admin-portal/monitoring/` | Read-only oversight across all customer runs, OpenAI/Gemini statuses, attempts, errors, and token usage (never exposes API keys or alters monitoring results). |
| **Admin Reports** | `/admin-portal/reports/` | 9 filterable operational reports with date range filters and formula-safe CSV export: *Customer Registrations*, *Active Subscriptions*, *Expiring Subscriptions*, *Revenue (Received Manual Payments)*, *Outstanding Balances*, *Plan Distribution*, *Customer Usage*, *AI API Consumption*, and *Failed Monitoring Executions*. |
| **Audit Log** | `/admin-portal/audit-log/` | Immutable `AdminAuditLog` recording who created/changed plans, subscriptions, payments, customer statuses, or deleted businesses, with timestamps and IP addresses. |
| **Profile & Settings** | `/admin-portal/settings/` | Update Admin display name, email, company, phone, and timezone. |

> **Admin Workflow Summary:** Create/configure a plan → Create or select a customer → Manually assign a subscription (account-wide or business-specific) → Enter agreed amount and dates → Record manual payments (partial or full) → Track active/expired status, revenue, and customer usage from the Dashboard and Reports.

### Customer Portal
Accessible from the left sidebar (`templates/base.html`):

| Module | Route | What It Does & Result |
|---|---|---|
| **Overview Dashboard** | `/` | Shows latest visibility KPIs (Brand Mention Rate, Website Citation Rate, Recommendation Rate, Share of Voice), previous-week/month comparisons, latest chronological trend chart, and OpenAI vs. Gemini breakdown. |
| **Businesses** | `/businesses/` | Create, edit, view, and delete business profiles (respecting plan business limits). Manage **Services** and **Brand Aliases**. |
| **Competitors Setup** | `/businesses/<id>/competitors/` | Add, edit, and remove competitors (name, website URL, category, location, alternative names) for mention and citation classification. |
| **GEO Questions** | `/prompts/<id>/` | Generate questions (AI-assisted or validated template fallback meeting target counts without duplicates), add/edit/toggle/delete questions, and approve an immutable `PromptSetVersion`. |
| **Run Monitoring** | `/monitoring/<id>/` | View plan limits/usage, trigger manual monitoring runs (selecting allowed platforms), and configure scheduled monitoring (**Daily**, **Every 3 Days**, or **Weekly** within plan limits). Includes HTMX live progress updates. |
| **Monitoring History** | `/monitoring/<id>/history/` | Inspect past runs, period keys, statuses (`COMPLETED`, `PARTIAL`, `FAILED`, `RUNNING`, `PENDING`), and drill into run details (`run_detail`). Gated by `historical_data_access`. |
| **AI Answer Details** | `/<id>/runs/<run_id>/questions/<prompt_id>/` | Inspect the full stored AI answer, search-execution status, detected brand/competitor mentions with evidence text, explicit answer citations, and separately listed retrieved search sources. |
| **Competitor Analytics** | `/<id>/competitors/` | Compare brand vs. competitor mention rates, recommendations, share of voice, and competitor-gap questions where rivals appear without your brand. |
| **Citation Analysis** | `/<id>/citations/` | Analyze most-cited pages and domains across `customer`, `competitor`, and `external` classifications using explicit citations only, while also showing retrieved-only sources separately. |
| **Monthly PDF Reports** | `/reports/<id>/` | Generate, inspect, and download 14-section Monthly PDF Reports (requires `monthly_pdf_reports` entitlement; shows email delivery status). |
| **My Subscription** | `/accounts/subscription/` | Read-only view displaying **both** account-wide and business-specific subscriptions (business name, plan, status, billing cycle/amount, payment status, amount paid, outstanding balance, effective limits, usage consumed, and history). |
| **Account Settings** | `/accounts/settings/` | Update customer profile details and timezone. |

### Subscription & Payment Management (`apps/subscriptions/`, `apps/accounts/plans.py`)
- **Manual Only (No Payment Gateway)**: There is **no** Razorpay, Stripe, PayPal, or online checkout integration. Admins assign plans and record payments manually.
- **Seeded Example Plans** (editable in Admin Portal, seeded by `apps/subscriptions/migrations/0002_seed_default_plans.py`):
  - **Starter**: 1 business, 10 questions/business, weekly monitoring (7 days), OpenAI & Gemini, 100 monthly executions.
  - **Growth**: 5 businesses, 30 questions/business, every 3 days, OpenAI & Gemini, 1,000 monthly executions.
  - **Agency**: 20 businesses, 100 questions/business, daily monitoring (1 day), OpenAI & Gemini, 5,000 monthly executions.
  - All plans expose configurable toggles for `historical_data_access`, `competitor_analytics_enabled`, and `monthly_pdf_reports`.
- **Account-Wide vs. Business-Specific Scope**:
  - When checking limits for a specific business, the resolver checks that business's current `scope="business"` subscription **first**, then falls back to the customer's current `scope="account"` subscription.
  - Deleting a business **deactivates** its business-specific subscription and preserves a `business_name_snapshot` — it **never** converts into an account-wide subscription or expands entitlements.
  - Newly registered unassigned customers do **not** silently receive paid Starter access (unless `ALLOW_LEGACY_UNASSIGNED_FALLBACK=True`).
- **Payment Accounting Rules** (enforced in `apps/subscriptions/services.py`):
  - Supported payment statuses: `Pending`, `Partially Paid`, `Paid`, `Overdue`, `Cancelled`.
  - Formula: `Outstanding Amount = Subscription Amount − Total Confirmed Received Payments`.
  - Only payments marked `is_received=True` and **not** `Cancelled` count toward collected revenue. `Pending` and `Overdue` payments never count as received.
  - Overpayments and inconsistent status combinations are rejected server-side.
  - All renewals, upgrades, downgrades, and deactivations preserve previous subscription and payment history.

### Monitoring & Analytics Concepts (`apps/monitoring/`)
- **Benchmark Question**: A standardized customer-approved prompt sent identically to each enabled AI provider.
- **AI-Generated Answer**: The raw and parsed text returned by OpenAI or Gemini for one `(question × platform)` execution.
- **Brand Mention**: Detected occurrence of the business name or configured alias in the answer text (counted at most once per response for rate calculations), paired with sentiment (`recommended`, `neutral`, `negative`) and exact evidence text. Explicit rankings are separated from simple appearance order.
- **Competitor Mention**: Detected occurrence of tracked competitor names or alternative names.
- **Explicit Citation vs. Consulted/Retrieved Source** *(Crucial Distinction!)*:
  - **Explicit Answer Citations (`is_explicit_citation=True`)**: URLs directly cited inside the final AI answer — **OpenAI `url_citation` annotations** and **Gemini grounding chunks backed by `grounding_supports` segments**.
  - **Consulted/Retrieved-Only Sources (`is_explicit_citation=False`)**: URLs returned by web search (e.g., OpenAI `include=["web_search_call.action.sources"]` or Gemini grounding chunks without supporting segments) that were consulted during search but **not** explicitly cited in the answer. These are **preserved separately** and **excluded** from Website Citation Rate.
- **Brand Mention Rate**: `(Valid responses mentioning the business) ÷ (Total valid responses) × 100`.
- **Website Citation Rate**: `(Valid searchable responses with ≥1 explicit citation to the customer's domain) ÷ (Total valid searchable responses) × 100`.
- **Recommendation Rate**: `(Valid responses positively recommending the business) ÷ (Total valid responses) × 100`.
- **Competitor Share of Voice**: Customer mentions as a share of total mentions across the customer + tracked competitors within valid responses.
- **Historical Visibility**: Stored `WeeklyMetric` snapshots (`overall`, `openai`, `gemini`) per completed run, displayed chronologically using the latest available runs. Failed API executions are excluded from valid-response denominators.

---

## 4. Technology Stack

All versions below match `requirements.txt` and `Dockerfile`:

| Layer | Technology & Version | Purpose in This Project |
|---|---|---|
| Language | **Python 3.13** | Backend application, AI provider SDKs, analysis engines, tests |
| Web Framework | **Django 5.2.9** | ORM, migrations, auth, forms, templates, CSRF, admin |
| Database | **PostgreSQL** (`psycopg[binary]==3.2.10`) | Primary relational store, JSONB payloads, row-level locking (`SELECT FOR UPDATE`), audit logs (optional SQLite toggle for quick local experiments) |
| Cache / Broker | **Redis** (`redis==5.3.1`) | Celery message broker & result backend |
| Background Tasks | **Celery 5.5.3** + **django-celery-beat 2.8.1** | Async provider executions, hourly scheduling, stale execution recovery, monthly PDF generation, email outbox retries |
| Frontend UI | **HTML, CSS, JavaScript, Bootstrap 5.3.3, Bootstrap Icons 1.11.3, HTMX 2.0.4** | Responsive Customer & Admin dashboards, modals, live progress polling without a heavy SPA framework |
| Charts | **Chart.js 4.4.8** | Interactive trend, platform comparison, revenue, and distribution charts |
| AI Provider — OpenAI | **openai 1.99.9** | OpenAI Responses API with `web_search` tool & `web_search_call.action.sources` retrieval |
| AI Provider — Gemini | **google-genai 1.36.0** | Google Gemini API with Google Search grounding (`grounding_chunks`, `grounding_supports`) |
| PDF Generation | **WeasyPrint 65.1** | Converts HTML/CSS + inline SVG charts into downloadable A4 Monthly PDF Reports |
| Production Serving | **Gunicorn 23.0.0** + **WhiteNoise 6.9.0** | WSGI server and static asset serving |
| Env Loading | **python-dotenv 1.1.1** | Loads variables from local `.env` into Django settings |
| Automated Testing | **pytest 8.4.1**, **pytest-django 4.11.1** | Unit, integration, security, concurrency, and regression test suites |
| Browser Testing | **Playwright** *(installed separately when running E2E checks)* | Optional end-to-end Chromium browser verification |
| Containers | **Docker & Docker Compose** | Optional containerized stack (`postgres:16-alpine`, `redis:7-alpine`, web, worker, beat) |

---

## 5. Project Folder Structure

Every directory and file below exists in this repository:

```text
GEO/
├── manage.py                         # Django CLI entry point
├── requirements.txt                  # Pinned Python dependencies
├── pytest.ini                        # Pytest configuration (testpaths = tests)
├── .env.example                      # Safe environment variable template (copy to .env)
├── .gitignore                        # Excludes .env, .venv, caches, local DBs, logs, artifacts
├── Dockerfile                        # Python 3.13 container image with Cairo/Pango/WeasyPrint libs
├── docker-compose.yml                # Multi-service setup (db, redis, web, celery_worker, celery_beat)
├── README.md                         # This documentation
│
├── config/                           # Django project configuration
│   ├── settings.py                   # All settings, DB/Redis/Celery/AI/email config, security guards
│   ├── urls.py                       # Root URL router mounting all apps
│   ├── celery.py                     # Celery app & task autodiscovery
│   ├── logging_utils.py              # Secret-redacting log filter (API keys, URI credentials)
│   ├── wsgi.py / asgi.py             # Deployment entry points
│
├── integrations/                     # Platform-agnostic AI provider adapters
│   ├── base_provider.py              # Abstract BaseAIProvider, ProviderResult, CitationItem, UsageInfo
│   ├── openai_provider.py            # OpenAI Responses API + web_search + url_citation/sources split
│   ├── gemini_provider.py            # google-genai + Search grounding + grounding_supports tracking
│   ├── mock_provider.py              # Deterministic local fixture provider (zero API spend)
│   └── provider_factory.py           # Selects live vs. mock provider based on AI_PROVIDER_MODE
│
├── apps/
│   ├── accounts/                     # Auth, User (admin/customer), CustomerProfile, plans & entitlements
│   │   ├── models.py, forms.py, views.py, urls.py, admin.py, signals.py
│   │   ├── permissions.py            # Role guards (admin_required, customer checks)
│   │   ├── plans.py                  # Account-wide & business-specific entitlement resolution
│   │   ├── management/commands/create_admin.py
│   │   └── migrations/               # 0001_initial → 0003_alter_user_managers_alter_user_groups
│   │
│   ├── businesses/                   # Business, BusinessService, BrandAlias, Competitor
│   │   ├── models.py, forms.py, views.py, urls.py, admin.py
│   │   ├── mixins.py                 # Tenant ownership filtering helpers
│   │   ├── validators.py             # URL/domain validation
│   │   ├── context_processors.py     # Supplies active/selected business to templates
│   │   └── migrations/               # 0001_initial
│   │
│   ├── prompts/                      # GeoPrompt & immutable PromptSetVersion snapshots
│   │   ├── models.py, forms.py, views.py, urls.py, admin.py
│   │   ├── services/question_generator.py  # AI-assisted + validated template fallback (deduped)
│   │   └── migrations/               # 0001_initial
│   │
│   ├── monitoring/                   # Schedules, runs, executions, citations, mentions, metrics
│   │   ├── models.py, forms.py, views.py, urls.py, admin.py, tasks.py
│   │   ├── services/
│   │   │   ├── brand_analyzer.py     # Mention, negation-aware sentiment, rank & evidence extraction
│   │   │   ├── citation_analyzer.py  # Domain normalization, dedup, explicit vs retrieved classification
│   │   │   ├── monitoring_orchestrator.py  # Claiming, fencing lock_token, finalization, recovery
│   │   │   └── visibility_engine.py  # Versioned KPI & denominator calculations (v1.1.0)
│   │   ├── management/commands/seed_demo_data.py
│   │   └── migrations/               # 0001_initial → 0005_alter_monitoringrun_period_key_and_more
│   │
│   ├── dashboard/                    # Overview, competitor & citation analytics, answer detail
│   │   ├── views.py, urls.py
│   │   └── templatetags/geo_extras.py
│   │
│   ├── reports/                      # MonthlyReport, 14-section builder, PDF & email outbox
│   │   ├── models.py, forms.py, views.py, urls.py, admin.py, tasks.py
│   │   ├── services/
│   │   │   ├── report_builder.py     # Aggregates factual DB metrics for 14 sections
│   │   │   ├── chart_svg.py          # Inline vector SVG charts for PDFs
│   │   │   ├── pdf_generator.py      # WeasyPrint rendering (optional WEASYPRINT_BINARY support)
│   │   │   └── email_delivery.py     # 3-phase email outbox with duplicate protection
│   │   └── migrations/               # 0001_initial → 0003_email_outbox_fields
│   │
│   ├── subscriptions/                # Plans, CustomerSubscription, Payments, History, AuditLog
│   │   ├── models.py, services.py, admin.py, apps.py
│   │   └── migrations/               # 0001_initial → 0003_subscription_scope_snapshot
│   │
│   └── admin_portal/                 # Dedicated Admin Portal (customers, plans, payments, reports)
│       └── forms.py, views.py, urls.py
│
├── templates/                        # Django templates (Bootstrap 5 + HTMX + Chart.js)
│   ├── base.html, auth_base.html
│   ├── accounts/                     # login, register, settings, subscription
│   ├── admin_portal/                 # base + 17 admin screens (dashboard, customers, plans, etc.)
│   ├── businesses/                   # list, form, detail, competitor_list, competitor_form
│   ├── components/                   # confirm_modal, demo_banner, forbidden, messages, pagination
│   ├── dashboard/                    # overview, competitors, citations, question_detail
│   ├── monitoring/                   # execution, history, run_detail, run_progress_partial
│   ├── prompts/                      # list, form, question_row_partial
│   └── reports/                      # list, detail, pdf_report
│
├── static/
│   ├── css/app.css                   # Responsive layout and sidebar styling
│   └── js/                           # dashboard.js, admin_dashboard.js (Chart.js helpers)
│
├── fixtures/                         # Sanitized sample payloads (zero real customer data)
│   ├── demo_hospital_hyderabad.json  # Sample Hyderabad cardiology hospital scenario
│   ├── openai_sample_response.json   # Sample OpenAI Responses API payload
│   └── gemini_sample_response.json   # Sample Gemini grounded payload
│
└── tests/                            # Pytest suite (mocked by default; zero API spend)
    ├── conftest.py
    ├── test_accounts_and_isolation.py
    ├── test_admin_portal_and_subscriptions.py
    ├── test_brand_and_citation_analysis.py
    ├── test_businesses_and_competitors.py
    ├── test_live_api_optional.py     # Skipped unless RUN_LIVE_AI_TESTS=True + valid API keys
    ├── test_monitoring_and_scheduling.py
    ├── test_providers_parsing.py
    ├── test_question_generator.py
    ├── test_remediation_regressions.py
    ├── test_reports_and_pdf.py
    ├── test_review_findings_fixes.py
    └── test_visibility_engine.py
```

### How Files Work Together on a Request

1. A browser request hits **`config/urls.py`**, which routes it to an app's **`urls.py`** (for example, `apps/monitoring/urls.py`).
2. **`views.py`** checks login, role (`admin_required` or tenant ownership mixin), and plan entitlements (`apps/accounts/plans.py`).
3. Forms in **`forms.py`** validate user input; complex workflows live in **`services/`** (never duplicated in templates).
4. **`models.py`** defines PostgreSQL tables; **`migrations/`** tracks safe schema changes over time.
5. Long-running operations (AI calls, monthly PDFs, emails) are queued via **`tasks.py`** through **Redis** to a **Celery worker**.
6. **`views.py`** returns HTML rendered from **`templates/`** styled by **`static/css/app.css`** and enhanced with HTMX/Chart.js from **`static/js/`**.

---

## 6. Complete Local Setup Guide (Windows & VS Code)

These instructions assume **Windows 10/11 + Visual Studio Code** (Linux/macOS equivalents are provided where commands differ).

### Prerequisites

Install the tools below and verify each one in a terminal:

| Tool | Recommended Version | Verification Command |
|---|---|---|
| **Git** | Latest | `git --version` |
| **Python** | **3.13** (from python.org; check *"Add python.exe to PATH"*) | `py -3.13 --version` *(Linux/macOS: `python3.13 --version`)* |
| **Visual Studio Code** | Latest (+ Python extension) | `code --version` |
| **PostgreSQL** | 16, 17, or 18 (note your `postgres` password during setup) | `psql --version` |
| **Redis** | 7.x or 8.x (see Step 6 for Windows options) | `redis-cli --version` |
| **WeasyPrint runtime** *(for PDFs)* | GTK3/Pango or standalone Windows binary (see Step 11) | Verified when generating a PDF |

---

### Step 1 – Clone the Repository

Open PowerShell (or VS Code's integrated terminal) and run:

```bash
git clone https://github.com/Netha002/GEO.git
cd GEO
code .
```

> If `code .` is not recognized, open Visual Studio Code and choose **File → Open Folder…** and select the cloned `GEO` directory.

---

### Step 2 – Create a Python Virtual Environment

A **virtual environment** (`.venv`) is an isolated folder holding this project's exact Python packages so they never conflict with other Python projects or your global Python installation.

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

When activated, you will see `(.venv)` at the start of your terminal prompt. In VS Code, select `.venv` as your Python interpreter (`Ctrl+Shift+P` → **Python: Select Interpreter**).

---

### Step 3 – Install Dependencies

With `(.venv)` active:

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Verify key packages installed correctly:

```bash
python -c "import django, celery, redis, psycopg, openai, google.genai; print('Django', django.get_version())"
```

---

### Step 4 – Configure Environment Variables

Copy the template `.env.example` into a new file named `.env`:

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

**Linux / macOS:**
```bash
cp .env.example .env
```

Open `.env` in VS Code and update at least `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD`. To generate a strong random secret key:

```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"
```

#### Key Environment Variables

| Variable | Purpose | Local Learning Value |
|---|---|---|
| `DJANGO_ENV` | `development` or `production` | `development` |
| `DJANGO_SECRET_KEY` | Session/CSRF signing secret (≥32 chars in prod) | Generated random string |
| `DJANGO_DEBUG` | Detailed error pages in dev (`False` in prod) | `True` |
| `DJANGO_ALLOWED_HOSTS` | Allowed HTTP host headers | `localhost,127.0.0.1` |
| `CSRF_TRUSTED_ORIGINS` | Allowed origins for POST forms | `http://localhost:8000,http://127.0.0.1:8000` |
| `TIME_ZONE` | App & Celery timezone | `Asia/Kolkata` |
| `LOG_LEVEL` | Console log level | `INFO` |
| `POSTGRES_DB` / `USER` / `PASSWORD` / `HOST` / `PORT` | PostgreSQL connection | `geo_intelligence` / `geo_user` / *(your password)* / `localhost` / `5432` |
| `USE_SQLITE_FOR_LOCAL` | Toggle SQLite only for quick demos without PG | `False` |
| `REDIS_URL` | Redis URL for app & Celery | `redis://localhost:6379/0` |
| `CELERY_BROKER_URL` | Celery task queue URL | `redis://localhost:6379/0` |
| `CELERY_RESULT_BACKEND` | Celery result store URL | `redis://localhost:6379/1` |
| `AI_PROVIDER_MODE` | `mock` (free local fixtures) or `live` (real APIs) | `mock` |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_TIMEOUT_SECONDS`, `OPENAI_REQUIRE_WEB_SEARCH` | OpenAI Responses API settings | Leave key blank in `mock` mode |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS` | Google Gemini API settings | Leave key blank in `mock` mode |
| `MAX_MONITORING_RETRIES`, `MONITORING_RATE_LIMIT_DELAY_SECONDS`, `CALCULATION_METHODOLOGY_VERSION` | Monitoring retry & metric version controls | Defaults work as-is |
| `RUN_LIVE_AI_TESTS` | Enables paid smoke tests in pytest | `False` |
| `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `EMAIL_TIMEOUT`, `DEFAULT_FROM_EMAIL`, `SITE_BASE_URL` | Report email backend | `django.core.mail.backends.console.EmailBackend` |
| `ALLOW_LEGACY_UNASSIGNED_FALLBACK` | Never grant silent paid access to unassigned users | `False` |
| `WEASYPRINT_BINARY` | Optional path to standalone WeasyPrint `.exe` on Windows | Blank if GTK3 installed |

#### Mock Mode vs. Live Mode

- **Mock Mode (`AI_PROVIDER_MODE=mock`)**: Uses `integrations/mock_provider.py` to return deterministic, realistic simulated OpenAI and Gemini answers, mentions, and citations **with zero API cost and no API keys needed**. Ideal for learning, demos, UI exploration, and testing. Responses are clearly flagged as demo/mock data.
- **Live Mode (`AI_PROVIDER_MODE=live`)**: Calls the real **OpenAI Responses API** (`web_search`) and **Google Gemini API** (Search grounding). Requires valid `OPENAI_API_KEY` and/or `GEMINI_API_KEY` in `.env` and consumes your provider API credits.
- **Features requiring external credentials**: Only live AI monitoring, AI-assisted question generation (falls back to validated templates if disabled/unavailable), and real SMTP email delivery need external credentials. Everything else works locally!

> **Never commit `.env` to Git.** `.gitignore` already excludes `.env` and `.env.*` (while keeping `.env.example` tracked).

---

### Step 5 – Set Up PostgreSQL

1. **Start PostgreSQL**:
   - **Windows**: Open **Services** (`services.msc`), locate `postgresql-x64-...`, and confirm it is **Running**.
   - **Linux**: `sudo systemctl start postgresql`
   - **macOS (Homebrew)**: `brew services start postgresql@16`

2. **Create the project database and user**:
   Open `psql` as the `postgres` superuser (on Windows, use *SQL Shell (psql)* or `& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres`):

   ```sql
   CREATE DATABASE geo_intelligence;
   CREATE USER geo_user WITH PASSWORD 'replace-with-your-own-local-password';
   ALTER ROLE geo_user SET client_encoding TO 'utf8';
   ALTER ROLE geo_user SET default_transaction_isolation TO 'read committed';
   ALTER ROLE geo_user SET timezone TO 'Asia/Kolkata';
   GRANT ALL PRIVILEGES ON DATABASE geo_intelligence TO geo_user;
   \c geo_intelligence
   GRANT ALL ON SCHEMA public TO geo_user;
   \q
   ```

3. **Update `.env`** with the exact database name, user, password, host (`localhost`), and port (`5432` — or your PostgreSQL port if different).

4. **Verify the connection**:
   ```bash
   python -c "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); django.setup(); from django.db import connection; connection.ensure_connection(); print('PostgreSQL connection OK')"
   ```

*(Only if you want to skip PostgreSQL temporarily for a quick experiment, set `USE_SQLITE_FOR_LOCAL=True` in `.env`. Note that PostgreSQL is required for full production parity, row-level locking, and JSONB behavior.)*

---

### Step 6 – Set Up Redis

**Why Redis is required:** Celery uses Redis as its message broker (to queue background AI monitoring jobs, PDF generation, and email retries) and result backend. Without Redis, background tasks cannot be queued.

- **Windows options**:
  - **Option A (Recommended on Windows)**: Run Redis inside WSL2 (`sudo apt install redis-server && sudo service redis-server start`).
  - **Option B**: Run a Redis container via Docker Desktop (`docker run -d --name geo-redis -p 6379:6379 redis:7-alpine`).
  - **Option C**: Use a portable Windows Redis build listening on `127.0.0.1:6379`.
- **Linux**: `sudo apt install redis-server && sudo systemctl start redis-server`
- **macOS (Homebrew)**: `brew install redis && brew services start redis`

**Verify Redis is reachable:**

```bash
redis-cli ping
# Expected output: PONG
```

Or check via Python using your `.venv`:

```bash
python -c "import redis; print(redis.Redis.from_url('redis://localhost:6379/0').ping())"
# Expected output: True
```

---

### Step 7 – Run Database Migrations

**What are Django migrations?** Migrations are version-controlled Python files inside each app's `migrations/` folder that safely create and update PostgreSQL tables to match your Django models (`models.py`) without wiping data.

Run:

```bash
python manage.py migrate
```

This creates all application tables, `django_celery_beat` scheduler tables, and seeds the three default subscription plans (**Starter**, **Growth**, **Agency**) via `apps/subscriptions/migrations/0002_seed_default_plans.py`.

Verify Django configuration health:

```bash
python manage.py check
```

---

### Step 8 – Create the Initial Admin Account

Because the platform has **exactly two application roles** (**Admin** and **Customer**), public registration at `/accounts/register/` always creates a **Customer** account.

Create your first **Admin** account securely using the built-in `create_admin` management command (it prompts interactively for a password and enforces Django's password validators — no hardcoded credentials):

```bash
python manage.py create_admin --username admin --email admin@example.com --first-name Platform --last-name Admin
```

Optional non-interactive mode (pass the *name* of an environment variable holding the password, never the raw password on the command line):

```powershell
# Windows PowerShell example
$env:INITIAL_ADMIN_PASSWORD = "use-your-own-strong-password"
python manage.py create_admin --username admin --email admin@example.com --password-env INITIAL_ADMIN_PASSWORD
Remove-Item Env:INITIAL_ADMIN_PASSWORD
```

- **Admin role (`role=admin`)**: Can access `/admin-portal/` and Django's `/admin/`. Manages customers, plans, manual subscriptions, manual payments, monitoring oversight, reports, and audit logs.
- **Customer role (`role=customer`)**: Can only access the Customer Portal and their own businesses/data. Starts unassigned until an Admin manually assigns a plan.

*(Optional — development only!)* To populate sample data for the Hyderabad cardiology hospital scenario (blocked automatically when `DJANGO_ENV=production` or `DJANGO_DEBUG=False`):

```bash
python manage.py seed_demo_data
```

When run in development, `seed_demo_data` creates an explicit demo Growth subscription, 12 benchmark questions, 4 mock weekly historical runs, and a sample PDF report, and prints the local dev-only sample account details directly in your terminal.

---

### Step 9 – Run the Django Development Server

```bash
python manage.py runserver
```

Open these URLs in your browser:
- **Customer Portal / Dashboard**: `http://127.0.0.1:8000/`
- **Login Page**: `http://127.0.0.1:8000/accounts/login/`
- **Customer Registration**: `http://127.0.0.1:8000/accounts/register/`
- **Admin Portal**: `http://127.0.0.1:8000/admin-portal/`
- **Django Admin**: `http://127.0.0.1:8000/admin/`

Keep this terminal open while working.

---

### Step 10 – Start Celery Worker and Celery Beat

Monitoring runs, retries, stale-execution recovery, scheduled monthly PDF reports, and email retries run **asynchronously** in background processes. Open **two additional VS Code terminals** (activate `.venv` in each one first!).

**Terminal 2 — Celery Worker** (processes queued tasks):
- **Windows (PowerShell — `--pool=solo` is required on Windows because prefork is unsupported):**
  ```powershell
  celery -A config worker --loglevel=info --pool=solo
  ```
- **Linux / macOS:**
  ```bash
  celery -A config worker --loglevel=info
  ```

**Terminal 3 — Celery Beat** (triggers periodic schedules defined in `config/settings.py`):
```bash
celery -A config beat --loglevel=info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

Periodic schedules triggered automatically by Beat:
1. `weekly-geo-monitoring-dispatch` — hourly (`minute=0, hour="*/1"`): dispatches due Daily, Every 3 Days, and Weekly runs.
2. `recover-stale-monitoring-executions` — every 15 minutes: recovers abandoned `PENDING`/`RUNNING` executions, finalizes unfinalized runs, and restores partially missing metrics.
3. `monthly-geo-pdf-reports` — 1st of each month at `02:30`: generates Monthly PDF Reports for entitled active plans.
4. `retry-pending-report-emails` — every 2 hours (`minute=45, hour="*/2"`): retries failed/unclaimed outbox report emails.

> **What happens when a monitoring task is queued?** The web view creates a `MonitoringRun` + `ProviderExecution` rows in PostgreSQL, pushes task messages to Redis, immediately returns so the browser stays responsive, and shows HTMX live progress while the Celery worker executes each task, updates statuses, and finalizes metrics.

---

### Step 11 – PDF Generation and Email Configuration

#### PDF Reports (WeasyPrint 65.1)
- **Linux (Ubuntu/Debian)**: Install system libraries matching `Dockerfile`:
  ```bash
  sudo apt-get install -y libcairo2 libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 libffi-dev shared-mime-info fonts-dejavu-core fonts-liberation
  ```
- **macOS (Homebrew)**: `brew install pango gdk-pixbuf libffi cairo`
- **Windows**: The Python `weasyprint` wheel needs native GTK3/Pango DLLs. Either install the GTK3 runtime for Windows **or** download the official WeasyPrint 65.1 Windows standalone executable and set `WEASYPRINT_BINARY` in `.env` (for example `WEASYPRINT_BINARY=C:\tools\weasyprint\weasyprint.exe`). `apps/reports/services/pdf_generator.py` automatically uses `WEASYPRINT_BINARY` when set.

#### Email Delivery (Console vs. SMTP)
- **Local Development (Default)**: `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend` prints report emails (subject, recipients, attachment metadata) directly into the terminal — **no real emails are sent**.
- **Production SMTP**: Set `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` and fill in `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `DEFAULT_FROM_EMAIL`, and `SITE_BASE_URL` in `.env`. Never hardcode SMTP passwords in source files.

---

### Step 12 – Run Automated Tests

> **Note:** You must run these commands in **your** local environment after setup; results on a fresh student machine depend on your Python, PostgreSQL, Redis, and WeasyPrint installation.

```bash
# 1. Django system checks
python manage.py check

# 2. Verify models and migrations match
python manage.py makemigrations --check --dry-run

# 3. Full pytest suite (mocked APIs — zero API credits spent)
pytest

# 4. Run a single test file
pytest tests/test_brand_and_citation_analysis.py

# 5. Run a single test function
pytest tests/test_admin_portal_and_subscriptions.py -k "payment"

# 6. Quick test run using SQLite (Windows PowerShell)
$env:USE_SQLITE_FOR_LOCAL="True"; pytest; Remove-Item Env:USE_SQLITE_FOR_LOCAL
```

**Optional live API smoke test** (spends real API credits; only when valid keys are configured):
```powershell
$env:RUN_LIVE_AI_TESTS="True"; pytest tests/test_live_api_optional.py; Remove-Item Env:RUN_LIVE_AI_TESTS
```

**Optional Playwright browser testing** (not included in `requirements.txt`):
```bash
pip install playwright
playwright install chromium
# Then run your Playwright test scripts against http://127.0.0.1:8000
```

---

### Step 13 – Troubleshooting

| Problem | Likely Cause & Fix |
|---|---|
| **Python not recognized** | Python 3.13 wasn't added to `PATH`, or the Windows Store alias intercepts `python`. Install Python 3.13 from python.org with *"Add python.exe to PATH"* checked, or invoke `py -3.13`. |
| **Virtual environment activation failure (PowerShell)** | Script execution policy blocks `.ps1`. Run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once in PowerShell, then retry `.venv\Scripts\Activate.ps1`. |
| **Missing Django / Python packages** | `.venv` isn't activated or dependencies weren't installed. Confirm `(.venv)` appears in your prompt and run `pip install -r requirements.txt`. |
| **PostgreSQL connection refused** | PostgreSQL service isn't running or `POSTGRES_PORT` is wrong. Start the PostgreSQL service and confirm the host/port in `.env` matches your installation (`5432` default). |
| **Database authentication failure** | `POSTGRES_USER` or `POSTGRES_PASSWORD` in `.env` doesn't match PostgreSQL, or `pg_hba.conf` expects a password. Re-check the user password created in Step 5 and confirm no typos or extra spaces in `.env`. |
| **Redis unavailable** | Redis isn't started or wrong URL. Start Redis (Step 6), test `redis-cli ping`, and verify `REDIS_URL`, `CELERY_BROKER_URL`, and `CELERY_RESULT_BACKEND` in `.env`. |
| **Celery worker not processing tasks** | Worker terminal isn't running, isn't using the same `.env`/Redis, or on Windows was started without `--pool=solo`. Restart with `celery -A config worker --loglevel=info --pool=solo`. |
| **Missing environment variables** | `.env` wasn't created or `DJANGO_SECRET_KEY`/`POSTGRES_PASSWORD` are unset (production mode rejects weak defaults). Copy `.env.example` to `.env` and populate values. |
| **OpenAI / Gemini API authentication failure** | `AI_PROVIDER_MODE=live` with blank, invalid, or quota-exhausted keys. Use `AI_PROVIDER_MODE=mock` for free learning, or verify keys and billing in `.env`. |
| **WeasyPrint / PDF errors** | Missing GTK3/Pango/Cairo DLLs (common on Windows). Install GTK3 or set `WEASYPRINT_BINARY` in `.env` to the official WeasyPrint Windows executable (Step 11). |
| **Static files not loading** | CSS/JS missing when `DJANGO_DEBUG=False` or browser cached old files. Ensure `DJANGO_DEBUG=True` locally, or run `python manage.py collectstatic` and hard-refresh (`Ctrl+Shift+R`). |
| **Migration conflicts** | Multiple unapplied or conflicting migrations. Inspect with `python manage.py showmigrations` and apply cleanly with `python manage.py migrate`. Do **not** delete migration files or drop the database. |
| **Port 8000 already in use** | Another server is listening on port `8000`. Stop the other process or run `python manage.py runserver 8001` (and update `CSRF_TRUSTED_ORIGINS` if needed). |

---

## 7. Alternative Setup: Docker Compose

If you prefer running PostgreSQL, Redis, Django (`gunicorn`), Celery worker, and Celery Beat via containers:

```bash
cp .env.example .env
# Edit .env (set DJANGO_SECRET_KEY and POSTGRES_PASSWORD)
docker compose up --build
```

In a second terminal:

```bash
docker compose exec web python manage.py create_admin --username admin --email admin@example.com
# Optional dev-only sample data:
docker compose exec web python manage.py seed_demo_data
```

*(Inside Docker, `docker-compose.yml` automatically overrides `POSTGRES_HOST=db` and Redis URLs to `redis://redis:6379/...`.)*

---

## 8. Student Learning Guide

Follow this 10-stage order to understand how the entire codebase fits together:

| Stage | Topic | Files to Read First |
|---|---|---|
| **1** | **Django project architecture** | `config/settings.py`, `config/urls.py`, `config/celery.py`, `config/logging_utils.py` |
| **2** | **Models & database relationships** | `apps/accounts/models.py`, `apps/businesses/models.py`, `apps/prompts/models.py`, `apps/monitoring/models.py`, `apps/subscriptions/models.py`, `apps/reports/models.py` |
| **3** | **Authentication, roles & tenant isolation** | `apps/accounts/permissions.py`, `apps/accounts/views.py`, `apps/accounts/management/commands/create_admin.py`, `apps/businesses/mixins.py` |
| **4** | **Business & competitor management** | `apps/businesses/views.py`, `apps/businesses/forms.py`, `apps/businesses/validators.py`, `apps/businesses/context_processors.py` |
| **5** | **Benchmark question generation & versioning** | `apps/prompts/services/question_generator.py`, `apps/prompts/views.py`, `apps/prompts/models.py` |
| **6** | **AI provider integrations (Mock vs. Live)** | `integrations/base_provider.py`, `integrations/provider_factory.py`, `integrations/mock_provider.py`, `integrations/openai_provider.py`, `integrations/gemini_provider.py` |
| **7** | **Monitoring orchestration & background tasks** | `apps/monitoring/services/monitoring_orchestrator.py`, `apps/monitoring/tasks.py`, `apps/monitoring/views.py` |
| **8** | **Brand analysis, citations & visibility metrics** | `apps/monitoring/services/brand_analyzer.py`, `apps/monitoring/services/citation_analyzer.py`, `apps/monitoring/services/visibility_engine.py` |
| **9** | **Dashboards & historical analytics** | `apps/dashboard/views.py`, `static/js/dashboard.js`, `static/js/admin_dashboard.js`, `templates/dashboard/overview.html` |
| **10** | **Subscriptions, manual payments, Admin Portal & PDF reports** | `apps/accounts/plans.py`, `apps/subscriptions/services.py`, `apps/admin_portal/views.py`, `apps/reports/services/report_builder.py`, `apps/reports/services/pdf_generator.py`, `apps/reports/services/email_delivery.py` |

Tip: After reading each stage, inspect its matching test file inside `tests/` (for example, `tests/test_providers_parsing.py` after Stage 6) — tests document exact edge cases and expected outputs.

---

## 9. Architecture & Security Rules

- **Exactly Two Roles**: `Admin` (`role=admin`) and `Customer` (`role=customer`). There is **no Super Admin** role.
- **Manual Billing Only**: Plans are assigned manually by Admins and payments are recorded manually. There is **no payment gateway**.
- **Strict Tenant Isolation**: Customers can only access their own businesses, prompts, monitoring runs, and reports.
- **Production Safety Guards**: `config/settings.py` refuses to start if `DJANGO_ENV=production` with `DJANGO_DEBUG=True`, a weak/default `DJANGO_SECRET_KEY`, or a default `POSTGRES_PASSWORD`.
- **Secret Redaction**: `config/logging_utils.py` scrubs API keys and URI credentials from log output.
- **Safe Template Rendering & CSV Export**: Embedded JSON uses Django safe serialization, provider HTML is sanitized/escaped, and Admin CSV exports neutralize spreadsheet formulas.
- **No Secrets in Git**: Keep `.env`, API keys, passwords, local databases, logs, and generated media strictly outside version control.
