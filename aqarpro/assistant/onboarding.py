# ruff: noqa: RUF001 — Arabic reply text is intentional
"""Deterministic onboarding: commands, signup, account linking, invitations and re-verification.

Signup and linking share one path: email → 6-digit code → resolve. The code (hashed, bound to
this session and email, 10 minutes, 5 wrong tries lock the number for an hour) stands in for a
confirm tap, so nobody reaches or creates an account under an email they cannot read.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlencode

import frappe
from frappe.utils import add_to_date, get_datetime, get_fullname, now_datetime, validate_email_address

from aqarpro.ai import gateway
from aqarpro.api.auth import create_person
from aqarpro.api.organizations import activate_invite, create_organization_records
from aqarpro.api.auth import own_name
from aqarpro.api.session import make_login_link
from aqarpro.assistant import inbound, reply
from aqarpro.assistant.reply import get_state, t, update_state
from aqarpro.serializers import OWNER_ORG_TYPES
from aqarpro.utils import errors, identity, one_time_code
from aqarpro.utils.command import safe_commit, write_audit
from aqarpro.utils.consent import launch_country, record_consent
from aqarpro.utils.rbac import is_platform_admin
from aqarpro.utils.tenant import clear_membership_cache

CODE_MINUTES = 10
MAX_CODE_ATTEMPTS = 5
CODE_EMAILS_PER_HOUR = 3
REVERIFY_DAYS = 30
VERIFIED_EMAIL_DAYS = 1
SMART_FILL_MIN_CHARS = 25
COUNTRY_PREFIXES = (("+974", "QA"), ("+971", "AE"), ("+966", "SA"))
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
ARABIC_MARKS = re.compile(r"[ً-ٰٟـ]")
ALEF_FORMS = str.maketrans("أإآ", "ااا")
EMAIL_RE = re.compile(r"[a-z0-9._%+'-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
MAX_ORG_NAME = 140  # CRM Organization is named by organization_name, a varchar(140)
COMMANDS = {
	"help": ("help", "مساعدة"),
	"login": ("login", "دخول", "تسجيل الدخول"),
	"new property": ("new property", "عقار جديد"),
	"switch agency": ("switch agency", "تغيير الوكالة"),
	"unlink": ("unlink", "إلغاء الربط"),
	"stop": ("stop", "توقف", "إيقاف"),
	"start": ("start", "ابدأ", "استئناف"),
	"cancel": ("cancel", "إلغاء"),
}
# In the order people are most likely to need them; developers join on the website (openspec 0035).
ORG_TYPES = ("landlord", "agency", "broker", "property-manager")
CONSENT_PAGE = "whatsapp"
NO_CODE = {"code_hash": None, "code_expires": None}
DECIDE_OPTIONS = {"existing": ("existing", "create"), "invite": ("join", "not_now")}
SYSTEM_SMART_FILL = (
	"You read the first WhatsApp message someone sent to AqarPro, a Qatar real-estate listing platform. "
	"Return a JSON object with only the keys the message clearly answers: agency_name (their agency or "
	'company name, as written), org_type ("agency", "landlord" for an owner listing their own property, '
	'"developer" or "property-manager"), has_account (true only if '
	"they say they already use AqarPro) and has_property (true only if they describe a property they want "
	"to list, not one they are looking for). Return {} when unsure."
)


def handle(session, batch: list[frappe._dict]) -> None:
	last = batch[-1]
	command = _command(last)
	if session.paused and command != "start":
		return
	resumed = session.paused
	if resumed:
		session.db_set("paused", 0, update_modified=False)
	if (
		session.state != "active"
		and get_state(session).verified_email
		and _idle(session, VERIFIED_EMAIL_DAYS)
	):
		session.db_set({"state": "new", "state_data": None, **NO_CODE}, update_modified=False)
	if session.state == "active" and command != "stop" and needs_reverify(session):
		_start_reverify(session, [] if resumed else batch)
		return
	if resumed:
		_greet(session, t(session, "resumed"))
		return
	if command and _run_command(session, command):
		return
	if session.state == "active":
		choice = reply.tapped(session, last) or ""
		if choice.startswith("switch:"):
			_switch(session, choice.removeprefix("switch:"))
		else:
			agent_turn(session, batch)
	elif any(msg.media_id or msg.latitude for msg in batch):
		_ask(session, t(session, "setup_first"))
	else:
		STEPS[session.state](session, batch)


def agent_turn(session, batch: list[frappe._dict]) -> None:
	from aqarpro.assistant import agent

	agent.turn(session, batch)


# ------------------------------------------------------------------ commands


def _run_command(session, command: str) -> bool:
	active = session.state == "active"
	if command == "help":
		contact = frappe.db.get_single_value("Aqar Platform Settings", "assistant_support_contact")
		reply.send_text(
			session, _join(t(session, "help"), contact and t(session, "support", contact=contact))
		)
	elif command == "stop":
		session.db_set("paused", 1, update_modified=False)
		# The same record as the choice on the web account page, so STOP here turns it off there (B6).
		record_consent(
			purpose="whatsapp_contact",
			granted=False,
			source="whatsapp",
			user=session.user,
			phone=_phone(session) or None,
			source_page=CONSENT_PAGE,
		)
		reply.send_text(session, t(session, "paused"))
	elif command == "start":
		_greet(session, t(session, "resumed") if active else None)
	elif command == "cancel":
		if active:
			return False
		_reset(session, t(session, "cancelled"))
	elif command == "login" and not active:
		# Somebody with an account signs in here the same way as with "I have an account" (point 12).
		session.db_set(NO_CODE, update_modified=False)
		_move(session, "email", mode="link")
		_ask(session, t(session, "login_start"))
	elif not active:
		_ask(session, t(session, "not_linked"))
	elif command == "login":
		reply.send_text(session, t(session, "login_link", link=_login_link(session)))
	elif command == "new property":
		session.db_set("open_property", None, update_modified=False)
		reply.send_text(session, t(session, "new_property"))
	elif command == "unlink":
		_unlink(session)
	elif command == "switch agency":
		_offer_switch(session)
	else:
		return False
	return True


def _unlink(session) -> None:
	user, organization = session.user, session.organization
	session.db_set(
		{
			"user": None,
			"organization": None,
			"open_property": None,
			"verified_at": None,
			"state": "new",
			"state_data": None,
			"context_start": now_datetime(),
		},
		update_modified=False,
	)
	_audit(session, user, organization, "whatsapp-unlinked")
	reply.send_text(session, t(session, "unlinked"))


def _offer_switch(session) -> None:
	others = [org for org in _active_organizations(session.user) if org != session.organization]
	current = _org_title(session.organization)
	if others:
		rows = [(f"switch:{org}", _org_title(org)) for org in others]
		reply.send_list(session, t(session, "switch_ask", org=current), rows)
	else:
		reply.send_text(session, t(session, "switch_none", org=current))


def _switch(session, organization: str) -> None:
	if organization not in _active_organizations(session.user):
		_offer_switch(session)
		return
	session.db_set(
		{"organization": organization, "open_property": None, "context_start": now_datetime()},
		update_modified=False,
	)
	frappe.db.set_value(
		"User", session.user, "custom_default_crm_organization", organization, update_modified=False
	)
	reply.send_text(session, t(session, "switched", org=_org_title(organization)))


def needs_reverify(session) -> bool:
	"""A linked sender silent for 30 days proves the email again: the number may have changed hands."""
	return _idle(session, REVERIFY_DAYS)


def _idle(session, days: int) -> bool:
	cutoff = add_to_date(now_datetime(), days=-days)
	return bool(session.last_seen) and get_datetime(session.last_seen) < cutoff


def _start_reverify(session, batch) -> None:
	email = frappe.db.get_value("User", session.user, "email")
	_move(session, "code", mode="reverify", email=email, carry=[msg.name for msg in batch])
	if reason := send_code(session, email):
		reply.send_text(session, _join(t(session, "reverify"), t(session, reason)))
	else:
		_ask(session, t(session, "reverify"))


# --------------------------------------------------------------------- steps


def _step_new(session, batch) -> None:
	choice = _choice(session, batch[-1], ("signup", "link", "buyer"))
	text = _texts(batch)
	if choice == "buyer":
		reply.send_text(session, t(session, "buyer", url=_seeker_link(session)))
		return
	if choice:
		_move(session, "org_type" if choice == "signup" else "email", mode=choice)
	elif len(text) > SMART_FILL_MIN_CHARS and _apply_fill(session, smart_fill(session, text), batch):
		return
	_ask(session)


def smart_fill(session, text: str) -> dict:
	"""Signup answers found in a free-text first message, at most once a day per number; {} otherwise."""
	provider = gateway.platform_provider()
	if provider.kind == "template" or over_limit(f"smart-fill:{session.name}", 1, 86400):
		return {}
	try:
		out, _usage = gateway._chat_json(provider, SYSTEM_SMART_FILL, {"text": text[:2000]})
	except Exception:
		errors.log_failure("WhatsApp assistant smart fill failed")
		return {}
	if not isinstance(out, dict):
		return {}
	fill = {key: True for key in ("has_account", "has_property") if out.get(key) is True}
	name = " ".join(str(out.get("agency_name") or "").split())
	if 2 <= len(name) <= MAX_ORG_NAME and not re.search("[<>]", name):
		fill["agency_name"] = name
	if out.get("org_type") in ORG_TYPES:
		fill["org_type"] = out["org_type"]
	emails = set(EMAIL_RE.findall(text.lower()))
	email = emails.pop() if len(emails) == 1 else ""
	if email and validate_email_address(email) == email:
		fill["email"] = email
	return fill


def _apply_fill(session, fill: dict, batch) -> bool:
	"""Skip every signup step the first message answered; False when it answered none."""
	if fill.get("has_property"):
		update_state(session, carry=[msg.name for msg in batch])
	if fill.get("agency_name") and frappe.db.exists("CRM Organization", fill["agency_name"]):
		del fill["agency_name"]
	if not fill.keys() & {"agency_name", "org_type", "email", "has_account"}:
		return False
	mode = "link" if fill.get("has_account") else "signup"
	answers = {} if mode == "link" else {key: fill[key] for key in ("agency_name", "org_type") if key in fill}
	data = update_state(session, mode=mode, **answers)
	if mode == "signup" and not data.org_type:
		_move(session, "org_type")
	elif mode == "signup" and not _has_name(data):
		_move(session, "org_name")
	elif fill.get("email") and not send_code(session, fill["email"]):
		_move(session, "code")
	else:
		_move(session, "email")
	kind = answers.get("org_type")
	details = ", ".join(filter(None, (answers.get("agency_name"), kind and t(session, f"btn_{kind}"))))
	_ask(session, details and t(session, "understood", details=details))
	return True


def _step_org_name(session, batch) -> None:
	name = " ".join(_typed(batch[-1]).split())
	if not name:
		_ask(session)
	elif not 2 <= len(name) <= MAX_ORG_NAME or re.search("[<>]", name):
		_ask(session, t(session, "org_name_invalid"))
	elif frappe.db.exists("CRM Organization", name):
		_ask(session, t(session, "org_name_taken", name=name))
	else:
		_ask_email_or_finish(session, update_state(session, agency_name=name))


def _step_org_type(session, batch) -> None:
	kind = _choice(session, batch[-1], ORG_TYPES)
	if not kind:
		_ask(session)
		return
	data = update_state(session, org_type=kind)
	if _has_name(data):
		_ask_email_or_finish(session, data)
	else:
		_move(session, "org_name")
		_ask(session)


def _has_name(data) -> bool:
	"""Owners list in their own name, so only companies are asked for one."""
	return bool(data.agency_name) or data.org_type == "landlord"


def _ask_email_or_finish(session, data) -> None:
	if data.verified_email:
		_finish_signup(session, data.verified_email)
		return
	_move(session, "email")
	_ask(session)


def _step_email(session, batch) -> None:
	text = _texts(batch)
	emails = set(EMAIL_RE.findall(text.lower()))
	email = emails.pop() if len(emails) == 1 else ""
	if not text:
		_ask(session)
	elif not email or validate_email_address(email) != email:
		_ask(session, t(session, "email_invalid"))
	elif reason := send_code(session, email):
		reply.send_text(session, t(session, reason))
	else:
		_move(session, "code")
		_ask(session)


def _step_code(session, batch) -> None:
	choice = _choice(session, batch[-1], ("resend", "change"))
	text = _texts(batch)
	if choice == "change":
		session.db_set(NO_CODE, update_modified=False)
		_move(session, "email")
		_ask(session)
	elif choice == "resend":
		if reason := send_code(session, get_state(session).email):
			reply.send_text(session, t(session, reason))
		else:
			_ask(session)
	elif EMAIL_RE.search(text.lower()):
		_step_email(session, batch)
	elif _locked(session):
		reply.send_text(session, t(session, "code_locked"))
	elif len(_digits(text)) != 6:
		_ask(session)
	elif check_code(session, text):
		_resolve(session)
	elif _locked(session):
		reply.send_text(session, t(session, "code_locked"))
	else:
		_ask(session, t(session, "code_wrong"))


def _step_decide(session, batch) -> None:
	data = get_state(session)
	choice = _choice(session, batch[-1], DECIDE_OPTIONS.get(data.decide, ("retry_email", "create")))
	if choice == "existing":
		_link_and_welcome(session, _user_for(data.verified_email), data.existing_org)
	elif choice == "join":
		_join_invite(session, data)
	elif choice == "not_now":
		update_state(session, skipped_invites=[*(data.skipped_invites or []), data.invite])
		_resolve(session)
	elif choice == "retry_email":
		_move(session, "email", mode="link")
		_ask(session)
	elif choice == "create" and data.org_type and _has_name(data):
		_finish_signup(session, data.verified_email)
	elif choice == "create":
		_move(session, "org_type", mode="signup")
		_ask(session)
	else:
		_ask(session)


def _step_terms(session, batch) -> None:
	"""Nobody gets an account without tapping I accept (meeting 17.12.26, point 3)."""
	choice = _choice(session, batch[-1], ("accept", "decline"))
	data = get_state(session)
	if choice == "accept" and data.verified_email:
		update_state(session, terms_accepted=str(now_datetime()))
		_finish_signup(session, data.verified_email)
	elif choice:
		_reset(session, t(session, "terms_declined"))
	else:
		_ask(session)


STEPS = {
	"new": _step_new,
	"terms": _step_terms,
	"org_name": _step_org_name,
	"org_type": _step_org_type,
	"email": _step_email,
	"code": _step_code,
	"decide": _step_decide,
}


def _ask(session, note: str | None = None) -> None:
	"""Send the prompt for the session's current step, after an optional note."""
	data = get_state(session)
	if session.state == "org_name":
		_prompt(session, note, t(session, "ask_org_name"))
	elif session.state == "org_type":
		rows = [(kind, t(session, f"btn_{kind}")) for kind in ORG_TYPES]
		reply.send_list(session, _join(note, t(session, "ask_org_type")), rows)
	elif session.state == "email":
		_prompt(session, note, t(session, "ask_email"))
	elif session.state == "terms":
		_prompt(session, note, t(session, "ask_terms", terms=_terms_url(session)), ("accept", "decline"))
	elif session.state == "code":
		email = _mask(data.email) if data.mode == "reverify" else data.email
		key = "ask_code" if _live_code(session) else "ask_resend"
		_prompt(session, note, t(session, key, email=email), ("resend", "change"))
	elif session.state == "decide" and data.decide == "invite":
		invite = frappe.db.get_value("Aqar Membership", data.invite, ["organization", "role"], as_dict=True)
		text = t(session, "invite_offer", org=_org_title(invite.organization), role=invite.role)
		_prompt(session, note, text, ("join", "not_now"))
	elif session.state == "decide" and data.decide == "existing":
		org = _org_title(data.existing_org)
		buttons = [
			("existing", t(session, "btn_existing", org=org)),
			("create", t(session, "btn_create_named", agency=data.agency_name) if data.agency_name else t(session, "btn_create")),
		]
		reply.send_buttons(session, _join(note, t(session, "existing_choice", org=org)), buttons)
	elif session.state == "decide":
		prompt = t(session, data.decide, email=data.email)
		_prompt(session, note, prompt, ("retry_email", "create"))
	else:
		name = _profile_name(session).split(" ")[0]
		_prompt(
			session, note, t(session, "welcome", name=f" {name}" if name else ""), ("signup", "link", "buyer")
		)


