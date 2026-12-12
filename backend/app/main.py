import logging
import secrets
import threading
import time
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from sqlalchemy.exc import OperationalError, TimeoutError as SQLAlchemyPoolTimeout
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.core.config import settings
from app.core import background
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.observability import RequestLogMiddleware, init_sentry, setup_logging
from app.core.database import SystemSessionLocal, engine
from app.core.locks import try_advisory_lock
from app.core.jobs import worker_loop
from app.core.rate_limit import limiter
from app.core.body_limit import BodySizeLimitMiddleware
from app.models.school import School
from app.routers import auth, students, student_import, invoices, invoice_documents, payments, terms, fee_structures, parent, users, mpesa, c2b, receipts, reports, assistant, announcements, automation, audit_logs, parent_assistant, messages, teachers, class_groups, notifications, webauthn_auth, notifications_general, attachments, direct_messages, subscription, platform, platform_mpesa, privacy, staff
from app.routers.students import guardian_requests_router
from app.services.overdue_automation_service import run_overdue_reminder_sweep
from app.services.subscription_service import compute_state

setup_logging()
logger = logging.getLogger(__name__)

# Optional error monitoring — only active when SENTRY_DSN is set.
init_sentry()

scheduler = BackgroundScheduler()

# In-process queue worker thread (see core/jobs.py). One thread is plenty for
# an in-process worker — it just claims a small batch and runs handlers, which
# are themselves I/O-bound (SMTP/SMS calls). Running several API instances
# means several of these threads, all pulling from the same `jobs` table
# safely (FOR UPDATE SKIP LOCKED); set RUN_JOB_WORKER=false to run the queue
# via `python -m app.worker` instead (recommended once volume grows enough
# that queue work should scale independently of the API).
_job_worker_stop = threading.Event()
_job_worker_thread: threading.Thread | None = None


def _ping_sweep_heartbeat() -> None:
    """Tell the external heartbeat monitor (Healthchecks.io etc.) the sweep ran."""
    if not settings.sweep_heartbeat_url:
        return
    try:
        import httpx

        httpx.get(settings.sweep_heartbeat_url, timeout=5)
    except Exception:  # noqa: BLE001 — monitoring must never break the sweep
        logger.warning("Could not ping sweep heartbeat URL")


def run_daily_overdue_sweep() -> None:
    """Runs across every opted-in school using SystemSessionLocal — this
    fires from a background thread with no incoming request and therefore
    no JWT/tenant context for Row-Level Security to key off of, the same
    situation the M-Pesa webhook is in (see database.py's comment on
    SystemSessionLocal). Tenant isolation here comes from this function's
    own explicit school_id loop, not from RLS."""
    from sqlalchemy import select  # local import — only this scheduled job needs it

    # If several workers/instances each run the scheduler, only one of them
    # does the school loop at a time. (Each school is ALSO locked individually
    # inside run_overdue_reminder_sweep, and every reminder is recorded as
    # soon as it is sent, so a second pass finds nothing left to send.)
    with try_advisory_lock("daily-overdue-sweep") as got_lock:
        if not got_lock:
            logger.info("Daily overdue sweep already running elsewhere — skipping on this worker")
            return

        db = SystemSessionLocal()
        try:
            candidates = db.execute(
                select(School.id, School.subscription_status, School.trial_ends_at, School.paid_until).where(
                    School.auto_reminders_enabled == True  # noqa: E712
                )
            ).all()
            # A school that has stopped paying (read-only: expired or suspended) must not keep spending the operator's
            # SMS and email credits on automatic reminders. Its parents can still pay; it just doesn't get nagged for it.
            school_ids = [r.id for r in candidates if not compute_state(r.subscription_status, r.trial_ends_at, r.paid_until).read_only]
            skipped = len(candidates) - len(school_ids)
            if skipped:
                logger.info("Daily overdue sweep: skipping %d read-only school(s)", skipped)
            for school_id in school_ids:
                try:
                    result = run_overdue_reminder_sweep(db, school_id)
                    logger.info(
                        "Overdue reminder sweep for school %s: checked=%d sent=%d errors=%d",
                        school_id, result.invoices_checked, result.reminders_sent, len(result.errors),
                    )
                except Exception:  # noqa: BLE001 — one school's failure shouldn't stop the rest
                    logger.exception("Overdue reminder sweep failed for school %s", school_id)
                    db.rollback()  # leave the session usable for the next school
            _ping_sweep_heartbeat()
        finally:
            db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001 — required by FastAPI's lifespan signature
    # Sync route handlers run on a shared thread pool (40 threads by default).
    # Every request waiting on the database or an SMS/email provider holds one,
    # so give it more headroom — threads are cheap, the DB pool is what limits
    # real concurrency (see db_pool_size in config.py).
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_size

    # Runs daily at 08:00 Nairobi time. A fixed clock time (rather than "24h
    # after this process started") means restarts, deploys and recycled
    # workers can't push the sweep around or silently skip it: a run that
    # was missed by less than an hour still fires (misfire_grace_time), and
    # re-running is always safe because every reminder tier is recorded
    # per invoice the moment it's sent. A bursar can also trigger a sweep
    # immediately via POST /api/automation/run-now.
    #
    # With multiple workers/instances every one of them schedules this job,
    # but the advisory locks in run_daily_overdue_sweep / run_overdue_reminder_sweep
    # make sure only one actually does the work. Set RUN_SCHEDULER=false on an
    # instance to stop it scheduling at all.
    if settings.run_scheduler:
        scheduler.add_job(
            run_daily_overdue_sweep,
            CronTrigger(hour=8, minute=0, timezone="Africa/Nairobi"),
            id="overdue_reminder_sweep",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
            replace_existing=True,
        )
        scheduler.start()
    else:
        logger.info("RUN_SCHEDULER=false — daily overdue sweep disabled on this instance")

    global _job_worker_thread
    if settings.run_job_worker:
        _job_worker_thread = threading.Thread(
            target=worker_loop, args=(_job_worker_stop,), name="ledgr-job-worker", daemon=True
        )
        _job_worker_thread.start()
    else:
        logger.info("RUN_JOB_WORKER=false — run `python -m app.worker` as a separate process instead")

    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)
    _job_worker_stop.set()
    if _job_worker_thread is not None:
        _job_worker_thread.join(timeout=10)
    background.shutdown()


