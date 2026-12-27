# ruff: noqa: RUF001 — Arabic reply text is intentional
"""Assistant replies: English and Arabic texts, and delivery through WA Message (retried once)."""

from __future__ import annotations

import re
import secrets

import frappe
from whatsapp.whatsapp.api.messages import _submit

from aqarpro.utils.command import safe_commit

TEXTS = {
	"en": {
		"error": "Something went wrong on our side. Please try again.",
		"welcome": "Hi{name} 👋 I'm AqarPro's AI assistant. I can set up your account and list your properties right here.",
		"btn_signup": "Get started",
		"btn_link": "I have an account",
		"btn_buyer": "Looking for a home",
		"buyer": "Save homes, get alerts and follow your enquiries on AqarPro. Your number is filled in: {url}",
		"setup_first": "Let's set up your account first, then send it again.",
		"ask_org_name": "What's your company called?",
		"org_name_invalid": "Please send a name between 2 and 140 characters.",
		"org_name_taken": "{name} is already on AqarPro. Please choose another name.",
		"ask_org_type": "Which describes you?",
		"btn_agency": "Agency",
		"btn_landlord": "Property owner",
		"btn_developer": "Developer",
		"btn_broker": "Freelancer",
		"btn_property-manager": "Property manager",
		"ask_email": "Your email for AqarPro?",
		"email_invalid": "That doesn't look like an email address. Please type it again.",
		"ask_code": "I sent a 6-digit code to {email}. Type it here. It expires in 10 minutes.",
		"ask_resend": "There's no active code for {email}. Tap *Resend code* to get a new one.",
		"btn_resend": "Resend code",
		"btn_change": "Change email",
		"code_wrong": "That code isn't right or has expired.",
		"code_locked": "Too many wrong codes. Please try again in an hour.",
		"code_limit": "Too many codes were requested. Please try again in an hour.",
		"email_failed": "I couldn't send the email just now. Please try again in a few minutes.",
		"account_unavailable": "This account can't be used with the WhatsApp assistant. Please use AqarPro on the web.",
		"admin_email": "This email belongs to an admin account, which can't be used on WhatsApp. Please use a different email.",
		"existing_choice": "Welcome back! You already have access to {org}.",
		"btn_existing": "Use {org}",
		"btn_create_named": "Create {agency}",
		"no_account": "There's no AqarPro account for {email} yet.",
		"no_agency": "Your AqarPro account isn't part of an agency yet.",
		"btn_retry_email": "Try another email",
		"btn_create": "Create new agency",
		"created": "Done ✅ {org} is ready (Starter trial).\nOpen AqarPro: {link}\n"
		"The link works once, for 15 minutes. Send *login* for a new one.",
		"linked": "Done ✅ You're connected to {org}.\nOpen AqarPro: {link}\n"
		"The link works once, for 15 minutes. Send *login* for a new one.",
		"hint_first": "Now send your first property: type it, send a voice note, or photos.",
		"hint_any": "Send a property any time: type it, send a voice note, or photos.",
		"understood": "Got it: {details}.",
		"terms": "By continuing you accept the Terms and Privacy policy: {terms}",
		"ask_terms": "Last step: please read the Terms and Privacy policy: {terms}\nTap *I accept* to create your account.",
		"btn_accept": "I accept",
		"btn_decline": "Don't accept",
		"terms_declined": "No problem, nothing was created. Send *start* when you're ready.",
		"login_start": "Let's sign you in. Send the email of your AqarPro account and I'll send you a code.",
		"invite_offer": "You're invited to join {org} as {role}.",
		"btn_join": "Join",
		"btn_not_now": "Not now",
		"invite_expired": "Your invitation to {org} has expired. Ask your manager to send a new one.",
		"switch_ask": "You're working in {org}. Which agency do you want to switch to?",
		"switch_none": "{org} is your only agency.",
		"switched": "Switched to {org} ✅",
		"reverify": "It's been a while. To keep your account safe, please confirm it's you.",
		"reverified": "Thanks, you're verified ✅",
		"login_link": "Open AqarPro: {link}\nThe link works once, for 15 minutes.",
		"not_linked": "This number isn't linked to a AqarPro account yet.",
		"new_property": "OK, a new property. Send its details: type them, send a voice note, or photos.",
		"unlinked": "This number is no longer linked to AqarPro. Send hi to start again.",
		"paused": "Paused. I won't reply until you send *start*.",
		"resumed": "Welcome back 👋",
		"cancelled": "Cancelled.",
		"assistant_offline": "The AI assistant is switched off right now. You can add properties in AqarPro: {url}",
		"assistant_unavailable": "I couldn't finish that because the AI service isn't responding. "
		"Please try again in a few minutes, or use AqarPro: {url}",
		"allowance_used": "{org} has used this month's WhatsApp assistant messages. "
		"You can keep working in AqarPro: {url}",
		"turn_limit": "You've sent a lot of messages this hour. Please wait a little, then try again.",
		"member_inactive": "Your access to {org} isn't active, so I can't change its properties. "
		"Send *switch agency* or *help*.",
		"agent_stopped": "I stopped there because it was taking too long. Anything already saved is kept. "
		"Send your next message to carry on.",
		"review_link": "Open it in AqarPro: {link}\nThe link works once, for 15 minutes.",
		"card_property": "Property",
		"card_rent": "for rent",
		"card_sale": "for sale",
		"card_price": "QAR {price}",
		"card_month": " / month",
		"card_year": " / year",
		"card_beds": "{n} bed",
		"card_baths": "{n} bath",
		"card_area": "{n} m²",
		"card_permit": "Permit: {permit}",
		"card_parking": "Parking: {value}",
		"card_contractTerm": "Contract: {value}",
		"card_acType": "AC: {value}",
		"card_kitchen": "Kitchen: {value}",
		"card_commission": "Commission: {value}",
		"card_utilities": "Kahramaa: {value}",
		"card_buildingType": "{value}",
		"card_deposit": "Deposit: QAR {value}",
		"card_photos": "Photos: {count} — {rooms}",
		"card_room_count": "{room} ×{n}",
		"card_floor_plan": "Floor plan ✓",
		"card_missing": "Still missing: {items}",
		"reminder_onboarding": "👋 You were setting up AqarPro — let's finish, it takes a minute.",
		"reminder_property": "👋 Your listing *{title}* is still a draft. Still missing: {items}.\nSend them here and I'll finish it, or send *new property* to start another.",
		"reminder_untitled": "your property",
		"card_complete": "Nothing missing — review it in AqarPro.",
		"copy_header": "📝 *Proposed listing text* (not saved yet)",
		"copy_header_saved": "📝 *Listing text* (saved ✅)",
		"copy_title_en": "*English title:*",
		"copy_description_en": "*English description:*",
		"copy_title_ar": "*Arabic title:*",
		"copy_description_ar": "*Arabic description:*",
		"media_cap": "I took the first 12 photos or files. Please send the rest in another message.",
		"media_failed": "I couldn't download one of your files. Please send it again.",
		"send_photos": "I can only use photos (JPG, PNG or WebP) and PDF floor plans. Please send photos instead.",
		"voice_failed": "I couldn't understand the voice note. Please type it instead.",
		"help": "Send a property as text, a voice note or photos. Commands: *login*, *new property*, "
		"*switch agency*, *unlink*, *stop*.",
		"support": "Support: {contact}",
		"code_email_subject": "Your AqarPro code",
		"code_email_body": "Your AqarPro WhatsApp code is {code}. It expires in 10 minutes. "
		"If you didn't ask for it, ignore this email.",
		"linked_email_subject": "A WhatsApp number was linked to your AqarPro account",
		"linked_email_body": "The WhatsApp number ending in {last4} was linked to your AqarPro account. "
		"If this wasn't you, contact AqarPro support right away.",
		"lead_alert": "🔔 New lead for {org}: {name}\nPhone: {phone}\nProperty: {property}\nSource: {source}\n"
		"Open your leads in AqarPro: {url}",
	},
	"ar": {
		"error": "حدث خطأ من جهتنا. يرجى المحاولة مرة أخرى.",
		"welcome": "مرحبًا{name} 👋 أنا مساعد عقار برو الذكي. أستطيع إعداد حسابك وإضافة عقاراتك هنا مباشرة.",
		"btn_signup": "ابدأ الآن",
		"btn_link": "لدي حساب",
		"btn_buyer": "أبحث عن منزل",
		"buyer": "احفظ المنازل واستلم التنبيهات وتابع استفساراتك في عقار برو. رقمك مُدخل مسبقًا: {url}",
		"setup_first": "لنُعدّ حسابك أولًا، ثم أرسلها مرة أخرى.",
		"ask_org_name": "ما اسم شركتك؟",
		"org_name_invalid": "أرسل اسمًا بين 2 و140 حرفًا.",
		"org_name_taken": "الاسم {name} مستخدم في عقار برو. اختر اسمًا آخر.",
		"ask_org_type": "أيّ وصف يناسبك؟",
		"btn_agency": "وكالة",
		"btn_landlord": "مالك عقار",
		"btn_developer": "مطوّر عقاري",
		"btn_broker": "مستقل",
		"btn_property-manager": "مدير عقارات",
		"ask_email": "ما بريدك الإلكتروني لعقار برو؟",
		"email_invalid": "هذا لا يبدو بريدًا إلكترونيًا صحيحًا. اكتبه مرة أخرى.",
		"ask_code": "أرسلت رمزًا من 6 أرقام إلى {email}. اكتبه هنا. صلاحيته 10 دقائق.",
		"ask_resend": "لا يوجد رمز صالح الآن للبريد {email}. اضغط *إعادة إرسال الرمز* لإرسال رمز جديد.",
		"btn_resend": "إعادة إرسال الرمز",
		"btn_change": "تغيير البريد",
		"code_wrong": "الرمز غير صحيح أو انتهت صلاحيته.",
		"code_locked": "محاولات خاطئة كثيرة. حاول مرة أخرى بعد ساعة.",
		"code_limit": "طُلبت رموز كثيرة. حاول مرة أخرى بعد ساعة.",
		"email_failed": "تعذّر إرسال البريد الآن. حاول مرة أخرى بعد بضع دقائق.",
		"account_unavailable": "لا يمكن استخدام هذا الحساب مع مساعد واتساب. استخدم عقار برو على الويب.",
		"admin_email": "هذا البريد لحساب مسؤول ولا يمكن استخدامه في واتساب. استخدم بريدًا آخر.",
		"existing_choice": "أهلًا بعودتك! لديك وصول إلى {org}.",
		"btn_existing": "استخدم {org}",
		"btn_create_named": "إنشاء {agency}",
		"no_account": "لا يوجد حساب في عقار برو للبريد {email} بعد.",
		"no_agency": "حسابك في عقار برو غير مرتبط بوكالة بعد.",
		"btn_retry_email": "بريد آخر",
		"btn_create": "إنشاء وكالة جديدة",
		"created": "تم ✅ أصبحت {org} جاهزة (تجربة Starter).\nافتح عقار برو: {link}\n"
		"الرابط يعمل مرة واحدة لمدة 15 دقيقة. أرسل *دخول* للحصول على رابط جديد.",
		"linked": "تم ✅ أنت متصل بـ {org}.\nافتح عقار برو: {link}\n"
		"الرابط يعمل مرة واحدة لمدة 15 دقيقة. أرسل *دخول* للحصول على رابط جديد.",
		"hint_first": "أرسل الآن أول عقار: اكتب تفاصيله أو أرسل رسالة صوتية أو صورًا.",
		"hint_any": "أرسل عقارًا في أي وقت: اكتب تفاصيله أو أرسل رسالة صوتية أو صورًا.",
		"understood": "تمام: {details}.",
		"terms": "بالمتابعة توافق على الشروط وسياسة الخصوصية: {terms}",
		"ask_terms": "الخطوة الأخيرة: اقرأ الشروط وسياسة الخصوصية: {terms}\nاضغط *أوافق* لإنشاء حسابك.",
		"btn_accept": "أوافق",
		"btn_decline": "لا أوافق",
		"terms_declined": "لا مشكلة، لم يُنشأ أي شيء. أرسل *ابدأ* عندما تكون جاهزًا.",
		"login_start": "لنسجّل دخولك. أرسل البريد الإلكتروني لحسابك في عقار برو وسأرسل لك رمزًا.",
		"invite_offer": "أنت مدعو للانضمام إلى {org} بدور {role}.",
		"btn_join": "انضمام",
		"btn_not_now": "ليس الآن",
		"invite_expired": "انتهت صلاحية دعوتك إلى {org}. اطلب من مديرك إرسال دعوة جديدة.",
		"switch_ask": "أنت تعمل الآن في {org}. إلى أي وكالة تريد الانتقال؟",
		"switch_none": "{org} هي وكالتك الوحيدة.",
		"switched": "تم الانتقال إلى {org} ✅",
		"reverify": "مر وقت منذ آخر رسالة. لحماية حسابك، يرجى تأكيد هويتك.",
		"reverified": "شكرًا، تم التحقق ✅",
		"login_link": "افتح عقار برو: {link}\nالرابط يعمل مرة واحدة لمدة 15 دقيقة.",
		"not_linked": "هذا الرقم غير مرتبط بحساب في عقار برو بعد.",
		"new_property": "حسنًا، عقار جديد. أرسل تفاصيله: اكتبها أو أرسل رسالة صوتية أو صورًا.",
		"unlinked": "لم يعد هذا الرقم مرتبطًا بعقار برو. أرسل مرحبا للبدء من جديد.",
		"paused": "تم الإيقاف. لن أرد حتى ترسل *ابدأ*.",
		"resumed": "أهلًا بعودتك 👋",
		"cancelled": "تم الإلغاء.",
		"assistant_offline": "مساعد الذكاء الاصطناعي متوقف حاليًا. يمكنك إضافة العقارات في عقار برو: {url}",
		"assistant_unavailable": "تعذر إكمال طلبك لأن خدمة الذكاء الاصطناعي لا تستجيب. "
		"حاول مرة أخرى بعد بضع دقائق، أو استخدم عقار برو: {url}",
		"allowance_used": "استهلكت {org} رسائل مساعد واتساب لهذا الشهر. يمكنك متابعة العمل في عقار برو: {url}",
		"turn_limit": "أرسلت رسائل كثيرة خلال هذه الساعة. انتظر قليلًا ثم حاول مرة أخرى.",
		"member_inactive": "وصولك إلى {org} غير نشط، لذلك لا يمكنني تعديل عقاراتها. "
		"أرسل *تغيير الوكالة* أو *مساعدة*.",
		"agent_stopped": "توقفت هنا لأن الأمر استغرق وقتًا طويلًا. ما حُفظ يبقى محفوظًا. أرسل رسالتك التالية للمتابعة.",
		"review_link": "افتحه في عقار برو: {link}\nالرابط يعمل مرة واحدة لمدة 15 دقيقة.",
		"card_property": "عقار",
		"card_rent": "للإيجار",
		"card_sale": "للبيع",
		"card_price": "{price} ر.ق",
		"card_month": " / شهر",
		"card_year": " / سنة",
		"card_beds": "غرف النوم: {n}",
		"card_baths": "الحمامات: {n}",
		"card_area": "{n} م²",
		"card_permit": "رقم التصريح: {permit}",
		"card_parking": "المواقف: {value}",
		"card_contractTerm": "العقد: {value}",
		"card_acType": "التكييف: {value}",
		"card_kitchen": "المطبخ: {value}",
		"card_commission": "العمولة: {value}",
		"card_utilities": "كهرماء: {value}",
		"card_buildingType": "{value}",
		"card_deposit": "التأمين: {value} ر.ق",
		"card_photos": "الصور: {count} — {rooms}",
		"card_room_count": "{room} ×{n}",
		"card_floor_plan": "مخطط الطابق ✓",
		"card_missing": "ما زال ناقصًا: {items}",
		"reminder_onboarding": "👋 كنت تُعد حسابك في عقار برو — لنُكمل، الأمر يستغرق دقيقة.",
		"reminder_property": "👋 إعلانك *{title}* ما زال مسودة. ما زال ناقصًا: {items}.\nأرسلها هنا وسأُكمله، أو أرسل *new property* لبدء عقار آخر.",
		"reminder_untitled": "عقارك",
		"card_complete": "لا شيء ناقص — راجعه في عقار برو.",
		"copy_header": "📝 *النص المقترح للإعلان* (لم يُحفظ بعد)",
		"copy_header_saved": "📝 *نص الإعلان* (تم الحفظ ✅)",
		"copy_title_en": "*العنوان بالإنجليزية:*",
		"copy_description_en": "*الوصف بالإنجليزية:*",
		"copy_title_ar": "*العنوان بالعربية:*",
		"copy_description_ar": "*الوصف بالعربية:*",
		"media_cap": "أخذت أول 12 صورة أو ملفًا. أرسل الباقي في رسالة أخرى.",
		"media_failed": "تعذر تنزيل أحد ملفاتك. أرسله مرة أخرى من فضلك.",
		"send_photos": "يمكنني استخدام الصور (JPG أو PNG أو WebP) ومخططات الطوابق بصيغة PDF فقط. أرسل صورًا بدلًا من ذلك.",
		"voice_failed": "لم أتمكن من فهم الرسالة الصوتية. اكتبها من فضلك.",
		"help": "أرسل العقار نصًا أو رسالة صوتية أو صورًا. الأوامر: *دخول*، *عقار جديد*، "
		"*تغيير الوكالة*، *إلغاء الربط*، *توقف*.",
		"support": "الدعم: {contact}",
		"code_email_subject": "رمز عقار برو",
		"code_email_body": "رمز واتساب الخاص بك في عقار برو هو {code}. صلاحيته 10 دقائق. "
		"إذا لم تطلبه فتجاهل هذه الرسالة.",
		"linked_email_subject": "تم ربط رقم واتساب بحسابك في عقار برو",
		"linked_email_body": "تم ربط رقم واتساب المنتهي بـ {last4} بحسابك في عقار برو. "
		"إذا لم تكن أنت فتواصل مع دعم عقار برو فورًا.",
		"lead_alert": "🔔 عميل محتمل جديد لـ {org}: {name}\nالهاتف: {phone}\nالعقار: {property}\nالمصدر: {source}\n"
		"افتح العملاء في عقار برو: {url}",
	},
}

