"""Persist a single unresolved submission per broker account."""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "toss_submission",
        sa.Column("account_seq", sa.BigInteger(), primary_key=True),
        sa.Column("client_order_id", sa.String(36), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("broker_order_id", sa.String(256)),
        sa.CheckConstraint("account_seq > 0 AND client_order_id ~ '^[A-Za-z0-9_-]{1,36}$' "
                           "AND request_hash ~ '^[a-f0-9]{64}$'", name="toss_submission_identity"),
        sa.CheckConstraint("(state IN ('PREPARED', 'SENDING', 'UNKNOWN') AND broker_order_id IS NULL) "
                           "OR (state = 'ACKNOWLEDGED' AND broker_order_id IS NOT NULL "
                           "AND broker_order_id ~ '^[A-Za-z0-9_-]+$')", name="toss_submission_state"),
    )
    op.create_index("uq_toss_submission_active_account", "toss_submission", ["account_seq"], unique=True,
                    postgresql_where=sa.text("state IN ('SENDING', 'UNKNOWN')"))
    op.execute("""
        CREATE FUNCTION guard_toss_submission() RETURNS trigger LANGUAGE plpgsql AS $$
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
                          OR (OLD.state = 'SENDING' AND NEW.state IN ('UNKNOWN', 'ACKNOWLEDGED'))
                          OR (OLD.state = 'UNKNOWN' AND NEW.state = 'ACKNOWLEDGED')) THEN
                RAISE check_violation USING MESSAGE = 'invalid submission transition';
            END IF;
            RETURN NEW;
        END;
        $$
        """)
    op.execute("""
        CREATE TRIGGER toss_submission_guard BEFORE INSERT OR UPDATE OR DELETE ON toss_submission
        FOR EACH ROW EXECUTE FUNCTION guard_toss_submission()
        """)
    op.execute("""
        CREATE TRIGGER toss_submission_truncate_guard BEFORE TRUNCATE ON toss_submission
        FOR EACH STATEMENT EXECUTE FUNCTION guard_toss_submission()
        """)


def downgrade() -> None:
    op.drop_table("toss_submission")
    op.execute("DROP FUNCTION guard_toss_submission()")