def _prompt(session, note: str | None, text: str, buttons: tuple[str, ...] = ()) -> None:
	text = _join(note, text)
	if buttons:
		reply.send_buttons(session, text, [(value, t(session, f"btn_{value}")) for value in buttons])
	else:
		reply.send_text(session, text)


def _greet(session, note: str | None) -> None:
	if session.state == "active":
		reply.send_text(session, note)
	else:
		_ask(session, note)


def _move(session, state: str, **data) -> None:
	session.db_set("state", state, update_modified=False)
	update_state(session, **data)


def _reset(session, note: str | None = None) -> None:
	session.db_set({"state": "new", "state_data": None, **NO_CODE}, update_modified=False)
	_ask(session, note)


def _offer(session, kind: str, note: str | None = None, **data) -> None:
	_move(session, "decide", decide=kind, **data)
	_ask(session, note)


# ------------------------------------------------------------------- codes


def send_code(session, email: str) -> str | None:
	"""Email a fresh code. Returns the reply text key saying why none went out, or None once it is sent."""
	if _locked(session):
		return "code_locked"
	if over_limit(f"code-email:{email}", CODE_EMAILS_PER_HOUR, 3600) or over_limit(
		f"code-number:{session.name}", CODE_EMAILS_PER_HOUR, 3600
	):
		return "code_limit"
	code = _new_code()
	expires = add_to_date(now_datetime(), minutes=CODE_MINUTES)
	session.db_set(
		{"code_hash": _code_hash(session.name, email, code), "code_expires": expires}, update_modified=False
	)
	update_state(session, email=email)
	# In test mode the code is fixed and nothing is sent, the same as on the website.
	if not one_time_code.test_code() and not _email(
		email, t(session, "code_email_subject"), t(session, "code_email_body", code=code), redact=True
	):
		return "email_failed"
	return None


