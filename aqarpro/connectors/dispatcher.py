# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Scheduled connector maintenance.

Portal delivery is pull-based (tokenized feeds rendered from approved job
snapshots, see aqarpro.api.feeds); there are no outbound partner pushes to
dispatch. The hourly job reconciles stale publishing jobs.
"""

from __future__ import annotations


def run_scheduled_connector_sync() -> None:
	from aqarpro.api.publishing import reconcile_stale_jobs

	reconcile_stale_jobs()
