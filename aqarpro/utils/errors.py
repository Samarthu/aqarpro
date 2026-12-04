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