def check_code(session, typed: str) -> bool:
	if _locked(session) or not session.code_hash:
		return False
	code = _digits(typed)
	expected = _code_hash(session.name, get_state(session).email, code)
	if _live_code(session) and hmac.compare_digest(expected, session.code_hash):
		session.db_set({**NO_CODE, "code_attempts": 0}, update_modified=False)
		return True
	attempts = (session.code_attempts or 0) + 1
	if attempts >= MAX_CODE_ATTEMPTS:
		lock = {"code_attempts": 0, "locked_until": add_to_date(now_datetime(), hours=1), **NO_CODE}
		session.db_set(lock, update_modified=False)
	else:
		session.db_set("code_attempts", attempts, update_modified=False)
	return False


def over_limit(key: str, limit: int, seconds: int) -> bool:
	"""Count one hit on `key`; True once more than `limit` hits fall inside the window."""
	cache_key = frappe.cache.make_key(f"aqar_wa_rate:{key}")
	count = frappe.cache.incrby(cache_key, 1)
	if count == 1:
		frappe.cache.expire(cache_key, seconds)
	return count > limit


def _digits(text: str) -> str:
	return "".join(re.findall("[0-9]", text.translate(ARABIC_DIGITS)))


def _new_code() -> str:
	return one_time_code.new_code()


