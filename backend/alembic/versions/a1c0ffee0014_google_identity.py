"""google sign-in — users.google_sub / email / email_hash, phone_hash nullable

Revision ID: a1c0ffee0014
Revises: a1c0ffee0013
Create Date: 2026-09-04 00:00:00.000000

A Google-only account has no phone number, so `phone_hash` becomes nullable and
a CHECK keeps every row anchored to at least one identity (phone OR google).
`email` is the Fernet-encrypted address; `email_hash` is a keyed HMAC used to
find an existing account to link a Google sign-in to.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1c0ffee0014"
down_revision: Union[str, None] = "a1c0ffee0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("google_sub", sa.String(length=255), nullable=True))
    op.add_column("users", sa.Column("email_hash", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("email", sa.Text(), nullable=True))

    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
    op.create_index("ix_users_email_hash", "users", ["email_hash"], unique=True)

    op.alter_column("users", "phone_hash", existing_type=sa.String(length=64), nullable=True)

    op.create_check_constraint(
        "ck_users_identity",
        "users",
        "phone_hash IS NOT NULL OR google_sub IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_identity", "users", type_="check")
    # Any Google-only rows would violate NOT NULL — clear them out first.
    op.execute("DELETE FROM users WHERE phone_hash IS NULL")
    op.alter_column("users", "phone_hash", existing_type=sa.String(length=64), nullable=False)

    op.drop_index("ix_users_email_hash", table_name="users")
    op.drop_index("ix_users_google_sub", table_name="users")

    op.drop_column("users", "email")
    op.drop_column("users", "email_hash")
    op.drop_column("users", "google_sub")
