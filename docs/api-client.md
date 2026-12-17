# AqarPro web app → API guide

**Single doc (flows + APIs + ops):** **[AQARPRO-PLATFORM-GUIDE.md](AQARPRO-PLATFORM-GUIDE.md)** — §6 is the same API catalogue in context.

Frappe 16 app `aqarpro`, consumed by the AqarPro Next.js frontend (`maxpro/apps/web`) when
`NEXT_PUBLIC_MAXPRO_DATA_MODE=frappe`.

## Transport and session

- The browser calls **same-origin** `/frappe/api/method/<method>`. `next.config.ts` rewrites this to `FRAPPE_URL`. No CORS and no cross-site cookies are involved.
- Sign in with `POST /api/method/login` (`usr`, `pwd`). This sets an HTTP-only `sid` cookie.
- Load the session with `GET aqarpro.api.session.get_session`. It returns the user, active memberships and `csrfToken`.
- Every `POST` needs the `X-Frappe-CSRF-Token` header.
- Mutations accept an optional `Idempotency-Key` header:
  - same key and same body: the stored result is replayed;
  - same key with a different body: `409`.
- Errors use Frappe's envelope. The frontend maps `exc_type` to a code:

  | `exc_type` | Code | HTTP |
  |---|---|---|
  | `AqarForbiddenError` | forbidden | 403 |
  | `AqarConflictError` | conflict | 409 |
  | `AqarCapacityError` | capacity | 402 |
  | `AqarValidationError` | validation | 422 |
  | `AqarUnavailableError` | unavailable | 503 |
  | `RateLimitExceededError` | rate-limited | 429 |

## Authorization model

- **Tenant:** `CRM Organization`.
- **Membership:** `Aqar Membership` (organization, user, role, status). Only Active memberships grant access.
- **Roles and permissions:** roles are owner, manager, agent, landlord and broker. The permission matrix is in `aqarpro/utils/rbac.py` and mirrors `organization-engine.ts`.
- **Platform admins:** `System Manager` or `Aqar Platform Admin`.
- **Mutations:** every one goes through `@org_command(permission)` in `aqarpro/utils/command.py`. It runs these checks in order:
  1. session actor
  2. membership
  3. role
  4. suspension and maintenance mode
  5. idempotency
  6. handler
  7. append-only `Aqar Audit Event`

  Denials are audited too.
- **Desk isolation:** `permission_query_conditions` and `has_permission` hooks scope every AqarPro DocType and AqarPro-created CRM Leads to the user's organizations.

## Endpoints (`aqarpro.api.*`)

### Session, organizations and team

| Method | Notes |
|---|---|
| `session.get_session` (GET, guest) | user, memberships, default org snapshot, checklist summary, csrfToken |
| `session.logout`, `session.select_organization(organization)` | |
| `auth.options` (GET, guest) | which ways in are available: mobile, Google/Apple, WhatsApp number, test code |
| `auth.start(identifier)` | guest; sends a code to a mobile or email |
| `auth.verify(identifier, code)`, `auth.password_login(identifier, password)`, `auth.second_step(ticket, code)`, `auth.resume(ticket)` | guest; return `status`: `signed-in`, `second-step`, `enrol-second-step` or `new` (with a 30-minute `ticket`) |
| `auth.complete(ticket, full_name, account_type, organization_name?, consents, locale, source_page)` | guest; creates the person, and the organisation for advertisers; needs terms + privacy |
| `auth.become_advertiser(account_type, organization_name?)` | signed in |
| `account.get_account / update_account / set_choice / add_contact / confirm_contact / set_password / sign_out_other_devices` | signed in |
| `account.begin_two_factor / confirm_two_factor / turn_off_two_factor`, `account.list_saved / save_item / remove_item` | signed in |
| `onboarding.get_launch_config` (GET, guest) | `launchCountry`, `policyVersion` |
| `onboarding.get_checklist(organization)` | B11 steps, capabilities |
| `onboarding.accept_terms(organization, source_page)` | member only, for themselves; records terms and privacy once, returns the checklist |
| `onboarding.dismiss_checklist()` | sets `User.custom_onboarding_dismissed_at` |
| `organizations.create_organization(name, organization_type, country)` | signed-in user becomes owner |
| `organizations.update_profile / update_branding / update_settings / submit_verification` | `profile` permission, `revision` checked. `update_settings` also takes `publicWhatsapp`: shown on public listings, kept when the key is missing, removed by `""` |
| `organizations.invite_member(organization, email, role)` | `team`; role is `owner`, `manager` or `agent`; reserves a seat, emails a token link, returns `inviteUrl` |
| `organizations.get_invite(token)` / `accept_invite(token, full_name, password, consents, locale)` | guest; terms and privacy consent required, password optional; never sets a password on an existing account |
| `organizations.change_member(member_id, revision, role, status, available)` | `team`; last-owner protection |
| `workspace.bootstrap(organization?)` (GET) | one `DemoState`-shaped payload for the frontend store |

### Properties, AI and publishing