def _code_hash(session_name: str, email: str, code: str) -> str:
	return hashlib.sha256(f"{session_name}|{email}|{code}".encode()).hexdigest()


def _locked(session) -> bool:
	return bool(session.locked_until and get_datetime(session.locked_until) > now_datetime())


def _live_code(session) -> bool:
	return bool(
		session.code_hash and session.code_expires and get_datetime(session.code_expires) > now_datetime()
	)


# ------------------------------------------------------------- resolution


def _resolve(session) -> None:
	data = update_state(session, verified_email=get_state(session).email)
	email = data.verified_email
	user = frappe.db.get_value("User", {"email": email}, ["name", "enabled"], as_dict=True)
	if user and not user.enabled:
		_reset(session, t(session, "account_unavailable"))
		return
	if user and is_platform_admin(user.name):
		_move(session, "email", verified_email=None)
		_ask(session, t(session, "admin_email"))
		return
	if data.mode == "reverify" and user and user.name == session.user:
		_reverified(session, data.carry)
		return
	invite = next((i for i in pending_invites(email) if i.name not in (data.skipped_invites or [])), None)
	if invite:
		_offer(session, "invite", invite=invite.name)
		return
	if not user:
		if data.mode == "signup":
			_finish_signup(session, email)
		else:
			_offer(session, "no_account", _expired_invite_note(session, email))
		return
	organizations = _active_organizations(user.name)
	if data.mode == "signup" and organizations:
		_offer(session, "existing", existing_org=_default_organization(user.name, organizations))
	elif data.mode == "signup":
		_finish_signup(session, email)
	elif organizations:
		_link_and_welcome(session, user.name, _default_organization(user.name, organizations))
	else:
		_offer(session, "no_agency", _expired_invite_note(session, email))


