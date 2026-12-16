# AqarPro / MaxPro platform guide (single reference)

**Audience:** Product, QA, developers, operations  
**Requirements:** AQP-REQ-001, user journeys **AQP-UJ-001** ([PDF](../AqarPro%20AI%20Platform%20%E2%80%94%20User%20Registration%20%26%20Onboarding%20Scenarios.pdf))  
**Stack:** Frappe 16 (`aqarpro`, `crm`, `whatsapp`) + MaxPro web (`maxpro/apps/web`, `NEXT_PUBLIC_MAXPRO_DATA_MODE=frappe`)

This is the **one document** for how the platform is supposed to work, what is implemented, and how pieces connect—from first visit through listings, portals, leads, WhatsApp, billing, and admin.

---

## Table of contents

1. [System overview](#1-system-overview)  
2. [User registration and onboarding (AQP-UJ-001)](#2-user-registration-and-onboarding-aqp-uj-001)  
3. [Post-onboarding: advertiser daily workflow](#3-post-onboarding-advertiser-daily-workflow)  
4. [MaxPro workspace map (routes)](#4-maxpro-workspace-map-routes)  
5. [Frappe Desk (Connector Hub and data)](#5-frappe-desk-connector-hub-and-data)  
6. [API reference (aqarpro.api)](#6-api-reference-aqarproapi)  
7. [Authorization, tenants, and capabilities](#7-authorization-tenants-and-capabilities)  
8. [WhatsApp and enquiries](#8-whatsapp-and-enquiries)  
9. [Connectors, feeds, and syndication](#9-connectors-feeds-and-syndication)  
10. [CRM and webhooks](#10-crm-and-webhooks)  
11. [Billing, plans, and quotas](#11-billing-plans-and-quotas)  
12. [Platform admin and moderation](#12-platform-admin-and-moderation)  
13. [Public site and guest access](#13-public-site-and-guest-access)  
14. [Configuration and operations](#14-configuration-and-operations)  
15. [Demo data and testing](#15-demo-data-and-testing)  
16. [Implementation status summary](#16-implementation-status-summary)  
17. [Related files in the repo](#17-related-files-in-the-repo)

---

## 1. System overview

```mermaid
flowchart LR
  subgraph public [Public]
    Marketing["Marketing pages"]
    Register["/register wizard"]
    PublicListings["Public property pages"]
  end
  subgraph maxpro [MaxPro_web_Frappe_mode]
    Workspace["/workspace"]
    API["/frappe/api/method/aqarpro.api.*"]
  end
  subgraph frappe [Frappe_bench]
    Orgs["CRM Organization tenant"]
    Props["Aqar Property"]
    CRM["CRM Lead"]
    Conn["Aqar Connector Config"]
    Jobs["Publishing / Syndication"]
  end
  Marketing --> Register
  Register --> Workspace
  Workspace --> API
  API --> Orgs
  API --> Props
  API --> CRM
  API --> Conn
  Conn --> Jobs
  PublicListings --> API
```

| Layer | Role |
|-------|------|
| **MaxPro web** | EN/AR UI; calls Frappe through same-origin rewrite; cookie session |
| **aqarpro** | Business logic, quotas, RBAC, APIs, consent, onboarding checklist |
| **crm** | CRM Lead / Organization (extended with custom fields) |
| **whatsapp** | Official message storage + send; aqarpro hooks inbound routing |

**Two UI modes**

| Mode | Env | Behaviour |
|------|-----|-----------|
| **Frappe (production path)** | `NEXT_PUBLIC_MAXPRO_DATA_MODE=frappe` | Real users, orgs, APIs |
| **Demo** | otherwise | Browser-local fictional data; same routes, no backend |

---

## 2. User registration and onboarding (AQP-UJ-001)

### 2.1 Account types (PDF §3)

| Type | Who | Public sign-up today |
|------|-----|----------------------|
| Seeker | Tenant, buyer, investor | **Not built** (wizard shows “coming later”) |
| Individual advertiser | Landlord | Org type **landlord** |
| Organisation | Agency, developer, property manager | **Wizard** |
| Internal staff | Moderator, admin | **Admin-created only** (no public register) |

**Launch rules:** independent **brokers** cannot join; existing broker accounts keep working. Advertisers must be in Qatar unless `aqarpro_launch_country` is set to `""`.

### 2.2 Building blocks B1–B11

| Block | Product today |
|-------|----------------|
| B1 Entry (`?next=`) | `next` is kept through every step; the save pop-up never leaves the page |
| B2 Account type | Seeker or advertiser, then owner / agency / developer / property manager. Skipped when the entry point decides |
| B3 Identity | Mobile or email with a code; password optional (≥10 chars); Google and Apple hidden until keys exist |
| B4 Verify contact | 6-digit code, 10 min, 5 tries, 60 s between codes. Advertisers confirm both contacts before publishing (mobile only where SMS works) |
| B5 Profile / locale | Name; site `en`/`ar`; company name in Arabic at verification |
| B6 Consent | **Aqar Consent** — terms, privacy (required); marketing, WhatsApp separate and never ticked; source page stored; STOP withdraws |
| B7 Organisation | Company name at sign-up; the rest at verification |
| B8 Verification | Company papers or QID + title deed; **verified** / **rejected** / **more information** |
| B9 Plan | Owners start on Starter, agencies on Agency Starter; change with **billing.apply_plan_change** ([plans](plans.md)) |
| B10 Security | Authenticator app + recovery codes, sign out other devices, lock-out. Staff enforcement: `aqarpro_require_staff_2fa` |
| B11 Checklist | **Server-driven** Setup hub + dashboard “What’s next” |

### 2.3 One sign-in and sign-up flow (Frappe mode)

**Routes:** `/[locale]/sign-in` and `/[locale]/register` → `AuthPage`; the same flow opens over a listing (`AuthDialog`).

| Step | Content |
|------|---------|
| 1 | Mobile or email |
| 2 | 6-digit code (or password; then the app code when two-step is on) |
| 3 | New people only: name, what brings you here, company name for companies, terms and two optional choices |
| Done | Back to where they were, or `/workspace` for advertisers |

`?as=seeker\|advertise\|landlord\|agency\|developer\|property-manager`, `?mobile=` and `?next=` prefill it. Server: `api/auth.py`. Account page: `/[locale]/account`, `api/account.py`. How to test: [42-sign-in-testing.md](../../../maxpro/docs/42-sign-in-testing.md).

**Creates atomically:** `User`, `CRM Organization` (status onboarding), `Aqar Membership` (owner), `Aqar Subscription` (trial), lead routing row, consent rows.

### 2.4 Setup hub and checklist (B11) — Phase 0 UX

**API:** `onboarding.get_checklist` (unchanged) · **`publishing.get_preflight`** for inline editor checks

| UI surface | Purpose |
|------------|---------|
| **`/workspace/setup`** | Primary hub: steps grouped **Account** (profile, consent, plan, team), **Trust** (verification + email status), **Go live** (property, WhatsApp, publish). One primary CTA (add first property when missing). |
| **Dashboard** | `FrappeWhatsNext` card when setup or listing work remains; it links to Setup. |
| **Property editor** | Sidebar **Publishing preflight** — client mirror while dirty; server `get_preflight` after each save. Permit field prominent for portals. |
| **Publish** | Banner when org not verified: portals wait on verification; editor link for blockers. |

**Step completion (same as before):**

| Step | Complete when | Link |
|------|---------------|------|
| profile | Name, type, country | `/workspace/organization` |
| consent | Terms granted | `/workspace/organization` |
| plan | Subscription exists | `/workspace/billing` |
| verification | submitted or verified | `/workspace/verification` |
| property | Any property | `/workspace/inventory/new` |
| team | >1 member (agency-like) or landlord exempt | `/workspace/team` |
| whatsapp | Active WhatsApp connector | `/workspace/integrations/whatsapp` |
| publish | Syndication log or published property | `/workspace/publish` |

Dismiss: `onboarding.dismiss_checklist`. Legacy `/workspace?onboarding=1` redirects to Setup.

### 2.5 All 20 REG scenarios (PDF catalogue)

| ID | Summary | Built? |
|----|---------|--------|
| REG-01 | Guest enquiry | Yes |
| REG-02, 03, 05 | Seeker signup / gated actions | Yes |
| REG-04 | Google / Apple | Built, hidden until keys exist; not tried with the real providers |
| REG-06 | WA account claim | Yes, by link or the same number |
| REG-07 | Owner lists | Yes |
| REG-08 | Seeker → advertiser | Yes |
| REG-09 | Broker signup | Closed at launch |
| REG-10 | Agency self-serve | Yes |
| REG-11 | Team invite | Yes |
| REG-12 | Join request | No (S2) |
| REG-14–15 | Developer / PM org | Yes |
| REG-16–17 | Enterprise / pilot | Manual admin |
| REG-18 | Staff account | Admin-created; two-step can be enforced |
| REG-19 | Pay / trial | Trial + manual plan; no hosted checkout |
| REG-20 | Verification lifecycle | Approve, reject, more information; expiry reminders no |
| REG-21 | Sign-in / recovery | Yes |
| REG-22 | Delete / export | No (S2) |

### 2.6 Team join (REG-11)

1. `organizations.invite_member` → email + `inviteUrl`  
2. Guest: `get_invite` → `accept_invite` (create user or link session)  
3. Roles: owner, manager, agent, landlord, broker (per membership)

**Sign-in:** `/[locale]/sign-in` — email + password (PDF email-code default not implemented).

---

## 3. Post-onboarding: advertiser daily workflow

Typical path after checklist (maps to PDF handover after B11):

```mermaid
flowchart TD
  A[Dashboard checklist] --> B[Create property draft]
  B --> C[Edit facts copy media]
  C --> D[Human review approve revision]
  D --> E[Connector Hub prepare portals]
  E --> F{Org verified?}
  F -->|No| G[Draft only / on-site preview]
  F -->|Yes| H[publishing.approve_and_queue]
  H --> I[Syndication log jobs]
  I --> J[Leads from portals web WA]
  J --> K[CRM assign reply consent]
```

| Stage | User action | Authority |
|-------|-------------|-----------|
| Property | Inventory → new → edit → media | `property.*`, revisions, quotas |
| Readiness | Review steps in editor | `facts_reviewed`, `copy_reviewed`, owner approval |
| Connectors | Marketplace / hub → acknowledge setup | `prepare_connector`, plan allowed connectors |
| Publish | Publish & Promote → destinations | **Requires verified org** for partner portals |
| Leads | Leads / inbox | `crm.command`, routing, consent before WA reply |
| Campaigns | Campaigns workspace | `campaigns.command`, approvals local/demo+server |
| Billing | Change plan, see usage | `billing.*`, seat/listing/portal limits |

---

## 4. MaxPro workspace map (routes)

Paths are under `/[locale]/workspace/...` (EN/AR). Frappe mode uses real APIs; demo uses local store.

| Area | Routes (examples) | Backend |
|------|-------------------|---------|
| Home | `/workspace` | `workspace.bootstrap`, What’s next card |
| Setup | `/workspace/setup` | `onboarding.get_checklist` (grouped Account / Trust / Go live) |
| Organization | `/workspace/organization`, `.../verification`, `.../team`, `.../billing` | `organizations.*`, `billing.*` |
| Inventory | `/workspace/inventory`, `.../new`, `.../[id]/edit`, `.../media` | `property.*`, `ai.*` |
| Publish | `/workspace/publish`, hub jobs/feeds | `publishing.*`, `feeds.*` |
| Hub | `/workspace/hub/marketplace`, `.../connectors/[id]`, `.../jobs`, `.../feeds` | `connectors.*` |
| Integrations | `.../integrations/whatsapp`, meta, google, ga4 | connectors + CRM |
| CRM | `/workspace/leads`, `.../inbox`, `.../assignment`, viewings | `crm.*` |
| Campaigns | `/workspace/campaigns`, `.../new`, `.../[id]` | `campaigns.*` |
| Analytics | `/workspace/analytics` | `crm.get_channel_analytics` |
| Admin (platform) | `/workspace/admin/*` | `admin.*` (platform admin) |
| Studio | `/workspace/studio` | AI copy / marketing assist |
| Settings | `/workspace/settings/domains`, preferences | branding APIs |

**Public marketing:** `/`, `/pricing`, `/register`, `/sign-in`, `/properties/[id]` (branding / listings when wired).

---

## 5. Frappe Desk (Connector Hub and data)

**Apps screen:** AqarPro → opens Desk (dock workspaces).

| Workspace | Purpose |
|-----------|---------|
| **Connector Hub** | Provision connectors, credentials, test handshake, feed hints |
| **Properties** | `Aqar Property` records |
| **Subscriptions** | Plans and org subscriptions |
| **Lead CRM** | CRM leads, routing (desk shortcuts) |

**Tenant setup (manual / legacy)**

1. CRM Organization + subscription  
2. User permissions per org  
3. `User.custom_default_crm_organization`  
4. Assignment rule on CRM Lead for `custom_organization`  
5. **Aqar Connector Config** per connector type on plan  

Connector definitions and setup playbooks: `aqarpro/connectors/registry.py`.

---

## 6. API reference (aqarpro.api)

**Transport**

- Browser → `/frappe/api/method/aqarpro.api.<module>.<method>`  
- Login: Frappe `POST /api/method/login` → `sid` cookie  
- POSTs: header `X-Frappe-CSRF-Token` from `session.get_session`  
- Optional `Idempotency-Key` on mutations (replay / 409 on body mismatch)

**Error mapping**

| Frappe `exc_type` | Client code | HTTP |
|-------------------|-------------|------|
| AqarForbiddenError | forbidden | 403 |
| AqarConflictError | conflict | 409 |
| AqarCapacityError | capacity | 402 |
| AqarValidationError | validation | 422 |
| AqarUnavailableError | unavailable | 503 |

### Session and onboarding

| Method | Notes |
|--------|-------|
| `session.get_session` | User, memberships, org snapshot, checklist summary, CSRF |
| `session.logout`, `session.select_organization` | |
| `onboarding.get_launch_config` | Guest; launch country |
| `onboarding.get_checklist`, `onboarding.dismiss_checklist` | |
| `auth.options`, `auth.start`, `auth.verify`, `auth.password_login`, `auth.second_step`, `auth.resume`, `auth.complete` | Guest; one flow for sign-in and sign-up |
| `auth.become_advertiser`, `account.*` | Signed in |
| `organizations.create_organization` | Extra org while signed in |
| `organizations.update_profile`, `update_branding`, `update_settings` | Revision-checked |
| `organizations.submit_verification` | Evidence file |
| `organizations.invite_member`, `get_invite`, `accept_invite` | |
| `organizations.change_member`, `revoke_invite`, `set_my_availability` | |
| `workspace.bootstrap` | Full workspace payload for UI store |

### Properties and AI

| Method | Notes |
|--------|-------|
| `property.create`, `revise`, `attach_media` | Revisions; lock on publish |
| `property.list_properties`, `get_property` | Org-scoped |
| `ai.generate_listing_copy` | 1 AI credit; template or configured LLM |

### Publishing and feeds

| Method | Notes |
|--------|-------|
| `publishing.get_preflight` | Per-destination missing fields |
| `publishing.approve_and_queue` | **Verified org**; quotas |
| `publishing.retry`, `cancel`, `acknowledge`, `list_jobs` | Job lifecycle |
| `feeds.get_feeds`, `feeds.rotate_feed_token` | Tokenized partner URLs |
| `feeds.feed` | **Guest** XML/JSON/CSV; rate limit + fetch log |

### Connectors

| Method | Notes |
|--------|-------|
| `connectors.get_connector_catalog` | Plan-filtered catalog + playbooks |
| `connectors.get_connectors`, `get_connector_detail` | Org instances |
| `connectors.prepare_connector` | Acknowledge eligibility |
| `connectors.save_connector_settings`, `test_connector_handshake` | |
| `connectors.get_connector_health` | Ops / admin style listing |

### CRM and webhooks

| Method | Notes |
|--------|-------|
| `crm.command` | intake, assign, stage, qualify, note, reply, **consent**, viewings, spend, … |
| `crm.update_routing`, `get_crm`, `get_lead`, `get_channel_analytics` | |
| `webhooks.property_finder_lead`, `qatar_living_lead`, `meta_lead_ads`, `direct_inquiry` | HMAC signed; fail closed without secret |

### Campaigns, billing, admin, public

| Method | Notes |
|--------|-------|
| `campaigns.command`, `list_campaigns` | Org campaigns |
| `billing.get_entitlements`, `preview_plan_change`, `apply_plan_change` | |
| `billing.stripe_webhook` (+ stubs) | Gateway hooks |
| `admin.list_organizations`, `set_organization_status`, `configure_plan` | |
| `admin.review_property`, `decide_verification`, `set_operations`, `audit_log` | |
| `public.list_properties`, `get_property`, `get_branding` | Guest-safe snapshots |

---

## 7. Authorization, tenants, and capabilities

- **Tenant:** `CRM Organization`  
- **Membership:** `Aqar Membership` — role + `Active` status  
- **Matrix:** `aqarpro/utils/rbac.py` (mirrors `organization-engine.ts` in demo UI)  
- **Mutations:** `@org_command(permission)` — membership, role, suspended org, maintenance, audit  

**Org state (onboarding-related)**

| Field | Values |
|-------|--------|
| `custom_org_status` | onboarding → active \| suspended |
| `custom_verification_status` | verification-pending → submitted → verified \| rejected |

**Capabilities (`organization_capabilities`) — enforced examples**

| Capability | Rule |
|------------|------|
| `canPublishPortals` | `verification == verified` → enforced in `approve_and_queue` |
| `canInviteTeam` | Agency-like org types |
| Draft editing | Active member with `property.edit` |

PDF §7.2 full matrix (seeker, grace, restricted, suspended) is **not fully enforced** yet.

---

## 8. WhatsApp and enquiries

### 8.1 Consent model

| Store | Use |
|-------|-----|
| `Aqar Consent` | Signup + WhatsApp STOP/withdraw audit |
| `CRM Lead.custom_reply_allowed` | Operational gate for templates/replies |
| `CRM Lead.custom_consent_at` | Set only when consent granted |

### 8.2 Outbound (new lead hook)

On `CRM Lead` after insert → `integrations/whatsapp.py`:

1. Agent alert (transactional) to `lead_owner` mobile if configured  
2. Buyer **template** only if `custom_reply_allowed`  
3. Else **Aqar WhatsApp Enquiry Session** → `awaiting_consent` for inbound YES  

Requires active **Aqar Connector Config** → WhatsApp Business → `whatsapp_account`.

### 8.3 Inbound (deterministic S1 bot)

`WA Message` on_submit → `integrations/whatsapp_inbound.py`

| Input | Action |
|-------|--------|
| STOP / UNSUBSCRIBE / إيقاف | Revoke lead consent; consent record |
| YES / نعم (in consent state) | Grant lead consent |
| 1 / enquiry | Collect detail → lead → ask YES |
| 2 / list property | List-intent lead → ask YES |
| 3 / agent | Notify fallback agent |
| default | Menu text |

**Not built:** LLM assistant ([maxpro/docs/41-whatsapp-ai-assistant.md](../../maxpro/docs/41-whatsapp-ai-assistant.md)).

**On the website:** AqarPro AI answers members and visitors, makes drafts and proposes text and replies (`api/assistant.py`, `assistant/web.py`; [design](../../maxpro/openspec/changes/0027-web-assistant/design.md)). It uses the AI key in Aqar Platform Settings. Without one, only the suggested questions work.

### 8.4 Web and CRM intake (REG-01)

- Signed webhooks → `intake_lead` with `reply_opt_in` / `consent`  
- CRM UI → `crm.command` type `consent`  
- Round-robin: `Aqar Lead Routing` + `decide_assignment` (row lock)

---

## 9. Connectors, feeds, and syndication

**Registry types:** Property Finder, Qatar Living, Bayut/Dubizzle, Meta catalog, Google Ads, GA4, OpenAI/LLM, WhatsApp Business.

| Category | Delivery | Typical use |
|----------|----------|-------------|
| Syndication | feed_only / api_push | Portal XML/JSON feeds, push jobs |
| Messaging | WhatsApp Business | Leads + replies |
| Analytics | GA4 | Measurement config |
| AI | OpenAI/LLM | Listing copy |

**Flow**

1. Plan allows connector → `prepare_connector` (acknowledge)  
2. Save settings → `test_connector_handshake`  
3. Activate on **Aqar Connector Config**  
4. Publish property → **Aqar Publishing Job** + **Aqar Syndication Log**  
5. Partners pull **feeds.feed** with org feed token (rotate via `rotate_feed_token`)  

Scheduled: `connectors.dispatcher.run_scheduled_connector_sync` (hourly).

---

## 10. CRM and webhooks

**Lead identity:** dedupe by `(organization, source, external_event_id)` and 24h phone+property heuristic.

**Commands (via `crm.command`):** stage, qualify, assign, note, reply (consent-gated WA), viewing schedule/status, channel spend, manual intake.

**Desk:** CRM Lead with `custom_organization`, property, portal source, consent fields.

**Webhooks:** `X-Aqar-Timestamp` + `X-Aqar-Signature` = HMAC-SHA256 over `{ts}.{body}`; 5-minute skew; **no secret → reject all**.

---

## 11. Billing, plans, and quotas

**Plans:** see [plans.md](plans.md) (`Aqar Subscription Plan.plan_code`).

**Enforcement (`utils/quotas.py`):** active listings, portal connectors, seats, AI credits, campaign credits.

| Action | Quota touch |
|--------|-------------|
| `approve_and_queue` | Listing + portal reservations |
| `invite_member` | Seats |
| `prepare_connector` | Plan-allowed connector types |
| `generate_listing_copy` | AI credits |
| `apply_plan_change` | Blocked if usage exceeds downgraded limits |

**Billing today:** Trial on signup; owner can `apply_plan_change` (manual gateway); Stripe webhook stub for future checkout.

---

## 12. Platform admin and moderation

**Roles:** `System Manager`, `Aqar Platform Admin`

| Function | API / Desk |
|----------|------------|
| Org directory / suspend | `admin.list_organizations`, `set_organization_status` |
| Plan terms | `admin.configure_plan` |
| Business verification | `admin.decide_verification`: `/workspace/admin`, or **Approve / Ask for more / Reject** on the *Aqar Verification* record in the desk |
| Listing moderation | `admin.review_property` + `Aqar Verification` on properties |
| Maintenance | `admin.set_operations` → blocks mutations |
| Audit | `Aqar Audit Event`, `admin.audit_log` |

MaxPro `/workspace/admin/*` mirrors these for platform admins.

---

## 13. Public site and guest access

| Surface | API |
|---------|-----|
| Property showcase | `public.list_properties`, `public.get_property` |
| Agency branding | `public.get_branding` |
| Partner feeds | `feeds.feed?token=…` (not UI) |
| Register / sign-in | Guest signup + Frappe login |

Suspended orgs excluded from public listings.

---

## 14. Configuration and operations

### Site config (`site_config.json`)

| Key | Purpose |
|-----|---------|
| `aqarpro_webhook_secret` | Lead webhooks + Next enquiry relay |
| `aqarpro_launch_country` | e.g. `QA` — signup country lock |
| `stripe_webhook_secret` | Stripe |
| `aqarpro_seed_demo` / `aqarpro_demo_password` | Auto-seed on migrate |

### Aqar Platform Settings (single DocType)

`public_site_url`, `feed_rate_limit_per_hour`, AI provider, `maintenance_mode`, `review_note_required`.

### Bench

```bash
bench --site <site> migrate
bench --site <site> run-tests --app aqarpro
bench --site <site> execute aqarpro.demo.seed --kwargs "{'password': '<10+ chars>'}"
```

Ensure **redis** running for migrate/workers.

---

## 15. Demo data and testing

### Seed demo orgs

| Method | When |
|--------|------|
| Desk → Platform Settings → Load demo data | Production-friendly |
| `aqarpro_seed_demo` on migrate | Deploy hook |
| `aqarpro.demo.seed` | CLI |

Demo users (after seed): `sara@`, `omar@`, `aisha@`, `karim@` (agency), `yousef@` (broker org), `mariam@` (landlord).

### QA scripts

**S1 advertiser (manual):** §2.3 wizard → checklist → verification approve → property → portal publish → WA STOP/YES test.

**Automated:** `bench --site <site> run-tests --app aqarpro` (property, quotas, webhooks, connectors, signup, checklist, WhatsApp inbound).

---

## 16. Implementation status summary

| Area | Status |
|------|--------|
| S1 advertiser onboarding wizard + Setup hub (Phase 0 UX) | **Done** — `/workspace/setup`, inline preflight, What’s next |
| Consent + launch country + org types (incl. dev/PM) | **Done** |
| Verification upload + admin decide + portal gate | **Done** |
| Properties, revisions, media, AI copy | **Done** (AI template/LLM per settings) |
| Publishing, jobs, feeds, syndication log | **Done** (partner acceptance = acknowledge flow) |
| Connector catalog + desk hub | **Done** |
| CRM, routing, consent, signed webhooks | **Done** |
| WhatsApp S1 menu + STOP + consent session | **Done** |
| Campaigns workspace + server commands | **Done** (simulation/approval rules) |
| Billing entitlements + manual plan change | **Done**; hosted checkout **not** |
| Seeker registration, OTP, social login | **Not done** |
| Email verification link on signup | **Done** |
| 2FA, magic-link sign-in (all users) | **Not done** |
| Portal jobs while unverified | **Done** — `pending_verification`, activates on org verify |
| Ready to publish + permit expiry + safe edits | **Done** |
| Lead first-response due | **Done** — routing `first_response_minutes` |
| Connector provision-all + test API | **Done** |
| Full WA AI assistant, REG-06 | **Not done** |
| REG-12 join requests, REG-22 export/delete | **Not done** |
| Full notification matrix (SMS/email all events) | **Partial** |
| Document expiry / billing restricted state | **Partial** |

---

## 17. Related files in the repo

| Path | Content |
|------|---------|
| `apps/aqarpro/aqarpro/api/*.py` | Whitelisted APIs |
| `apps/aqarpro/aqarpro/hooks.py` | Permissions, doc events, app screen |
| `apps/aqarpro/aqarpro/connectors/registry.py` | Connector playbooks |
| `maxpro/apps/web/src/components/auth/onboarding-wizard.tsx` | Register UI |
| `maxpro/apps/web/src/components/auth/frappe-setup-page.tsx` | Grouped Setup hub |
| `maxpro/apps/web/src/lib/listing-preflight.ts` | Editor preflight hook |
| `maxpro/apps/web/src/lib/frappe-repository.ts` | API client |
| `maxpro/docs/11-gemini-requirements.md` | GEM traceability |
| `maxpro/docs/41-whatsapp-ai-assistant.md` | Future WA AI design |

---

*This guide supersedes scattered onboarding notes for product/QA purposes. For API-only detail, module contracts also live in `api-client.md` (kept in sync with §6). PDF scenario prose and open decisions remain authoritative in AQP-UJ-001 §6 and §9.*