"""Fee-deadline traffic against the LOAD-TEST copy of Ledgr (loadtest/docker-compose.yml). Never point it at production.

Who is simulated, and how each behaves (taken from the frontend's own polling and pages):
  * Parents, from all the seeded schools. A parent opens the dashboard (profile, children with invoices and balances,
    notifications), then keeps it open: the unread badge polls every 25 s. Now and then they download an invoice or a
    receipt. One in PASSWORD_SHARE signs in with a password; the rest are already signed in (loadtest.tokens).
  * Paying parents (Loadtest Academy 1 takes paybill payments): "Safaricom" sends the C2B confirmation for one of
    their children, then the parent's screen re-checks the balances every 3 s, as usePaymentWatch does.
  * Bursars (3): invoices, student details, statements, recording cash, reconciliation, reports, an export now and then.

Steps up the number of parents online (STEPS, each held STEP_SECONDS; new ones arrive SPAWN_RATE a second) so the
report shows where it starts to strain.

    docker compose -f loadtest/docker-compose.yml run --rm locust -f locustfile.py --headless --host http://api:4000 \
        --csv results/load-<label> --html results/load-<label>.html
"""

import json
import os
import random
import uuid
from pathlib import Path

import gevent
from locust import HttpUser, LoadTestShape, between, events, task

RESULTS = Path(__file__).resolve().parent / "results"
TOKENS = json.loads((RESULTS / "tokens.json").read_text())
SEED = json.loads((RESULTS / "seed.json").read_text())
CALLBACK_SECRET = os.environ.get("MPESA_CALLBACK_SECRET", "loadtest-only-callback-secret-0123456789")
PASSWORD_SHARE = int(os.environ.get("PASSWORD_SHARE", "5"))  # 1 parent in 5 types a password
STEPS = [int(n) for n in os.environ.get("STEPS", "25,50,100,200,400").split(",")]
STEP_SECONDS = int(os.environ.get("STEP_SECONDS", "120"))
# New parents arriving per second. 2 a second is 120 a minute: a surge, but people arriving, not a wall of them at once.
SPAWN_RATE = float(os.environ.get("SPAWN_RATE", "2"))
BURSARS = 3

_parents = TOKENS["parents"][:]
random.Random(7).shuffle(_parents)
_next_parent = 0


def fake_ip() -> str:
    """Each parent comes from their own address, as on the internet (the API trusts X-Forwarded-For in this setup)."""
    return f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"


class Parent(HttpUser):
    weight = 100
    wait_time = between(20, 30)  # the unread badge polls every 25 s

    def on_start(self):
        global _next_parent
        self.me = _parents[_next_parent % len(_parents)]
        _next_parent += 1
        self.children = []
        self.client.headers["X-Forwarded-For"] = fake_ip()
        token = self.me["token"]
        if random.randint(1, PASSWORD_SHARE) == 1:
            resp = self.client.post("/api/auth/login", name="sign in (password)",
                                    json={"email": self.me["email"], "password": SEED["password"]})
            if resp.ok:
                token = resp.json()["token"]
        self.client.headers["Authorization"] = f"Bearer {token}"
        self.dashboard()

    def dashboard(self):
        self.client.get("/api/users/me", name="parent: profile")
        children = self.client.get("/api/parent/students", name="parent: children and balances")
        self.client.get("/api/parent/notifications", name="parent: notifications")
        if children.ok:
            self.children = children.json()

    @task(20)
    def unread_badge(self):
        self.client.get("/api/notifications/summary", name="unread badge (25 s poll)")

    @task(3)
    def reopen_dashboard(self):
        self.dashboard()

    @task(2)
    def download_invoice(self):
        invoices = [i for c in self.children for i in c.get("invoices", [])]
        if invoices:
            self.client.get(f"/api/invoices/{random.choice(invoices)['id']}/pdf", name="parent: invoice PDF")

    @task(1)
    def download_receipt(self):
        payments = [p for c in self.children for i in c.get("invoices", []) for p in i.get("payments", [])]
        payments = [p for p in payments if float(p.get("amount", 0)) > 0]
        if payments:
            self.client.get(f"/api/payments/{random.choice(payments)['id']}/receipt", name="parent: receipt PDF")

    @task(4)
    def pay_by_paybill(self):
        if not self.me["pays_by_paybill"]:
            self.unread_badge()
            return
        # Safaricom's confirmation, from Safaricom: no parent token on it.
        self.client.post(
            "/api/payments/c2b/confirmation", name="M-Pesa C2B confirmation", params={"token": CALLBACK_SECRET},
            headers={"Authorization": None}, json={
                "TransID": "L" + uuid.uuid4().hex[:9].upper(), "TransTime": "20261211190000",
                "TransAmount": str(random.choice([1000, 2500, 5000, 7500, 10000])),
                "BusinessShortCode": SEED["shortcode"], "BillRefNumber": random.choice(self.me["admissions"]),
                "MSISDN": "2547" + str(random.randint(10000000, 99999999)), "FirstName": "PARENT"})
        # The parent's screen watching for the money: every 3 s, a few times.
        for _ in range(random.randint(2, 5)):
            gevent.sleep(3)
            self.client.get("/api/parent/students", name="parent: watching for the payment (3 s)")