def pending_invites(email: str) -> list[frappe._dict]:
	return frappe.get_all(
		"Aqar Membership",
		filters={"email": email, "status": "Invited", "invite_expires": (">", now_datetime())},
		fields=["name", "organization", "role"],
		order_by="creation asc",
	)


def _expired_invite_note(session, email: str) -> str | None:
	filters = {"email": email, "status": "Invited", "invite_expires": ("<=", now_datetime())}
	organization = frappe.db.get_value("Aqar Membership", filters, "organization")
	return organization and t(session, "invite_expired", org=_org_title(organization))


def _join_invite(session, data) -> None:
	live = {"name": data.invite, "status": "Invited", "invite_expires": (">", now_datetime())}
	if not frappe.db.exists("Aqar Membership", live):
		_resolve(session)
		return
	member = frappe.get_doc("Aqar Membership", data.invite)
	name = member.full_name or _profile_name(session) or member.email
	user = _user_for(member.email) or create_person(email=member.email, full_name=name, locale=session.language or "en")
	activate_invite(member, user)
	_link_and_welcome(session, user, member.organization)


def _reverified(session, carry: list[str] | None) -> None:
	now = now_datetime()
	session.db_set(
		{
			"state": "active",
			"state_data": None,
			"verified_at": now,
			"last_seen": now,
			"code_attempts": 0,
			**NO_CODE,
		},
		update_modified=False,
	)
	reply.send_text(session, t(session, "reverified"))
	if carry:
		_continue(session, carry)


