# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Authenticated organization command boundary.

Every tenant mutation exposed to the AqarPro frontend is wrapped with
`@org_command(...)` (below `@frappe.whitelist()`), which:

1. derives the actor from the Frappe session (never from the payload),
2. resolves the target organization and the actor's active membership,
3. enforces the role permission matrix, suspension and maintenance mode,
4. replays/conflicts on a repeated `Idempotency-Key` header,
5. runs the handler and appends an `Aqar Audit Event` in the same transaction.
"""

from __future__ import annotations

import functools
import hashlib
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import frappe
from frappe import _

from aqarpro.utils import errors
from aqarpro.utils.rbac import can, is_platform_admin
from aqarpro.utils.tenant import get_membership

REDACT_KEYS = {"api_key", "api_secret", "password", "token", "pwd", "new_password", "secret"}


@dataclass
class CommandContext:
	organization: str | None
	user: str
	role: str
	membership: str | None
	command: str
	audited: bool = False
	notes: list[str] = field(default_factory=list)

	def audit(
		self,
		action: str,
		target_doctype: str | None = None,
		target_name: str | None = None,
		revision: int | None = None,
		note: str = "",
		diff: dict | None = None,
		outcome: str = "applied",
	):
		write_audit(
			organization=self.organization,
			actor=self.user,
			role=self.role,
			action=action,
			target_doctype=target_doctype,
			target_name=target_name,
			revision=revision,
			note=note,
			diff=diff,
			outcome=outcome,
		)
		self.audited = True

DEADLOCK_TRIES = 8


def redact(value):
	if isinstance(value, dict):
		return {k: ("[redacted]" if k.lower() in REDACT_KEYS else redact(v)) for k, v in value.items()}
	if isinstance(value, list):
		return [redact(v) for v in value[:50]]
	if isinstance(value, str) and len(value) > 500:
		return value[:500] + "…"
	return value


def write_audit(
	*,
	organization,
	actor,
	role,
	action,
	target_doctype=None,
	target_name=None,
	revision=None,
	note="",
	diff=None,
	outcome="applied",
):
	request_ip = getattr(frappe.local, "request_ip", None)
	frappe.get_doc(
		{
			"doctype": "Aqar Audit Event",
			"organization": organization,
			"actor": actor if frappe.db.exists("User", actor) else None,
			"role": role,
			"action": action[:140],
			"target_doctype": target_doctype,
			"target_name": (str(target_name)[:140] if target_name else None),
			"revision": revision,
			"outcome": outcome,
			"note": (note or "")[:1000],
			"request_id": request_header("X-Request-Id"),
			"ip_address": request_ip,
			"diff": json.dumps(redact(diff), default=str) if diff else None,
		}
	).insert(ignore_permissions=True)


def request_header(name: str) -> str | None:
	"""Header value, or None outside an HTTP request (jobs, tests, console)."""
	try:
		return frappe.get_request_header(name)
	except RuntimeError:
		return None


def current() -> CommandContext:
	ctx = getattr(frappe.local, "aqar_ctx", None)
	if not ctx:
		frappe.throw(_("No organization command context."))
	return ctx


def _maintenance_on() -> bool:
	try:
		return bool(frappe.db.get_single_value("Aqar Platform Settings", "maintenance_mode"))
	except Exception:
		return False


def _digest(kwargs: dict) -> str:
	return hashlib.sha256(json.dumps(kwargs, sort_keys=True, default=str).encode()).hexdigest()


def _idempotency_key() -> str | None:
	key = request_header("Idempotency-Key") or frappe.flags.get("aqar_idempotency_key")
	return key[:120] if key else None


def resolve_context(organization: str | None, permission: str | None, command: str) -> CommandContext:
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)

	platform = is_platform_admin(user)
	membership = get_membership(organization, user) if organization else None

	if organization and not membership and not platform:
		raise_denied(organization, user, "none", command, _("You are not an active member of this organization."))

	role = membership.role if membership else ("super-admin" if platform else "none")

	if permission:
		effective = "super-admin" if platform and permission in ("admin", "moderate") else role
		if not can(effective, permission) and not (platform and not membership):
			raise_denied(organization, user, role, command, _("Your role ({0}) cannot perform {1}.").format(role, permission))

	if organization and not platform:
		status = frappe.db.get_value("CRM Organization", organization, "custom_org_status")
		if status == "suspended":
			raise_denied(organization, user, role, command, _("This organization is suspended."))
		if _maintenance_on():
			errors.unavailable(_("AqarPro is in maintenance mode. Changes are temporarily disabled."))

	return CommandContext(
		organization=organization,
		user=user,
		role=role,
		membership=membership.name if membership else None,
		command=command,
	)


def retry_on_deadlock(write):
	"""MariaDB cancels one of two people writing at the same moment. Run `write` again instead of failing them.
	`write` must hold only database work that a rollback undoes."""
	for attempt in range(DEADLOCK_TRIES):
		try:
			return write()
		except frappe.QueryDeadlockError:
			if attempt == DEADLOCK_TRIES - 1:
				raise
			frappe.db.rollback()
			frappe.clear_messages()
			time.sleep(random.uniform(0.05, 0.2) * (attempt + 1))


def safe_commit():
	"""Commit outside tests (tests run inside a rolled-back transaction)."""
	if not frappe.flags.in_test:
		frappe.db.commit()


def raise_denied(organization, user, role, command, message):
	"""Record the denial durably, then raise."""
	if not frappe.flags.in_test:
		frappe.db.rollback()
	try:
		write_audit(
			organization=organization if organization and frappe.db.exists("CRM Organization", organization) else None,
			actor=user,
			role=role,
			action=f"denied:{command}",
			outcome="denied",
			note=message,
		)
		safe_commit()
	except Exception:
		if not frappe.flags.in_test:
			frappe.db.rollback()
	frappe.throw(message, errors.AqarForbiddenError)


def org_command(
	permission: str | None = None,
	*,
	org_from: Callable[[dict], str | None] | None = None,
	idempotent: bool = True,
	retry: bool = False,
):
	"""Decorate a whitelisted function that mutates tenant data.

	`retry` runs the command again when two people write at the same moment (see retry_on_deadlock). Records
	numbered from a shared series need it. Only for handlers that do nothing but database work."""

	def decorator(fn):
		command = f"{fn.__module__.rsplit('.', 1)[-1]}.{fn.__name__}"

		def run(*args, **kwargs):
			if org_from:
				organization = org_from(kwargs)
				if organization is None:
					frappe.throw(_("Record not found."), frappe.DoesNotExistError)
			else:
				organization = kwargs.get("organization")
			ctx = resolve_context(organization, permission, command)

			key = _idempotency_key() if idempotent else None
			scope_key = digest = None
			if key:
				scope_key = hashlib.sha256(f"{ctx.user}|{organization}|{command}|{key}".encode()).hexdigest()
				digest = _digest(kwargs)
				existing = frappe.db.get_value(
					"Aqar Idempotency Receipt", {"scope_key": scope_key}, ["digest", "response"], as_dict=True
				)
				if existing:
					if existing.digest != digest:
						errors.conflict(_("This idempotency key was already used for a different request."))
					return json.loads(existing.response) if existing.response else None

			previous = getattr(frappe.local, "aqar_ctx", None)
			frappe.local.aqar_ctx = ctx
			try:
				result = fn(*args, **kwargs)
			finally:
				frappe.local.aqar_ctx = previous

			if not ctx.audited:
				write_audit(
					organization=organization,
					actor=ctx.user,
					role=ctx.role,
					action=command,
					diff={k: v for k, v in kwargs.items() if k != "cmd"},
				)
			if scope_key:
				try:
					frappe.get_doc(
						{
							"doctype": "Aqar Idempotency Receipt",
							"scope_key": scope_key,
							"organization": organization,
							"user": ctx.user,
							"command": command,
							"digest": digest,
							"response": json.dumps(result, default=str),
						}
					).insert(ignore_permissions=True)
				except frappe.DuplicateEntryError:
					errors.conflict(_("A concurrent request with the same idempotency key is in progress."))
			return result

		@functools.wraps(fn)
		def wrapper(*args, **kwargs):
			return retry_on_deadlock(lambda: run(*args, **kwargs)) if retry else run(*args, **kwargs)

		return wrapper

	return decorator


def org_read(fn):
	"""Decorate a whitelisted read that takes `organization`; enforces membership."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		organization = kwargs.get("organization")
		user = frappe.session.user
		if user == "Guest":
			frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)
		if not organization:
			frappe.throw(_("Organization is required."), errors.AqarValidationError)
		if not is_platform_admin(user) and not get_membership(organization, user):
			frappe.throw(_("Not permitted for organization {0}").format(organization), errors.AqarForbiddenError)
		return fn(*args, **kwargs)

	return wrapper


def lock_row(doctype: str, name: str) -> None:
	"""Serialize concurrent commands on one record (SELECT ... FOR UPDATE)."""
	if not frappe.db.get_value(doctype, name, "name", for_update=True):
		frappe.throw(_("{0} {1} not found").format(doctype, name), frappe.DoesNotExistError)
