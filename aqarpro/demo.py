"""Demo workspace data for AqarPro.

Three ways to create it:

    bench --site aqarpro.local execute aqarpro.demo.seed          # local / any bench
    Desk → Aqar Platform Settings → "Load demo data"              # production, no shell needed
    site_config: "aqarpro_seed_demo": 1, "aqarpro_demo_password": "…" → next `migrate` (deploy)

Production safety: outside developer mode a password must be supplied (button or site config);
the shared default password and the demo platform-admin account are developer-mode only.

Everything is created through the same API functions the AqarPro frontend calls (run as the
demo users), so revisions, quotas, preflight, publishing jobs, feeds, routing and the audit
trail are all real. The data is fictional and clearly labelled; the photos are the stock
fixtures from `maxpro/apps/web/public/demo-media` (see its README).

Running `seed` again is a no-op once the demo organizations exist.
"""

import io
import os
import secrets
import uuid

import frappe
from frappe.utils import add_days, add_to_date, now_datetime, today

DEMO_PASSWORD = "MaxPro-Demo-2026!"
DOMAIN = "demo.maxpro.qa"
PHOTOS = (("living.jpg", "Living room", "Living room"), ("bedroom.jpg", "Bedroom", "Master bedroom"), ("exterior.jpg", "Exterior", "Building exterior"))

ORGS = [
	{
		"name": "Pearl Coast Realty",
		"name_ar": "بيرل كوست العقارية",
		"type": "agency",
		"plan": "agency",
		"members": [
			("owner", "sara", "Sara Al-Kuwari"),
			("manager", "omar", "Omar Haddad"),
			("agent", "aisha", "Aisha Rahman"),
			("agent", "karim", "Karim Nasser"),
		],
		"connectors": ["property-finder", "qatar-living", "meta-catalog", "bayut-dubizzle", "google-ads"],
	},
	{
		"name": "Lusail Homes Brokerage",
		"name_ar": "لوسيل هومز للوساطة",
		"type": "broker",
		"plan": "freelancer-premium",
		"members": [("broker", "yousef", "Yousef Al-Marri")],
		"connectors": ["property-finder", "qatar-living"],
	},
	{
		"name": "Mariam Al-Sulaiti Properties",
		"name_ar": "عقارات مريم السليطي",
		"type": "landlord",
		"plan": "freelancer-premium",
		"members": [("landlord", "mariam", "Mariam Al-Sulaiti")],
		"connectors": ["qatar-living"],
	},
]


def _facts(title_en, title_ar, *, purpose, price, area, beds, baths, district, lat, lng, ptype="Apartment", furnishing="Furnished",
	city="Doha", deposit=None, cheques=4, amenities=(), desc_en="", desc_ar="", permit=None):
	return {
		"titleEn": title_en,
		"titleAr": title_ar,
		"descriptionEn": desc_en or f"{title_en}. {beds} bedrooms, {baths} bathrooms, {area} sqm in {district}, {city}.",
		"descriptionAr": desc_ar or f"{title_ar}. {beds} غرف نوم، {baths} حمامات، {area} متر مربع في {district}، {city}.",
		"propertyType": ptype,
		"purpose": purpose,
		"priceQar": price,
		"depositQar": deposit if deposit is not None else (price if purpose == "rent" else 0),
		"cheques": cheques if purpose == "rent" else 1,
		"areaSqm": area,
		"beds": beds,
		"baths": baths,
		"city": city,
		"district": district,
		"latitude": lat,
		"longitude": lng,
		"permit": permit or f"DEMO-{uuid.uuid4().hex[:6].upper()}",
		"ownerApproved": True,
		"amenities": list(amenities),
		"rentalFrequency": "month",
		"furnishing": furnishing,
	}


