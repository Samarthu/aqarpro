"""WhatsApp assistant intake.

Every incoming message on the assistant number queues `process(profile)`. A per-sender lease
(`processing_until`, taken with one conditional UPDATE and committed) lets one job work at a
time without holding row locks during AI calls; the job waits for the sender to go quiet,
claims every unprocessed message by moving the `last_message` pointer, answers the batch once,
releases the lease and re-checks for messages that arrived meanwhile.
"""

from __future__ import annotations

import mimetypes
import time

import frappe
from frappe.utils import add_to_date, now_datetime, time_diff_in_seconds
from frappe.utils.background_jobs import get_queues_timeout

from aqarpro.assistant import reply
from aqarpro.utils import errors
from aqarpro.utils.command import safe_commit

QUEUE = "whatsapp_assistant"
QUIET_SECONDS = 3
MAX_WAIT_SECONDS = 15
LEASE_SECONDS = 150
BATCH_LIMIT = 50
MAX_ROUNDS = 10


def on_message(doc, method=None) -> None:
	if frappe.flags.aqar_assistant_simulate:
		return
	try:
		if doc.direction != "Incoming" or not _accepts(doc.whatsapp_account):
			return
		frappe.enqueue(
			"aqarpro.assistant.inbound.process",
			queue=QUEUE if QUEUE in get_queues_timeout() else "long",
			enqueue_after_commit=True,
			profile=doc.to,
			message=doc.name,
		)
	except Exception:
		errors.log_failure("WhatsApp assistant: could not queue a message")


def _accepts(account: str | None) -> bool:
	settings = "Aqar Platform Settings"
	if not frappe.db.get_single_value(settings, "assistant_enabled"):
		return False
	# ponytail: unsigned webhooks are accepted (user's call, 2026-12-04), so a forged POST can act as any
	# sender; setting the Meta App Secret in WA Settings > Webhook Secret turns signature checks back on.
	return bool(account) and account == frappe.db.get_single_value(settings, "assistant_whatsapp_account")


def process(profile: str, message: str | None = None) -> None:
	frappe.set_user("Administrator")
	session = get_session(profile, message)
	for _round in range(MAX_ROUNDS):
		if not _take_lease(session.name):
			return
		try:
			session.reload()
			_wait_for_quiet(session)
			batch = _claim(session)
			if batch:
				_handle(session, batch)
		finally:
			_release(session.name)
		if not pending_messages(session):
			return


def get_session(profile: str, message: str | None = None):
	if frappe.db.exists("Aqar WhatsApp Session", profile):
		return frappe.get_doc("Aqar WhatsApp Session", profile)
	session = frappe.get_doc(
		{
			"doctype": "Aqar WhatsApp Session",
			"wa_profile": profile,
			"context_start": now_datetime(),
			"last_message": _incoming_before(profile, message) if message else None,
		}
	)
	try:
		session.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback()
		return frappe.get_doc("Aqar WhatsApp Session", profile)
	safe_commit()
	return session


MESSAGE_FIELDS = (
	"name",
	"creation",
	"message",
	"message_id",
	"reply_id",
	"media_id",
	"mime_type",
	"media_url",
	"latitude",
	"longitude",
	"whatsapp_account",
)


def pending_messages(session) -> list[frappe._dict]:
	m = frappe.qb.DocType("WA Message")
	query = (
		frappe.qb.from_(m)
		.select(*(getattr(m, field) for field in MESSAGE_FIELDS))
		.where((m.to == session.wa_profile) & (m.direction == "Incoming") & (m.docstatus == 1))
		.orderby(m.creation)
		.orderby(m.name)
		.limit(BATCH_LIMIT)
	)
	last = session.last_message and frappe.db.get_value(
		"WA Message", session.last_message, ["creation", "name"], as_dict=True
	)
	if last:
		query = query.where(
			(m.creation > last.creation) | ((m.creation == last.creation) & (m.name > last.name))
		)
	return query.run(as_dict=True)


def dispatch(session, batch: list[frappe._dict]) -> None:
	from aqarpro.assistant import onboarding

	onboarding.handle(session, batch)


def _incoming_before(profile: str, message: str) -> str | None:
	"""The pointer for a new session: older messages (sent before the assistant knew this sender) are skipped."""
	created = frappe.db.get_value("WA Message", message, "creation")
	older = frappe.get_all(
		"WA Message",
		filters={"to": profile, "direction": "Incoming", "creation": ("<", created)},
		order_by="creation desc, name desc",
		limit=1,
		pluck="name",
	)
	return older[0] if older else None


def _take_lease(name: str) -> bool:
	now = now_datetime()
	frappe.db.sql(
		"update `tabAqar WhatsApp Session` set processing_until=%s "
		"where name=%s and (processing_until is null or processing_until < %s)",
		(add_to_date(now, seconds=LEASE_SECONDS), name, now),
	)
	taken = frappe.db._cursor.rowcount == 1
	safe_commit()
	return taken


def _release(name: str) -> None:
	frappe.db.set_value("Aqar WhatsApp Session", name, "processing_until", None, update_modified=False)
	safe_commit()


def renew_lease(session) -> None:
	"""Slow work (downloads, transcription) keeps the lease so no second job takes over the batch."""
	until = add_to_date(now_datetime(), seconds=LEASE_SECONDS)
	frappe.db.set_value(
		"Aqar WhatsApp Session", session.name, "processing_until", until, update_modified=False
	)
	safe_commit()


