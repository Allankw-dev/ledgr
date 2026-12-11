# Load testing

A throwaway copy of Ledgr, filled with schools shaped like real ones, run with Render's CPU and memory limits, then
put under fee-deadline traffic. Nothing here touches production: its own database, its own network, placeholder
secrets that only work inside these containers, and no email, SMS, AI or live M-Pesa settings at all.
`loadtest.setup_db.guarded_url` refuses any database that isn't the local `ledgr_loadtest`.

## What's simulated

**Data** (`seed.py`): 5 schools of 2,000 students each (10,000 students on one server), 16 classes each, 3 terms of
2026 invoiced and paid the way schools usually are (most paid in full, some in part, some in arrears), next term's fees
set but not yet invoiced, about 1 parent account per 1.3 students (siblings share one), M-Pesa records for every paybill
payment, a review queue of unmatched payments, and audit entries. Loadtest Academy 1 takes paybill payments; the others
are its neighbours on the same server.

**Traffic** (`locustfile.py`), taken from what the frontend really does:

- Parents from all 5 schools open the dashboard and leave it open: the unread badge polls every 25 s. One in five
  signs in with a password (bcrypt, the expensive part); the rest are already signed in, as most parents are.
- Paying parents: Safaricom's paybill confirmation arrives, then the parent's screen re-checks balances every 3 s.
- Three bursars work through invoices, students, statements, cash payments, reconciliation, reports and exports.
- The number of parents online steps up, two minutes a step, joining at 2 a second (`STEPS`, default
  `25,50,100,200,400`; `STEP_SECONDS`; `SPAWN_RATE`).

**Server**: the API image is built the way Render builds it (`pip install -r requirements.txt`, `gunicorn -c
gunicorn_conf.py`, one worker), with the CPU and memory of the plan being tested. `DB_LATENCY_MS` adds delay between the
API and its database: 150 ms models today's setup (API in Oregon, database in Frankfurt), 0 models both in one region.

## Running it

From `backend/`:

```
docker compose -f loadtest/docker-compose.yml up -d --build loadtest-db
docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.setup_db
docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.seed

# One server setup at a time (API_CPUS: 0.1 free, 0.5 Starter, 1 Standard; DB_LATENCY_MS: 150 today, 0 same region)
API_CPUS=0.1 DB_LATENCY_MS=150 docker compose -f loadtest/docker-compose.yml up -d --force-recreate api
docker compose -f loadtest/docker-compose.yml run --rm -e LABEL=free-oregon tools python -m loadtest.timings
docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.reset   # undo the last run's writes
docker compose -f loadtest/docker-compose.yml run --rm -e JWT_EXPIRES_MINUTES=240 tools python -m loadtest.tokens
docker compose -f loadtest/docker-compose.yml run --rm locust -f locustfile.py --headless --host http://api:4000 \
    --csv results/load-free-oregon --html results/load-free-oregon.html
python loadtest/summarize.py free-oregon               # one line per step: parents, requests/s, median, p95, failures

docker compose -f loadtest/docker-compose.yml down -v   # throw it all away
```

Reports land in `loadtest/results/` (ignored by git).

## Results (December 2026)

Run on one Windows machine with Docker Desktop, so the numbers show the shape of things more than exact production
figures. The database container had 2 CPUs and 1 GB.

### Bugs found and fixed

| What | Seen as | Fix |
|---|---|---|
| An M-Pesa payment that pays more than one invoice, or leaves credit, gave every row the same M-Pesa receipt number, which the database's unique index on that number refuses | 500 on Safaricom's confirmation; the money was not recorded (live in production) | Only the first row keeps the receipt number (`payment_service.py`, PR #35) |
| Bulk invoicing reloaded every student one by one after each chunk's commit | 1,937 queries and 284 s to invoice 2,000 students on the free plan | Plain values, not ORM objects, cross the commits (`invoice_service.py`) |
| Excel exports styled every cell separately | Aging report 63 s on the free plan | Named styles (`spreadsheet_style.py`) |
| Sign-ins held a database connection while bcrypt ran, and ran bcrypt in parallel on a fraction of a CPU | A burst of 24 sign-ins: 9 failed with 503 and dashboards waited 19 s | Connection handed back before bcrypt; one check at a time (`auth.py`, `security.py`) |

### One request at a time (`timings.py`, after the fixes)

| Setup | Password sign-in | Invoice 2,000 students | Bursar pages | Parent dashboard | Paybill confirmation | PDFs | Excel exports |
|---|---|---|---|---|---|---|---|
| Free, Oregon (today) | 9.0 s | 31 s | 0.8–1.6 s | 1.8 s | 4.3 s | 1.8–2.4 s | 17–19 s |
| Starter, Oregon | 2.7 s | 15 s | 0.8–1.5 s | 1.9 s | 4.4 s | 1.6–1.7 s | 3.7–5.6 s |
| Starter, Frankfurt | 1.1 s | 4.5 s | 17–88 ms | 77 ms | 97 ms | 83–154 ms | 3.4–4.7 s |

With the API in Oregon and the database in Frankfurt every query pays about 150 ms, so pages that run 6–17 queries take
a second or more whatever the plan. Moving the API to the database's region does more than any plan upgrade.

### Many parents at once (`locustfile.py`)

API and database in the same region, all fixes in, parents joining at 2 a second and staying online. Each line is
the two minutes after the number of parents online reached that step:

| Parents online | Standard (1 CPU) | Starter (0.5 CPU), best of 3 runs |
|---:|---|---|
| 50 | 38 ms median, 91 ms p95, 0 failed | 1.0 s median while parents sign in, 0 failed |
| 100 | 39 ms, 98 ms, 0 failed | 240 ms, 7.5 s, 0 failed |
| 200 | 42 ms, 140 ms, 0 failed | 60 ms, 6.2 s, 0 failed |
| 300 | 49 ms, 690 ms, 0 failed | 54 ms, 4.0 s, 0 failed |
| 400 | 25% failed | 57% failed |

Failures above 300 are requests waiting more than 15 s for a database connection (503), because each request holds
one while it waits for CPU. On Starter the same code held to 300 in one run and failed from 200 in another, so treat
300 as a ceiling rather than a promise. Before the sign-in fix, Standard reached 1.8 s p95 at 300 parents and 63%
failures at 400.

Sign-ins one at a time (`PASSWORD_HASH_CONCURRENCY=1`), Starter:

| Traffic | One at a time | No limit |
|---|---|---|
| 24 sign-ins at once plus 40 dashboards | dashboards 6.6 s median, all succeed | 29.5 s median (connection released); before any fix 9 sign-ins failed |
| A sign-in every 2 s plus 4 dashboards a second, 60 s | dashboards 124 ms median, 214 ms p95 | 126 ms, 201 ms |

### What to run production on

1. **Put the API in the database's region (Frankfurt).** Every query from Oregon pays about 150 ms; that is what makes
   pages take a second.
2. **Starter or bigger.** The free plan's tenth of a CPU takes 9 s for a password sign-in and up to 19 s for an Excel
   export, and it sleeps when idle.
3. **Starter in Frankfurt is good for about 300 parents online at once**, which is more than one 2,000-student school
   usually sees on a deadline. Standard degrades less past that point.
4. Not tested here: Supabase's free database (a smaller shared machine than the 2 CPUs used here) and a separate job
   worker (`RUN_JOB_WORKER=false` plus `python -m app.worker`), which would take bulk invoicing and exports off the
   API's CPU.
