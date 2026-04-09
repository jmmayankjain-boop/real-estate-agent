"""
Scheduler Service
-----------------
Uses APScheduler (BackgroundScheduler) to:
  • Trigger crawl + notification for each active UserPreference on schedule.
  • Schedule fires at 08:00 IST on the correct day (based on frequency).
  • Jobs are stored in SQLite so they survive server restarts.
  • On first-ever submission the crawl runs immediately (as per spec).
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy  import SQLAlchemyJobStore
from apscheduler.executors.pool        import ThreadPoolExecutor

from config          import settings
from models.database import SessionLocal, UserPreference

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

# ─────────────────────────────────────────────────────────────────────────────
#  Singleton scheduler
# ─────────────────────────────────────────────────────────────────────────────

_scheduler: Optional[BackgroundScheduler] = None


def get_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is None:
        jobstores  = {"default": SQLAlchemyJobStore(url=settings.DATABASE_URL)}
        executors  = {"default": ThreadPoolExecutor(max_workers=4)}
        job_defaults = {"coalesce": True, "max_instances": 1}
        _scheduler = BackgroundScheduler(
            jobstores=jobstores,
            executors=executors,
            job_defaults=job_defaults,
            timezone=IST,
        )
    return _scheduler


def start_scheduler():
    sched = get_scheduler()
    if not sched.running:
        sched.start()
        logger.info("APScheduler started")


def shutdown_scheduler():
    sched = get_scheduler()
    if sched.running:
        sched.shutdown(wait=False)
        logger.info("APScheduler stopped")


# ─────────────────────────────────────────────────────────────────────────────
#  Frequency helpers
# ─────────────────────────────────────────────────────────────────────────────

_FREQ_DAYS = {
    "3days":  3,
    "7days":  7,
    "30days": 30,
}


def _next_run_at(frequency: str) -> datetime:
    """Return the next 08:00 IST run time based on frequency."""
    days = _FREQ_DAYS.get(frequency, 7)
    now_ist = datetime.now(IST)
    target = now_ist + timedelta(days=days)
    # Pin to 08:00 IST on that day
    return target.replace(hour=8, minute=0, second=0, microsecond=0)


# ─────────────────────────────────────────────────────────────────────────────
#  Job function executed by APScheduler
# ─────────────────────────────────────────────────────────────────────────────

def _run_job_for_user(user_pref_id: int):
    """Called by the scheduler at the scheduled time."""
    # Import here to avoid circular imports at module load time
    from services.crawler_orchestrator import (
        run_crawl, select_listings_to_send, mark_as_sent,
    )
    from services.notification_service import send_whatsapp, send_email

    db = SessionLocal()
    try:
        user_pref = db.query(UserPreference).filter_by(id=user_pref_id).first()
        if not user_pref or not user_pref.is_active:
            logger.info(f"Skipping job for user_pref #{user_pref_id} — inactive/deleted")
            return

        # Compute next run time *before* sending (so we can include it in message)
        next_run = _next_run_at(user_pref.frequency)

        # Run crawl
        new_listings = run_crawl(user_pref, db)

        # Select what to inline vs Excel
        inline, excel = select_listings_to_send(new_listings)

        # Send notifications
        send_whatsapp(
            to_number=user_pref.whatsapp_number,
            inline_listings=inline,
            excel_listings=excel,
            user_pref=user_pref,
            next_crawl_at=next_run,
        )
        send_email(
            to_email=user_pref.email,
            inline_listings=inline,
            excel_listings=excel,
            user_pref=user_pref,
            next_crawl_at=next_run,
        )

        # Mark sent
        if inline or excel:
            mark_as_sent(user_pref_id, inline + excel, db)

        # Update next_crawl_at in DB
        user_pref.next_crawl_at = next_run
        db.commit()

        # Reschedule next run
        schedule_next_run(user_pref_id, user_pref.frequency)

    except Exception as exc:
        logger.error(f"Job for user_pref #{user_pref_id} failed: {exc}", exc_info=True)
    finally:
        db.close()


# ─────────────────────────────────────────────────────────────────────────────
#  Public API used by app.py
# ─────────────────────────────────────────────────────────────────────────────

def run_immediately(user_pref_id: int):
    """
    Trigger a crawl right now (used on first form submission, per spec).
    Runs in a background thread via APScheduler so the HTTP response
    returns quickly.
    """
    sched = get_scheduler()
    job_id = f"immediate_{user_pref_id}_{datetime.now().timestamp()}"
    sched.add_job(
        _run_job_for_user,
        trigger="date",
        run_date=datetime.now(IST),
        args=[user_pref_id],
        id=job_id,
        replace_existing=True,
    )
    logger.info(f"Immediate crawl scheduled for user_pref #{user_pref_id}")


def schedule_next_run(user_pref_id: int, frequency: str):
    """
    Schedule (or reschedule) the recurring crawl for a user preference.
    Always fires at 08:00 IST on the target day.
    """
    sched = get_scheduler()
    next_run = _next_run_at(frequency)
    job_id = f"recur_{user_pref_id}"

    sched.add_job(
        _run_job_for_user,
        trigger="date",
        run_date=next_run,
        args=[user_pref_id],
        id=job_id,
        replace_existing=True,
    )
    logger.info(
        f"Next crawl for user_pref #{user_pref_id} scheduled at "
        f"{next_run.strftime('%Y-%m-%d %H:%M IST')}"
    )
    return next_run


def cancel_jobs(user_pref_id: int):
    """Remove all scheduled jobs for a user preference."""
    sched = get_scheduler()
    for job_id in [f"recur_{user_pref_id}"]:
        try:
            sched.remove_job(job_id)
        except Exception:
            pass
    logger.info(f"Cancelled jobs for user_pref #{user_pref_id}")
