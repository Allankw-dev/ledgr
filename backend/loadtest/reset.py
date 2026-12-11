"""Puts the load-test database back to just-seeded, so every server setup is measured on the same data.

Seeded history ends in November 2026; anything created later was made by a test run (payments, M-Pesa records,
audit entries, jobs, next term's invoices). This removes it and recalculates every invoice's amount paid and status
from the ledger, the same way invoice_service.recalculate_invoice_status does.

    docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.reset
"""

from sqlalchemy import create_engine, text

from loadtest.setup_db import guarded_url

SEEDED_UNTIL = "2026-12-01"

STATEMENTS = [
    "DELETE FROM mpesa_transactions WHERE created_at >= :cut",
    "DELETE FROM payments WHERE created_at >= :cut AND reversal_of_id IS NOT NULL",
    "DELETE FROM payments WHERE created_at >= :cut",
    # audit_logs is append-only (a trigger refuses DELETE): entries made by test runs stay, and change no totals.
    "DELETE FROM jobs",
    "DELETE FROM idempotency_keys",
    "DELETE FROM refresh_tokens",
    *(f"DELETE FROM {t} WHERE invoice_id IN (SELECT id FROM invoices WHERE created_at >= :cut)"
      for t in ("invoice_items", "invoice_reminder_logs", "invoice_risk_snapshots", "invoice_outcomes", "payment_plans")),
    "DELETE FROM invoices WHERE created_at >= :cut",
    """
    UPDATE invoices i SET amount_paid = p.paid,
        status = CASE WHEN i.status = 'CANCELLED' THEN i.status
                      WHEN p.paid >= i.total_amount THEN 'PAID'
                      WHEN p.paid > 0 THEN 'PARTIALLY_PAID'
                      WHEN i.due_date < now() THEN 'OVERDUE'
                      ELSE 'ISSUED' END::invoicestatus
    FROM (SELECT inv.id, coalesce(sum(pay.amount) FILTER (WHERE pay.status IN ('CONFIRMED', 'REVERSED')), 0) AS paid
          FROM invoices inv LEFT JOIN payments pay ON pay.invoice_id = inv.id GROUP BY inv.id) p
    WHERE p.id = i.id AND (i.amount_paid <> p.paid OR i.status::text <> CASE WHEN i.status = 'CANCELLED' THEN i.status::text
        WHEN p.paid >= i.total_amount THEN 'PAID' WHEN p.paid > 0 THEN 'PARTIALLY_PAID'
        WHEN i.due_date < now() THEN 'OVERDUE' ELSE 'ISSUED' END)
    """,
]


def main() -> None:
    engine = create_engine(guarded_url())
    with engine.begin() as conn:
        for sql in STATEMENTS:
            done = conn.execute(text(sql), {"cut": SEEDED_UNTIL}).rowcount
            if done:
                print(f"{done:>6}  {' '.join(sql.split())[:90]}")
    with engine.connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM ANALYZE"))
    print("Back to just-seeded.")


if __name__ == "__main__":
    main()
