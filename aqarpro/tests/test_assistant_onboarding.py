import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, now_datetime, time_diff_in_seconds

from aqarpro.ai import gateway
from aqarpro.api.organizations import accept_invite, create_organization_records, invite_member
from aqarpro.assistant import inbound, onboarding, reply
from aqarpro.tests.factory import incoming, make_bot_account, make_org, make_user, unique
from aqarpro.utils.errors import AqarValidationError

LOGIN_LINK = "aqarpro.api.session.whatsapp_login?key="


class TestAssistantOnboarding(IntegrationTestCase):
	"""Drives senders through the real intake pipeline; only Meta and the agent are stubbed."""

	def setUp(self):
		self.account = make_bot_account()
		self.phone = self._new_phone()
		self._patch("aqarpro.assistant.inbound.frappe.enqueue")
		self._patch("whatsapp.whatsapp.doctype.wa_message.wa_message.WAMessage._send")
		self.agent = self._patch("aqarpro.assistant.onboarding.agent_turn")
		self._patch("aqarpro.assistant.onboarding._new_code", return_value="123456")
		self.sendmail = self._patch("aqarpro.assistant.onboarding.frappe.sendmail")
		self._patch("aqarpro.ai.gateway.platform_provider", return_value=gateway.Provider("template"))
		patcher = patch.object(inbound, "QUIET_SECONDS", 0)
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.cache.delete_keys("aqar_wa_rate:")
		# A developer's site may be in test mode, where no code is sent.
		live = patch.dict(frappe.local.conf, {"assistant_test_code": None})
		live.start()
		self.addCleanup(live.stop)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _patch(self, target: str, **kwargs):
		patcher = patch(target, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def _new_phone(self) -> str:
		return f"+9745{secrets.randbelow(10**7):07d}"

	def say(self, text: str = "", **fields) -> list[frappe._dict]:
		msg = incoming(self.account, self.phone, text, **fields)
		self.profile = msg.to
		inbound.process(msg.to)
		return self._replies(after=msg.creation)

	def burst(self, *texts: str) -> list[frappe._dict]:
		messages = [incoming(self.account, self.phone, text) for text in texts]
		self.profile = messages[-1].to
		inbound.process(self.profile)
		return self._replies(after=messages[-1].creation)

	def tap(self, value: str) -> list[frappe._dict]:
		option_id, title = self._option(value)
		return self.say(title, reply_id=option_id)

	def _option(self, value: str) -> tuple[str, str]:
		for row in reversed(self._replies()):
			for option_id, title in row.raw_options:
				if option_id.endswith(f":{value}"):
					return option_id, title
		raise AssertionError(f"no option {value}")

	def _replies(self, after=None) -> list[frappe._dict]:
		filters = {"to": self.profile, "direction": "Outgoing"}
		if after:
			filters["creation"] = (">", after)
		rows = frappe.get_all(
			"WA Message", filters=filters, fields=["name", "message"], order_by="creation asc"
		)
		for row in rows:
			row.raw_options = [
				(option.get("button_id") or option.get("list_item_id"), option.title)
				for child, id_field in (
					("WA Message Interactive Button", "button_id"),
					("WA Message List Item", "list_item_id"),
				)
				for option in frappe.get_all(
					child, filters={"parent": row.name}, fields=[id_field, "title"], order_by="idx asc"
				)
			]
			row.options = [option_id.split(":", 1)[1] for option_id, _title in row.raw_options]
		return rows

	def _session(self) -> frappe._dict:
		return frappe.db.get_value(
			"Aqar WhatsApp Session",
			self.profile,
			["state", "user", "organization", "paused", "locked_until"],
			as_dict=True,
		)

	def _reach_code_step(self, email: str) -> None:
		self.say("Hi")
		self.tap("link")
		self.say(email)

	def _signup_until_code(self, name: str, email: str) -> None:
		self.say("Hi")
		self.tap("signup")
		self.tap("agency")
		self.say(name)
		self.say(email)

	def _invite(self, expired: bool = False) -> tuple[str, str, dict]:
		org, owner = make_org("agency")
		email = f"{unique('agent')}@example.com"
		frappe.set_user(owner)
		invite = invite_member(organization=org, email=email, role="agent")
		frappe.set_user("Administrator")
		if expired:
			frappe.db.set_value(
				"Aqar Membership", invite["id"], "invite_expires", add_days(now_datetime(), -1)
			)
		return org, email, invite

	def _smart_fill(self, answer: dict):
		provider = gateway.Provider("openai-compatible", "https://openrouter.ai/api/v1", "m", "k")
		self._patch("aqarpro.ai.gateway.platform_provider", return_value=provider)
		return self._patch("aqarpro.ai.gateway._chat_json", return_value=(answer, {}))

	def _link_existing(self) -> tuple[str, str]:
		org, owner = make_org()
		self._reach_code_step(owner)
		self.say("123456")
		return org, owner

	def test_greeting_offers_three_choices(self):
		out = self.say("Hi")
		self.assertEqual(out[-1].options, ["signup", "link", "buyer"])
		self.assertIn("AI", out[-1].message)

	def test_full_signup_creates_agency(self):
		name = unique("Gulf Homes")
		uid = frappe.generate_hash(length=6)
		self._signup_until_code(name, f"Ahmed.{uid}@GulfHomes.qa ")
		out = self.say("123456")
		# Nothing exists until the person taps I accept under the Terms and Privacy links (meeting 17.12.26, point 3).
		self.assertEqual(out[-1].options, ["accept", "decline"])
		self.assertIn("/terms", out[-1].message)
		self.assertFalse(frappe.db.exists("CRM Organization", name))
		out = self.tap("accept")
		email = f"ahmed.{uid}@gulfhomes.qa"
		self.assertTrue(frappe.db.exists("CRM Organization", name))
		member = frappe.db.get_value(
			"Aqar Membership", {"organization": name}, ["role", "status", "user"], as_dict=True
		)
		self.assertEqual((member.role, member.status, member.user), ("owner", "Active", email))
		self.assertEqual(frappe.db.get_value("Aqar Subscription", {"organization": name}, "status"), "Trial")
		session = self._session()
		self.assertEqual((session.state, session.user, session.organization), ("active", email, name))
		self.assertFalse(frappe.db.get_value("User", email, "mobile_no"))
		self.assertTrue(
			frappe.db.exists("Aqar Audit Event", {"organization": name, "action": "organization-created"})
		)
		self.assertIn(LOGIN_LINK, out[-1].message)

	def test_country_from_phone(self):
		phones = ("+97455550001", "+971501234567", "+966501234567", "+447700900123")
		self.assertEqual([onboarding.country_from_phone(p) for p in phones], ["QA", "AE", "SA", "QA"])

	def test_taken_agency_name_asks_again(self):
		org, _owner = make_org()
		self.say("Hi")
		self.tap("signup")
		self.tap("agency")
		out = self.say(org)
		self.assertIn(org, out[-1].message)
		self.assertEqual(self._session().state, "org_name")

	def test_wrong_code_five_times_locks(self):
		self._reach_code_step(f"{unique('locked')}@example.com")
		for _attempt in range(5):
			self.say("000000")
		locked_until = get_datetime(self._session().locked_until)
		self.assertAlmostEqual(time_diff_in_seconds(locked_until, now_datetime()), 3600, delta=60)
		out = self.say("123456")
		self.assertEqual(self._session().state, "code")
		self.assertIn(reply.TEXTS["en"]["code_locked"], out[-1].message)

	def test_text_without_a_code_is_not_a_wrong_try(self):
		self._signup_until_code(unique("Gulf Homes"), f"{unique('nocode')}@example.com")
		for text in ("I didn't get it", "ok wait", "ما وصلني الرمز", "12345", "still nothing"):
			self.assertEqual(self.say(text)[-1].options, ["resend", "change"])
		session = frappe.db.get_value(
			"Aqar WhatsApp Session", self.profile, ["locked_until", "code_attempts"], as_dict=True
		)
		self.assertEqual((session.locked_until, session.code_attempts), (None, 0))

	def test_code_accepts_arabic_indic_digits(self):
		org, owner = make_org()
		self._reach_code_step(owner)
		self.say("١٢٣ ٤٥٦")
		self.assertEqual((self._session().state, self._session().organization), ("active", org))

	def test_code_in_arabic_digits_keeps_the_chat_language(self):
		self._signup_until_code(unique("Gulf Homes"), f"{unique('digits')}@example.com")
		self.say("١٢٣ ٤٥٦")
		self.assertEqual(frappe.db.get_value("Aqar WhatsApp Session", self.profile, "language"), "en")

	def test_code_prompt_without_a_live_code_asks_to_resend(self):
		self._signup_until_code(unique("Gulf Homes"), f"{unique('stale')}@example.com")
		older_button = {"reply_id": "000000:resend"}
		self.assertIn("I sent", self.say("Resend code", **older_button)[-1].message)
		frappe.db.set_value(
			"Aqar WhatsApp Session", self.profile, "code_expires", add_days(now_datetime(), -1)
		)
		out = self.say("Resend code", **older_button)
		self.assertNotIn("I sent", out[-1].message)
		self.assertIn("Resend code", out[-1].message)

	def test_code_email_rate_limit(self):
		self.say("Hi")
		session = inbound.get_session(self.profile)
		email = f"{unique('rate')}@example.com"
		self.assertEqual(
			[onboarding.send_code(session, email) for _ in range(4)], [None, None, None, "code_limit"]
		)

	def test_code_email_that_cannot_be_sent_is_not_reported_as_sent(self):
		self.sendmail.side_effect = frappe.OutgoingEmailError
		self._signup_until_code(unique("Gulf Homes"), f"{unique('mail')}@example.com")
		self.assertEqual(self._replies()[-1].message, reply.TEXTS["en"]["email_failed"])
		self.assertEqual(self._session().state, "email")

	def test_existing_account_signup_offers_use_or_create(self):
		org, owner = make_org()
		name = unique("Gulf Homes")
		self._signup_until_code(name, owner)
		out = self.say("123456")
		self.assertEqual(out[-1].options, ["existing", "create"])
		self.tap("existing")
		self.assertEqual(self._session().organization, org)

		self.phone = self._new_phone()
		self._signup_until_code(name, owner)
		self.say("123456")
		self.tap("create")
		self.tap("accept")
		self.assertEqual(
			frappe.db.get_value("Aqar Membership", {"organization": name, "user": owner}, "role"), "owner"
		)
		self.assertEqual((self._session().organization, self._session().user), (name, owner))

	def test_declining_the_terms_creates_nothing(self):
		name = unique("Gulf Homes")
		self._signup_until_code(name, f"{unique('no')}@example.com")
		self.say("123456")
		out = self.tap("decline")
		self.assertFalse(frappe.db.exists("CRM Organization", name))
		self.assertEqual(self._session().state, "new")
		self.assertIn(reply.TEXTS["en"]["terms_declined"].split(",")[0], out[-1].message)

	def test_login_from_an_unlinked_number_signs_in_with_a_code(self):
		# Meeting 17.12.26, point 12.
		org, owner = make_org()
		self.say("Hi")
		out = self.say("login")
		self.assertIn(reply.TEXTS["en"]["login_start"].split(".")[0], out[-1].message)
		self.assertEqual((self._session().state, reply.get_state(inbound.get_session(self.profile)).mode), ("email", "link"))
		self.say(owner)
		out = self.say("123456")
		session = self._session()
		self.assertEqual((session.state, session.user, session.organization), ("active", owner, org))
		self.assertIn(LOGIN_LINK, out[-1].message)

	def test_link_mode_unknown_email_offers_retry_or_create(self):
		self._reach_code_step(f"{unique('nobody')}@example.com")
		out = self.say("123456")
		self.assertEqual(out[-1].options, ["retry_email", "create"])

	def test_platform_admin_email_asks_for_another_email(self):
		admin = make_user()
		frappe.get_doc("User", admin).add_roles("System Manager")
		name = unique("Lumina")
		self._signup_until_code(name, admin)
		out = self.say("123456")
		session = self._session()
		self.assertEqual((session.state, session.user), ("email", None))
		self.assertIn("admin account", out[-1].message)
		data = reply.get_state(inbound.get_session(self.profile))
		self.assertEqual((data.agency_name, data.verified_email), (name, None))

	def test_buyer_gets_public_site_link(self):
		frappe.db.set_single_value("Aqar Platform Settings", "public_site_url", "https://app.maxpro.qa")
		self.say("Hi")
		out = self.tap("buyer")
		self.assertIn("https://app.maxpro.qa", out[-1].message)

	def test_home_seeker_gets_a_sign_in_link_with_their_number(self):
		self.say("Hi")
		out = self.tap("buyer")
		self.assertIn("/en/sign-in?as=seeker&mobile=" + self.phone.replace("+", "%2B"), out[-1].message)
		self.assertEqual(self._session().state, "new")

	def test_owner_is_not_asked_for_a_company(self):
		email = f"{unique('owner')}@example.com"
		self.say("Hi")
		out = self.tap("signup")
		self.assertEqual(out[-1].options, ["landlord", "agency", "broker", "property-manager"])
		self.tap("landlord")
		self.assertEqual(self._session().state, "email")
		self.say(email)
		self.say("123456")
		self.tap("accept")
		session = self._session()
		self.assertEqual((session.state, session.user), ("active", email))
		kind = frappe.db.get_value("CRM Organization", session.organization, "custom_org_type")
		self.assertEqual(kind, "Private Landlord")

	def test_signup_records_consent_and_confirms_the_email(self):
		email = f"{unique('consent')}@example.com"
		self._signup_until_code(unique("Gulf Homes"), email)
		self.say("123456")
		self.tap("accept")
		rows = frappe.get_all("Aqar Consent", filters={"user": email, "granted": 1}, fields=["purpose", "source", "phone"])
		self.assertEqual({(r.purpose, r.source, r.phone) for r in rows},
			{("terms", "whatsapp", self.phone), ("privacy", "whatsapp", self.phone)})
		self.assertTrue(frappe.db.get_value("User", email, "custom_email_verified"))

	def test_number_signs_in_on_the_web_only_when_webhooks_are_signed(self):
		before = frappe.db.get_single_value("WA Settings", "webhook_secret")
		self.addCleanup(frappe.db.set_single_value, "WA Settings", "webhook_secret", before)
		for secret, expected in ((None, None), ("meta-app-secret", True)):
			with self.subTest(signed=bool(secret)):
				self.phone = self._new_phone()
				email = f"{unique('signed')}@example.com"
				frappe.db.set_single_value("WA Settings", "webhook_secret", secret)
				self._signup_until_code(unique("Gulf Homes"), email)
				self.say("123456")
				self.tap("accept")
				self.assertEqual(
					frappe.db.get_value("User", email, "custom_verified_mobile"), self.phone if expected else None
				)

	def test_stop_is_stored_as_a_withdrawn_consent(self):
		self.say("Hi")
		self.say("stop")
		row = frappe.db.get_value(
			"Aqar Consent", {"phone": self.phone, "purpose": "whatsapp_contact"}, ["granted", "source"], as_dict=True
		)
		self.assertEqual((row.granted, row.source), (0, "whatsapp"))

	def test_stop_pauses_until_start(self):
		self.say("Hi")
		self.say("stop")
		self.assertEqual(self.say("hello?"), [])
		self.assertTrue(self.say("start"))
		self.assertFalse(self._session().paused)

	def test_unlink_clears_session(self):
		self._link_existing()
		self.say("unlink")
		session = self._session()
		self.assertEqual((session.state, session.user, session.organization), ("new", None, None))

	def test_media_before_signup_asks_to_set_up_first(self):
		out = self.say("", media_id="m1", mime_type="image/jpeg")
		self.assertIn(reply.TEXTS["en"]["setup_first"], out[-1].message)

	def test_login_command_sends_fresh_link(self):
		self._link_existing()
		out = self.say("login")
		self.assertIn(LOGIN_LINK, out[-1].message)

	def test_stale_button_reasks_current_step(self):
		self.say("Hi")
		stale_id, title = self._option("link")
		self.tap("signup")
		out = self.say(title, reply_id=stale_id)
		self.assertEqual(self._session().state, "org_type")
		self.assertIn(reply.TEXTS["en"]["ask_org_type"], out[-1].message)

	def test_typed_button_title_counts_as_tap(self):
		self.say("Hi")
		self.say("get started")
		self.assertEqual(self._session().state, "org_type")

	def test_linked_sender_goes_to_agent(self):
		self._link_existing()
		self.say("2 bed apartment in The Pearl, 11,500 a month")
		self.agent.assert_called_once()

	def test_email_is_found_in_free_text(self):
		self.say("Hi")
		self.tap("link")
		uid = frappe.generate_hash(length=6)
		self.say(f"my email is Sara.{uid}@Example.com.")
		session = inbound.get_session(self.profile)
		self.assertEqual((session.state, reply.get_state(session).email), ("code", f"sara.{uid}@example.com"))

	def test_email_then_thanks_in_one_burst_sends_code(self):
		self.say("Hi")
		self.tap("link")
		self.burst(f"{unique('burst')}@example.com", "thanks")
		self.assertEqual(self._session().state, "code")

	def test_two_emails_are_refused(self):
		self.say("Hi")
		self.tap("link")
		out = self.say("a@example.com, b@example.com")
		self.assertEqual(self._session().state, "email")
		self.assertIn(reply.TEXTS["en"]["email_invalid"], out[-1].message)

	def test_code_typed_with_other_text_is_accepted(self):
		_org, owner = make_org()
		self._reach_code_step(owner)
		self.say("Code: 123-456")
		self.assertEqual(self._session().state, "active")

	def test_new_email_at_code_step_sends_a_new_code(self):
		self._reach_code_step(f"{unique('typo')}@example.con")
		fixed = f"{unique('fixed')}@example.com"
		self.say(fixed)
		session = inbound.get_session(self.profile)
		self.assertEqual((session.state, reply.get_state(session).email), ("code", fixed))

	def test_location_before_signup_asks_to_set_up_first(self):
		out = self.say("Lusail", latitude="25.43", longitude="51.49")
		self.assertIn(reply.TEXTS["en"]["setup_first"], out[-1].message)

	def test_start_without_pause_reasks_current_step(self):
		out = self.say("start")
		self.assertEqual(out[-1].options, ["signup", "link", "buyer"])
		self.assertNotIn(reply.TEXTS["en"]["resumed"], out[-1].message)

	def test_agency_name_the_database_cannot_store_asks_again(self):
		self.say("Hi")
		self.tap("signup")
		self.tap("agency")
		for name in ("<b>Gulf</b>", "G" * 141):
			out = self.say(name)
			self.assertEqual(self._session().state, "org_name")
			self.assertIn(reply.TEXTS["en"]["org_name_invalid"], out[-1].message)

	def test_invite_join_after_code(self):
		org, email, _invite = self._invite()
		self._reach_code_step(email)
		out = self.say("123456")
		self.assertEqual(out[-1].options, ["join", "not_now"])
		self.tap("join")
		member = frappe.db.get_value(
			"Aqar Membership", {"organization": org, "email": email}, ["status", "user"], as_dict=True
		)
		self.assertEqual((member.status, member.user), ("Active", email))
		self.assertEqual((self._session().organization, self._session().user), (org, email))

	def test_expired_invite_is_not_offered(self):
		org, email, _invite = self._invite(expired=True)
		self._reach_code_step(email)
		out = self.say("123456")
		self.assertEqual(out[-1].options, ["retry_email", "create"])
		self.assertIn(reply.TEXTS["en"]["invite_expired"].format(org=org), out[-1].message)

	def test_not_now_keeps_invite_pending(self):
		_org, email, invite = self._invite()
		self._reach_code_step(email)
		self.say("123456")
		out = self.tap("not_now")
		self.assertEqual(out[-1].options, ["retry_email", "create"])
		self.assertEqual(frappe.db.get_value("Aqar Membership", invite["id"], "status"), "Invited")

	def test_accept_invite_web_path_still_works(self):
		_org, email, invite = self._invite()
		token = invite["inviteUrl"].rsplit("/", 1)[1]
		frappe.set_user("Guest")
		with self.assertRaises(AqarValidationError):
			accept_invite(token=token)
		accept_invite(token=token, consents={"terms": True, "privacy": True, "marketing": False})
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Aqar Membership", invite["id"], "status"), "Active")
		user = frappe.db.get_value("User", {"email": email})
		self.assertEqual(
			{r.purpose: r.granted for r in frappe.get_all("Aqar Consent", {"user": user}, ["purpose", "granted"])},
			{"terms": 1, "privacy": 1, "marketing": 0},
		)

	def test_switch_agency_sets_default_and_context(self):
		org, owner = self._link_existing()
		other = create_organization_records(
			user=owner,
			email=owner,
			full_name="Owner",
			name=unique("Second"),
			name_ar="",
			organization_type="agency",
			country="QA",
		)
		frappe.db.set_value("User", owner, "custom_default_crm_organization", org)
		before = frappe.db.get_value("Aqar WhatsApp Session", self.profile, "context_start")
		out = self.say("switch agency")
		self.assertEqual(out[-1].options, [f"switch:{other}"])
		self.tap(f"switch:{other}")
		session = frappe.db.get_value(
			"Aqar WhatsApp Session", self.profile, ["organization", "context_start"], as_dict=True
		)
		self.assertEqual(session.organization, other)
		self.assertGreater(session.context_start, before)
		self.assertEqual(frappe.db.get_value("User", owner, "custom_default_crm_organization"), other)
		self.agent.assert_not_called()

	def test_reverify_after_30_days(self):
		_org, owner = self._link_existing()
		frappe.db.set_value("Aqar WhatsApp Session", self.profile, "last_seen", add_days(now_datetime(), -31))
		verified_before = frappe.db.get_value("Aqar WhatsApp Session", self.profile, "verified_at")
		out = self.say("2 bed in The Pearl, 11,500 a month")
		self.assertEqual(self._session().state, "code")
		self.assertNotIn(owner, out[-1].message)
		self.agent.assert_not_called()
		self.say("123456")
		session = frappe.db.get_value(
			"Aqar WhatsApp Session", self.profile, ["state", "verified_at"], as_dict=True
		)
		self.assertEqual(session.state, "active")
		self.assertGreater(session.verified_at, verified_before)
		carried = self.agent.call_args.args[1]
		self.assertEqual([msg.message for msg in carried], ["2 bed in The Pearl, 11,500 a month"])

	def test_stop_and_start_do_not_skip_reverification(self):
		self._link_existing()
		frappe.db.set_value("Aqar WhatsApp Session", self.profile, "last_seen", add_days(now_datetime(), -31))
		self.say("stop")
		self.say("are you there?")
		self.say("start")
		self.assertEqual(self._session().state, "code")
		self.assertNotIn("whatsapp_login", self.say("login")[-1].message)

	def test_verified_email_expires_after_a_day_of_silence(self):
		_org, owner = make_org()
		self._signup_until_code(unique("Gulf Homes"), owner)
		self.say("123456")
		self.assertEqual(self._session().state, "decide")
		frappe.db.set_value("Aqar WhatsApp Session", self.profile, "last_seen", add_days(now_datetime(), -2))
		out = self.say("hi")
		self.assertEqual(self._session().state, "new")
		self.assertEqual(out[-1].options, ["signup", "link", "buyer"])

	def test_smart_fill_skips_answered_steps(self):
		name = unique("Gulf Homes")
		self._smart_fill({"agency_name": name, "org_type": "property-manager"})
		out = self.say(f"Ahmed here from {name}, we are brokers in Doha")
		data = reply.get_state(inbound.get_session(self.profile))
		self.assertEqual(self._session().state, "email")
		self.assertEqual((data.agency_name, data.org_type), (name, "property-manager"))
		self.assertIn(reply.TEXTS["en"]["ask_email"].split("{")[0], out[-1].message)

	def test_smart_fill_once_per_day(self):
		fill = self._smart_fill({"agency_name": unique("Gulf Homes"), "org_type": "property-manager"})
		self.say("Ahmed here from Gulf Homes, we are brokers in Doha")
		self.say("cancel")
		self.say("Ahmed here from Gulf Homes, we are brokers in Doha")
		self.assertEqual(fill.call_count, 1)
		self.assertEqual(self._session().state, "new")

	def test_property_in_first_message_continues_after_signup(self):
		name = unique("Gulf Homes")
		email = f"{unique('ahmed')}@example.com"
		self._smart_fill({"agency_name": name, "org_type": "property-manager", "has_property": True})
		first = f"Ahmed, {name} brokerage, {email} - villa Lusail 3 bed 15k"
		self.say(first)
		self.assertEqual(self._session().state, "code")
		self.say("123456")
		self.tap("accept")
		self.assertEqual(self._session().organization, name)
		carried = self.agent.call_args.args[1]
		self.assertEqual([msg.message for msg in carried], [first])
		context_start = frappe.db.get_value("Aqar WhatsApp Session", self.profile, "context_start")
		self.assertEqual(context_start, carried[0].creation)