# Interactive API docs list every endpoint and its schema — handy in dev, a
# free map of the attack surface in production.
_docs_kwargs = (
    {"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.is_production_like else {}
)
app = FastAPI(title="Ledgr API", version="0.1.0", lifespan=lifespan, **_docs_kwargs)

# Rate limiting — auth endpoints are the prime brute-force target, and are
# decorated individually in app/routers/auth.py (@limiter.limit(...)).
# This MUST be the same Limiter instance those decorators use — importing
# from app.core.rate_limit rather than constructing a second one here is
# what makes that true; two separate Limiter() instances would silently
# not rate-limit anything, since slowapi checks against app.state.limiter.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Resolve the real client IP from X-Forwarded-For (for rate limiting and audit
# logs). Done here, in the app, rather than trusting each server launcher to
# do it: under gunicorn's uvicorn worker the launcher-level setting was NOT
# taking effect and every user appeared as 127.0.0.1 — one shared bucket.
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.forwarded_allow_ips)

# Compress larger JSON responses (lists, analytics) — big bandwidth savings on
# slow mobile connections. Small responses are left alone.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(SecurityHeadersMiddleware)

# Inside CORS (so a 413 still carries CORS headers and the browser can show the real error), outside the app.
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    # No cookies are used anywhere: the app authenticates with an Authorization header. Leaving credentials
    # off means a malicious site can never ride a browser's stored cookies into this API.
    allow_credentials=False,
    # Only what the frontend actually sends (see frontend/src/api). Anything else is refused at preflight.
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID", "If-None-Match"],
    # Polled chat threads answer 304 when unchanged; the browser only lets the app read the ETag if it is exposed.
    expose_headers=["ETag"],
    max_age=600,
)
# Added last = outermost: sees every request, including CORS preflights.
app.add_middleware(RequestLogMiddleware)


@app.exception_handler(OperationalError)
@app.exception_handler(SQLAlchemyPoolTimeout)
async def database_unavailable_handler(request: Request, exc: Exception):  # noqa: ARG001
    # Database unreachable or the connection pool is saturated. A 503 with
    # Retry-After tells clients (and load balancers) this is temporary, rather
    # than a generic 500 that looks like a bug in the request.
    logger.error("Database unavailable: %s", exc.__class__.__name__)
    return JSONResponse(
        status_code=503,
        content={"error": "Service temporarily unavailable, please try again shortly"},
        headers={"Retry-After": "5"},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):  # noqa: ARG001
    # Never leak stack traces or internals to the client — but DO keep them in the logs.
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"error": "Internal server error"})


