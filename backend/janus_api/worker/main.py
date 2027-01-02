import asyncio
import json
import logging
import os
import signal
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import purge_expired as purge_expired_audit
from janus_api.auth import models as auth_models
from janus_api.auth.prune import prune_retired_refreshes
from janus_api.backup import jobs as backup_jobs
from janus_api.business.automation_scan import lead_changes_once as workflow_lead_stages_once
from janus_api.business.automation_scan import scan_once as workflow_clock_once
from janus_api.business.engine import run_once as run_workflow_once
from janus_api.business.export_jobs import expire_once as export_expire_once
from janus_api.business.export_jobs import run_once as export_once
from janus_api.business.report_mail import run_once as report_once
from janus_api.calendars.sync import push_once as calendar_push_once
from janus_api.calendars.sync import sync_once as calendar_sync_once
from janus_api.callintel.jobs import process_once as call_recording_once
from janus_api.callintel.jobs import retention_once as call_audio_retention_once
from janus_api.core import redact
from janus_api.core.db import check_database_role, session_factory
from janus_api.crm.attachments import removals_once as file_removals_once
from janus_api.crm.background import run_once as crm_jobs_once
from janus_api.crm.morning import run_once as morning_once
from janus_api.crm.notifications import push_once as notification_push_once
from janus_api.crm.quotes_jobs import expire_once as quote_expire_once
from janus_api.crm.quotes_jobs import remind_once as quote_remind_once
from janus_api.crm.reminders import run_once as remind_once
from janus_api.crm.report_builder_mail import run_once as builder_report_once
from janus_api.crm.scoring_config import learn_once as lead_scoring_learn_once
from janus_api.crm.sequences_runner import run_once as sequence_once
from janus_api.crm.sequences_runner import sweep_once as sequence_sweep
from janus_api.developers.outbound import deliver_once as webhook_deliver_once
from janus_api.imports.worker import run_once as imports_once
from janus_api.knowledge.embed import embed_once as knowledge_embed_once
from janus_api.knowledge.worker import index_once as knowledge_once
from janus_api.plugins.marketplaces.poller import poll_once as marketplace_poll_once
from janus_api.plugins.providers.forms_family import run_once as forms_family_once
from janus_api.plugins.providers.meta_leads import check_once as meta_check_once
from janus_api.plugins.pulls import pull_once
from janus_api.portfolio.alerts import add_owner_defaults
from janus_api.portfolio.alerts import run_once as alert_once
from janus_api.portfolio.digest import run_once as digest_once
from janus_api.support.jobs import late_once as ticket_late_once
from janus_api.whatsapp.phone_app import sync_once as phone_sync_once
from janus_api.whatsapp.worker import (
    fetch_media_once,
    prune_events,
    reassign_once,
    sla_alert_once,
    wake_once,
)
from janus_api.whatsapp.worker import run_once as send_once
from janus_api.worker.service import run_once

DEFAULTS_EVERY = 600.0
AUDIT_PURGE_EVERY = 86_400.0

