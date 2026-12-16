# Tenant onboarding

**Full platform documentation (onboarding + listings + CRM + connectors + APIs):** **[AQARPRO-PLATFORM-GUIDE.md](AQARPRO-PLATFORM-GUIDE.md)**

## Quick Desk checklist

1. Create **CRM Organization** (or user completes MaxPro `/register` wizard).
2. Assign **Aqar Subscription** (owners: Starter; agencies: an Agency plan, see [plans.md](plans.md)).
3. **User Permission** per desk user for their org only.
4. Set **User.custom_default_crm_organization** for API default.
5. **Assignment Rule** on **CRM Lead** matching `custom_organization`.
6. Apps → **AqarPro** → **Connector Hub** → provision connectors on plan.

See the platform guide §5 and §9 for Connector Hub detail.