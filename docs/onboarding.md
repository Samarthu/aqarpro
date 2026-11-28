# Tenant onboarding

1. Create a **CRM Organization** record for each landlord, broker, or agency.
2. Assign **Aqar Subscription** linked to the organization (Starter / Pro / Enterprise).
3. For each desk user, add **User Permission** allowing their **CRM Organization** only.
4. Optionally set **User.custom_default_crm_organization** for API default context.
5. Create **Assignment Rule** on **CRM Lead** with condition matching `custom_organization`.
6. Open **Connector Hub** workspace (Apps → AqarPro → Open in Desk).

## Connector Hub (Desk)

1. Confirm the organization has an **Aqar Subscription** (plan controls allowed connectors).
2. Use **Aqar Connector Config** list or API `provision_connector` to add a connector type included on the plan.
3. Fill credentials per the on-form **Setup Guide** (varies by type: feed token, Pixel ID, WA Account, etc.).
4. Run **Test Handshake** on the form; when healthy, enable **Is Active**.
5. Publish a property; review **Aqar Syndication Log** for feed/API sync rows.
6. Copy guest **feed URLs** from the connector form (Property Finder / Meta / JSON) using the org `custom_feed_token` on CRM Organization.