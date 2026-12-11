"""Fills the load-test database with schools shaped like real ones: classes, a year of terms, fees, invoices, payments,
M-Pesa records, parents and audit entries.

    docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.seed
    (LOADTEST_SCHOOLS=5, LOADTEST_STUDENTS=2000 per school by default)

School 1, "Loadtest Academy 1", is the one the load test signs in to. It takes M-Pesa on the server-wide paybill
(600999 in docker-compose.yml), as a school in "Server-wide" mode does. The other schools are its neighbours on the same
server, so every query has other schools' rows to skip past, as production would.

Term 1, 2 and 3 of 2026 are history (invoiced, mostly paid, some arrears). Term 1 2027 has its fees set but no
invoices yet: loadtest/timings.py generates them through the API, as a bursar would at the start of term.

Every account's password is PASSWORD below, which is why loadtest.setup_db.guarded_url refuses any real database.
"""

import json
import os
import random
import string
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, insert, text

from app.core.security import hash_password
from app.models.enums import (
    FeeCategory,
    GuardianLinkStatus,
    InvoiceStatus,
    MpesaTransactionStatus,
    PaymentMethod,
    PaymentStatus,
    UserRole,
)
from app.models.invoice import FeeStructure, Invoice, InvoiceItem
from app.models.mpesa_transaction import MpesaTransaction
from app.models.payment import AuditLog, Payment
from app.models.school import School, User
from app.models.student import SchoolClass, Student, StudentGuardian, Term
from loadtest.setup_db import guarded_url

PASSWORD = "LoadTest-only-2026!"
SHORTCODE = "600999"
RESULTS = Path(__file__).resolve().parent / "results"

FIRST = ["Achieng", "Akinyi", "Amani", "Baraka", "Brian", "Chebet", "Cynthia", "Daniel", "Faith", "Grace", "Hassan", "Ian", "Imani", "Jabari", "Jane", "Joseph", "Kamau", "Kendi", "Kevin", "Kipchoge", "Lilian", "Mercy", "Mohamed", "Mwangi", "Nafula", "Naliaka", "Njeri", "Nyokabi", "Odhiambo", "Otieno", "Rehema", "Ruth", "Said", "Sharon", "Stephen", "Wambui", "Wanjiru", "Wekesa", "Zawadi"]
LAST = ["Achieng", "Atieno", "Chege", "Gathoni", "Kamau", "Kariuki", "Kibet", "Kimani", "Koech", "Langat", "Macharia", "Maina", "Mutai", "Mutua", "Mwangi", "Ndungu", "Njoroge", "Nyambura", "Ochieng", "Odera", "Omondi", "Onyango", "Otieno", "Owino", "Rotich", "Ruto", "Wafula", "Waweru", "Wekesa"]

# 8 grades x 2 streams. Tuition rises with the grade, as it usually does.
GRADES = [(f"Grade {g}", Decimal(11000 + 1000 * g)) for g in range(1, 9)]
STREAMS = ["East", "West"]
SCHOOL_WIDE_FEES = [(FeeCategory.MEALS, "Lunch", Decimal(4500)), (FeeCategory.ACTIVITY, "Activity fee", Decimal(1000))]


def d(y: int, m: int, day: int) -> datetime:
    return datetime(y, m, day, 6, 0, tzinfo=UTC)  # 09:00 in Nairobi


# name, start, end, due date, share paid in full, share paid in part (the rest paid nothing)
TERMS = [
    ("Term 1 2026", d(2026, 1, 5), d(2026, 4, 3), d(2026, 1, 31), 0.93, 0.05),
    ("Term 2 2026", d(2026, 5, 4), d(2026, 8, 7), d(2026, 5, 31), 0.92, 0.06),
    ("Term 3 2026", d(2026, 8, 31), d(2026, 10, 30), d(2026, 9, 30), 0.70, 0.18),
]
NEXT_TERM = ("Term 1 2027", d(2027, 1, 5), d(2027, 4, 2))


