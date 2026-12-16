from frappe.tests import UnitTestCase

from aqarpro.assistant import places


class TestPlaces(UnitTestCase):
	def test_known_district_gets_its_english_name_and_city(self):
		self.assertEqual(places.normalise({"district": "الوعب"}), {"district": "Al Waab", "city": "Doha"})
		self.assertEqual(
			places.normalise({"district": "fox hills"}), {"district": "Fox Hills", "city": "Lusail"}
		)
		self.assertEqual(places.normalise({"district": "Al-Sadd"}), {"district": "Al Sadd", "city": "Doha"})
		self.assertEqual(places.normalise({"district": "Pearl"}), {"district": "The Pearl", "city": "Doha"})

	def test_city_the_member_gave_is_kept(self):
		self.assertEqual(
			places.normalise({"district": "The Pearl", "city": "Lusail"}),
			{"district": "The Pearl", "city": "Lusail"},
		)
		self.assertEqual(places.normalise({"city": "الدوحة"}), {"city": "Doha"})

	def test_unknown_places_are_saved_as_typed(self):
		self.assertEqual(places.normalise({"district": "Umm Lekhba"}), {"district": "Umm Lekhba"})
		self.assertEqual(places.normalise({"beds": 2}), {"beds": 2})

	def test_arabic_names(self):
		self.assertEqual(
			[places.arabic(name) for name in ("Al Waab", "Doha", "Fox Hills", "Umm Lekhba", None)],
			["الوعب", "الدوحة", "فوكس هيلز", "Umm Lekhba", None],
		)

	def test_district_written_with_its_sub_area_still_gets_its_city(self):
		facts = places.normalise({"district": "the pearl, Porto Arabia"})
		self.assertEqual(facts, {"district": "The Pearl, Porto Arabia", "city": "Doha"})
		self.assertEqual(places.arabic(facts["district"]), "اللؤلؤة، بورتو أرابيا")
		self.assertEqual(
			places.normalise({"district": "اللؤلؤة، Viva Bahriya"}),
			{"district": "The Pearl, Viva Bahriya", "city": "Doha"},
		)
		self.assertEqual(places.normalise({"district": "Umm Lekhba, Doha"}), {"district": "Umm Lekhba, Doha"})
