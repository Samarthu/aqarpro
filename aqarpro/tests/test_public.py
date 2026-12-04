import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api import public
from aqarpro.tests.factory import make_bot_account


class TestAssistantContact(IntegrationTestCase):
	def test_number_in_digits_only_while_the_assistant_is_on(self):
		make_bot_account()
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_whatsapp_number", "+974 5555-0101")
		self.assertEqual(public.get_assistant_contact(), {"whatsapp": "97455550101"})
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_enabled", 0)
		self.assertEqual(public.get_assistant_contact(), {"whatsapp": None})
