"""Session tokens for the simulated parents who are already signed in.

Most parents stay signed in for weeks: the app swaps in a fresh access token for them without asking for a password.
So on a fee deadline only some of them type a password (and pay for bcrypt). locustfile.py signs a share of its
parents in for real; the rest use a token from here, made with the app's own function and the load-test secret.

    docker compose -f loadtest/docker-compose.yml run --rm -e JWT_EXPIRES_MINUTES=240 tools python -m loadtest.tokens
"""

import json
from pathlib import Path

from sqlalchemy import create_engine, text

from app.core.security import create_access_token
from loadtest.setup_db import guarded_url

RESULTS = Path(__file__).resolve().parent / "results"


def main() -> None:
    engine = create_engine(guarded_url())
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT u.id, u.email, u.school_id, s.name, s.mpesa_mode, "
            "       array_agg(st.admission_number ORDER BY st.admission_number) AS admissions "
            "FROM users u JOIN schools s ON s.id = u.school_id "
            "JOIN student_guardians g ON g.user_id = u.id AND g.status = 'APPROVED' "
            "JOIN students st ON st.id = g.student_id "
            "WHERE u.role = 'PARENT' GROUP BY u.id, u.email, u.school_id, s.name, s.mpesa_mode ORDER BY u.email"
        )).all()
        staff = conn.execute(text(
            "SELECT u.id, u.email, u.school_id, u.role FROM users u WHERE u.role IN ('BURSAR', 'SCHOOL_ADMIN')"
        )).all()
    parents = [{
        "email": r.email, "school": r.name, "pays_by_paybill": r.mpesa_mode == "GLOBAL", "admissions": list(r.admissions),
        "token": create_access_token(r.id, r.school_id, "PARENT"),
    } for r in rows]
    bursars = [{"email": r.email, "token": create_access_token(r.id, r.school_id, str(r.role))}
               for r in staff if str(r.role).endswith("BURSAR")]
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "tokens.json").write_text(json.dumps({"parents": parents, "bursars": bursars}))
    print(f"{len(parents)} parents and {len(bursars)} bursars")


if __name__ == "__main__":
    main()