app.include_router(subscription.router)
app.include_router(platform.router)
app.include_router(platform_mpesa.router)
app.include_router(auth.router)
app.include_router(student_import.router)
app.include_router(students.router)
app.include_router(invoices.router)
app.include_router(invoice_documents.router)
app.include_router(payments.router)
app.include_router(terms.router)
app.include_router(terms.classes_router)
app.include_router(fee_structures.router)
app.include_router(parent.router)
app.include_router(users.router)
app.include_router(mpesa.router)
app.include_router(c2b.router)
app.include_router(guardian_requests_router)
app.include_router(receipts.router)
app.include_router(reports.router)
app.include_router(assistant.router)
app.include_router(announcements.router)
app.include_router(automation.router)
app.include_router(audit_logs.router)
app.include_router(parent_assistant.router)
app.include_router(messages.router)
app.include_router(teachers.router)
app.include_router(staff.router)
app.include_router(class_groups.router)
app.include_router(notifications.router)
app.include_router(notifications_general.router)
app.include_router(attachments.router)
app.include_router(direct_messages.router)
app.include_router(webauthn_auth.router)
app.include_router(privacy.router)


@app.get("/")
@app.head("/")
def root():
    """No real content lives here — this only exists so a platform-level
    port/liveness probe hitting bare `/` (Render, uptime bots, etc.) gets a
    cheap 200 instead of a 404. Real health checks belong on /health below."""
    return {"service": "ledgr-api", "status": "ok"}


@app.get("/health")
def health():
    """Liveness — is the process up? Cheap, never touches the database."""
    return {"status": "ok"}


@app.get("/health/ready")
@limiter.limit("120/minute")  # per IP: far above any monitor's pace, but stops it being a free way to hammer the database
def health_ready(request: Request):
    """Readiness — can this instance actually serve requests? Point your
    load balancer / uptime monitor here so a worker that has lost its
    database is taken out of rotation instead of returning errors."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ok"}


@app.get("/health/status")
def health_status(token: str = ""):
    """Deep check for an uptime monitor's keyword/status alert. Hidden (404)
    unless MONITOR_TOKEN is set and matches. Returns 503 when something needs
    attention: DB down, jobs stuck or dead, scheduler/worker not running."""
    if not settings.monitor_token or not secrets.compare_digest(
        token.encode(), settings.monitor_token.encode()
    ):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    checks: dict = {}
    problems: list[str] = []
    try:
        start = time.perf_counter()
        with SystemSessionLocal() as db:
            row = db.execute(
                text(
                    "SELECT "
                    "count(*) FILTER (WHERE status = 'pending') AS pending, "
                    "count(*) FILTER (WHERE status = 'running') AS running, "
                    "count(*) FILTER (WHERE status = 'dead' AND finished_at > now() - interval '24 hours') AS dead_24h, "
                    "coalesce(extract(epoch FROM (now() - min(run_at) "
                    "FILTER (WHERE status = 'pending' AND run_at <= now()))), 0) AS oldest_pending_s "
                    "FROM jobs"
                )
            ).one()
        checks["db_ms"] = round((time.perf_counter() - start) * 1000)
        checks["jobs_pending"] = row.pending
        checks["jobs_running"] = row.running
        checks["jobs_dead_24h"] = row.dead_24h
        checks["oldest_pending_s"] = round(float(row.oldest_pending_s))
        if row.dead_24h > 0:
            problems.append(f"{row.dead_24h} job(s) exhausted retries in the last 24h")
        if float(row.oldest_pending_s) > 600:
            problems.append("job queue backlog: oldest pending job is over 10 minutes old")
    except Exception:  # noqa: BLE001
        logger.exception("Status check could not query the database")
        problems.append("database unavailable")

    if settings.run_job_worker:
        alive = _job_worker_thread is not None and _job_worker_thread.is_alive()
        checks["job_worker_alive"] = alive
        if not alive:
            problems.append("job worker thread is not running")
    if settings.run_scheduler:
        checks["scheduler_running"] = scheduler.running
        if not scheduler.running:
            problems.append("scheduler is not running")

    checks["file_storage"] = settings.file_storage_backend
    if settings.file_storage_backend == "none":
        problems.append("no durable file storage: chat photos and files are refused (set SUPABASE_URL and SUPABASE_SERVICE_KEY)")

    body = {"status": "degraded" if problems else "ok", "problems": problems, "checks": checks}
    return JSONResponse(status_code=503 if problems else 200, content=body)