| Method | Notes |
|---|---|
| `property.create(organization, client_id?)` | `PRP-<uuid>` client ids are adopted as the document name |
| `property.revise(name, expected_revision, changes, action, approved)` | stale revision returns 409; a revision invalidates moderation and campaign approvals |
| `property.attach_media(name, expected_revision, file_url, room, kind, label)` | after `upload_file`; EXIF/GPS stripped |
| `property.list_properties / get_property` | |
| `ai.generate_listing_copy(property_name, expected_revision, tone)` | 1 credit (refunded on failure); fact-only proposal |
| `assistant.status()` | guest; `{connected}` says whether free questions work |
| `assistant.ask(organization, messages, locale, page, task)` | any member; the last 12 messages, ending with the question. Returns `text`, `cards`, `pages` (links), `proposal` (listing text), `reply` (to a customer), `ai`, `changed`. 60 an hour; each AI answer uses one monthly assistant message. `task` is a suggested question, answered without AI when none is connected |
| `assistant.ask_public(messages, locale, page, task)` | guest; published homes only. 40 an hour per address |
| `publishing.get_preflight(name, destinations)` | |
| `publishing.approve_and_queue(name, expected_revision, destinations, approved)` | requires verified org; one job per destination; listing and portal quotas locked |
| `publishing.retry / cancel / acknowledge(job_id, …)` | `accepted` only via `acknowledge` (partner evidence) |
| `feeds.get_feeds(organization)` / `feeds.rotate_feed_token(organization, destination)` | |
| `feeds.feed?token=…&format=xml\|json\|csv` | **public partner URL**; approved snapshots only; rate-limited and logged |
| `connectors.prepare_connector / save_connector_settings / get_connector_catalog / test_connector_handshake` | |

### CRM

| Method | Notes |
|---|---|
| `crm.command(organization, command)` | `CrmCommand` from `lead-crm.ts`: intake, assign, stage, qualify, note, reply, consent, view, view-status, availability, spend |
| `crm.update_routing / get_crm / get_channel_analytics / get_lead` | |
| `webhooks.property_finder_lead / qatar_living_lead / meta_lead_ads / direct_inquiry` | signed: `X-Aqar-Timestamp` and `X-Aqar-Signature = hex(HMAC-SHA256(secret, f"{ts}.{body}"))`, 5-minute replay window; **fails closed** without `aqarpro_webhook_secret` |

### Campaigns, billing, admin and public

| Method | Notes |
|---|---|
| `campaigns.command(organization?, command)` | `CampaignCommand`; the campaign role is derived from the membership |
| `billing.get_entitlements / preview_plan_change / apply_plan_change` | downgrade blocked by usage |
| `billing.stripe_webhook` | verifies `Stripe-Signature` with `stripe_webhook_secret` |
| `admin.*` | platform admin only: organizations, status, plans, moderation, verification, operations, audit |
| `public.list_properties / get_property / get_branding` | guest-safe projections of approved snapshots. `advertiser.verified` and `advertiser.whatsapp` are read now, not from the snapshot |
| `public.report_property(name, reason, details)` (POST, guest, 20 an hour) | a to-do for each `Aqar Platform Admin`; while it is open, the same reason adds its text to it; reasons `details`, `unavailable`, `photos`, `fraud`, `other` |

## Site configuration

| Key | Purpose |
|---|---|
| `aqarpro_webhook_secret` | inbound lead webhooks and the Next `/api/enquiry` relay (`AQARPRO_WEBHOOK_SECRET`) |
| `aqarpro_public_ai_daily_limit` | AI answers a day for all visitors together; default 500 |
| `aqarpro_launch_country` | e.g. `QA` — restricts public signup country |
| `stripe_webhook_secret` | Stripe webhooks |

**Aqar Platform Settings** (single DocType):

| Setting | Purpose |
|---|---|
| `public_site_url` | frontend URL used in invitations and feed landing pages |
| `feed_rate_limit_per_hour` | per-token feed fetch limit |
| AI provider | `template` (default, no model) or OpenAI-compatible base URL, model and key |
| `maintenance_mode` | pauses mutations |
| `review_note_required` | requires a note on moderation decisions |

Per-organization AI keys can instead be stored on an **OpenAI / LLM** Connector Config.

## Demo data

The demo dataset is three fictional Doha organizations (Agency, Pro and Starter plans), each with members, properties, photos, publishing jobs, feed fetches, leads, viewings, channel spend and campaigns. All of it is created through the API functions above. A deploy does not create it; use one of these:

| Where | How |
|---|---|
| Production, without shell access | Desk → **Aqar Platform Settings** → **Load demo data** (System Manager). Enter a password for the demo users. The data is created in a background job, so a worker must be running. |
| Production, on deploy | Add `"aqarpro_seed_demo": 1` and `"aqarpro_demo_password": "<10+ chars>"` to site config. The next `migrate` seeds the data; if seeding fails, the error goes to Error Log and the migrate still completes. |
| Any bench | `bench --site <site> execute aqarpro.demo.seed --kwargs "{'password': '<10+ chars>'}"` |

**Production rules:**
- Outside developer mode, a password is required.
- The developer default password `MaxPro-Demo-2026!` and the `admin@demo.maxpro.qa` platform-admin account are created only on developer-mode sites.
- Maintenance mode must be off.
- The AI step runs only with the offline template provider, so it never spends a real model key.

Users:

| Account | Role |
|---|---|
| `sara@demo.maxpro.qa` | Pearl Coast Realty owner |
| `omar@demo.maxpro.qa` | Pearl Coast Realty manager |
| `aisha@demo.maxpro.qa`, `karim@demo.maxpro.qa` | Pearl Coast Realty agents |
| `yousef@demo.maxpro.qa` | Lusail Homes Brokerage broker |
| `mariam@demo.maxpro.qa` | landlord |

Re-running is a no-op once the demo organizations exist.
