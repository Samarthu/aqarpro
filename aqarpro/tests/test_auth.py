"""AQP-UJ-001: one sign-in flow for new and known people, codes, two-step sign-in, and the person's own account."""

import secrets
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import frappe
import pyotp
from frappe.tests import IntegrationTestCase
from frappe.utils.password import check_password, set_encrypted_password

from aqarpro.api import account, auth, social
from aqarpro.api.onboarding import build_checklist
from aqarpro.api.project import create as create_project
from aqarpro.tests.factory import make_org, make_user, unique
from aqarpro.utils import identity, one_time_code, two_factor
from aqarpro.utils.errors import AqarConflictError, AqarForbiddenError, AqarUnavailableError, AqarValidationError

CODE = "424242"
TERMS = {"terms": True, "privacy": True}


class AuthCase(IntegrationTestCase):
	def setUp(self):
		self.login_manager = MagicMock()
		self.login_manager.login_as.side_effect = self._login_as
		self._patch_object(frappe.local, "login_manager", self.login_manager, create=True)
		self._patch("aqarpro.utils.one_time_code.new_code", return_value=CODE)
		self.deliver = self._patch("aqarpro.utils.one_time_code._deliver", return_value=True)
		self._patch("aqarpro.utils.one_time_code.mobile_available", return_value=True)
		self.clear_sessions = self._patch("aqarpro.api.auth.clear_sessions")
		self._patch("aqarpro.api.account.clear_sessions")
		self._clear_cache()
		self.addCleanup(self._clear_cache)
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.aqar_second_step_done = None

	def _login_as(self, user):
		manager = MagicMock(user=user)
		two_factor.enforce(manager)  # the real `on_login` hook
		frappe.set_user(user)

	def _clear_cache(self):
		for prefix in ("aqar_code", "aqar_auth", "aqar_password", "aqar_2fa", "aqar_oauth", "aqar_new_org"):
			frappe.cache.delete_keys(prefix)

	def _patch(self, target, **kwargs):
		patcher = patch(target, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def _patch_object(self, *args, **kwargs):
		patcher = patch.object(*args, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def phone(self) -> str:
		return f"+9746{secrets.randbelow(10**7):07d}"

	def staff(self) -> str:
		frappe.set_user("Administrator")
		user = make_user()
		frappe.get_doc("User", user).add_roles("Aqar Platform Admin")
		frappe.set_user("Guest")
		return user

	def enter(self, identifier: str) -> dict:
		auth.start(identifier)
		return auth.verify(identifier, CODE)

	def join(self, identifier: str, **kwargs) -> dict:
		step = self.enter(identifier)
		self.assertEqual(step["status"], "new")
		return auth.complete(step["ticket"], **{"full_name": "Sara Ali", "consents": TERMS, **kwargs})


class TestJoining(AuthCase):
	def test_seeker_joins_with_a_mobile_number_and_no_email(self):
		phone = self.phone()
		out = self.join(phone.removeprefix("+974"), source_page="/en/favorites")
		self.assertEqual((out["status"], out["home"]), ("signed-in", "/account"))
		user = frappe.session.user
		self.assertTrue(identity.is_placeholder(user))
		row = frappe.db.get_value("User", user, ["user_type", "custom_verified_mobile", "mobile_no"], as_dict=True)
		self.assertEqual((row.user_type, row.custom_verified_mobile, row.mobile_no), ("Website User", phone, phone))
		self.assertNotIn("Sales User", frappe.get_roles(user))
		self.assertIsNone(account.get_account()["email"])
		consent = frappe.db.get_value(
			"Aqar Consent", {"user": user, "purpose": "terms"}, ["phone", "source_page", "policy_version"], as_dict=True
		)
		self.assertEqual((consent.phone, consent.source_page), (phone, "/en/favorites"))
		self.assertTrue(consent.policy_version)

	def test_the_same_number_signs_in_the_next_time(self):
		phone = self.phone()
		self.join(phone)
		user = frappe.session.user
		frappe.set_user("Guest")
		self.assertEqual(self.enter(phone)["status"], "signed-in")
		self.assertEqual(frappe.session.user, user)

	def test_terms_are_needed_and_marketing_is_only_what_was_ticked(self):
		step = self.enter(f"{unique('s')}@example.com")
		with self.assertRaises(AqarValidationError):
			auth.complete(step["ticket"], "Sara Ali", consents={"terms": True, "marketing": True})
		self.assertEqual(frappe.session.user, "Guest")
		auth.complete(step["ticket"], "Sara Ali", consents=TERMS)  # the mistake did not cost the ticket
		self.assertEqual(account.get_account()["choices"], {"marketing": False, "whatsapp_contact": False})

	def test_a_ticket_works_once(self):
		step = self.enter(f"{unique('s')}@example.com")
		auth.complete(step["ticket"], "Sara Ali", consents=TERMS)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.AuthenticationError):
			auth.complete(step["ticket"], "Sara Ali", consents=TERMS)

	def test_joining_needs_no_outside_exchange_rate(self):
		with patch("crm.api.exchange_rate._fetch_exchange_rate", side_effect=AssertionError("outside service called")):
			organization = frappe.get_doc({"doctype": "CRM Organization", "organization_name": f"Rate {frappe.generate_hash(length=8)}"})
			organization.insert(ignore_permissions=True)
		self.assertEqual((organization.currency, organization.exchange_rate), ("QAR", 1))

	def test_owner_needs_no_company_name_and_companies_do(self):
		email = f"{unique('owner')}@example.com"
		out = self.join(email, account_type="landlord", full_name="Khalid Al Thani")
		self.assertEqual(out["home"], "/workspace")
		org = frappe.get_doc("CRM Organization", out["organizationId"])
		self.assertTrue(org.organization_name.startswith("Khalid Al Thani"))
		self.assertEqual((org.custom_org_type, org.custom_verification_status), ("Private Landlord", "verification-pending"))
		self.assertEqual(frappe.db.get_value("User", email, "user_type"), "System User")
		steps = {s["id"]: s["done"] for s in build_checklist(org.name, email)["steps"]}
		self.assertTrue(steps["consent"])
		self.assertFalse(steps["contacts"], "the mobile number is not confirmed yet")

		frappe.set_user("Guest")
		step = self.enter(f"{unique('agency')}@example.com")
		with self.assertRaises(AqarValidationError):
			auth.complete(step["ticket"], "Noor Agency", consents=TERMS, account_type="agency")

	def test_two_owners_can_share_a_name(self):
		first = self.join(self.phone(), account_type="landlord", full_name="Same Name")
		frappe.set_user("Guest")
		second = self.join(self.phone(), account_type="landlord", full_name="Same Name")
		self.assertNotEqual(first["organizationId"], second["organizationId"])

	def test_developers_and_freelancers_can_join(self):
		# Meeting 17.12.26, point 4; point 5 was reversed on 27.12.26 (openspec 0035).
		step = self.enter(f"{unique('d')}@example.com")
		out = auth.complete(step["ticket"], "A Developer", consents=TERMS, account_type="developer", organization_name=unique("D"))
		org = frappe.get_doc("CRM Organization", out["organizationId"])
		self.assertEqual((org.custom_org_type, org.custom_verification_status), ("Developer", "verification-pending"))
		plan = frappe.db.get_value("Aqar Subscription", {"organization": org.name}, "plan")
		self.assertEqual(frappe.db.get_value("Aqar Subscription Plan", plan, "plan_code"), "developer")
		project = create_project(organization=org.name, facts={"nameEn": "First Tower"})
		self.assertIn("verification", project["missing"], "nothing is public before AqarPro checks the company")
		frappe.set_user("Guest")
		step = self.enter(f"{unique('b')}@example.com")
		out = auth.complete(step["ticket"], "A Freelancer", consents=TERMS, account_type="broker", organization_name=unique("B"))
		self.assertEqual(frappe.db.get_value("CRM Organization", out["organizationId"], "custom_org_type"), "Independent Broker")

	def test_seeker_becomes_an_advertiser_on_the_same_account(self):
		self.join(self.phone())
		user = frappe.session.user
		out = auth.become_advertiser("agency", organization_name=unique("Gulf"))
		self.assertEqual(frappe.session.user, user)
		self.assertEqual(
			frappe.db.get_value("Aqar Membership", {"organization": out["organizationId"], "user": user}, "role"), "owner"
		)
		self.assertIn("Sales User", frappe.get_roles(user))


class TestCodes(AuthCase):
	def test_same_answer_for_known_and_unknown(self):
		known, unknown = make_user(), f"{unique('x')}@example.com"
		self.assertEqual(auth.start(known).keys(), auth.start(unknown).keys())

	def test_resend_waits_a_minute_and_stops_after_five(self):
		email = f"{unique('r')}@example.com"
		auth.start(email)
		with self.assertRaisesRegex(frappe.TooManyRequestsError, "Wait"):
			auth.start(email)
		for _ in range(5):
			frappe.cache.delete_keys("aqar_code_wait")
			auth.start(email)
		frappe.cache.delete_keys("aqar_code_wait")
		with self.assertRaisesRegex(frappe.TooManyRequestsError, "15 minutes"):
			auth.start(email)

	def test_five_wrong_tries_burn_the_code(self):
		user = make_user()
		auth.start(user)
		for _ in range(5):
			with self.assertRaises(frappe.AuthenticationError):
				auth.verify(user, "000000")
		with self.assertRaises(frappe.AuthenticationError):
			auth.verify(user, CODE)
		self.assertEqual(frappe.session.user, "Guest")

	def test_a_code_works_once_and_in_arabic_digits(self):
		user = make_user()
		auth.start(user)
		self.assertEqual(auth.verify(user, "٤٢٤ ٢٤٢")["status"], "signed-in")
		frappe.set_user("Guest")
		with self.assertRaises(frappe.AuthenticationError):
			auth.verify(user, CODE)

	def test_staff_cannot_enter_with_a_code_alone(self):
		staff = self.staff()
		auth.start(staff)
		self.deliver.assert_not_called()
		with self.assertRaises(frappe.AuthenticationError):
			auth.verify(staff, CODE)

	def test_suspended_person_is_told_whom_to_contact(self):
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_support_contact", "help@aqarpro.test")
		user = make_user()
		frappe.db.set_value("User", user, "enabled", 0)
		with self.assertRaisesRegex(AqarForbiddenError, "help@aqarpro.test"):
			self.enter(user)

	def test_no_text_gateway_says_so(self):
		with patch("aqarpro.utils.one_time_code.mobile_available", return_value=False):
			with self.assertRaises(AqarUnavailableError):
				auth.start(self.phone())

	def test_bad_identifiers(self):
		for value in ("", "123", "not an email@", f"x@{identity.PLACEHOLDER_DOMAIN}"):
			with self.subTest(value), self.assertRaises(AqarValidationError):
				auth.start(value)


class TestPassword(AuthCase):
	def _with_password(self) -> str:
		self.join(f"{unique('p')}@example.com", password="correct horse battery")
		user = frappe.session.user
		frappe.set_user("Guest")
		return user

	def test_password_signs_in_and_five_misses_lock(self):
		user = self._with_password()
		self.assertEqual(auth.password_login(user, "correct horse battery")["status"], "signed-in")
		frappe.set_user("Guest")
		for _ in range(5):
			with self.assertRaises(frappe.AuthenticationError):
				auth.password_login(user, "wrong")
		with self.assertRaises(frappe.TooManyRequestsError):
			auth.password_login(user, "correct horse battery")
		self.assertEqual(self.enter(user)["status"], "signed-in", "a code still works while passwords are locked")

	def test_forgotten_password_is_replaced_after_a_code(self):
		user = self._with_password()
		self.enter(user)
		account.set_password("a brand new secret")
		check_password(user, "a brand new secret")
		self.assertEqual(self.clear_sessions.call_args.kwargs, {"user": user, "keep_current": True, "force": True})

	def test_changing_a_password_without_a_code_needs_the_old_one(self):
		user = self._with_password()
		auth.password_login(user, "correct horse battery")
		self._clear_cache()
		with self.assertRaises(AqarValidationError):
			account.set_password("a brand new secret", current_password="nope")
		account.set_password("a brand new secret", current_password="correct horse battery")


class TestTwoStep(AuthCase):
	def _turn_on(self) -> tuple[str, str, list[str]]:
		user = make_user()
		frappe.set_user(user)
		secret = account.begin_two_factor()["secret"]
		codes = account.confirm_two_factor(pyotp.TOTP(secret).now())["recoveryCodes"]
		frappe.cache.delete_keys("aqar_2fa")
		frappe.set_user("Guest")
		return user, secret, codes

	def test_code_then_app(self):
		user, secret, _codes = self._turn_on()
		step = self.enter(user)
		self.assertEqual((step["status"], frappe.session.user), ("second-step", "Guest"))
		now = pyotp.TOTP(secret).now()
		self.assertEqual(auth.second_step(step["ticket"], now)["status"], "signed-in")
		frappe.set_user("Guest")
		frappe.cache.delete_keys("aqar_code")
		again = self.enter(user)
		with self.assertRaises(frappe.AuthenticationError, msg="an app code works once"):
			auth.second_step(again["ticket"], now)

	def test_recovery_code_works_once(self):
		user, _secret, codes = self._turn_on()
		self.assertEqual(len(codes), 8)
		auth.second_step(self.enter(user)["ticket"], codes[0])
		self.assertEqual(frappe.session.user, user)
		frappe.set_user("Guest")
		frappe.cache.delete_keys("aqar_code")
		with self.assertRaises(frappe.AuthenticationError):
			auth.second_step(self.enter(user)["ticket"], codes[0])

	def test_no_other_door_skips_it(self):
		user, _secret, _codes = self._turn_on()
		frappe.flags.aqar_second_step_done = None
		with self.assertRaises(frappe.AuthenticationError):
			two_factor.enforce(MagicMock(user=user))

	def test_staff_must_set_it_up_where_required(self):
		staff = self.staff()
		frappe.utils.password.update_password(staff, "staff password 1")
		with self.change_settings_conf(aqarpro_require_staff_2fa=1):
			step = auth.password_login(staff, "staff password 1")
			self.assertEqual(step["status"], "enrol-second-step")
			out = auth.second_step(step["ticket"], pyotp.TOTP(step["secret"]).now())
		self.assertEqual((out["status"], len(out["recoveryCodes"])), ("signed-in", 8))

	def change_settings_conf(self, **values):
		return patch.dict(frappe.local.conf, values)


class TestAccount(AuthCase):
	def test_mobile_person_adds_an_email_and_keeps_everything(self):
		self.join(self.phone(), account_type="landlord")
		old = frappe.session.user
		org = frappe.db.get_value("Aqar Membership", {"user": old}, "organization")
		account.save_item("favourite", "AQ-1", title="Pearl flat")
		email = f"{unique('added')}@example.com"
		account.add_contact(email)
		account.confirm_contact(email, CODE)
		self.assertEqual(frappe.session.user, old)
		self.assertEqual(frappe.db.get_value("Aqar Membership", {"organization": org}, ["user", "email"]), (old, email))
		frappe.get_doc("User", old).save(ignore_permissions=True)
		self.assertEqual(identity.find_user("email", email), old)
		out = account.get_account()
		self.assertEqual((out["email"], out["emailVerified"], len(out["saved"])), (email, True, 1))

	def test_an_address_someone_left_can_be_used_by_another_person(self):
		first, second = (f"{unique(x)}@example.com" for x in ("left", "new"))
		self.join(first)
		moved = frappe.session.user
		account.add_contact(second)
		account.confirm_contact(second, CODE)
		frappe.set_user("Guest")
		self.join(first)
		self.assertNotEqual(frappe.session.user, moved)
		self.assertEqual(identity.real_email(frappe.session.user), first)
		self.assertEqual(identity.real_email(moved), second)

	def test_someone_elses_number_cannot_be_added(self):
		phone = self.phone()
		self.join(phone)
		frappe.set_user(make_user())
		with self.assertRaises(AqarConflictError):
			account.add_contact(phone)

	def test_stop_on_whatsapp_turns_the_choice_off(self):
		from aqarpro.utils.consent import record_consent

		phone = self.phone()
		self.join(phone, consents={**TERMS, "whatsapp_contact": True})
		self.assertTrue(account.get_account()["choices"]["whatsapp_contact"])
		record_consent(purpose="whatsapp_contact", granted=False, source="whatsapp", phone=phone)
		self.assertFalse(account.get_account()["choices"]["whatsapp_contact"])

	def test_enquiries_sent_before_joining_appear(self):
		from aqarpro.api.crm import intake_lead

		phone = self.phone()
		org, _owner = make_org()
		lead = intake_lead(org, source="WhatsApp", external_event_id=None, name="Sara", phone=phone)
		frappe.set_user("Guest")
		self.join(phone)
		self.assertEqual([e["id"] for e in account.get_account()["enquiries"]], [lead])

	def test_saved_items_belong_to_one_person(self):
		self.join(self.phone())
		account.save_item("favourite", "AQ-1")
		account.save_item("favourite", "AQ-1")
		account.save_item("search", "purpose=Rent", title="Rentals", details={"beds": 2}, alert=True)
		self.assertEqual(len(account.list_saved()), 2)
		account.remove_item("favourite", "AQ-1")
		self.assertEqual([i["kind"] for i in account.list_saved()], ["search"])
		frappe.set_user(make_user())
		self.assertEqual(account.list_saved(), [])


class TestSocial(AuthCase):
	def _person(self, **values):
		return {"provider": "google", "sub": frappe.generate_hash(length=12), "email": None, "full_name": "Mona", **values}

	def test_matching_email_links_and_the_account_id_signs_in_later(self):
		user = make_user()
		person = self._person(email=user)
		self.assertEqual(social.resolve(person)["status"], "signed-in")
		frappe.set_user("Guest")
		self.assertEqual(social.resolve({**person, "email": None})["status"], "signed-in")
		self.assertEqual(frappe.session.user, user)

	def test_new_person_still_gives_their_own_consent(self):
		person = self._person(email=f"{unique('g')}@example.com")
		step = social.resolve(person)
		self.assertEqual((step["status"], step["fullName"]), ("new", "Mona"))
		self.assertEqual(auth.resume(step["ticket"])["email"], person["email"])
		auth.complete(step["ticket"], "Mona", consents=TERMS)
		self.assertEqual(frappe.db.get_value("User", person["email"], "custom_google_sub"), person["sub"])

	def test_callback_needs_the_browser_that_started(self):
		frappe.cache.set_value(
			"aqar_oauth:st", {"provider": "google", "nonce": "n", "browser": "b", "next": "", "locale": "en"}
		)
		frappe.local.response = frappe._dict()
		self.addCleanup(setattr, frappe.local, "response", frappe._dict())
		with patch.object(frappe.local, "request", MagicMock(method="GET", cookies={"aqar_oauth": "other"}), create=True):
			social.callback(state="st", code="c")
		self.assertEqual(parse_qs(urlparse(frappe.local.response.location).query)["error"], ["expired"])

	def _google_settings(self, enable=1, client_id="a", client_secret="b"):
		frappe.db.set_single_value("Google Settings", {"enable": enable, "client_id": client_id})
		set_encrypted_password("Google Settings", "Google Settings", client_secret, "client_secret")

	def test_the_choice_made_before_leaving_comes_back(self):
		self._google_settings()
		for given, expected in (("landlord", ["landlord"]), ("advertise", ["advertise"]), ("admin", None)):
			frappe.local.response = frappe._dict()
			self.addCleanup(setattr, frappe.local, "response", frappe._dict())
			cookies = MagicMock()
			with patch.object(frappe.local, "cookie_manager", cookies, create=True):
				social.begin("google", next="/en/properties", joining_as=given)
			state = parse_qs(urlparse(frappe.local.response.location).query)["state"][0]
			browser = cookies.set_cookie.call_args.args[1]
			request = MagicMock(method="GET", cookies={"aqar_oauth": browser})
			with patch.object(frappe.local, "request", request, create=True):
				social.callback(state=state, error="access_denied")
			query = parse_qs(urlparse(frappe.local.response.location).query)
			self.assertEqual((query["error"], query["next"], query.get("as")), (["cancelled"], ["/en/properties"], expected))

	def test_buttons_wait_for_keys(self):
		with patch.dict(frappe.local.conf, {"aqarpro_apple": None}):
			self._google_settings(enable=0)
			self.assertEqual(social.configured_providers(), [])
			self._google_settings(client_id="")
			self.assertEqual(social.configured_providers(), [])
			self._google_settings()
			self.assertEqual(social.configured_providers(), ["google"])
			self.assertEqual(social._keys("google"), {"client_id": "a", "client_secret": "b"})

	def test_a_deadlock_is_tried_again_instead_of_failing_the_person(self):
		from aqarpro.utils import command

		calls = []

		def write():
			calls.append(1)
			if len(calls) < 3:
				raise frappe.QueryDeadlockError
			return "done"

		with patch.object(frappe.db, "rollback"), patch.object(command.time, "sleep"):
			self.assertEqual(command.retry_on_deadlock(write), "done")
			calls[:] = [1] * 10
			with patch.object(command, "DEADLOCK_TRIES", 2), self.assertRaises(frappe.QueryDeadlockError):
				command.retry_on_deadlock(lambda: (_ for _ in ()).throw(frappe.QueryDeadlockError()))

	def test_two_people_saving_at_once_both_succeed(self):
		from aqarpro.api import property as property_api
		from aqarpro.utils import command

		org, owner = make_org()
		frappe.set_user(owner)
		self.addCleanup(frappe.set_user, "Administrator")
		real, tries = frappe.new_doc, []

		def new_doc(doctype, *args, **kwargs):
			if doctype == "Aqar Property":
				tries.append(1)
				if len(tries) == 1:
					raise frappe.QueryDeadlockError
			return real(doctype, *args, **kwargs)

		with patch.object(frappe, "new_doc", new_doc), patch.object(frappe.db, "rollback"), patch.object(command.time, "sleep"):
			made = property_api.create(organization=org)
		self.assertGreater(len(tries), 1)
		self.assertEqual(frappe.get_all("Aqar Property", {"organization": org}, pluck="name"), [made["id"]])
		self.assertEqual(frappe.db.count("Aqar Audit Event", {"organization": org, "action": "property-created"}), 1)

	def test_codes_and_wrong_tries_survive_a_cache_clear(self):
		frappe.cache.set_value("aqar_auth_ticket:t", {"kind": "new"}, expires_in_sec=60)
		one_time_code._count("aqar_password_tries:email:x@example.com", 60)
		self.addCleanup(frappe.cache.delete_value, ["aqar_auth_ticket:t", "aqar_password_tries:email:x@example.com"])
		frappe.clear_cache()
		self.assertTrue(frappe.cache.get_value("aqar_auth_ticket:t"))
		self.assertEqual(one_time_code._count("aqar_password_tries:email:x@example.com", 60), 2)
