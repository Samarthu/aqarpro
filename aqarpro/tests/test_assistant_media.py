import base64
import hashlib
import io
from unittest.mock import Mock

import frappe
from frappe.utils import now_datetime
from PIL import Image
from pypdf import PdfWriter

from aqarpro.assistant import media, reply
from aqarpro.tests.factory import incoming, unique
from aqarpro.tests.test_assistant_agent import AgentTestCase, _calls, _final


def _jpeg(seed: str) -> bytes:
	out = io.BytesIO()
	Image.new("RGB", (1200, 800), color=tuple(hashlib.md5(seed.encode()).digest()[:3])).save(
		out, format="JPEG"
	)
	return out.getvalue()


def _pdf() -> bytes:
	writer = PdfWriter()
	writer.add_blank_page(width=200, height=200)
	out = io.BytesIO()
	writer.write(out)
	return out.getvalue()


def _images(messages: list[dict]) -> list[dict]:
	return [
		part
		for message in messages
		if isinstance(message["content"], list)
		for part in message["content"]
		if part["type"] == "image_url"
	]


class TestAssistantMedia(AgentTestCase):
	def setUp(self):
		super().setUp()
		self.download = self._patch(
			"whatsapp.whatsapp.api.whatsapp.WhatsApp.download_media",
			side_effect=lambda media_id: (_jpeg(media_id), "image/jpeg"),
		)

	def media(self, mime: str = "image/jpeg", caption: str = "", **fields) -> frappe._dict:
		return incoming(self.account, self.phone, caption, media_id=unique("media"), mime_type=mime, **fields)

	def attach(self, *handles: str, room: str = "Bedroom", kind: str = "image") -> dict:
		return {"items": [{"handle": handle, "room": room, "kind": kind} for handle in handles]}

	def _stt_log(self) -> list[str]:
		filters = {"organization": self.org, "kind": "whatsapp-assistant", "model": "openai/whisper-1"}
		return frappe.get_all("Aqar AI Request Log", filters=filters, pluck="status")

	def open_property(self):
		name = frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property")
		return frappe.get_doc("Aqar Property", name)

	def test_photos_attach_by_handle(self):
		items = {
			"items": [
				{"handle": "p1", "room": "Kitchen", "kind": "image"},
				{"handle": "p2", "room": "Bedroom", "kind": "image"},
			]
		}
		self.run_batch([self.media(), self.media()], _calls(("attach_photos", items)), _final("Added 2."))
		doc = self.open_property()
		self.assertEqual([row.room for row in doc.media], ["Kitchen", "Bedroom"])
		on_property = {"attached_to_doctype": "Aqar Property", "attached_to_name": doc.name}
		self.assertEqual(frappe.db.count("File", on_property), 2)
		first, second = (call.args[1] for call in self.chat.call_args_list)
		self.assertEqual(len(_images(first)), 2)
		for part in _images(first):
			data = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
			with Image.open(io.BytesIO(data)) as img:
				self.assertLessEqual(max(img.size), 768)
		self.assertEqual(_images(second), [])

	def test_handle_from_before_context_start_is_rejected(self):
		self.run_batch([self.media()], _final("Got it."))
		self.session.db_set("context_start", now_datetime())
		self.turn("add it", _calls(("attach_photos", self.attach("p1"))), _final("Which photo?"))
		self.assertFalse(self._tool_results()[0]["ok"])

	def test_relabel_keeps_all_photos(self):
		photos = [self.media() for _ in range(3)]
		self.run_batch(photos, _calls(("attach_photos", self.attach("p1", "p2", "p3"))), _final("Added 3."))
		self.turn(
			"the second is the bathroom",
			_calls(("set_photo_room", {"photo_number": 2, "room": "Bathroom"})),
			_final("Done."),
		)
		rows = sorted(self.open_property().media, key=lambda row: row.sort_order)
		self.assertEqual([row.room for row in rows], ["Bedroom", "Bathroom", "Bedroom"])
		for row in rows:
			self.assertTrue(frappe.db.exists("File", {"file_url": row.image}))

	def test_handles_stay_put_after_attaching(self):
		photos = [self.media() for _ in range(2)]
		self.run_batch(
			photos,
			_calls(
				("attach_photos", self.attach("p1", room="Kitchen")), ("attach_photos", self.attach("p2"))
			),
			_final("Added 2."),
		)
		self.assertEqual([result["ok"] for result in self._tool_results()], [True, True])
		self.assertEqual([row.room for row in self.open_property().media], ["Kitchen", "Bedroom"])
		self.turn("thanks", _final("ok"))
		self.assertEqual(self.said()[-3:-1], ["[photo attached: Kitchen]", "[photo attached: Bedroom]"])

	def test_burst_over_12_media_is_capped(self):
		text = self.run_batch([self.media() for _ in range(13)], _final("Got them."))
		self.assertEqual(self.download.call_count, 12)
		self.assertIn("12", text.removeprefix("Got them."))

	def test_video_and_sticker_ask_for_photos(self):
		text = self.run_batch([self.media("video/mp4"), self.media("image/webp")], _final("OK."))
		self.download.assert_not_called()
		self.assertIn(reply.TEXTS["en"]["send_photos"], text)

	def test_pdf_only_as_floor_plan(self):
		self.download.side_effect = lambda media_id: (_pdf(), "application/pdf")
		pdf = self.media("application/pdf", media_url="plan.pdf")
		self.run_batch(
			[pdf],
			_calls(("attach_photos", self.attach("p1", room="Other"))),
			_calls(("attach_photos", self.attach("p1", room="Floor plan", kind="floor-plan"))),
			_final("Added the floor plan."),
		)
		self.assertEqual([result["ok"] for result in self._tool_results()], [False, True])
		self.assertEqual([row.kind for row in self.open_property().media], ["floor-plan"])

	def test_voice_note_transcribed_into_message(self):
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_stt_model", "openai/whisper-1")
		transcript = "فيلا في لوسيل ثلاث غرف"
		self._patch("aqarpro.ai.gateway.transcribe", return_value=transcript)
		voice = self.media("audio/ogg; codecs=opus")
		self.run_batch([voice], _final("تم."))
		self.assertEqual(frappe.db.get_value("WA Message", voice.name, "message"), transcript)
		self.assertIn(transcript, self.said())
		self.assertEqual(frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "language"), "ar")
		self.assertEqual(self._stt_log(), ["succeeded"])

	def test_transcription_failure_falls_back_to_type_it(self):
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_stt_model", "openai/whisper-1")
		self._patch("aqarpro.ai.gateway.transcribe", side_effect=RuntimeError("unsupported audio"))
		villa = incoming(self.account, self.phone, "villa in Lusail")
		text = self.run_batch([self.media("audio/ogg; codecs=opus"), villa], _final("Saved."))
		self.assertIn(reply.TEXTS["en"]["voice_failed"], text)
		self.assertIn("villa in Lusail", self.said())
		self.assertEqual(self._stt_log(), ["failed"])

	def test_voice_note_alone_that_fails_skips_the_model(self):
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_stt_model", "openai/whisper-1")
		self._patch("aqarpro.ai.gateway.transcribe", side_effect=RuntimeError("unsupported audio"))
		used = self._used()
		text = self.run_batch([self.media("audio/ogg; codecs=opus")])
		self.assertEqual(text, reply.TEXTS["en"]["voice_failed"])
		self.chat.assert_not_called()
		self.assertEqual(self._used(), used)

	def test_model_failure_keeps_media_notices(self):
		villa = incoming(self.account, self.phone, "villa in Lusail")
		text = self.run_batch([self.media("image/webp"), villa], RuntimeError("provider down"))
		self.assertTrue(text.startswith(reply.TEXTS["en"]["assistant_unavailable"].split("{")[0]))
		self.assertIn(reply.TEXTS["en"]["send_photos"], text)

	def test_location_pin_reaches_model_as_coordinates(self):
		self.turn("Porto Arabia, The Pearl", _final("Saved."), latitude="25.3712", longitude="51.5487")
		self.assertIn("[location 25.3712,51.5487] Porto Arabia, The Pearl", self.said())
		link = "https://www.google.com/maps/@25.3712,51.5487,17z"
		self.turn(link, _final("Saved."))
		self.assertIn(f"[location 25.3712,51.5487] {link}", self.said())

	def test_map_coordinates_parses_full_urls(self):
		self.assertEqual(
			media.map_coordinates("https://www.google.com/maps/@25.3712,51.5487,17z"), ("25.3712", "51.5487")
		)
		self.assertEqual(
			media.map_coordinates("here https://maps.google.com/?q=25.37,51.55 thanks"), ("25.37", "51.55")
		)
		self.assertIsNone(media.map_coordinates("https://www.google.com/maps/@95.1,51.5,17z"))

	def test_map_short_link_follows_allowed_hosts_only(self):
		head = self._patch("aqarpro.assistant.media.requests.head")
		head.return_value = Mock(headers={"location": "https://evil.example/@25.1,51.2"})
		self.assertIsNone(media.map_coordinates("https://maps.app.goo.gl/abc"))
		head.return_value = Mock(headers={"location": "https://www.google.com/maps/@25.37,51.55,17z"})
		self.assertEqual(media.map_coordinates("https://maps.app.goo.gl/abc"), ("25.37", "51.55"))
		self.assertIsNone(media.map_coordinates("https://evil.example/@25.1,51.2"))
		self.assertIs(head.call_args.kwargs["allow_redirects"], False)