class Bursar(HttpUser):
    fixed_count = BURSARS
    wait_time = between(5, 15)

    def on_start(self):
        self.client.headers["Authorization"] = f"Bearer {TOKENS['bursars'][0]['token']}"
        self.client.headers["X-Forwarded-For"] = fake_ip()
        page = self.client.get("/api/invoices", params={"page": 1, "page_size": 100}, name="bursar: invoices")
        self.invoices = page.json().get("items", []) if page.ok else []

    def _student(self):
        return random.choice(self.invoices)["student_id"] if self.invoices else None

    @task(5)
    def invoices_page(self):
        self.client.get("/api/invoices", params={"page": random.randint(1, 60), "page_size": 25}, name="bursar: invoices")

    @task(2)
    def overdue(self):
        self.client.get("/api/invoices", params={"page": 1, "page_size": 25, "status": "OVERDUE"},
                        name="bursar: overdue invoices")

    @task(4)
    def student(self):
        if sid := self._student():
            self.client.get(f"/api/students/{sid}/details", name="bursar: student details")

    @task(2)
    def statement(self):
        if sid := self._student():
            self.client.get(f"/api/students/{sid}/statement", name="bursar: statement PDF")

    @task(2)
    def record_cash(self):
        if sid := self._student():
            self.client.post("/api/payments", name="bursar: record cash payment",
                             headers={"Idempotency-Key": str(uuid.uuid4())},
                             json={"student_id": sid, "amount": "200", "method": "CASH"})

    @task(2)
    def dashboard(self):
        self.client.get("/api/reports/analytics", name="bursar: dashboard analytics")
        self.client.get("/api/notifications/summary", name="unread badge (25 s poll)")

    @task(1)
    def reconciliation(self):
        self.client.get("/api/payments/unallocated", name="bursar: unallocated payments")
        self.client.get("/api/payments/mpesa-mismatches", name="bursar: M-Pesa mismatches")

    @task(1)
    def aging(self):
        self.client.get("/api/reports/aging", name="bursar: aging report")

    @task(1)
    def export(self):
        if random.random() < 0.3:
            self.client.get("/api/reports/bursar-export", params={"term_id": SEED["next_term_id"], "format": "xlsx"},
                            name="bursar: fee report Excel")


class Steps(LoadTestShape):
    """Parents online: STEPS[0] for STEP_SECONDS, then STEPS[1], and so on (plus the bursars)."""

    def tick(self):
        step = int(self.get_run_time() // STEP_SECONDS)
        if step >= len(STEPS):
            return None
        return STEPS[step] + BURSARS, SPAWN_RATE


@events.quitting.add_listener
def _summary(environment, **_kwargs):
    total = environment.stats.total
    print(f"TOTAL {total.num_requests} requests, {total.num_failures} failed, "
          f"p95 {total.get_response_time_percentile(0.95)} ms")
