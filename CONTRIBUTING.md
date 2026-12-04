# Contributing to Ledgr

Thanks for helping. This is a small project, so for anything larger than a bug fix, please open an issue first
to agree on the approach.

Contributions are licensed under the [Apache License 2.0](LICENSE). Security problems go through
[`SECURITY.md`](SECURITY.md), never a public issue. Never commit secrets, `.env` files or personal data.

## Set up

```bash
# Backend (Python 3.12)
cd backend
pip install -r requirements-dev.txt
cp .env.example .env              # set DATABASE_URL and JWT_SECRET at minimum
alembic upgrade head
uvicorn app.main:app --reload --port 4000

# Frontend (separate terminal)
cd frontend
npm install
cp .env.example .env              # set VITE_API_URL if the backend is not on localhost:4000
npm run dev
```

The README has the full walkthrough. Database tests need a throwaway Postgres: set `TEST_DATABASE_URL` to a
database whose name contains `test`. The suite drops and recreates tables, so never point it at a real database.

## Before you open a pull request

Run the checks CI runs:

```bash
cd backend && pytest
cd frontend && npm run lint && npm test && npm run build
```

Keep the Alembic history a single line (`alembic heads` must list exactly one).

## Pull requests
- Keep each PR small and focused, with a short description of what changed and why.
- Add or update tests for behaviour you change.
- Do not include unrelated formatting changes.
- Never include real credentials, even in tests; use obviously fake values.
