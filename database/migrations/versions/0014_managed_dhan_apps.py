"""Add encrypted Dhan application settings for managed broker consent."""
from alembic import op
import sqlalchemy as sa

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

TABLE = 'managed_dhan_apps'


def upgrade():
    op.create_table(
        TABLE,
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('client_identity', sa.String(100), nullable=False),
        sa.Column('masked_client_id', sa.String(8), nullable=False),
        sa.Column('nickname', sa.String(80), nullable=False),
        sa.Column('ciphertext', sa.Text(), nullable=False),
        sa.Column('attempt_id', sa.String(64)),
        sa.UniqueConstraint('user_id', 'client_identity'),
    )
    if op.get_bind().dialect.name == 'postgresql':
        op.execute(f'ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY')
        op.execute(f"""CREATE POLICY managed_broker_owner ON {TABLE}
            USING (user_id = current_setting('app.user_id', true))
            WITH CHECK (user_id = current_setting('app.user_id', true))""")


def downgrade():
    op.drop_table(TABLE)