def _finish_signup(session, email: str) -> None:
	data = get_state(session)
	if not data.terms_accepted:
		_move(session, "terms")
		_ask(session)
		return
	if data.agency_name and frappe.db.exists("CRM Organization", data.agency_name):
		_move(session, "org_name")
		_ask(session, t(session, "org_name_taken", name=data.agency_name))
		return
	user = _user_for(email) or create_person(
		email=email, full_name=_profile_name(session) or email, locale=session.language or "en"
	)
	phone = _phone(session)
	organization = create_organization_records(
		user=user,
		email=email,
		full_name=get_fullname(user),
		name=data.agency_name or own_name(get_fullname(user)),
		name_ar="",
		organization_type=data.org_type,
		country=launch_country() or country_from_phone(phone),
	)
	# The person tapped I accept under links to both (_step_terms).
	for purpose in ("terms", "privacy"):
		record_consent(
			purpose=purpose,
			granted=True,
			source="whatsapp",
			user=user,
			phone=phone or None,
			organization=organization,
			source_page=CONSENT_PAGE,
		)
	role = "owner" if data.org_type in OWNER_ORG_TYPES else data.org_type
	write_audit(
		organization=organization,
		actor=user,
		role=role,
		action="organization-created",
		target_doctype="CRM Organization",
		target_name=organization,
		revision=1,
		note="via WhatsApp",
	)
	link(session, user, organization)
	text = t(session, "created", org=_org_title(organization), link=_login_link(session))
	_welcome(session, text, "hint_first", data.carry)


