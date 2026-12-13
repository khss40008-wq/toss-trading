"""Record a proven pre-dispatch stop without releasing an unknown send."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _set_states(*, allow_not_sent: bool) -> None:
    not_sent = ", 'NOT_SENT'" if allow_not_sent else ""
    op.drop_constraint("toss_submission_state", "toss_submission", type_="check")
    op.create_check_constraint(
        "toss_submission_state", "toss_submission",
        f"(state IN ('PREPARED', 'SENDING', 'UNKNOWN'{not_sent}) AND broker_order_id IS NULL) "
        "OR (state = 'ACKNOWLEDGED' AND broker_order_id IS NOT NULL "
        "AND broker_order_id ~ '^[A-Za-z0-9_-]+$')",
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION guard_toss_submission() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
                RAISE check_violation USING MESSAGE = 'submission history is required';
            ELSIF TG_OP = 'INSERT' THEN
                IF NEW.state <> 'PREPARED' THEN
                    RAISE check_violation USING MESSAGE = 'submission must be prepared';
                END IF;
            ELSIF (NEW.account_seq, NEW.client_order_id, NEW.request_hash)
                    IS DISTINCT FROM (OLD.account_seq, OLD.client_order_id, OLD.request_hash)
                  OR NOT ((OLD.state = 'PREPARED' AND NEW.state = 'SENDING')
                          OR (OLD.state = 'SENDING' AND NEW.state IN ('UNKNOWN', 'ACKNOWLEDGED'{not_sent}))
                          OR (OLD.state = 'UNKNOWN' AND NEW.state = 'ACKNOWLEDGED')) THEN
                RAISE check_violation USING MESSAGE = 'invalid submission transition';
            END IF;
            RETURN NEW;
        END;
        $$
        """)


def upgrade() -> None:
    _set_states(allow_not_sent=True)


def downgrade() -> None:
    # Reinstating the check refuses a downgrade that would discard a NOT_SENT record.
    _set_states(allow_not_sent=False)