def _wait_for_quiet(session) -> None:
	deadline = time.monotonic() + MAX_WAIT_SECONDS
	while time.monotonic() < deadline:
		pending = pending_messages(session)
		if not pending or time_diff_in_seconds(now_datetime(), pending[-1].creation) >= QUIET_SECONDS:
			return
		time.sleep(1)
		_new_snapshot()


def _new_snapshot() -> None:
	"""REPEATABLE READ keeps showing the first snapshot; end it so newly committed messages are seen."""
	if not frappe.flags.in_test:
		frappe.db.rollback()


def _claim(session) -> list[frappe._dict]:
	batch = pending_messages(session)
	if batch:
		session.db_set(
			{"last_message": batch[-1].name, "language": _language(session, batch)}, update_modified=False
		)
		safe_commit()
	return batch


def _language(session, batch: list[frappe._dict]) -> str:
	for msg in reversed(batch):
		language = not msg.reply_id and reply.detect_language(msg.message, None)
		if language:
			return language
	return session.language or "en"


def _handle(session, batch: list[frappe._dict]) -> None:
	_show_typing(batch[-1])
	try:
		dispatch(session, batch)
	except Exception:
		_new_snapshot()
		errors.log_failure(
			"WhatsApp assistant turn failed",
			reference_doctype="Aqar WhatsApp Session",
			reference_name=session.name,
		)
		session.reload()
		try:
			reply.send_text(session, reply.t(session, "error"))
		except Exception:
			errors.log_failure("WhatsApp assistant: error reply failed")
	if not session.paused:
		session.db_set("last_seen", now_datetime(), update_modified=False)
	safe_commit()


def _show_typing(msg: frappe._dict) -> None:
	if not msg.message_id or frappe.flags.aqar_assistant_simulate:
		return
	from whatsapp.whatsapp.doctype.wa_message.wa_message import _get_whatsapp_client

	try:
		account = frappe.get_doc("WA Account", msg.whatsapp_account)
		client = _get_whatsapp_client(account, frappe.get_single("WA Settings"))
		client.mark_as_read(msg.message_id, typing=True)
	except Exception:
		pass  # best effort; the whatsapp client already records Meta errors in WA Log


def simulate(
	phone: str, text: str | None = None, media_path: str | None = None, reply_id: str | None = None
) -> str:
	"""Developer tool for `bench execute`: run one message through the assistant without Meta.

	Pass `reply_id` (shown in brackets in the transcript) to tap a button; `media_path` sends a
	local file as an image, PDF or voice note. Returns the bot's replies.
	"""
	from unittest.mock import patch

	from whatsapp.whatsapp.api.whatsapp import WhatsApp
	from whatsapp.whatsapp.doctype.wa_message.wa_message import WAMessage
	from whatsapp.whatsapp.webhook import _create_incoming_message

	account = frappe.db.get_single_value("Aqar Platform Settings", "assistant_whatsapp_account")
	since = now_datetime()
	msg = {
		"from": phone.lstrip("+"),
		"id": f"sim-{frappe.generate_hash(length=12)}",
		"timestamp": str(int(time.time())),
	}
	mime = media_path and (mimetypes.guess_type(media_path)[0] or "application/octet-stream")
	content = None
	if media_path:
		with open(media_path, "rb") as f:
			content = f.read()
	if reply_id:
		reply_body = {"id": reply_id, "title": text or reply_id}
		msg.update(type="interactive", interactive={"type": "button_reply", "button_reply": reply_body})
	elif media_path:
		kind = "audio" if mime.startswith("audio/") else "document" if mime == "application/pdf" else "image"
		msg.update({"type": kind, kind: {"id": "sim-media", "mime_type": mime, "caption": text or ""}})
	else:
		msg.update(type="text", text={"body": text or ""})

	frappe.flags.aqar_assistant_simulate = True
	try:
		_create_incoming_message(msg, account, {"name": "Simulator"})
		incoming = frappe.db.get_value("WA Message", {"message_id": msg["id"]}, ["name", "to"], as_dict=True)
		frappe.db.commit()
		with (
			patch.object(WAMessage, "_send", _simulated_send),
			patch.object(WhatsApp, "download_media", lambda _client, _media_id: (content, mime)),
		):
			process(incoming.to, message=incoming.name)
	finally:
		frappe.flags.aqar_assistant_simulate = False
	frappe.db.commit()
	return _transcript(incoming.to, since)


def _simulated_send(self) -> None:
	self.status = "Sent"


def _transcript(profile: str, since) -> str:
	lines = []
	for row in frappe.get_all(
		"WA Message",
		filters={"to": profile, "direction": "Outgoing", "creation": (">=", since)},
		fields=["name", "message"],
		order_by="creation asc",
	):
		lines.append(f"Bot: {row.message}")
		for child, id_field in (
			("WA Message Interactive Button", "button_id"),
			("WA Message List Item", "list_item_id"),
		):
			for option in frappe.get_all(
				child, filters={"parent": row.name}, fields=[id_field, "title"], order_by="idx asc"
			):
				lines.append(f"  [{option[id_field]}] {option.title}")
	return "\n".join(lines)
