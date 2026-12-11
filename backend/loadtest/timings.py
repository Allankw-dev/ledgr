"""Times the screens and documents a school uses most, one request at a time, against the load-test API, and counts
the SQL statements each request sends to the database (each one is a round trip, so on a distant database every
statement adds the distance once).

    docker compose -f loadtest/docker-compose.yml run --rm -e LABEL=free tools python -m loadtest.timings

Writes loadtest/results/timings-<LABEL>.md and .json. Run loadtest.seed first.
"""

import json
import os
import statistics
import time
import uuid
from pathlib import Path

import requests
from sqlalchemy import create_engine, text

from loadtest import reset
from loadtest.setup_db import guarded_url

API = os.environ.get("API_URL", "http://api:4000")
LABEL = os.environ.get("LABEL", "run")
REPEAT = int(os.environ.get("REPEAT", "3"))
RESULTS = Path(__file__).resolve().parent / "results"
CALLBACK_SECRET = os.environ.get("MPESA_CALLBACK_SECRET", "")

# Statements the app sends on its own (the job worker and scheduler), not because of the request being timed.
BACKGROUND = ("FROM jobs", "UPDATE jobs", "pg_try_advisory", "pg_advisory", "pg_stat_statements", "FROM schools WHERE schools.auto_reminders")

engine = create_engine(guarded_url())


def wait_for_api() -> None:
    for _ in range(120):
        try:
            if requests.get(f"{API}/health", timeout=5).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise SystemExit("The API did not come up")


def reset_statements() -> None:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_stat_statements_reset()"))


def count_statements() -> int:
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT s.query, s.calls FROM pg_stat_statements s JOIN pg_roles r ON r.oid = s.userid "
            "WHERE r.rolname IN ('ledgr_app', 'postgres')"
        )).all()
    return sum(calls for query, calls in rows if not any(b in query for b in BACKGROUND))


def login(email: str, password: str) -> tuple[str, float]:
    started = time.perf_counter()
    resp = requests.post(f"{API}/api/auth/login", json={"email": email, "password": password}, timeout=120)
    elapsed = time.perf_counter() - started
    resp.raise_for_status()
    return resp.json()["token"], elapsed


def measure(name: str, call, repeat: int = REPEAT) -> dict:
    times, statements, size, status = [], [], 0, None
    for _ in range(repeat):
        reset_statements()
        started = time.perf_counter()
        resp = call()
        times.append(time.perf_counter() - started)
        statements.append(count_statements())
        size, status = len(resp.content), resp.status_code
    result = {"name": name, "status": status, "median_ms": round(statistics.median(times) * 1000),
              "max_ms": round(max(times) * 1000), "statements": min(statements), "bytes": size}
    print(f"{name:55s} {status}  {result['median_ms']:>7} ms  {result['statements']:>5} SQL  {size:>9} B", flush=True)
    return result


