from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import frappe
from frappe.auth import CookieManager
from frappe.tests import IntegrationTestCase
from werkzeug.wrappers import Response

from aqarpro.api.session import make_login_link, whatsapp_login
from aqarpro.tests.factory import make_org, make_user

class TestLoginLink(IntegrationTestCase):
	def setUp(self):
		self.login_manager = MagicMock()
		patcher = patch.object(frappe.local, "login_manager", self.login_manager, create=True)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(setattr, frappe.local, "response", frappe._dict())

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

	def test_login_link_still_asks_for_the_second_step(self):
		user = make_user()
		frappe.db.set_value("User", user, "custom_two_factor_enabled", 1)
		response = self._open(make_login_link(user, None, "/ar/workspace"))
		self.login_manager.login_as.assert_not_called()
		self.assertTrue(response.location.startswith("/ar/sign-in?ticket="))
		self.assertIn("step=second-step", response.location)