def _link_and_welcome(session, user: str, organization: str) -> None:
	carry = get_state(session).carry
	link(session, user, organization)
	text = t(session, "linked", org=_org_title(organization), link=_login_link(session))
	_welcome(session, text, "hint_any", carry)


def _welcome(session, text: str, hint: str, carry: list[str] | None) -> None:
	reply.send_text(session, text if carry else _join(text, t(session, hint)))
	if carry:
		_continue(session, carry)


def _continue(session, names: list[str]) -> None:
	"""Handle messages that waited for linking or re-verification as if they had just arrived."""
	batch = frappe.get_all(
		"WA Message",
		filters={"name": ("in", names)},
		fields=list(inbound.MESSAGE_FIELDS),
		order_by="creation asc, name asc",
	)
	session.db_set("context_start", batch[0].creation, update_modified=False)
	safe_commit()  # the account exists and the welcome went out; a failing turn must not roll them back
	handle(session, batch)


def link(session, user: str, organization: str) -> None:
	"""Bind this number to a user whose email was just confirmed with a code."""
	now = now_datetime()
	identity.mark_verified(user, "email", frappe.db.get_value("User", user, "email"))
	_confirm_number(user, _phone(session))
	session.db_set(
		{
			"user": user,
			"organization": organization,
			"state": "active",
			"state_data": None,
			"open_property": None,
			"verified_at": now,
			"context_start": now,
			"last_seen": now,
			"code_attempts": 0,
			"locked_until": None,
			**NO_CODE,
		},
		update_modified=False,
	)
	frappe.db.set_value("User", user, "custom_default_crm_organization", organization, update_modified=False)
	clear_membership_cache()
	_audit(session, user, organization, "whatsapp-linked")
	_email(
		frappe.db.get_value("User", user, "email") or user,
		t(session, "linked_email_subject"),
		t(session, "linked_email_body", last4=_phone(session)[-4:]),
	)


def _confirm_number(user: str, phone: str) -> None:
	"""A WhatsApp sender owns the number, so it can also sign them in on the web. That holds only while Meta's
	signature is checked: without WA Settings > Webhook Secret anybody could post as any number."""
	if not phone or not frappe.db.get_single_value("WA Settings", "webhook_secret"):
		return
	if frappe.db.get_value("User", user, "custom_verified_mobile") or identity.find_user("mobile", phone):
		return
	identity.mark_verified(user, "mobile", phone, contact=False)