def main() -> None:
    seed = json.loads((RESULTS / "seed.json").read_text())
    password, school_id, next_term = seed["password"], seed["school_id"], seed["next_term_id"]
    wait_for_api()
    reset.main()  # same data for every server setup, and next term not yet invoiced

    with engine.begin() as conn:
        term3 = conn.execute(text("SELECT id FROM terms WHERE school_id = :s AND name = 'Term 3 2026'"),
                             {"s": school_id}).scalar_one()
        student_id, invoice_id = conn.execute(text(
            "SELECT i.student_id, i.id FROM invoices i WHERE i.term_id = :t AND i.status = 'PARTIALLY_PAID' LIMIT 1"
        ), {"t": term3}).one()
        payment_id = conn.execute(text(
            "SELECT id FROM payments WHERE invoice_id = :i ORDER BY paid_at LIMIT 1"), {"i": invoice_id}).scalar_one()
    results = []
    logins = [login("bursar1@s1.loadtest.example", password)[1] for _ in range(REPEAT)]
    token = login("bursar1@s1.loadtest.example", password)[0]
    results.append({"name": "Sign in (bursar)", "status": 200, "median_ms": round(statistics.median(logins) * 1000),
                    "max_ms": round(max(logins) * 1000), "statements": None, "bytes": 0})
    print(f"{'Sign in (bursar)':55s} 200  {results[-1]['median_ms']:>7} ms", flush=True)
    staff = {"Authorization": f"Bearer {token}"}

    def get(path, **params):
        return lambda: requests.get(f"{API}{path}", headers=staff, params=params, timeout=300)

    results.append(measure("Generate next term's invoices (2,000 students)", lambda: requests.post(
        f"{API}/api/invoices/bulk-generate", headers=staff, timeout=900,
        json={"term_id": next_term, "due_date": "2027-01-15T21:00:00Z"}), repeat=1))

    results += [
        measure("Dashboard: analytics", get("/api/reports/analytics")),
        measure("Dashboard: recent invoices", get("/api/invoices", page=1, page_size=10)),
        measure("Dashboard: anomalies", get("/api/payments/anomalies")),
        measure("Unread badge (every 25 s per user)", get("/api/notifications/summary")),
        measure("Invoices: page 1", get("/api/invoices", page=1, page_size=25)),
        measure("Invoices: page 40 of a term", get("/api/invoices", page=40, page_size=25, term_id=term3)),
        measure("Invoices: overdue only", get("/api/invoices", page=1, page_size=25, status="OVERDUE")),
        measure("Students: page 1", get("/api/students", page=1, page_size=25)),
        measure("Student details", get(f"/api/students/{student_id}/details")),
        measure("Student statement (PDF)", get(f"/api/students/{student_id}/statement")),
        measure("Invoice (PDF)", get(f"/api/invoices/{invoice_id}/pdf")),
        measure("Receipt (PDF)", get(f"/api/payments/{payment_id}/receipt")),
        measure("Unallocated payments", get("/api/payments/unallocated")),
        measure("M-Pesa mismatches", get("/api/payments/mpesa-mismatches")),
        measure("Audit log page 1", get("/api/audit-logs", page=1, page_size=25)),
        measure("Aging report", get("/api/reports/aging")),
        measure("Aging report export (Excel)", get("/api/reports/aging/export", format="xlsx")),
        measure("Fee report export, Term 3 (Excel)", get("/api/reports/bursar-export", term_id=term3, format="xlsx")),
        measure("Fee report export, Term 3 (CSV)", get("/api/reports/bursar-export", term_id=term3, format="csv")),
    ]

    adm = seed["admission_numbers"][7]
    results.append(measure("Record a cash payment", lambda: requests.post(
        f"{API}/api/payments", timeout=60, headers={**staff, "Idempotency-Key": str(uuid.uuid4())},
        json={"student_id": student_id, "amount": "500", "method": "CASH", "reference_code": "LOADTEST"})))
    results.append(measure("M-Pesa paybill payment arrives (C2B)", lambda: requests.post(
        f"{API}/api/payments/c2b/confirmation", params={"token": CALLBACK_SECRET}, timeout=60, json={
            "TransID": "L" + uuid.uuid4().hex[:9].upper(), "TransTime": "20261211103000", "TransAmount": "1500.00",
            "BusinessShortCode": seed["shortcode"], "BillRefNumber": adm, "MSISDN": "254700000001",
            "FirstName": "LOAD", "LastName": "TEST"})))

    parent_logins = []
    for email in seed["parents"][:REPEAT]:
        t, elapsed = login(email, password)
        parent_logins.append(elapsed)
    results.append({"name": "Sign in (parent)", "status": 200, "median_ms": round(statistics.median(parent_logins) * 1000),
                    "max_ms": round(max(parent_logins) * 1000), "statements": None, "bytes": 0})
    parent = {"Authorization": f"Bearer {t}"}
    results += [
        measure("Parent: children, invoices and balances", lambda: requests.get(
            f"{API}/api/parent/students", headers=parent, timeout=60)),
        measure("Parent: notifications", lambda: requests.get(f"{API}/api/parent/notifications", headers=parent, timeout=60)),
        measure("Parent: profile", lambda: requests.get(f"{API}/api/users/me", headers=parent, timeout=60)),
    ]

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"timings-{LABEL}.json").write_text(json.dumps(results, indent=1))
    lines = ["| Request | Median | Slowest | SQL statements | Status |", "|---|---:|---:|---:|---|"]
    for r in results:
        stmts = "" if r["statements"] is None else r["statements"]
        lines.append(f"| {r['name']} | {r['median_ms']:,} ms | {r['max_ms']:,} ms | {stmts} | {r['status']} |")
    (RESULTS / f"timings-{LABEL}.md").write_text("\n".join(lines) + "\n")
    bad = [r for r in results if r["status"] >= 400]
    if bad:
        raise SystemExit(f"{len(bad)} request(s) failed: " + ", ".join(f"{r['name']} ({r['status']})" for r in bad))


if __name__ == "__main__":
    main()