PROPERTIES = {
	"Pearl Coast Realty": [
		dict(facts=_facts("Sea-view 2BR apartment, Porto Arabia", "شقة غرفتين بإطلالة بحرية، بورتو أرابيا", purpose="rent", price=11000, area=110, beds=2, baths=2,
			district="The Pearl", lat="25.3712", lng="51.5503", amenities=("Sea view", "Balcony", "Covered parking", "Gym", "Pool")),
			publish=["property-finder", "qatar-living", "meta-catalog"], stage="published", ai=True),
		dict(facts=_facts("3BR apartment with skyline view, West Bay", "شقة ثلاث غرف بإطلالة على الأبراج، الخليج الغربي", purpose="sale", price=2450000, area=185, beds=3, baths=3,
			district="West Bay", lat="25.3240", lng="51.5310", furnishing="Semi-furnished", amenities=("Concierge", "Pool", "Gym", "Covered parking")),
			publish=["property-finder", "bayut-dubizzle"], stage="published"),
		dict(facts=_facts("Modern 1BR marina apartment, Lusail", "شقة غرفة واحدة حديثة في المارينا، لوسيل", purpose="rent", price=7500, area=78, beds=1, baths=1,
			district="Lusail Marina", city="Lusail", lat="25.4214", lng="51.4905", amenities=("Marina view", "Gym", "Pool")),
			publish=["qatar-living"], stage="published"),
		dict(facts=_facts("Grade-A office floor, Msheireb Downtown", "مكتب درجة أولى، مشيرب قلب الدوحة", purpose="rent", price=15000, area=140, beds=0, baths=2, ptype="Office",
			district="Msheireb", lat="25.2867", lng="51.5262", furnishing="Unfurnished", amenities=("Metro access", "Reception", "Parking")),
			publish=[], stage="reviewed"),
		dict(facts=_facts("5BR family villa with garden, Al Waab", "فيلا عائلية خمس غرف مع حديقة، الوعب", purpose="rent", price=22000, area=420, beds=5, baths=6, ptype="Villa",
			district="Al Waab", lat="25.2645", lng="51.4697", furnishing="Unfurnished", amenities=("Private garden", "Maid room", "Shared pool")),
			publish=[], stage="media"),
		dict(facts={"titleEn": "2BR apartment near Al Sadd Street", "titleAr": "", "purpose": "sale", "priceQar": 1350000, "propertyType": "Apartment",
			"city": "Doha", "district": "Al Sadd", "beds": 2, "baths": 2, "areaSqm": 120}, publish=[], stage="draft"),
	],
	"Lusail Homes Brokerage": [
		dict(facts=_facts("Brand-new 3BR townhouse, Fox Hills", "تاون هاوس جديد ثلاث غرف، فوكس هيلز", purpose="rent", price=13500, area=230, beds=3, baths=4, ptype="Townhouse",
			district="Fox Hills", city="Lusail", lat="25.4321", lng="51.4870", furnishing="Unfurnished", amenities=("Rooftop terrace", "Covered parking")),
			publish=["property-finder", "qatar-living"], stage="published", ai=True),
		dict(facts=_facts("Studio with canal view, Qetaifan Island", "استوديو بإطلالة على القناة، جزيرة القطيفان", purpose="sale", price=780000, area=52, beds=0, baths=1, ptype="Apartment",
			district="Qetaifan Island North", city="Lusail", lat="25.4602", lng="51.5168", amenities=("Beach access", "Pool")),
			publish=[], stage="reviewed"),
	],
	"Mariam Al-Sulaiti Properties": [
		dict(facts=_facts("Family 4BR villa in compound, Al Gharrafa", "فيلا عائلية أربع غرف في مجمع، الغرافة", purpose="rent", price=16000, area=350, beds=4, baths=5, ptype="Villa",
			district="Al Gharrafa", city="Al Rayyan", lat="25.3420", lng="51.4380", furnishing="Unfurnished", amenities=("Compound pool", "Kids play area", "Security")),
			publish=["qatar-living"], stage="published"),
	],
}

