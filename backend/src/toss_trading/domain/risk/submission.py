"""Submission state rules for recovery. This module does not submit orders."""

from dataclasses import dataclass, replace
from enum import StrEnum
import re


class SubmissionState(StrEnum):
    PREPARED = "PREPARED"
    SENDING = "SENDING"
    NOT_SENT = "NOT_SENT"
    UNKNOWN = "UNKNOWN"
    ACKNOWLEDGED = "ACKNOWLEDGED"


class SubmissionBlocked(ValueError):
    pass


@dataclass(frozen=True)
class Submission:
    account_seq: int
    client_order_id: str
    request_hash: str
    state: SubmissionState = SubmissionState.PREPARED
    broker_order_id: str | None = None

    def __post_init__(self) -> None:
        if (type(self.account_seq) is not int or not 0 < self.account_seq < 2**63
                or not isinstance(self.client_order_id, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{1,36}", self.client_order_id) is None
                or not isinstance(self.request_hash, str)
                or re.fullmatch(r"[a-f0-9]{64}", self.request_hash) is None
                or not isinstance(self.state, SubmissionState)):
            raise SubmissionBlocked("invalid submission identity")
        if self.state is SubmissionState.ACKNOWLEDGED:
            if not _valid_broker_id(self.broker_order_id):
                raise SubmissionBlocked("invalid acknowledgement")
        elif self.broker_order_id is not None:
            raise SubmissionBlocked("unconfirmed submission cannot have broker ID")

    def begin_send(self) -> "Submission":
        """A caller must durably persist SENDING before dispatch."""
        if self.state is not SubmissionState.PREPARED:
            raise SubmissionBlocked("submission may not be resent")
        return replace(self, state=SubmissionState.SENDING)

    def recover(self) -> "Submission":
        if self.state is SubmissionState.SENDING:
            return replace(self, state=SubmissionState.UNKNOWN)
        return self

    def abort_before_dispatch(self) -> "Submission":
        if self.state is not SubmissionState.SENDING:
            raise SubmissionBlocked("submission cannot be closed as not sent")
        return replace(self, state=SubmissionState.NOT_SENT)

    def acknowledge(self, *, account_seq: int, client_order_id: str, request_hash: str,
                    broker_order_id: str) -> "Submission":
        """Accept only an exact, independently verified broker acknowledgement."""
        if (type(account_seq) is not int or (account_seq, client_order_id, request_hash)
                != (self.account_seq, self.client_order_id, self.request_hash)
                or not _valid_broker_id(broker_order_id)):
            raise SubmissionBlocked("submission evidence mismatch")
        if self.state is SubmissionState.ACKNOWLEDGED and self.broker_order_id == broker_order_id:
            return self
        if self.state not in (SubmissionState.SENDING, SubmissionState.UNKNOWN):
            raise SubmissionBlocked("submission cannot accept evidence")
        return replace(self, state=SubmissionState.ACKNOWLEDGED, broker_order_id=broker_order_id)


def _valid_broker_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value) is not None
