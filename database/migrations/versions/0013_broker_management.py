"""Add profile-only managed broker accounts."""
from alembic import op
import sqlalchemy as sa

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None

ACCOUNTS = 'managed_broker_accounts'
EVENTS = 'managed_broker_events'


def upgrade():
    op.create_table(
        ACCOUNTS,
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('broker', sa.String(30), nullable=False),
        sa.Column('broker_identity', sa.String(100)),
        sa.Column('masked_client_id', sa.String(8), nullable=False),
        sa.Column('nickname', sa.String(80), nullable=False),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('default_slot', sa.Integer()),
        sa.Column('profile', sa.JSON(), nullable=False),
        sa.Column('ciphertext', sa.Text()),
        sa.Column('key_version', sa.String(30)),
        *[sa.Column(name, sa.DateTime(timezone=True)) for name in ('expires_at', 'verified_at', 'removed_at')],
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('user_id', 'id'),
        sa.UniqueConstraint('broker', 'broker_identity'),
        sa.UniqueConstraint('user_id', 'default_slot'),
    )
    op.create_index('ix_managed_broker_accounts_user_id', ACCOUNTS, ['user_id'])
    op.create_table(
        EVENTS,
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), nullable=False),
        sa.Column('account_id', sa.String(36), nullable=False),
        sa.Column('event', sa.String(40), nullable=False),
        sa.Column('consent_version', sa.String(30)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id', 'account_id'], [ACCOUNTS + '.user_id', ACCOUNTS + '.id']),
    )
    op.create_index('ix_managed_broker_events_owner_account', EVENTS, ['user_id', 'account_id', 'created_at'])
    if op.get_bind().dialect.name == 'postgresql':
        for table in (ACCOUNTS, EVENTS):
            op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
            op.execute(f"""CREATE POLICY managed_broker_owner ON {table}
                USING (user_id = current_setting('app.user_id', true))
                WITH CHECK (user_id = current_setting('app.user_id', true))""")


def downgrade():
    op.drop_table(EVENTS)
    op.drop_table(ACCOUNTS)