LEADS = [
	# (org, property index, source, name, phone, message, consent, days ago)
	("Pearl Coast Realty", 0, "Property Finder", "Fatima Al-Thani", "+97455510001", "Is the apartment still available from next month? We are a family of three.", True, 6),
	("Pearl Coast Realty", 0, "Meta Ads", "James Whitfield", "+97455510002", "Interested — can I see it this weekend?", True, 5),
	("Pearl Coast Realty", 0, "Qatar Living", "Priya Menon", "+97455510003", "Does the rent include chiller and internet?", True, 4),
	("Pearl Coast Realty", 1, "Property Finder", "Khalid Al-Mansoori", "+97455510004", "Please share the service charges and handover date.", True, 3),
	("Pearl Coast Realty", 1, "Direct Website", "Elena Petrova", "+97455510005", "Is the price negotiable for a cash buyer?", False, 2),
	("Pearl Coast Realty", 2, "Qatar Living", "Mohammed Saleh", "+97455510006", "Can I pay with 12 cheques?", True, 1),
	("Pearl Coast Realty", 2, "WhatsApp", "Noura Al-Hajri", "+97455510007", "مرحبا، هل الشقة متاحة؟", True, 0),
	("Lusail Homes Brokerage", 0, "Property Finder", "Daniel Okafor", "+97455510008", "We'd like a viewing on Saturday morning.", True, 2),
	("Lusail Homes Brokerage", 0, "Qatar Living", "Hessa Al-Kubaisi", "+97455510009", "Pets allowed?", True, 1),
	("Mariam Al-Sulaiti Properties", 0, "Qatar Living", "Ravi Kumar", "+97455510010", "Is the villa available for a 2-year lease?", True, 3),
]


def _user(local: str, full_name: str) -> str:
	email = f"{local}@{DOMAIN}"
	if not frappe.db.exists("User", email):
		from aqarpro.api.organizations import _create_user

		_create_user(email, full_name, frappe.flags.aqar_demo_password or DEMO_PASSWORD)
	return email


def _as(user: str):
	from aqarpro.utils.tenant import clear_membership_cache

	frappe.set_user(user)
	clear_membership_cache()


def _floor_plan_png(title: str) -> bytes:
	from PIL import Image, ImageDraw

	img = Image.new("RGB", (900, 600), "white")
	d = ImageDraw.Draw(img)
	d.rectangle([40, 40, 860, 560], outline="black", width=6)
	d.line([450, 40, 450, 380], fill="black", width=4)
	d.line([40, 380, 860, 380], fill="black", width=4)
	d.line([650, 380, 650, 560], fill="black", width=4)
	for xy, label in (((180, 200), "LIVING"), ((600, 200), "BEDROOM"), ((280, 460), "KITCHEN"), ((720, 460), "BATH")):
		d.text(xy, label, fill="black")
	d.text((50, 570), f"Illustrative demo floor plan - {title[:60]}", fill="gray")
	buf = io.BytesIO()
	img.save(buf, "PNG")
	return buf.getvalue()


def _upload(prop: str, file_name: str, content: bytes) -> str:
	f = frappe.get_doc({"doctype": "File", "file_name": file_name, "attached_to_doctype": "Aqar Property", "attached_to_name": prop,
		"is_private": 0, "content": content})
	f.insert(ignore_permissions=True)
	return f.file_url


def _build_property(org: str, spec: dict) -> str:
	from aqarpro.api import property as prop_api
	from aqarpro.api.publishing import approve_and_queue

	r = prop_api.create(organization=org, client_id=f"AQ-{10**8 + secrets.randbelow(9 * 10**8)}")
	name, rev = r["id"], r["property"]["revision"]
	r = prop_api.revise(name=name, expected_revision=rev, changes={"facts": spec["facts"]}, action="Facts entered")
	rev = r["property"]["revision"]
	if spec["stage"] == "draft":
		return name

	folder = frappe.get_app_path("aqarpro", "public", "demo")
	for file_name, room, label in PHOTOS:
		with open(os.path.join(folder, file_name), "rb") as fh:
			url = _upload(name, f"{name.lower()}-{file_name}", fh.read())
		rev = prop_api.attach_media(name=name, expected_revision=rev, file_url=url, room=room, kind="image", label=label)["property"]["revision"]
	url = _upload(name, f"{name.lower()}-floor-plan.png", _floor_plan_png(spec["facts"]["titleEn"]))
	rev = prop_api.attach_media(name=name, expected_revision=rev, file_url=url, room="Floor plan", kind="floor-plan", label="Floor plan")["property"]["revision"]

	if spec.get("ai"):
		from aqarpro.ai.gateway import resolve_provider
		from aqarpro.api.ai import generate_listing_copy

		# Only the offline template provider: never spend a real model key on demo data.
		if resolve_provider(org).kind == "template":
			generate_listing_copy(property_name=name, expected_revision=rev)
	if spec["stage"] == "media":
		return name

	rev = prop_api.revise(name=name, expected_revision=rev, changes={"studioStage": 5}, action="Approved", approved=True)["property"]["revision"]
	if spec["publish"]:
		approve_and_queue(name=name, expected_revision=rev, destinations=spec["publish"], approved=True)
	return name


