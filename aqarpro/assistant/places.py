"""Well-known Qatar places: one English name for every spelling (English or Arabic), and each district's city."""

from __future__ import annotations

import re

CITIES = {
	"Doha": "الدوحة",
	"Lusail": "لوسيل",
	"Al Wakrah": "الوكرة",
	"Al Rayyan": "الريان",
	"Al Khor": "الخور",
	"Umm Salal": "أم صلال",
}
# English name: (Arabic name, city, other spellings). Matching ignores case, spaces, hyphens and a leading al/the/ال.
DISTRICTS = {
	"Al Waab": ("الوعب", "Doha", ()),
	"The Pearl": ("اللؤلؤة", "Doha", ("The Pearl Qatar", "The Pearl Island", "جزيرة اللؤلؤة", "اللؤلؤة قطر")),
	"Porto Arabia": ("بورتو أرابيا", "Doha", ()),
	"Viva Bahriya": ("فيفا بحرية", "Doha", ()),
	"West Bay": ("الخليج الغربي", "Doha", ("ويست باي",)),
	"West Bay Lagoon": ("ويست باي لاجون", "Doha", ()),
	"Al Dafna": ("الدفنة", "Doha", ()),
	"Msheireb": ("مشيرب", "Doha", ("Musheireb", "Mushaireb", "Msheireb Downtown")),
	"Bin Mahmoud": ("بن محمود", "Doha", ("Fereej Bin Mahmoud", "Bin Mahmood", "فريج بن محمود")),
	"Al Sadd": ("السد", "Doha", ("Al Sad",)),
	"Old Airport": ("المطار القديم", "Doha", ()),
	"Al Mansoura": ("المنصورة", "Doha", ()),
	"Najma": ("النجمة", "Doha", ()),
	"Al Hilal": ("الهلال", "Doha", ()),
	"Al Muntazah": ("المنتزه", "Doha", ()),
	"Al Nasr": ("النصر", "Doha", ()),
	"Madinat Khalifa": ("مدينة خليفة", "Doha", ()),
	"Al Duhail": ("الدحيل", "Doha", ()),
	"Al Markhiya": ("المرخية", "Doha", ()),
	"Onaiza": ("عنيزة", "Doha", ()),
	"Al Messila": ("المسيلة", "Doha", ()),
	"Al Thumama": ("الثمامة", "Doha", ()),
	"Abu Hamour": ("أبو هامور", "Doha", ()),
	"Ain Khalid": ("عين خالد", "Doha", ()),
	"Al Mirqab": ("المرقاب", "Doha", ()),
	"Umm Ghuwailina": ("أم غويلينة", "Doha", ()),
	"Al Gharrafa": ("الغرافة", "Al Rayyan", ("Gharafa", "Al Gharafa")),
	"Fox Hills": ("فوكس هيلز", "Lusail", ()),
	"Lusail Marina": ("مارينا لوسيل", "Lusail", ("Marina District", "لوسيل مارينا")),
	"Al Erkyah": ("العركية", "Lusail", ("Erkiyah",)),
	"Qetaifan Island": ("جزيرة القطيفان", "Lusail", ("Qetaifan", "القطيفان")),
}
ARABIC_LETTER_VARIANTS = str.maketrans("أإآةى", "اااهي")
SEPARATORS = re.compile(r"\s*[,،]\s*")


def _key(name: str) -> str:
	key = re.sub(r"[^a-z0-9ء-غف-ي]", "", (name or "").lower().translate(ARABIC_LETTER_VARIANTS))
	return re.sub(r"^(al|el|the|ال)", "", key)


_CITY = {_key(spelling): english for english, arabic in CITIES.items() for spelling in (english, arabic)}
_DISTRICT = {
	_key(spelling): english
	for english, (arabic, _city, others) in DISTRICTS.items()
	for spelling in (english, arabic, *others)
}


def normalise(facts: dict) -> dict:
	"""Known districts and cities get their English names; a known district brings its city unless one was given.
	A district written with its sub-area ("The Pearl, Porto Arabia") counts by its known parts."""
	facts = dict(facts)
	parts = [part for part in SEPARATORS.split(facts.get("district") or "") if part]
	known = [_DISTRICT.get(_key(part)) for part in parts]
	if any(known):
		facts["district"] = ", ".join(name or part for name, part in zip(known, parts, strict=True))
		facts["city"] = facts.get("city") or DISTRICTS[next(filter(None, known))][1]
	if city := _CITY.get(_key(facts.get("city"))):
		facts["city"] = city
	return facts


def arabic(name: str | None) -> str | None:
	"""The Arabic name of a known district or city, part by part, else the name as saved."""
	if not name:
		return name
	return "، ".join(
		DISTRICTS[part][0] if part in DISTRICTS else CITIES.get(part, part) for part in SEPARATORS.split(name)
	)
