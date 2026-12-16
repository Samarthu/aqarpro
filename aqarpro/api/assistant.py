# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""AqarPro AI on the website. The conversation lives in the browser and comes with each question; nothing is stored."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from aqarpro.ai import gateway
from aqarpro.assistant import web
from aqarpro.assistant.onboarding import over_limit
from aqarpro.utils import errors
from aqarpro.utils.command import resolve_context, retry_on_deadlock, safe_commit
from aqarpro.utils.quotas import check_assistant_allowance, count_assistant_turn

MAX_MESSAGES = 12
MAX_LENGTH = 2000
MEMBER_PER_HOUR = 60
VISITOR_PER_HOUR = 40
# Visitors cost money and belong to no plan, so the whole site has a daily limit. Site config: aqarpro_public_ai_daily_limit.
PUBLIC_PER_DAY = 500


@frappe.whitelist(allow_guest=True, methods=["GET"])
def status():
	"""Whether free questions work, or only the suggested ones."""
	return {"connected": _connected()}


@frappe.whitelist(methods=["POST"])
def ask(organization: str, messages: str | list, locale: str = "en", page: str | dict | None = None, task: str | None = None):
	ctx = resolve_context(organization, None, "assistant.ask")
	if not ctx.organization:
		errors.validation(_("Organization is required."))
	messages, page = _messages(messages), _page(page)

	def turn():
		return web.Turn(locale=_locale(locale), organization=organization, user=ctx.user, role=ctx.role)

	if over_limit(f"web:{ctx.user}", MEMBER_PER_HOUR, 3600):
		frappe.throw(_("That is a lot of questions. Try again in an hour."), frappe.TooManyRequestsError)
	if not _connected():
		return web.quick(turn(), task, page)
	check_assistant_allowance(organization)
	answer = _answer(web.ask, turn, messages, task, page)
	if answer["ai"]:
		safe_commit()
		retry_on_deadlock(lambda: count_assistant_turn(organization))
	return answer


@frappe.whitelist(allow_guest=True, methods=["POST"])
def ask_public(messages: str | list, locale: str = "en", page: str | dict | None = None, task: str | None = None):
	messages, page = _messages(messages), _page(page)

	def turn():
		return web.Turn(locale=_locale(locale))

	if over_limit(f"public:{getattr(frappe.local, 'request_ip', None) or 'local'}", VISITOR_PER_HOUR, 3600):
		frappe.throw(_("That is a lot of questions. Try again in an hour."), frappe.TooManyRequestsError)
	if not _connected():
		return web.quick(turn(), task, page)
	if over_limit("public:day", cint(frappe.conf.get("aqarpro_public_ai_daily_limit")) or PUBLIC_PER_DAY, 86400):
		if task in web.PUBLIC_QUICK:
			return web.quick(turn(), task, page)
		errors.unavailable(_("The assistant has answered all it can today. The suggested questions still work."))
	return _answer(web.ask_public, turn, messages, task, page)


def _answer(run, turn, messages: list[dict], task: str | None, page: dict) -> dict:
	"""When the model fails, a suggested question still gets its fixed answer."""
	try:
		return run(turn(), messages, page)
	except Exception:
		errors.log_failure("AqarPro AI model call failed")
		frappe.clear_messages()
		fixed = web.quick(turn(), task, page) if task else None
		if fixed and (task in web.QUICK or task in web.PUBLIC_QUICK):
			return fixed
		errors.unavailable(_("The AI service did not answer. Try again in a moment."))


def _connected() -> bool:
	return gateway.platform_provider().kind != "template"


def _locale(value: str) -> str:
	return "ar" if value == "ar" else "en"


def _page(value) -> dict:
	value = frappe.parse_json(value) if value else {}
	return value if isinstance(value, dict) else {}


def _messages(value) -> list[dict]:
	"""The last messages of the conversation, ending with the question. Only text: no system or tool messages."""
	rows = frappe.parse_json(value)
	if not isinstance(rows, list):
		errors.validation(_("Type a question."))
	clean = [
		{"role": row["role"], "content": row["content"].strip()[:MAX_LENGTH]}
		for row in rows[-MAX_MESSAGES:]
		if isinstance(row, dict) and row.get("role") in ("user", "assistant") and isinstance(row.get("content"), str) and row["content"].strip()
	]
	if not clean or clean[-1]["role"] != "user":
		errors.validation(_("Type a question."))
	return clean