def _campaign_input(prop: str, channel: str, facts: dict) -> dict:
	media = [m.media_id for m in frappe.get_doc("Aqar Property", prop).media if m.kind == "image"]
	start = add_days(today(), 2)
	return {
		"propertyId": prop,
		"objective": "enquiries",
		"channel": channel,
		"headlineEn": facts["titleEn"],
		"headlineAr": facts["titleAr"],
		"copyEn": f"{facts['beds']} bedrooms, {facts['baths']} bathrooms, {facts['areaSqm']} sqm. QAR {facts['priceQar']} per month.",
		"copyAr": f"{facts['beds']} غرف نوم، {facts['baths']} حمامات، {facts['areaSqm']} متر مربع. {facts['priceQar']} ريال شهرياً.",
		"startDate": str(start),
		"endDate": str(add_days(start, 30)),
		"mediaBudget": 3000,
		"serviceFee": 450,
		"targeting": "broad-housing",
		"conversionGoal": "enquiry",
		"adminRequired": True,
		"assetIds": media[:3],
		"checklist": {"housing": True, "factual": True, "rights": True, "providerLimitations": True},
	}


def _campaigns(org: str, owner: str, manager: str, props: list[str]):
	from aqarpro.api.campaigns import command

	facts = PROPERTIES[org][0]["facts"]
	_as(manager)
	c = command(organization=org, command={"type": "create", "input": _campaign_input(props[0], "meta-catalog", facts)})
	cid = c["id"]
	for action, role, actor in (("submit-policy", "editor", manager), ("review-policy", "policy-reviewer", manager),
		("request-advertiser", "editor", manager), ("approve-advertiser", "advertiser", owner)):
		_as(actor)
		rev = frappe.db.get_value("Aqar Campaign", cid, "revision")
		command(organization=org, command={"type": "transition", "id": cid, "revision": rev, "action": action, "role": role})
	_as(manager)
	command(organization=org, command={"type": "create", "input": _campaign_input(props[0], "google-ads", facts)})


def _crm(org: str, props: list[str], manager: str, owner: str):
	from aqarpro.api.crm import command, intake_lead
	from aqarpro.serializers import member_aliases

	created = []
	for i, (lead_org, idx, source, name, phone, message, consent, days) in enumerate(LEADS):
		if lead_org != org:
			continue
		_as(manager)
		lead = intake_lead(org, source=source, external_event_id=f"demo-{org[:12]}-{i}", name=name,
			email=f"{name.split()[0].lower()}.{i}@example.com", phone=phone, property_name=props[idx], reply_allowed=consent,
			message=message, source_at=add_to_date(now_datetime(), days=-days, hours=-3))
		created.append(lead)

	aliases = member_aliases(org)
	agents = [a for u, a in aliases.items() if frappe.db.get_value("Aqar Membership", {"organization": org, "user": u}, "role") in ("agent", "broker", "landlord")]
	agent = agents[0] if agents else list(aliases.values())[0]
	run = lambda cmd: command(organization=org, command=cmd)  # noqa: E731
	if len(created) >= 1:
		run({"type": "qualify", "leadId": created[0], "qualification": "Qualified", "priority": "High", "text": "Family relocating in January; budget confirmed."})
		run({"type": "reply", "leadId": created[0], "text": "Thank you — the apartment is available from 1 January. Would Saturday 11:00 suit you for a viewing?"})
		run({"type": "view", "leadId": created[0], "agent": agent, "date": str(add_days(today(), 2)), "time": "11:00"})
	if len(created) >= 2:
		run({"type": "note", "leadId": created[1], "text": "Asked for weekend viewing; prefers WhatsApp."})
		run({"type": "stage", "leadId": created[1], "stage": "Contacted"})
	if len(created) >= 4:
		run({"type": "qualify", "leadId": created[3], "qualification": "Qualified", "priority": "Normal", "text": "Cash buyer, wants handover in Q1."})
		run({"type": "view", "leadId": created[3], "agent": agent, "date": str(add_days(today(), 3)), "time": "16:30"})
	if len(created) >= 5:
		run({"type": "qualify", "leadId": created[4], "qualification": "Not qualified", "priority": "Normal", "text": "Looking for 40% below asking price."})
	_as(owner)  # channel spend is a billing permission
	for source, qar, days in (("Property Finder", 1200, 20), ("Meta Lead Ads", 850, 12), ("Qatar Living", 400, 9)):
		run({"type": "spend", "source": source, "qar": qar, "date": str(add_days(today(), -days))})