TEXT_LIMIT = 4096
INTERACTIVE_TEXT_LIMIT = 1024
BUTTON_TITLE_LIMIT = 20
ROOM_NAMES_AR = {
	"Living room": "غرفة المعيشة",
	"Bedroom": "غرفة نوم",
	"Bathroom": "حمام",
	"Kitchen": "مطبخ",
	"Exterior": "الواجهة",
	"Floor plan": "مخطط الطابق",
	"Other": "أخرى",
}
PROPERTY_TYPES_AR = {
	"Apartment": "شقة",
	"Villa": "فيلا",
	"Townhouse": "تاون هاوس",
	"Penthouse": "بنتهاوس",
	"Compound": "فيلا في مجمع سكني",
	"Commercial office": "مكتب تجاري",
	"Studio": "استوديو",
	"Land": "أرض",
}
FURNISHING_AR = {"Furnished": "مفروش", "Semi-furnished": "شبه مفروش", "Unfurnished": "غير مفروش"}
OVERVIEW_AR = {
	"None": "لا يوجد",
	"Street": "في الشارع",
	"Shared": "مشتركة",
	"Dedicated covered": "مخصصة مغطاة",
	"Dedicated open": "مخصصة مكشوفة",
	"Monthly": "شهري",
	"6 months": "6 أشهر",
	"Annual": "سنوي",
	"Flexible": "مرن",
	"Central": "مركزي",
	"Split": "سبليت",
	"Window": "شباك",
	"Open": "مفتوح",
	"Closed": "مغلق",
	"Half month": "نصف شهر",
	"One month": "شهر واحد",
	"Other": "أخرى",
	"Included": "مشمولة",
	"Not included": "غير مشمولة",
	"Capped": "بحد أقصى",
	"Apartment building": "مبنى شقق",
	"Tower": "برج",
	"Compound": "مجمع سكني",
	"Villa": "فيلا",
	"Standalone": "مستقل",
}
# Arabic copy is optional, so it never appears here.
MISSING_LABELS = {
	"English property title": ("title", "العنوان"),
	"English description": ("description", "الوصف"),
	"Valid asking price": ("price", "السعر"),
	"Area and bathroom specifications": ("area and bathrooms", "المساحة والحمامات"),
	"Valid rental payment terms": ("payment terms", "شروط الدفع"),
	"City and district": ("city and district", "المدينة والمنطقة"),
	"Location coordinates": ("location pin", "موقع العقار"),
	"At least three categorized media assets": ("3 room photos", "3 صور للغرف"),
	"Permit number": ("permit number", "رقم التصريح"),
}
ROW_TITLE_LIMIT = 24
MAX_ROWS = 10
ARABIC = re.compile(r"[؀-ۿ]")
LATIN = re.compile(r"[A-Za-z]")
NOT_LANGUAGE = re.compile(r"\S+@\S+|https?://\S+|[\u0660-\u0669\u06f0-\u06f9]")