Job = Callable[[async_sessionmaker[AsyncSession]], Awaitable[bool]]
# Run several workers with JANUS_WORKER_LANES (e.g. "outbound" on one, "media" on another) so a
# slow lane, like downloading files, never delays sending. Default: every lane in one process.
LANES: dict[str, list[tuple[str, Job]]] = {
    "inbound": [("ingest", run_once)],
    "outbound": [("whatsapp_send", send_once)],
    "media": [("chat_media", fetch_media_once)],
    "timers": [
        ("chat_snooze", wake_once),
        ("chat_reassign", reassign_once),
        ("chat_sla", sla_alert_once),
        ("ticket_late", ticket_late_once),
        ("activity_reminders", remind_once),
        ("morning_summary", morning_once),
        # Meta sign-ins checked about twice a day each (revoked or expiring: needs attention).
        ("meta_check", meta_check_once),
        # Numbers that stay on the phone: Meta must be asked for their chats within 24 hours.
        ("whatsapp_phone_sync", phone_sync_once),
        ("notification_push", notification_push_once),
    ],
    # Workflow runs (and their waits) in their own lane, so a slow report never delays them.
    "automations": [
        ("workflows", run_workflow_once),
        # Quiet leads and deals, and schedules: a batch per due workflow, never a tight loop.
        ("workflow_clock", workflow_clock_once),
        ("workflow_lead_stages", workflow_lead_stages_once),
    ],
    "sequences": [("sequence_steps", sequence_once), ("sequence_stops", sequence_sweep)],
    "business": [
        ("digest", digest_once),
        ("alerts", alert_once),
        ("reports", report_once),
        # Builder reports (CRM & Sales → Reports) emailed on a schedule.
        ("crm_reports", builder_report_once),
    ],
    # The Owner's export of every record: built beside the other jobs (an asyncio task), its
    # files removed after 7 days. Give it its own worker for very large companies.
    "exports": [("business_export", export_once), ("business_export_expiry", export_expire_once)],
    # Company backups (on demand and scheduled), restores and sandbox copies (backup/jobs.py).
    "backups": [
        ("company_backup_schedule", backup_jobs.schedule_once),
        ("company_backup", backup_jobs.backup_once),
        ("company_data_job", backup_jobs.data_once),
    ],
    "quotes": [("quote_expiry", quote_expire_once), ("quote_reminders", quote_remind_once)],
    # Reading sources, then embedding their passages for search by meaning (knowledge/embed.py).
    "knowledge": [("knowledge_index", knowledge_once), ("knowledge_embed", knowledge_embed_once)],
    # IndiaMART and TradeIndia pull keys: one rate-limited provider call per run.
    "marketplaces": [("marketplace_pull", marketplace_poll_once)],
    # Plugins that Janus polls or keeps signed in: Google Sheets / Forms reads, Typeform renewals.
    "plugins": [("forms_family", forms_family_once)],
    # Polling plugins: IMAP, Microsoft 365 and Gmail inboxes, Exotel and Smartflo call records.
    "pulls": [("plugin_pulls", pull_once)],
    # Bring your data: big files and CRM pulls; give it its own worker for large imports.
    "imports": [("data_imports", imports_once)],
    # Lead scores and duplicate checks, asked for by the API and done here (crm/background.py).
    # Learned lead scoring models retrained weekly or when asked (crm/scoring_config.py).
    # Stored files of deleted records that storage refused to remove, retried (crm/attachments.py).
    "crm": [
        ("crm_jobs", crm_jobs_once),
        ("lead_scoring_learn", lead_scoring_learn_once),
        ("file_removals", file_removals_once),
    ],
    # Personal calendars: Janus meetings and calls pushed in, busy times read back (calendars/).
    "calendars": [("calendar_push", calendar_push_once), ("calendar_sync", calendar_sync_once)],
    # Outbound webhooks: signed POSTs of CRM events, retried with backoff (developers/outbound.py).
    "webhooks": [("webhook_deliveries", webhook_deliver_once)],
    # Call recordings fetched, transcribed and summarised (slow: provider downloads and speech to
    # text), and audio removed past each company's retention (callintel/jobs.py).
    "calls": [
        ("call_recordings", call_recording_once),
        ("call_audio_retention", call_audio_retention_once),
    ],
}


def lanes() -> list[str]:
    wanted = os.environ.get("JANUS_WORKER_LANES", "all").replace(" ", "")
    if wanted in ("", "all"):
        return list(LANES)
    chosen = [lane for lane in wanted.split(",") if lane]
    unknown = [lane for lane in chosen if lane not in LANES]
    if unknown:
        raise RuntimeError(f"Unknown worker lanes: {', '.join(unknown)}")
    return chosen


assert auth_models  # Register the users table referenced by lead ownership foreign keys.


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # Pull keys ride in provider query strings (IndiaMART, TradeIndia); httpx logs URLs.
    redact.install()
    await check_database_role()
    factory = session_factory()
    async with factory() as db:
        allowed = await db.scalar(
            text(
                "SELECT has_function_privilege(current_user, "
                "'public.claim_ingest_job()', 'EXECUTE')"
            )
        )
        if not allowed:
            raise RuntimeError("Worker requires the restricted janus_worker database role")
        await db.execute(text("SELECT public.ensure_raw_event_partitions()"))
        await db.commit()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    jobs = [(name, job) for lane in lanes() for name, job in LANES[lane]]
    logging.getLogger("janus").info(json.dumps({"event": "worker_started", "lanes": lanes()}))
    # Owners who never chose get the weekly email and red alerts; checked every ten minutes.
    defaults_due = 0.0
    audit_purge_due = 0.0
    try:
        while not stop.is_set():
            if loop.time() >= defaults_due:
                defaults_due = loop.time() + DEFAULTS_EVERY
                try:
                    await add_owner_defaults(factory)
                    await prune_events(factory)
                    await prune_retired_refreshes(factory)
                    # Audit events past what each company keeps them for, once a day.
                    if loop.time() >= audit_purge_due:
                        audit_purge_due = loop.time() + AUDIT_PURGE_EVERY
                        await purge_expired_audit(factory)
                except Exception as error:
                    logging.getLogger("janus").error(
                        json.dumps(
                            {
                                "event": "owner_defaults_failed",
                                "exception_type": type(error).__name__,
                            }
                        )
                    )
            busy = False
            for name, job in jobs:
                # Each job on its own: one that keeps failing never holds up the others.
                try:
                    busy = await job(factory) or busy
                except Exception as error:
                    logging.getLogger("janus").error(
                        json.dumps(
                            {
                                "event": "worker_transaction_failed",
                                "job": name,
                                "exception_type": type(error).__name__,
                            }
                        )
                    )
            if busy:
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass
    finally:
        await factory.kw["bind"].dispose()


if __name__ == "__main__":
    asyncio.run(main())