def country_from_phone(phone: str) -> str:
	phone = "+" + (phone or "").lstrip("+")
	return next((country for prefix, country in COUNTRY_PREFIXES if phone.startswith(prefix)), "QA")


# ------------------------------------------------------------------ helpers


def _command(msg) -> str | None:
	text = _norm(_typed(msg))
	if not text:
		return None
	return next((name for name, words in COMMANDS.items() if text in {_norm(word) for word in words}), None)


def _choice(session, msg, options: tuple[str, ...]) -> str | None:
	"""A tap on the current step's buttons, or typed text equal to one of their titles."""
	value = reply.tapped(session, msg)
	if value:
		return value if value in options else None
	text = _norm(_typed(msg))
	for option in options:
		if text and text in {_norm(texts.get(f"btn_{option}", "")) for texts in reply.TEXTS.values()}:
			return option
	return None


def _typed(msg) -> str:
	return "" if msg.reply_id or msg.media_id else (msg.message or "").strip()


def _texts(batch) -> str:
	return "\n".join(filter(None, map(_typed, batch)))


def _norm(text: str) -> str:
	text = ARABIC_MARKS.sub("", (text or "").casefold()).translate(ALEF_FORMS)
	return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def _join(*parts: str | None) -> str:
	return "\n\n".join(part for part in parts if part)


def _audit(session, user: str | None, organization: str | None, action: str) -> None:
	if not organization:
		return
	role = frappe.db.get_value("Aqar Membership", {"organization": organization, "user": user}, "role")
	write_audit(
		organization=organization,
		actor=user,
		role=role or "none",
		action=action,
		target_doctype="Aqar WhatsApp Session",
		target_name=session.name,
		note=f"WhatsApp number ending {_phone(session)[-4:]}",
	)


def _email(recipient: str, subject: str, message: str, redact: bool = False) -> bool:
	"""False when the email can't be queued, e.g. with no outgoing account; it is sent after commit."""
	try:
		frappe.sendmail(
			recipients=[recipient],
			subject=subject,
			message=message,
			now=True,
			redact_message_after_send=redact,
		)
	except Exception:
		errors.log_failure("WhatsApp assistant email failed")
		return False
	return True


def _login_link(session) -> str:
	return make_login_link(session.user, session.organization, f"/{_lang(session)}/workspace")


def _active_organizations(user: str) -> list[str]:
	return frappe.get_all(
		"Aqar Membership",
		filters={"user": user, "status": "Active"},
		pluck="organization",
		order_by="creation asc",
	)


def _default_organization(user: str, organizations: list[str]) -> str:
	default = frappe.db.get_value("User", user, "custom_default_crm_organization")
	return default if default in organizations else organizations[0]


def _user_for(email: str | None) -> str | None:
	return email and frappe.db.get_value("User", {"email": email})


def _org_title(organization: str | None) -> str:
	return frappe.db.get_value("CRM Organization", organization, "organization_name") or organization or ""


def _profile_name(session) -> str:
	name = (frappe.db.get_value("WA Profile", session.wa_profile, "profile_name") or "").strip()
	return name if re.search(r"[^\W\d_]", name) else ""


def _phone(session) -> str:
	return frappe.db.get_value("WA Profile", session.wa_profile, "phone_number") or ""


def _site_url() -> str:
	return (
		frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or "http://localhost:3000"
	).rstrip("/")


def _seeker_link(session) -> str:
	"""Opens the web sign-in with this number filled in; the code it sends proves the number (REG-06)."""
	query = urlencode({"as": "seeker", "mobile": _phone(session), "next": f"/{_lang(session)}/properties"})
	return f"{_site_url()}/{_lang(session)}/sign-in?{query}"


def _lang(session) -> str:
	return session.language or "en"


def _terms_url(session) -> str:
	return f"{_site_url()}/{_lang(session)}/terms"


def _mask(email: str) -> str:
	local, _, domain = (email or "").partition("@")
	return f"{local[:1]}***@{domain}"