def t(session, key: str, **kw) -> str:
	text = TEXTS.get(session.language, TEXTS["en"]).get(key) or TEXTS["en"][key]
	return text.format(**kw) if kw else text


def detect_language(text: str, default: str | None = "en") -> str | None:
	"""Arabic when Arabic letters outnumber Latin ones; `default` when emails, links and digits leave no letters."""
	text = NOT_LANGUAGE.sub("", text or "")
	arabic, latin = len(ARABIC.findall(text)), len(LATIN.findall(text))
	if not arabic and not latin:
		return default
	return "ar" if arabic > latin else "en"


def get_state(session) -> frappe._dict:
	return frappe._dict(frappe.parse_json(session.state_data) or {})


def update_state(session, **values) -> frappe._dict:
	data = get_state(session)
	data.update(values)
	session.db_set("state_data", frappe.as_json(data), update_modified=False)
	return data


def send_text(session, text: str, ai: bool = False, **fields) -> str:
	"""`ai` marks text the model wrote; everything else reaches the model as an automatic AqarPro message."""
	return _deliver(session, text[:TEXT_LIMIT], custom_ai_reply=int(ai), **fields)


def send_buttons(session, text: str, buttons: list[tuple[str, str]], ai: bool = False) -> str:
	nonce = _new_nonce(session)
	titles = _titles([title for _value, title in buttons], BUTTON_TITLE_LIMIT)
	rows = [
		{"button_id": f"{nonce}:{value}", "title": title}
		for (value, _title), title in zip(buttons, titles, strict=True)
	]
	return _deliver(session, text[:INTERACTIVE_TEXT_LIMIT], interactive_buttons=rows, custom_ai_reply=int(ai))


