# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Typed API errors.

The AqarPro frontend maps `exc_type` from the Frappe error envelope to its stable
DataError codes: forbidden | conflict | validation | capacity | unavailable.
"""

from __future__ import annotations

import frappe


class AqarValidationError(frappe.ValidationError):
	http_status_code = 422


class AqarConflictError(frappe.ValidationError):
	http_status_code = 409


class AqarCapacityError(frappe.ValidationError):
	http_status_code = 402


class AqarForbiddenError(frappe.PermissionError):
	http_status_code = 403


class AqarUnavailableError(frappe.ValidationError):
	http_status_code = 503
	# An expected answer, not a fault. Whoever raises it logs the cause with log_failure; Frappe's own report would
	# add the request again, with the chat or the facts in it.
	skip_error_log = True


def validation(message: str):
	frappe.throw(message, AqarValidationError)


def conflict(message: str):
	frappe.throw(message, AqarConflictError)


def capacity(message: str):
	frappe.throw(message, AqarCapacityError)


def forbidden(message: str):
	frappe.throw(message, AqarForbiddenError)


def unavailable(message: str):
	frappe.throw(message, AqarUnavailableError)


def log_failure(title: str, **reference):
	"""Write the current exception to the Error Log with where it happened, and nothing people typed or we keep secret.

	`frappe.log_error(title)` also stores the local variables (in developer mode) and the request's form fields
	(always). Around an AI service or a sign-in code those hold the conversation, the API key or the code."""
	request = getattr(frappe.local, "form_dict", None)
	frappe.local.form_dict = frappe._dict()
	try:
		frappe.log_error(title, frappe.get_traceback(), **reference)
	finally:
		frappe.local.form_dict = request
