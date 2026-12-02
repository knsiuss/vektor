"""Cron expression matcher and HMAC webhook verifier for autonomous workflows."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from datetime import datetime

from modules.workflows.models import WorkflowDefinition


def _match_field(field: str, value: int, minimum: int, maximum: int) -> bool:
    for part in field.split(","):
        token = part.strip()
        if not token:
            return False
        step = 1
        if "/" in token:
            base, raw_step = token.split("/", 1)
            if not raw_step.isdigit() or int(raw_step) <= 0:
                return False
            step = int(raw_step)
            token = base
        if token == "*":
            if (value - minimum) % step == 0 and minimum <= value <= maximum:
                return True
            continue
        if "-" in token:
            lo_s, hi_s = token.split("-", 1)
            if not (lo_s.isdigit() and hi_s.isdigit()):
                return False
            lo, hi = int(lo_s), int(hi_s)
            if lo > hi or lo < minimum or hi > maximum:
                return False
            if lo <= value <= hi and (value - lo) % step == 0:
                return True
            continue
        if not token.isdigit():
            return False
        num = int(token)
        if num < minimum or num > maximum:
            return False
        if value == num:
            return True
    return False


def matches_cron(expr: str, dt: datetime) -> bool:
    """Return True when a standard 5-field cron expression matches ``dt``."""
    parts = expr.strip().split()
    if len(parts) != 5:
        return False
    minute, hour, dom, month, dow = parts
    # Normalize Python weekday (Mon=0..Sun=6) to standard cron (Sun=0..Sat=6).
    cron_dow = (dt.weekday() + 1) % 7
    return (
        _match_field(minute, dt.minute, 0, 59)
        and _match_field(hour, dt.hour, 0, 23)
        and _match_field(dom, dt.day, 1, 31)
        and _match_field(month, dt.month, 1, 12)
        and (_match_field(dow, cron_dow, 0, 7) or (cron_dow == 0 and _match_field(dow, 7, 0, 7)))
    )


def verify_workflow_webhook_signature(
    body: bytes,
    secret: str,
    signature_header: str | None,
) -> bool:
    """Verify HMAC-SHA256 webhook signature using constant-time comparison."""
    if not secret or not signature_header:
        return False
    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:]
    if not provided:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided.lower())


class WorkflowScheduler:
    """Evaluates enabled cron-triggered workflows due at a given timestamp."""

    def due_workflows(
        self,
        workflows: Iterable[WorkflowDefinition],
        now: datetime,
    ) -> list[WorkflowDefinition]:
        due: list[WorkflowDefinition] = []
        for wf in workflows:
            if not wf.enabled or wf.trigger_type != "cron" or not wf.cron_expr:
                continue
            if matches_cron(wf.cron_expr, now):
                due.append(wf)
        return due
