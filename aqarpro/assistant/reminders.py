"""One nudge when a member goes quiet halfway through signup or a listing.

Hourly. Only inside WhatsApp's 24-hour customer-service window (last message 2-22 hours ago), so a
free-form message is allowed and no Meta template is needed. One reminder per onboarding step or
draft (`reminder_key`); a member who paused the assistant ("stop") gets none. Off until a platform admin
ticks Aqar Platform Settings > Send continue reminders.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, now_datetime
from frappe.utils.background_jobs import get_queues_timeout

from aqarpro.assistant import inbound, onboarding, reply
from aqarpro.utils import errors

QUIET_HOURS = 2
WINDOW_HOURS = 22
ONBOARDING_STEPS = ("org_name", "org_type", "email", "code", "decide")
BATCH = 200


def run() -> None:
	settings = frappe.db.get_singles_dict("Aqar Platform Settings", cast=True)
	if not (settings.assistant_enabled and settings.assistant_reminders_enabled):
		return
	frappe.set_user("Administrator")
	now = now_datetime()
	for name in frappe.get_all(
		"Aqar WhatsApp Session",
		filters={
			"paused": 0,
			"state": ("in", (*ONBOARDING_STEPS, "active")),
			"last_seen": ("between", (add_to_date(now, hours=-WINDOW_HOURS), add_to_date(now, hours=-QUIET_HOURS))),
		},
		pluck="name",
		order_by="last_seen asc",
		limit=BATCH,
	):
		try:
			remind(frappe.get_doc("Aqar WhatsApp Session", name))
		except Exception:
			frappe.db.rollback()
			errors.log_failure("WhatsApp assistant: reminder failed", reference_doctype="Aqar WhatsApp Session", reference_name=name)


def remind(session) -> bool:
	"""Send the reminder this session is due, if any; True when one was sent."""
	key = due(session)
	if not key or not inbound._take_lease(session.name):  # a reply being processed right now wins
		return False
	try:
		session.reload()
		if due(session) != key or inbound.pending_messages(session):  # the member wrote: answer that instead
			return False
		session.db_set({"reminder_key": key, "last_reminder_at": now_datetime()}, update_modified=False)
		if key.startswith("onboarding:"):
			onboarding._ask(session, reply.t(session, "reminder_onboarding"))  # repeats the step's question and buttons
		else:
			reply.send_text(session, _property_reminder(session))
		return True
	finally:
		inbound._release(session.name)
		# inbound.process gives up while we hold the lease and relies on the holder to pick up what arrived.
		if inbound.pending_messages(session):
			queue = inbound.QUEUE if inbound.QUEUE in get_queues_timeout() else "long"
			frappe.enqueue("aqarpro.assistant.inbound.process", queue=queue, enqueue_after_commit=True, profile=session.wa_profile)


def due(session) -> str | None:
	"""What the member left unfinished, as a reminder key; None when nothing is or it was already reminded."""
	if session.paused or not session.last_seen:
		return None
	if session.state in ONBOARDING_STEPS and reply.get_state(session).mode == "reverify":
		return None  # a member confirming their email again is not "setting up AqarPro"
	if session.state in ONBOARDING_STEPS:
		key = f"onboarding:{session.state}"
	elif session.state == "active" and session.open_property and _unfinished(session):
		key = f"property:{session.open_property}"
	else:
		return None
	return None if key == session.reminder_key else key


def _unfinished(session) -> bool:
	from aqarpro.assistant.agent import chat_missing

	row = frappe.db.get_value("Aqar Property", session.open_property, ["organization", "status"], as_dict=True)
	if not row or row.organization != session.organization or row.status != "Draft":
		return False
	if frappe.db.get_value("CRM Organization", row.organization, "custom_org_status") == "suspended":
		return False
	return bool(chat_missing(frappe.get_doc("Aqar Property", session.open_property)))


def _property_reminder(session) -> str:
	from aqarpro.assistant.agent import _missing_label, chat_missing

	doc = frappe.get_doc("Aqar Property", session.open_property)
	ar = session.language == "ar"
	title = ((doc.title_ar if ar else "") or doc.title_en or "").strip() or reply.t(session, "reminder_untitled")
	items = list(dict.fromkeys(_missing_label(session, item) for item in chat_missing(doc)))
	return reply.t(session, "reminder_property", title=title, items=("، " if ar else ", ").join(items))


# After the 24-hour window Meta allows only approved templates. Not used yet (user's call, 2026-12-06:
# 24-hour reminders only); run `create_continue_templates` only after an explicit yes, because
# inserting a WA Template submits it to Meta for review.
CONTINUE_TEMPLATE = "aqarpro_continue_listing"
CONTINUE_TEMPLATE_BODIES = {
	"en": "Your AqarPro draft is waiting. Reply to this message and the assistant continues where you left off.",
	"ar": "مسودتك في عقار برو بانتظارك. رد على هذه الرسالة وسيتابع المساعد من حيث توقفت.",
}


def create_continue_templates() -> list[str]:
	account = frappe.db.get_single_value("Aqar Platform Settings", "assistant_whatsapp_account")
	created = []
	for language, body in CONTINUE_TEMPLATE_BODIES.items():
		if frappe.db.exists("WA Template", {"template_name": CONTINUE_TEMPLATE, "language": language, "whatsapp_account": account}):
			continue
		doc = frappe.get_doc(
			{
				"doctype": "WA Template",
				"template_label": CONTINUE_TEMPLATE,
				"template_type": "Utility",
				"language": language,
				"whatsapp_account": account,
				"reference_doctype": "Aqar WhatsApp Session",
				"message": body,
				"footer": "AqarPro",
			}
		).insert(ignore_permissions=True)
		created.append(doc.name)
	return created
