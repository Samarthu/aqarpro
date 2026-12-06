from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import frappe
from frappe.auth import CookieManager
from frappe.tests import IntegrationTestCase
from werkzeug.wrappers import Response

from aqarpro.api.organizations import signup
from aqarpro.api.session import login_with_code, make_login_link, request_login_code, whatsapp_login
from aqarpro.tests.factory import make_org, make_user
from aqarpro.utils.errors import AqarConflictError

CODE = "424242"


class TestLoginLink(IntegrationTestCase):
	def setUp(self):
		self.login_manager = MagicMock()
		patcher = patch.object(frappe.local, "login_manager", self.login_manager, create=True)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(setattr, frappe.local, "response", frappe._dict())
		self.addCleanup(frappe.cache.delete_keys, "aqar_wa_rate:login-code")

	def _open(self, link_or_key: str) -> frappe._dict:
		key = parse_qs(urlparse(link_or_key).query).get("key", [link_or_key])[0]
		frappe.local.response = frappe._dict()
		whatsapp_login(key=key)
		return frappe.local.response

	def test_login_link_signs_in_once(self):
		user = make_user()
		link = make_login_link(user, None, "/en/workspace/inventory/P1")
		response = self._open(link)
		self.login_manager.login_as.assert_called_once_with(user)
		self.assertEqual((response.type, response.location), ("redirect", "/en/workspace/inventory/P1"))
		response = self._open(link)
		self.login_manager.login_as.assert_called_once()
		self.assertEqual((response.type, response.location), ("redirect", "/en/link-expired"))

	def _stale_session_cookies(self) -> CookieManager:
		# A request carrying an expired session queues the session cookies for deletion, and Frappe deletes
		# after it sets, so the fresh sid would be wiped and the member land on sign-in.
		cookies = CookieManager()
		patcher = patch.object(frappe.local, "cookie_manager", cookies, create=True)
		patcher.start()
		self.addCleanup(patcher.stop)
		cookies.delete_cookie(["full_name", "user_id", "sid", "user_image", "system_user"])
		self.login_manager.login_as.side_effect = lambda user: cookies.set_cookie(
			"sid", "fresh-sid", httponly=True
		)
		return cookies

	def _last_sid(self, cookies: CookieManager) -> str:
		response = Response()
		cookies.flush_cookies(response)
		return [header for header in response.headers.getlist("Set-Cookie") if header.startswith("sid=")][-1]

	def test_login_link_survives_a_stale_session_cookie(self):
		cookies = self._stale_session_cookies()
		self._open(make_login_link(make_user(), None, "/en/workspace"))
		self.assertTrue(self._last_sid(cookies).startswith("sid=fresh-sid"))

	def test_login_link_sets_default_org(self):
		org, owner = make_org()
		frappe.db.set_value("User", owner, "custom_default_crm_organization", None)
		self.addCleanup(setattr, frappe.local.flags, "commit", False)
		self._open(make_login_link(owner, org, "/en/workspace"))
		self.assertEqual(frappe.db.get_value("User", owner, "custom_default_crm_organization"), org)
		self.assertTrue(frappe.local.flags.commit, "a GET request is rolled back unless flags.commit is set")

	def test_login_link_rejects_absolute_redirect(self):
		user = make_user()
		frappe.cache.set_value(
			"aqar_wa_login:evil-key",
			{"user": user, "organization": None, "path": "https://evil.example"},
			expires_in_sec=60,
		)
		self.assertEqual(self._open("evil-key").location, "/en/workspace")
		self.assertIn("key=", make_login_link(user, None, "//evil.example"))
		self.assertEqual(self._open(make_login_link(user, None, "//evil.example")).location, "/en/workspace")

	def test_login_link_url_uses_public_site_url(self):
		frappe.db.set_single_value("Aqar Platform Settings", "public_site_url", "https://app.maxpro.qa/")
		link = make_login_link(make_user(), None, "/en/workspace")
		self.assertTrue(
			link.startswith("https://app.maxpro.qa/frappe/api/method/aqarpro.api.session.whatsapp_login?key=")
		)

	def test_login_link_refuses_disabled_user(self):
		user = make_user()
		link = make_login_link(user, None, "/en/workspace")
		frappe.db.set_value("User", user, "enabled", 0)
		self.assertEqual(self._open(link).location, "/en/link-expired")
		self.login_manager.login_as.assert_not_called()

	def test_login_link_refuses_platform_admin(self):
		self.assertEqual(self._open(make_login_link("Administrator", None, "/ar/workspace")).location, "/ar/link-expired")
		self.login_manager.login_as.assert_not_called()

	# ------------------------------------------------- sign in with an emailed code

	def _request_code(self, email: str) -> MagicMock:
		"""Ask for a code (always CODE here) and return the mocked email sender."""
		with (
			patch("aqarpro.assistant.onboarding._new_code", return_value=CODE),
			patch("aqarpro.assistant.onboarding._email", return_value=True) as send,
		):
			self.assertEqual(request_login_code(email), {"ok": True})
		return send

	def _refused(self, email: str, code: str) -> None:
		with self.assertRaises(frappe.AuthenticationError):
			login_with_code(email, code)

	def test_code_signs_in_once(self):
		user = make_user()
		send = self._request_code(f" {user.upper()} ")
		self.assertEqual(send.call_args.args[0], user)
		self.assertIn(CODE, send.call_args.args[2])
		self.assertEqual(login_with_code(user, "424 242"), {"ok": True})
		self.login_manager.login_as.assert_called_once_with(user)
		self._refused(user, CODE)

	def test_code_answers_unknown_emails_the_same_way(self):
		self._request_code("nobody.here@example.com").assert_not_called()
		self._refused("nobody.here@example.com", CODE)

	def test_code_refuses_platform_admin_and_disabled_user(self):
		self._request_code(frappe.db.get_value("User", "Administrator", "email")).assert_not_called()
		user = make_user()
		self._request_code(user)
		frappe.db.set_value("User", user, "enabled", 0)
		self._refused(user, CODE)
		self._request_code(user).assert_not_called()
		self.login_manager.login_as.assert_not_called()

	def test_five_wrong_codes_burn_the_code(self):
		user = make_user()
		self._request_code(user)
		for _ in range(5):
			self._refused(user, "000000")
		self._refused(user, CODE)
		self.login_manager.login_as.assert_not_called()

	def test_code_emails_are_rate_limited(self):
		user = make_user()
		for _ in range(3):
			self._request_code(user)
		with self.assertRaises(frappe.TooManyRequestsError):
			self._request_code(user)

	def test_code_sign_in_survives_a_stale_session_cookie(self):
		cookies = self._stale_session_cookies()
		user = make_user()
		self._request_code(user)
		login_with_code(user, CODE)
		self.assertTrue(self._last_sid(cookies).startswith("sid=fresh-sid"))

	def test_signup_with_existing_email_points_to_sign_in(self):
		user = make_user()
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.cache.delete_keys, "rl:")
		before = frappe.db.count("CRM Organization")
		with self.assertRaisesRegex(AqarConflictError, "already has an AqarPro account"):
			signup(email=user.upper(), full_name="Someone", password="a-long-password-1", organization_name=f"Dup {frappe.generate_hash(length=6)}")
		self.assertEqual(frappe.db.count("CRM Organization"), before)