def uid() -> str:
    return str(uuid.uuid4())


def mpesa_code(rng: random.Random) -> str:
    return "T" + "".join(rng.choices(string.ascii_uppercase + string.digits, k=9))


def instalments(rng: random.Random, amount: Decimal) -> list[Decimal]:
    """How a family pays a term's bill: at once, or in two or three goes."""
    parts = rng.choices([1, 2, 3], weights=[45, 35, 20])[0]
    if parts == 1:
        return [amount]
    cuts = sorted(rng.sample(range(1, 20), parts - 1))
    shares = [b - a for a, b in zip([0, *cuts], [*cuts, 20], strict=True)]
    paid = [(amount * s / 20).quantize(Decimal(1)) for s in shares[:-1]]
    return [*paid, amount - sum(paid)]


class Seeder:
    def __init__(self, conn, rng: random.Random, password_hash: str):
        self.conn = conn
        self.rng = rng
        self.password_hash = password_hash
        self.rows: dict[str, list[dict]] = {}
        self.phone = 254700000000
        self.parents = 0

    def add(self, model, **row) -> str:
        row.setdefault("id", uid())
        self.rows.setdefault(model.__tablename__, []).append(row)
        return row["id"]

    def flush(self) -> dict[str, int]:
        order = [School, User, Term, SchoolClass, Student, StudentGuardian, FeeStructure, Invoice, InvoiceItem,
                 Payment, MpesaTransaction, AuditLog]
        counts = {}
        for model in order:
            rows = self.rows.pop(model.__tablename__, [])
            # One batch needs the same columns in every row; rows that leave a column out keep its database default.
            by_columns: dict[tuple, list[dict]] = {}
            for row in rows:
                by_columns.setdefault(tuple(sorted(row)), []).append(row)
            for group in by_columns.values():
                for i in range(0, len(group), 5000):
                    self.conn.execute(insert(model.__table__), group[i : i + 5000])
            counts[model.__tablename__] = len(rows)
        return counts

    def next_phone(self) -> str:
        self.phone += self.rng.randint(1, 900)
        return f"+{self.phone}"

    def school(self, n: int, students: int, mpesa_mode: str) -> dict:
        rng = self.rng
        school_id = self.add(
            School, name=f"Loadtest Academy {n}", country="KE", currency="KES", timezone="Africa/Nairobi",
            contact_email=f"office@s{n}.loadtest.example", contact_phone="+254700000000",
            address=f"P.O. Box {1000 + n}, Nairobi", is_active=True, auto_reminders_enabled=False,
            plan="STANDARD", subscription_status="ACTIVE", mpesa_mode=mpesa_mode,
        )
        staff = {}
        for key, role, name in [("admin", UserRole.SCHOOL_ADMIN, "Head Teacher"), ("bursar1", UserRole.BURSAR, "Bursar One"),
                                ("bursar2", UserRole.BURSAR, "Bursar Two")]:
            staff[key] = self.add(
                User, school_id=school_id, email=f"{key}@s{n}.loadtest.example", password_hash=self.password_hash,
                role=role, full_name=name, is_active=True, token_version=0, totp_enabled=False, email_opt_out=False,
            )

        classes = []
        for grade, tuition in GRADES:
            for stream in STREAMS:
                classes.append((self.add(SchoolClass, school_id=school_id, name=f"{grade} {stream}"), tuition))

        terms = []
        for name, start, end, due, full, part in TERMS:
            term_id = self.add(Term, school_id=school_id, name=name, start_date=start, end_date=end, is_active=False)
            terms.append((term_id, start, due, full, part))
        next_term_id = self.add(Term, school_id=school_id, name=NEXT_TERM[0], start_date=NEXT_TERM[1],
                                end_date=NEXT_TERM[2], is_active=True)

        # Fees for every term, including next term's (not invoiced yet).
        fees: dict[str, dict[str, list[tuple[str, Decimal]]]] = {}
        for term_id in [t[0] for t in terms] + [next_term_id]:
            per_class = {}
            wide = [(self.add(FeeStructure, school_id=school_id, term_id=term_id, class_id=None, category=cat, name=label,
                              amount=amt, is_mandatory=True), amt) for cat, label, amt in SCHOOL_WIDE_FEES]
            for class_id, tuition in classes:
                tid = self.add(FeeStructure, school_id=school_id, term_id=term_id, class_id=class_id,
                               category=FeeCategory.TUITION, name="Tuition", amount=tuition, is_mandatory=True)
                per_class[class_id] = [(tid, tuition), *wide]
            fees[term_id] = per_class

        # Students, in families: most have one child here, some two or three (siblings share a surname and a parent).
        roster = []
        admission = 1000
        while len(roster) < students:
            surname = rng.choice(LAST)
            kids = min(rng.choices([1, 2, 3], weights=[70, 22, 8])[0], students - len(roster))
            parent_ids = []
            for p in range(1 if rng.random() < 0.8 else 2):
                self.parents += 1
                parent_ids.append(self.add(
                    User, school_id=school_id, email=f"parent{self.parents}@s{n}.loadtest.example", password_hash=self.password_hash,
                    role=UserRole.PARENT, full_name=f"{rng.choice(FIRST)} {surname}", phone=self.next_phone(),
                    is_active=True, token_version=0, totp_enabled=False, email_opt_out=False,
                    terms_accepted_at=d(2026, 1, 10), terms_version="2026-01",
                ))
            for _ in range(kids):
                admission += 1
                class_id, _tuition = rng.choice(classes)
                student_id = self.add(Student, school_id=school_id, class_id=class_id, admission_number=str(admission),
                                      full_name=f"{rng.choice(FIRST)} {rng.choice(FIRST)} {surname}", is_active=True,
                                      created_at=d(2025, 12, 1))
                roster.append((student_id, class_id, str(admission)))
                for i, parent_id in enumerate(parent_ids):
                    self.add(StudentGuardian, student_id=student_id, user_id=parent_id,
                             relationship_type="mother" if i == 0 else "father", is_primary=i == 0,
                             status=GuardianLinkStatus.APPROVED)

        # A year of bills and what was paid against them.
        for term_id, start, due, full, part in terms:
            for student_id, class_id, adm in roster:
                lines = fees[term_id][class_id]
                total = sum((amt for _, amt in lines), Decimal(0))
                roll = rng.random()
                if roll < full:
                    paid = total
                elif roll < full + part:
                    paid = (total * Decimal(rng.uniform(0.2, 0.8))).quantize(Decimal(1))
                else:
                    paid = Decimal(0)
                status = (InvoiceStatus.PAID if paid == total else InvoiceStatus.PARTIALLY_PAID if paid else
                          InvoiceStatus.OVERDUE)
                invoice_id = self.add(Invoice, school_id=school_id, student_id=student_id, term_id=term_id,
                                      total_amount=total, amount_paid=paid, due_date=due, status=status,
                                      created_at=start - timedelta(days=14), updated_at=start)
                for fee_id, amt in lines:
                    self.add(InvoiceItem, invoice_id=invoice_id, fee_structure_id=fee_id, amount=amt)
                if paid:
                    for amount in instalments(rng, paid):
                        self.payment(school_id, staff, student_id, invoice_id, adm, amount,
                                     start - timedelta(days=14) + timedelta(days=rng.uniform(0, 70)), mpesa_mode)
        # A few families paid more than they owed: credit held for them, not against any invoice.
        for student_id, _c, adm in rng.sample(roster, max(1, students // 100)):
            self.payment(school_id, staff, student_id, None, adm, Decimal(rng.choice([500, 1000, 1500, 2000])),
                         d(2026, 10, rng.randint(1, 28)), mpesa_mode)
        # M-Pesa payments nobody could match (the payer mistyped the admission number): the bursar's review queue.
        if mpesa_mode == "GLOBAL":
            for _ in range(max(1, students // 200)):
                self.add(MpesaTransaction, trans_id=mpesa_code(rng), trans_time=d(2026, 11, rng.randint(1, 28)),
                         amount=Decimal(rng.choice([2000, 5000, 7500])), bill_ref_number=f"ADM {rng.randint(1, 99)}",
                         business_shortcode=SHORTCODE, msisdn=self.next_phone().lstrip("+"), payer_name="UNKNOWN PAYER",
                         status=MpesaTransactionStatus.UNMATCHED)

        return {"school_id": school_id, "number": n, "students": len(roster), "next_term_id": next_term_id,
                "admission_numbers": [adm for _, _, adm in roster]}

    def payment(self, school_id, staff, student_id, invoice_id, adm, amount, when, mpesa_mode) -> None:
        rng = self.rng
        method = rng.choices([PaymentMethod.MPESA, PaymentMethod.BANK_TRANSFER, PaymentMethod.CASH], weights=[80, 15, 5])[0]
        code = mpesa_code(rng) if method == PaymentMethod.MPESA else f"BNK{rng.randint(100000, 999999)}"
        payment_id = self.add(
            Payment, school_id=school_id, student_id=student_id, invoice_id=invoice_id, amount=amount, method=method,
            status=PaymentStatus.CONFIRMED, reference_code=code,
            external_txn_id=code if method == PaymentMethod.MPESA else None, paid_at=when, created_at=when,
            notes=None if invoice_id else "Paid more than was owed: held as credit",
        )
        if method == PaymentMethod.MPESA and mpesa_mode == "GLOBAL":
            self.add(MpesaTransaction, trans_id=code, trans_time=when, amount=amount, bill_ref_number=adm,
                     business_shortcode=SHORTCODE, msisdn=self.next_phone().lstrip("+"), payer_name="PARENT",
                     status=MpesaTransactionStatus.MATCHED, school_id=school_id, matched_student_id=student_id,
                     matched_payment_id=payment_id, created_at=when)
        self.add(AuditLog, school_id=school_id, user_id=None if method == PaymentMethod.MPESA else staff["bursar1"],
                 action="MPESA_PAYMENT_CONFIRMED" if method == PaymentMethod.MPESA else "PAYMENT_CONFIRMED",
                 entity_type="Payment", entity_id=payment_id, log_metadata={"amount": str(amount)}, created_at=when)


def main() -> None:
    schools = int(os.environ.get("LOADTEST_SCHOOLS", "5"))
    per_school = int(os.environ.get("LOADTEST_STUDENTS", "2000"))
    engine = create_engine(guarded_url())
    started = time.monotonic()
    with engine.begin() as conn:
        if conn.execute(text("SELECT count(*) FROM schools")).scalar_one():
            raise SystemExit("The load-test database already has schools. Start over with `docker compose ... down -v`.")
        seeder = Seeder(conn, random.Random(2026), hash_password(PASSWORD))
        made = []
        for n in range(1, schools + 1):
            made.append(seeder.school(n, per_school, "GLOBAL" if n == 1 else "OFF"))
            print(f"school {n}: {made[-1]['students']} students", flush=True)
        counts = seeder.flush()
    with engine.connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM ANALYZE"))

    main_school = made[0]
    with engine.connect() as conn:
        parents = conn.execute(text(
            "SELECT email FROM users WHERE school_id = :s AND role = 'PARENT' ORDER BY email"
        ), {"s": main_school["school_id"]}).scalars().all()
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "seed.json").write_text(json.dumps({
        "password": PASSWORD,
        "shortcode": SHORTCODE,
        "school_id": main_school["school_id"],
        "next_term_id": main_school["next_term_id"],
        "admission_numbers": main_school["admission_numbers"],
        "parents": parents,
        "counts": counts,
    }, indent=1))
    print(json.dumps(counts, indent=1))
    print(f"Seeded in {time.monotonic() - started:.0f} s. Main school parents: {len(parents)}")


if __name__ == "__main__":
    main()