def _publishing_activity(org: str):
	"""Simulate partners pulling the feeds; one Property Finder listing is confirmed live."""
	from aqarpro.api.publishing import acknowledge, mark_fetched

	jobs = frappe.get_all("Aqar Publishing Job", filters={"organization": org, "status": "queued"}, fields=["name", "destination"], order_by="creation asc")
	fetched = [j.name for j in jobs if j.destination != "bayut-dubizzle"]
	if fetched:
		mark_fetched(fetched)
	pf = next((j for j in jobs if j.destination == "property-finder"), None)
	if pf:
		acknowledge(job_id=pf.name, accepted=True, external_reference=f"PF-{uuid.uuid4().hex[:8].upper()}", note="Live on Property Finder (demo)")


def _platform_admin() -> str:
	email = _user("admin", "AqarPro Operations")
	user = frappe.get_doc("User", email)
	if "Aqar Platform Admin" not in [r.role for r in user.roles]:
		user.add_roles("Aqar Platform Admin")
	return email


def _password(password: str | None) -> str:
	password = (password or frappe.conf.get("aqarpro_demo_password") or "").strip()
	if not password and frappe.conf.get("developer_mode"):
		password = DEMO_PASSWORD
	if len(password) < 10:
		frappe.throw("Choose a demo password of at least 10 characters (or set aqarpro_demo_password in site config).")
	return password


def demo_present() -> bool:
	return bool(frappe.db.exists("CRM Organization", ORGS[0]["name"]))


