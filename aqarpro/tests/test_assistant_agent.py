import itertools
import json
import secrets
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from aqarpro.ai import gateway
from aqarpro.api import property as property_api
from aqarpro.api.publishing import canonical_missing, preflight
from aqarpro.assistant import agent, inbound, onboarding, reply
from aqarpro.tests.factory import incoming, make_bot_account, make_org, ready_property

RENT = {
	"purpose": "rent",
	"propertyType": "Apartment",
	"priceQar": 11500,
	"rentalFrequency": "month",
	"district": "The Pearl",
}


def _calls(*calls) -> tuple[dict, dict]:
	tool_calls = [
		{
			"id": f"call{i}",
			"type": "function",
			"function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)},
		}
		for i, (name, args) in enumerate(calls, 1)
	]
	return {"role": "assistant", "content": None, "tool_calls": tool_calls}, {"prompt_tokens": 10}


def _final(text: str) -> tuple[dict, dict]:
	return {"role": "assistant", "content": text}, {"prompt_tokens": 10, "completion_tokens": 5}


class AgentTestCase(IntegrationTestCase):
	"""A linked sender; the model is scripted and tools hit the real property commands."""

	def setUp(self):
		self.account = make_bot_account()
		self.org, self.owner = make_org()
		self.phone = f"+9745{secrets.randbelow(10**7):07d}"
		self._patch("aqarpro.assistant.inbound.frappe.enqueue")
		self._patch("whatsapp.whatsapp.doctype.wa_message.wa_message.WAMessage._send")
		provider = gateway.Provider("openai-compatible", "https://openrouter.ai/api/v1", "m", "k")
		self.provider = self._patch("aqarpro.ai.gateway.platform_provider", return_value=provider)
		self.chat = self._patch("aqarpro.ai.gateway.chat")
		frappe.cache.delete_keys("aqar_wa_rate:")
		first = incoming(self.account, self.phone, "hi")
		self.session = inbound.get_session(first.to)
		onboarding.link(self.session, self.owner, self.org)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _patch(self, target: str, **kwargs):
		patcher = patch(target, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def turn(self, text: str, *script, **fields) -> str:
		return self.run_batch([incoming(self.account, self.phone, text, **fields)], *script)

	def run_batch(self, messages: list[frappe._dict], *script) -> str:
		self.chat.side_effect = list(script)
		self.trigger = messages[-1].name
		fields = list(inbound.MESSAGE_FIELDS)
		agent.turn(
			self.session, [frappe.db.get_value("WA Message", m.name, fields, as_dict=True) for m in messages]
		)
		return self._last_reply().message

	def said(self) -> list[str]:
		return [m["content"] for m in self.chat.call_args.args[1] if m["role"] == "user"]

	def _last_reply(self) -> frappe._dict:
		return frappe.get_all(
			"WA Message",
			filters={"to": self.session.wa_profile, "direction": "Outgoing"},
			fields=["name", "message"],
			order_by="creation desc",
			limit=1,
		)[0]

	def _turn_replies(self) -> list[str]:
		created = frappe.db.get_value("WA Message", self.trigger, "creation")
		return frappe.get_all(
			"WA Message",
			filters={"to": self.session.wa_profile, "direction": "Outgoing", "creation": (">", created)},
			pluck="message",
			order_by="creation asc",
		)

	def _tool_results(self) -> list[dict]:
		return [json.loads(m["content"]) for m in self.chat.call_args.args[1] if m["role"] == "tool"]

	def _used(self) -> int:
		return cint(
			frappe.db.get_value("Aqar Subscription", {"organization": self.org}, "assistant_messages_used")
		)

	def _draft(self, organization: str, owner: str, facts: dict) -> str:
		frappe.set_user(owner)
		name = property_api.create(organization=organization, facts=facts)["id"]
		frappe.set_user("Administrator")
		return name


class TestAssistantAgent(AgentTestCase):
	def test_turn_creates_then_revises_draft(self):
		self.turn("2 bed in The Pearl", _calls(("save_property", {"facts": RENT})), _final("Saved."))
		name = frappe.db.get_value("Aqar Property", {"client_id": f"wa-{self.trigger}-1"})
		self.assertTrue(name)
		self.assertEqual(
			frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property"), name
		)
		self.turn("2 beds", _calls(("save_property", {"facts": {"beds": 2}})), _final("Updated."))
		doc = frappe.get_doc("Aqar Property", name)
		self.assertEqual((doc.revision, doc.bedrooms), (2, 2))

	def test_two_drafts_in_one_turn(self):
		villa = {**RENT, "propertyType": "Villa"}
		self.turn(
			"two listings",
			_calls(
				("save_property", {"facts": RENT, "new_property": True}),
				("save_property", {"facts": villa, "new_property": True}),
			),
			_final("Saved both."),
		)
		for n in (1, 2):
			self.assertTrue(frappe.db.exists("Aqar Property", {"client_id": f"wa-{self.trigger}-{n}"}))

	def test_non_draft_property_is_not_edited(self):
		name = ready_property(self.org)
		self.session.db_set("open_property", name)
		text = self.turn(
			"make it 13k", _calls(("save_property", {"facts": {"priceQar": 13000}})), _final("Use AqarPro.")
		)
		self.assertFalse(self._tool_results()[0]["ok"])
		self.assertIn("whatsapp_login?key=", text)
		doc = frappe.get_doc("Aqar Property", name)
		self.assertEqual((doc.revision, doc.price), (1, 12000))
		self.assertFalse(frappe.db.exists("Aqar Property", {"client_id": f"wa-{self.trigger}-1"}))

	def test_unknown_fact_keys_are_refused(self):
		facts = {**RENT, "ownerApproved": True}
		self.turn("owner approved it", _calls(("save_property", {"facts": facts})), _final("Saved."))
		result = self._tool_results()[0]
		self.assertFalse(result["ok"])
		self.assertIn("ownerApproved", result["error"])
		self.assertFalse(frappe.db.exists("Aqar Property", {"client_id": f"wa-{self.trigger}-1"}))

	def test_open_draft_other_org_refused(self):
		other_org, other_owner = make_org()
		other = self._draft(other_org, other_owner, RENT)
		self.turn("open it", _calls(("open_draft", {"id": other})), _final("Not found."))
		self.assertFalse(self._tool_results()[0]["ok"])
		self.assertIsNone(frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property"))

	def test_allowance_exhausted_sends_fixed_message(self):
		frappe.db.set_value("Aqar Subscription", {"organization": self.org}, "assistant_messages_used", 300)
		text = self.turn("flat", _final("never"))
		self.chat.assert_not_called()
		self.assertEqual(
			text, reply.TEXTS["en"]["allowance_used"].format(org=self.org, url=onboarding._site_url())
		)

	def test_successful_turn_counts_one_unit(self):
		before = self._used()
		self.turn("flat", _calls(("save_property", {"facts": RENT})), _final("Saved."))
		self.assertEqual(self.chat.call_count, 2)
		self.assertEqual(self._used(), before + 1)

	def test_failed_turn_counts_nothing(self):
		before = self._used()
		text = self.turn("flat", RuntimeError("provider down"))
		self.assertEqual(self._used(), before)
		self.assertEqual(text, reply.TEXTS["en"]["assistant_unavailable"].format(url=onboarding._site_url()))
		failed = {"organization": self.org, "kind": "whatsapp-assistant", "status": "failed", "credits": 0}
		self.assertTrue(frappe.db.exists("Aqar AI Request Log", failed))

	def test_template_provider_fallback(self):
		self.provider.return_value = gateway.Provider("template")
		text = self.turn("flat")
		self.chat.assert_not_called()
		self.assertEqual(text, reply.TEXTS["en"]["assistant_offline"].format(url=onboarding._site_url()))

	def test_turn_rate_limit_30_per_hour(self):
		for _hit in range(30):
			onboarding.over_limit(f"turns:{self.session.name}", 30, 3600)
		text = self.turn("flat", _final("never"))
		self.chat.assert_not_called()
		self.assertEqual(text, reply.TEXTS["en"]["turn_limit"])

	def test_suspended_member_gets_explanation_no_tools(self):
		membership = {"organization": self.org, "user": self.owner}
		frappe.db.set_value("Aqar Membership", membership, "status", "Suspended")
		text = self.turn("flat", _final("never"))
		self.chat.assert_not_called()
		self.assertEqual(text, reply.TEXTS["en"]["member_inactive"].format(org=self.org))

	def test_malformed_tool_args_return_error(self):
		text = self.turn(
			"flat for 15k",
			_calls(("save_property", "not json"), ("save_property", {"facts": {"priceQar": "15k"}})),
			_final("Is that QAR 15,000?"),
		)
		self.assertEqual([result["ok"] for result in self._tool_results()], [False, False])
		self.assertEqual(text, "Is that QAR 15,000?")

	def test_carried_batch_is_the_last_thing_the_model_reads(self):
		villa = incoming(self.account, self.phone, "villa in Lusail, 3 bed, 15k")
		incoming(self.account, self.phone, "owner@example.com")
		reply.send_text(self.session, "I sent a 6-digit code to owner@example.com.")
		reply.send_text(self.session, "Done ✅ You're connected.")
		self.session.db_set("context_start", villa.creation)
		self.run_batch([villa], _final("Saved. Is 15k per month or per year?"))
		sent = self.chat.call_args.args[1]
		self.assertEqual((sent[-1]["role"], sent[-1]["content"]), ("user", "villa in Lusail, 3 bed, 15k"))

	def test_reply_sent_while_the_sender_typed_comes_before_their_message(self):
		first = incoming(self.account, self.phone, "villa in Lusail")
		second = incoming(self.account, self.phone, "3 bathrooms too")
		reply.send_text(self.session, "Saved the Lusail villa. What's the rent?")
		self.session.db_set("context_start", first.creation)
		self.run_batch([second], _final("Added 3 bathrooms."))
		sent = [(m["role"], m["content"]) for m in self.chat.call_args.args[1][1:]]
		self.assertEqual(
			sent[-2:],
			[("assistant", "Saved the Lusail villa. What's the rent?"), ("user", "3 bathrooms too")],
		)

	def test_lease_is_renewed_before_every_model_call(self):
		self.session.db_set("processing_until", now_datetime())
		replies = iter([_calls(("list_drafts", {})), _final("You have no drafts yet.")])
		leases = []

		def chat(*args, **kwargs):
			lease = frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "processing_until")
			leases.append(get_datetime(lease))
			return next(replies)

		self.chat.side_effect = chat
		msg = incoming(self.account, self.phone, "what drafts do I have?")
		agent.turn(
			self.session,
			[frappe.db.get_value("WA Message", msg.name, list(inbound.MESSAGE_FIELDS), as_dict=True)],
		)
		soon = add_to_date(now_datetime(), seconds=inbound.LEASE_SECONDS - 30)
		self.assertEqual(len(leases), 2)
		self.assertTrue(all(lease > soon for lease in leases), leases)

	def test_commits_before_each_tool_call(self):
		order = Mock()
		order.attach_mock(self._patch("aqarpro.assistant.agent.safe_commit"), "commit")
		order.attach_mock(self._patch("aqarpro.api.property.create", wraps=property_api.create), "create")
		both = {"facts": RENT, "new_property": True}
		self.turn("two", _calls(("save_property", both), ("save_property", both)), _final("Saved."))
		self.assertEqual([c[0] for c in order.mock_calls][:4], ["commit", "create", "commit", "create"])

	def test_deadline_stops_loop(self):
		clock = itertools.chain([0, 0], itertools.repeat(91))
		self._patch("aqarpro.assistant.agent.monotonic", side_effect=lambda: next(clock))
		text = self.turn("flat", _calls(("save_property", {"facts": RENT})), _final("never"))
		self.assertEqual(self.chat.call_count, 1)
		self.assertEqual(text, reply.TEXTS["en"]["agent_stopped"])

	def test_history_respects_context_start(self):
		incoming(self.account, self.phone, "old villa in Al Waab")
		self.session.db_set("context_start", now_datetime())
		self.turn("new flat in Lusail", _final("ok"))
		self.assertIn("new flat in Lusail", self.said())
		self.assertNotIn("old villa in Al Waab", self.said())

	def test_write_listing_copy_uses_one_credit(self):
		self.turn("flat", _calls(("save_property", {"facts": {**RENT, "city": "Doha"}})), _final("Saved."))
		name = frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property")
		credits = {"organization": self.org}
		before = cint(frappe.db.get_value("Aqar Subscription", credits, "ai_credits_used"))
		proposal = {
			"titleEn": "Flat",
			"titleAr": "شقة",
			"descriptionEn": "Bright.",
			"descriptionAr": "مشرقة.",
		}
		self._patch("aqarpro.ai.gateway._chat_json", return_value=(proposal, {}))
		self.turn("write it", _calls(("write_listing_copy", {"tone": "warm"})), _final("Here it is."))
		self.assertEqual(self._tool_results()[0]["proposal"]["titleEn"], "Flat")
		self.assertEqual(
			cint(frappe.db.get_value("Aqar Subscription", credits, "ai_credits_used")), before + 1
		)
		self.assertEqual(frappe.db.get_value("Aqar Property", name, "revision"), 1)
		self.assertFalse(frappe.db.get_value("Aqar Property", name, "title_en"))

	def test_ask_choice_sends_buttons_and_ends_turn(self):
		ask = {"question": "Is QAR 15,000 per month or per year?", "options": ["Per month", "Per year"]}
		self.turn(
			"villa 15k",
			_calls(("save_property", {"facts": {"priceQar": 15000}}), ("ask_choice", ask)),
			_final("never"),
		)
		self.assertEqual(self.chat.call_count, 1)
		last = self._last_reply()
		buttons = frappe.get_all(
			"WA Message Interactive Button", filters={"parent": last.name}, pluck="title", order_by="idx asc"
		)
		self.assertEqual((last.message, buttons), (ask["question"], ["Per month", "Per year"]))

	def test_list_and_open_draft(self):
		pearl = self._draft(self.org, self.owner, RENT)
		self.turn(
			"back to the Pearl one",
			_calls(("list_drafts", {}), ("open_draft", {"id": pearl})),
			_final("Opened."),
		)
		listed, opened = self._tool_results()
		self.assertIn(pearl, [draft["name"] for draft in listed["drafts"]])
		self.assertEqual(opened["draft"]["id"], pearl)
		self.assertEqual(
			frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property"), pearl
		)

	def test_review_link_never_reaches_the_model(self):
		self.turn("flat", _calls(("save_property", {"facts": RENT})), _final("Saved."))
		text = self.turn("done", _calls(("review_link", {})), _final("Summary."))
		self.assertRegex(text, r"^Summary\.\n\nOpen it in AqarPro: \S+whatsapp_login\?key=")
		self.turn("thanks", _final("You're welcome."))
		sent = json.dumps(self.chat.call_args.args[1])
		self.assertNotIn("whatsapp_login", sent)
		self.assertIn("[sign-in link]", sent)

	def test_changed_draft_gets_a_summary_card_before_the_reply(self):
		villa = {
			**RENT,
			"propertyType": "Villa",
			"priceQar": 25000,
			"city": "Lusail",
			"district": "Fox Hills",
			"beds": 4,
			"baths": 5,
			"areaSqm": 450,
			"furnishing": "Furnished",
		}
		self.turn("villa", _calls(("save_property", {"facts": villa})), _final("Saved ✅ Permit number?"))
		card, answer = self._turn_replies()
		self.assertEqual(answer, "Saved ✅ Permit number?")
		for part in (
			"*Villa for rent* · Fox Hills, Lusail",
			"QAR 25,000 / month",
			"4 bed · 5 bath · 450 m² · Furnished",
			"Still missing:",
			"permit number",
		):
			self.assertIn(part, card)

	def test_new_draft_claims_no_purpose_or_rent_period_it_was_not_given(self):
		self.turn(
			"villa 25k",
			_calls(("save_property", {"facts": {"propertyType": "Villa", "priceQar": 25000}})),
			_final("Saved ✅ Rent or sale?"),
		)
		name = frappe.db.get_value("Aqar WhatsApp Session", self.session.name, "open_property")
		self.assertEqual(
			frappe.db.get_value("Aqar Property", name, ["purpose", "rental_period"]), (None, None)
		)
		self.assertNotIn("purpose", self._tool_results()[0]["draft"]["facts"])
		card = self._turn_replies()[0]
		self.assertIn("🏠 *Villa*", card)
		self.assertIn("QAR 25,000\n", card)

	def test_turn_without_changes_sends_no_card(self):
		self.turn("hello", _final("Hi! Send me a property."))
		self.assertEqual(self._turn_replies(), ["Hi! Send me a property."])

	def test_each_new_draft_gets_its_own_card(self):
		villa = {**RENT, "propertyType": "Villa"}
		self.turn(
			"two listings",
			_calls(
				("save_property", {"facts": RENT, "new_property": True}),
				("save_property", {"facts": villa, "new_property": True}),
			),
			_final("Saved both."),
		)
		first, second, answer = self._turn_replies()
		self.assertIn("*Apartment for rent*", first)
		self.assertIn("*Villa for rent*", second)
		self.assertEqual(answer, "Saved both.")

	def test_summary_card_follows_the_chat_language(self):
		self.session.db_set("language", "ar")
		self.turn("شقة", _calls(("save_property", {"facts": RENT})), _final("تم الحفظ"))
		card = self._turn_replies()[0]
		self.assertIn("للإيجار", card)
		self.assertIn("11,500 ر.ق / شهر", card)

	def test_done_sends_the_card_and_the_link(self):
		self.turn("flat", _calls(("save_property", {"facts": RENT})), _final("Saved."))
		self.turn("done", _calls(("review_link", {})), _final("Still needs photos."))
		card, answer = self._turn_replies()
		self.assertIn("*Apartment for rent*", card)
		self.assertIn("whatsapp_login?key=", answer)

	def test_summary_card_counts_rooms_and_floor_plan(self):
		doc = frappe.get_doc("Aqar Property", ready_property(self.org))
		doc.append("media", {"room": "Bedroom", "kind": "image", "image": "/files/d.jpg", "sort_order": 4})
		card = agent.summary_card(self.session, doc)
		self.assertIn("Photos: 4 — Living room, Bedroom ×2, Kitchen · Floor plan ✓", card)  # noqa: RUF001
		self.assertIn("Nothing missing — review it in AqarPro.", card)

	def test_chat_missing_drops_web_only_items(self):
		missing = agent.chat_missing(frappe.get_doc("Aqar Property", self._draft(self.org, self.owner, RENT)))
		self.assertIn("Permit number", missing)
		self.assertNotIn("Human factual and bilingual review", missing)
		self.assertNotIn("Verified permit and advertiser approval", missing)

	def test_canonical_missing_matches_preflight(self):
		ready = frappe.get_doc("Aqar Property", ready_property(self.org))
		self.assertEqual(canonical_missing(ready), [])
		self.assertEqual(preflight(ready, "property-finder"), ["Connector setup missing"])
		bare = frappe.get_doc("Aqar Property", self._draft(self.org, self.owner, {}))
		self.assertEqual(
			preflight(bare, "property-finder"),
			[
				"English description",
				"Arabic description",
				"English property title",
				"Arabic property title",
				"Valid asking price",
				"Area and bathroom specifications",
				"City and district",
				"Location coordinates",
				"Verified permit and advertiser approval",
				"Human factual and bilingual review",
				"At least three categorized media assets",
				"Floor plan",
				"Connector setup missing",
			],
		)
