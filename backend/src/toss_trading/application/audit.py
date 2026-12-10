"""Safe internal audit events without credentials or request bodies."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection

from toss_trading.adapters.persistence.models import system_event


def record_admin_event(conn: Connection, code: str, subject_id: UUID) -> None:
    conn.execute(system_event.insert().values(
        id=uuid4(), kind="ADMIN_AUTH", severity="INFO",
        subject_type="ADMIN", subject_id=subject_id,
        message_code=code, context_json={},
        occurred_at=datetime.now(timezone.utc),
    ))
