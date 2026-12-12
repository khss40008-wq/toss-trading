"""Persist a successful API command and its retry response with the mutation."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from fastapi import Header, HTTPException
from sqlalchemy import func, select

from toss_trading.adapters.persistence.models import system_event


CommandKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                  pattern=r"^[A-Za-z0-9._:-]+$")]


def idempotent_command(conn, *, operation, username, key, body, mutate):
    event_id = uuid5(NAMESPACE_URL, json.dumps(["toss-trading", operation, username, key]))
    digest = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode()).hexdigest()
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(event_id)))))
    previous = conn.scalar(select(system_event.c.context_json).where(system_event.c.id == event_id))
    if previous is not None:
        if previous["request_hash"] != digest:
            raise HTTPException(409, "idempotency key already used with different input")
        return previous["response"]
    subject_id, response = mutate()
    conn.execute(system_event.insert().values(
        id=event_id, kind="ADMIN_COMMAND", severity="INFO", subject_type="API_COMMAND",
        subject_id=subject_id, message_code=operation.split(":", 1)[0],
        context_json={"administrator": username, "request_hash": digest, "response": response},
        occurred_at=datetime.now(timezone.utc)))
    return response