def seed(password: str | None = None, notify_user: str | None = None):
	"""Create the demo organizations. Returns a summary; a no-op when they already exist."""
	from aqarpro.api.billing import apply_plan_change
	from aqarpro.api.connectors import prepare_connector, save_connector_settings
	from aqarpro.api.organizations import create_organization_records
	from aqarpro.utils.quotas import FIRST_PLAN, plan_audience
	from aqarpro.utils.command import _maintenance_on

	if demo_present():
		print("Demo data already present.")
		_print_logins()
		return _finish(notify_user, "Demo data is already present.")
	if _maintenance_on():
		frappe.throw("Turn off maintenance mode in Aqar Platform Settings before loading demo data.")
	if not frappe.db.exists("Aqar Subscription Plan", {"plan_code": "agency"}):
		from aqarpro.install import seed_subscription_plans

		seed_subscription_plans()

	frappe.flags.aqar_demo_password = _password(password)
	original = frappe.session.user
	frappe.flags.mute_emails = True
	admin = None
	try:
		if frappe.conf.get("developer_mode"):
			admin = _platform_admin()
		for spec in ORGS:
			(owner_role, owner_local, owner_name), *others = spec["members"]
			owner = _user(owner_local, owner_name)
			org = create_organization_records(user=owner, email=owner, full_name=owner_name, name=spec["name"], name_ar=spec["name_ar"],
				organization_type=spec["type"], country="QA")
			frappe.db.set_value("CRM Organization", org, {"custom_org_status": "active", "custom_verification_status": "verified"})
			for role, local, full_name in others:
				user = _user(local, full_name)
				frappe.get_doc({"doctype": "Aqar Membership", "organization": org, "user": user, "email": user, "full_name": full_name,
					"role": role, "status": "Active", "available": 1 if role == "agent" else 0, "accepted_at": now_datetime()}).insert(ignore_permissions=True)
			_as(owner)
			if spec["plan"] != FIRST_PLAN[plan_audience(spec["type"])]:
				apply_plan_change(organization=org, plan=spec["plan"])
			for connector in spec["connectors"]:
				if connector in ("bayut-dubizzle",):
					save_connector_settings(organization=org, connector_id=connector, account_identifier="DEMO-BAYUT", agreement_acknowledged=True)
				prepare_connector(organization=org, connector_id=connector, prepared=True, acknowledged=True)

			props = [_build_property(org, p) for p in PROPERTIES[spec["name"]]]
			_publishing_activity(org)
			manager = next((f"{local}@{DOMAIN}" for role, local, _n in others if role == "manager"), owner)
			_crm(org, props, manager, owner)
			if spec["type"] == "agency":
				_campaigns(org, owner, manager, props)
				_as(owner)
				from aqarpro.api.organizations import invite_member

				invite_member(organization=org, email=f"layla@{DOMAIN}", role="agent", full_name="Layla Ahmed")
		frappe.db.commit()
	finally:
		frappe.flags.mute_emails = False
		frappe.flags.aqar_demo_password = None
		frappe.set_user(original)
	print("AqarPro demo data created.")
	_print_logins(admin)
	return _finish(notify_user, "AqarPro demo data created. Sign in as sara@demo.maxpro.qa with the demo password.")


def _finish(notify_user: str | None, message: str) -> dict:
	if notify_user:
		frappe.publish_realtime("msgprint", {"message": message, "title": "Demo data", "indicator": "green"}, user=notify_user)
	return {"message": message, "users": [f"{local}@{DOMAIN}" for spec in ORGS for _r, local, _n in spec["members"]]}


@frappe.whitelist(methods=["POST"])
def load_demo_data(password: str):
	"""Desk button (Aqar Platform Settings). System Manager only; runs as a background job."""
	frappe.only_for("System Manager")
	if demo_present():
		return {"status": "present", "message": "Demo data is already present."}
	if len((password or "").strip()) < 10:
		frappe.throw("Choose a demo password of at least 10 characters.")
	frappe.enqueue("aqarpro.demo.seed_job", queue="long", timeout=1800, password=password.strip(), notify_user=frappe.session.user,
		job_id="aqarpro-demo-seed", deduplicate=True)
	return {"status": "queued", "message": "Creating demo data in the background. You will get a message when it is ready (about a minute)."}


def seed_job(password: str, notify_user: str):
	try:
		seed(password=password, notify_user=notify_user)
	except Exception:
		frappe.db.rollback()
		frappe.log_error("AqarPro demo data failed")
		frappe.publish_realtime("msgprint", {"message": "Demo data could not be created. See Error Log (AqarPro demo data failed).", "title": "Demo data", "indicator": "red"}, user=notify_user)
		frappe.db.commit()


def seed_on_migrate():
	"""Opt-in: site_config `aqarpro_seed_demo: 1` (+ `aqarpro_demo_password`) seeds on deploy/migrate.
	Never breaks the migration: failures are logged."""
	if not frappe.conf.get("aqarpro_seed_demo") or demo_present():
		return
	try:
		seed()
	except Exception:
		frappe.db.rollback()
		frappe.log_error("AqarPro demo data failed (migrate)")
		frappe.db.commit()


def _print_logins(admin: str | None = None):
	print("Demo users (password: the one you chose; MaxPro-Demo-2026! on developer sites by default):")
	for spec in ORGS:
		for role, local, full_name in spec["members"]:
			print(f"  {spec['name']:<30} {role:<9} {local}@{DOMAIN}  ({full_name})")
	if admin:
		print(f"  {'(platform admin)':<30} {'admin':<9} {admin}")