def send_list(session, text: str, rows: list[tuple[str, str]]) -> str:
	nonce = _new_nonce(session)
	rows = rows[:MAX_ROWS]
	titles = _titles([title for _value, title in rows], ROW_TITLE_LIMIT)
	items = [
		{"list_item_id": f"{nonce}:{value}", "title": title}
		for (value, _title), title in zip(rows, titles, strict=True)
	]
	return _deliver(session, text[:INTERACTIVE_TEXT_LIMIT], interactive_list_items=items)


def _titles(titles: list[str], limit: int) -> list[str]:
	"""WhatsApp rejects a message whose option titles repeat, so a clashing title gets its position appended."""
	out = []
	for position, title in enumerate(titles, 1):
		fitted = _fit(title, limit)
		if fitted in out:
			suffix = f" {position}"
			fitted = _fit(title, limit - len(suffix)) + suffix
		out.append(fitted)
	return out


def _fit(title: str, limit: int) -> str:
	return title if len(title) <= limit else title[: limit - 1].rstrip() + "…"


def tapped(session, msg) -> str | None:
	"""The tapped value, or None when the tap belongs to an earlier step's buttons."""
	nonce, _, value = (msg.get("reply_id") or "").partition(":")
	return value if value and nonce == get_state(session).get("nonce") else None


def _new_nonce(session) -> str:
	nonce = secrets.token_hex(3)
	update_state(session, nonce=nonce)
	return nonce


def _deliver(session, text: str, **fields) -> str:
	"""Tries once more if the send failed, then commits: Meta's receipts for the message arrive within a second,
	and the webhook drops those for a message it can't see yet."""
	name = _submit_reply(session, text, fields)
	if frappe.db.get_value("WA Message", name, "status") == "Failed":
		name = _submit_reply(session, text, fields)
	safe_commit()
	return name


def _submit_reply(session, text: str, fields: dict) -> str:
	doc = frappe.get_doc(
		{
			"doctype": "WA Message",
			"direction": "Outgoing",
			"to": session.wa_profile,
			"whatsapp_account": frappe.db.get_value("WA Profile", session.wa_profile, "whatsapp_account"),
			"message": text,
			"reference_doctype": "Aqar WhatsApp Session",
			"reference_docname": session.name,
			**fields,
		}
	).insert(ignore_permissions=True)
	_submit(doc, "WhatsApp assistant reply failed")
	return doc.name
