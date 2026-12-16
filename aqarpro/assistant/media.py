"""WhatsApp media for the agent: photos and PDFs saved as private Files, voice notes transcribed, map links read."""

from __future__ import annotations

import base64
import io
import re
from dataclasses import replace
from urllib.parse import unquote, urljoin, urlsplit

import frappe
import requests
from PIL import Image, ImageOps
from whatsapp.whatsapp.doctype.wa_message.wa_message import _get_whatsapp_client

from aqarpro.ai import gateway
from aqarpro.assistant import inbound, reply
from aqarpro.utils import errors

EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}
MEDIA_LIMIT = 12
IMAGE_SIDE = 768
MAP_HOPS = 3
ALLOWED_MAP_HOSTS = ("google.com", "www.google.com", "maps.google.com", "maps.app.goo.gl", "goo.gl")
LINK = re.compile(r"https?://\S+")
COORDINATES = re.compile(r"(?:@|[?&](?:q|ll)=)(-?\d{1,2}\.\d+),\s*\+?(-?\d{1,3}\.\d+)")


def prepare(session, batch: list[frappe._dict]) -> list[str]:
	"""Save photos and PDFs, transcribe voice notes and read map links. Returns notices for the reply."""
	notices = []
	saved = 0
	transcribed = False
	for msg in batch:
		mime = (msg.mime_type or "").split(";")[0].strip().lower()
		if msg.media_id and mime.startswith("audio/"):
			transcribed = _transcribe(session, msg) or transcribed
			if not msg.message:
				notices.append("voice_failed")
			inbound.renew_lease(session)
		# WhatsApp sends photos as JPEG; a WebP without a document file name is a sticker
		elif msg.media_id and mime in EXTENSIONS and (mime != "image/webp" or msg.media_url):
			if saved == MEDIA_LIMIT:
				notices.append("media_cap")
				continue
			saved += 1
			if not _save(msg, EXTENSIONS[mime]):
				notices.append("media_failed")
			inbound.renew_lease(session)
		elif msg.media_id:
			notices.append("send_photos")
		elif not msg.latitude and (coordinates := map_coordinates(msg.message)):
			msg.latitude, msg.longitude = coordinates
			frappe.db.set_value(
				"WA Message",
				msg.name,
				{"latitude": msg.latitude, "longitude": msg.longitude},
				update_modified=False,
			)
	if transcribed:
		session.db_set("language", inbound._language(session, batch), update_modified=False)
	return [reply.t(session, key) for key in dict.fromkeys(notices)]


def photo_handles(session) -> dict[str, str]:
	"""Handle → File for media not yet on a property. Handles count every saved media item since context_start,
	so attaching one never renumbers the rest."""
	return {handle: row.file for handle, row in _saved_media(session).items() if row.file}


def labels(session) -> dict[str, str]:
	"""History text for saved media, by WA Message."""
	out = {}
	for handle, row in _saved_media(session).items():
		kind = "PDF" if row.attach.lower().endswith(".pdf") else "photo"
		if row.file:
			out[row.name] = (
				f'[{kind} {handle} caption="{row.message}"]' if row.message else f"[{kind} {handle}]"
			)
			continue
		room = frappe.db.get_value(
			"Aqar Property Media", {"image": row.attach, "parenttype": "Aqar Property"}, "room"
		)
		out[row.name] = f"[{kind} attached: {room}]" if room else f"[{kind} removed]"
	return out


def new_photo_parts(session, batch: list[frappe._dict]) -> list[dict]:
	"""This burst's waiting photos as content parts, each after its handle."""
	names = {msg.name for msg in batch}
	parts = []
	for handle, row in _saved_media(session).items():
		if row.name in names and row.file and not row.attach.lower().endswith(".pdf"):
			parts += [{"type": "text", "text": handle}, image_part(row.file)]
	return parts


def image_part(file_name: str) -> dict:
	content = frappe.get_doc("File", file_name).get_content()
	with Image.open(io.BytesIO(content)) as img:
		small = ImageOps.exif_transpose(img).convert("RGB")
	small.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
	out = io.BytesIO()
	small.save(out, format="JPEG", quality=80)
	data = base64.b64encode(out.getvalue()).decode()
	return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}


def map_coordinates(text: str | None) -> tuple[str, str] | None:
	"""Coordinates in a Google Maps link. Short links are followed by hand, at most 3 hops, only on map hosts."""
	for url in LINK.findall(text or ""):
		hops = 0
		while urlsplit(url).hostname in ALLOWED_MAP_HOSTS:
			found = COORDINATES.search(unquote(url))
			if found:
				lat, lng = found.groups()
				return (lat, lng) if abs(float(lat)) <= 90 and abs(float(lng)) <= 180 else None
			if hops == MAP_HOPS:
				break
			hops += 1
			try:
				location = requests.head(url, allow_redirects=False, timeout=5).headers.get("location")
			except requests.RequestException:
				break
			if not location:
				break
			url = urljoin(url, location)
	return None


def _saved_media(session) -> dict[str, frappe._dict]:
	rows = frappe.get_all(
		"WA Message",
		filters={
			"to": session.wa_profile,
			"direction": "Incoming",
			"creation": (">=", session.context_start),
			"attach": ("is", "set"),
		},
		fields=["name", "attach", "message"],
		order_by="creation asc, name asc",
	)
	waiting = {}
	if rows:
		waiting = dict(
			frappe.get_all(
				"File",
				filters={
					"attached_to_doctype": "WA Message",
					"attached_to_name": ("in", [row.name for row in rows]),
				},
				fields=["attached_to_name", "name"],
				as_list=True,
			)
		)
	return {f"p{i}": frappe._dict(row, file=waiting.get(row.name)) for i, row in enumerate(rows, 1)}


def _save(msg, extension: str) -> bool:
	try:
		content, _mime = _client(msg).download_media(msg.media_id)
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"wa-{msg.name}{extension}",
				"content": content,
				"is_private": 1,
				"attached_to_doctype": "WA Message",
				"attached_to_name": msg.name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		errors.log_failure(
			"WhatsApp assistant media download failed",
			reference_doctype="WA Message",
			reference_name=msg.name,
		)
		return False
	frappe.db.set_value("WA Message", msg.name, "attach", file.file_url, update_modified=False)
	msg.attach = file.file_url
	return True


def _transcribe(session, msg) -> bool:
	model = frappe.db.get_single_value("Aqar Platform Settings", "assistant_stt_model")
	provider = gateway.platform_provider()
	if not model or provider.kind == "template":
		return False
	try:
		audio, _mime = _client(msg).download_media(msg.media_id)
		text = gateway.transcribe(provider, audio, msg.mime_type, model)
	except Exception:
		errors.log_failure(
			"WhatsApp assistant transcription failed", reference_doctype="WA Message", reference_name=msg.name
		)
		text = None
	stt = replace(provider, model=model)
	status = "failed" if text is None else "succeeded"
	gateway.log_call(session.organization, session.user, "whatsapp-assistant", stt, {}, status)
	if not text:
		return False
	msg.message = text
	frappe.db.set_value("WA Message", msg.name, "message", text, update_modified=False)
	return True


def _client(msg):
	return _get_whatsapp_client(
		frappe.get_doc("WA Account", msg.whatsapp_account), frappe.get_single("WA Settings")
	)
