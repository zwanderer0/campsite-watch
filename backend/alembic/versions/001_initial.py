"""initial schema

Revision ID: 001
Revises:
Create Date: 2026-07-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # SQLModel create_all is used at runtime; this revision documents baseline.
    pass


def downgrade() -> None:
    pass
