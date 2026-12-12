"""one shared token mode for searches and detections

Revision ID: 0028
Revises: 0027

`detect_token_mode` chose between one token and the four-account pool for API
detection only. Searches now use the same choice, so the column becomes
`api_token_mode`. The stored value is kept.
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("app_settings", "detect_token_mode", new_column_name="api_token_mode")
    op.execute(
        "ALTER TABLE app_settings RENAME CONSTRAINT app_settings_detect_token_mode "
        "TO app_settings_api_token_mode"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE app_settings RENAME CONSTRAINT app_settings_api_token_mode "
        "TO app_settings_detect_token_mode"
    )
    op.alter_column("app_settings", "api_token_mode", new_column_name="detect_token_mode")
