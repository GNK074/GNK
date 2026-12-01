"""Account connections for profile verification, isolated from execution."""
from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint

from app.core.config import ident, now
from app.database.session import Base


class ManagedBrokerAccount(Base):
    __tablename__ = 'managed_broker_accounts'
    __table_args__ = (
        UniqueConstraint('user_id', 'id'),
        UniqueConstraint('broker', 'broker_identity'),
        UniqueConstraint('user_id', 'default_slot'),
    )
    id = Column(String(36), primary_key=True, default=ident)
    user_id = Column(String(36), ForeignKey('users.id'), nullable=False, index=True)
    broker = Column(String(30), nullable=False)
    broker_identity = Column(String(100))
    masked_client_id = Column(String(8), nullable=False)
    nickname = Column(String(80), nullable=False, default='')
    status = Column(String(30), nullable=False)
    default_slot = Column(Integer)
    profile = Column(JSON, nullable=False, default=dict)
    ciphertext = Column(Text)
    key_version = Column(String(30))
    expires_at = Column(DateTime(timezone=True))
    verified_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now, onupdate=now)
    removed_at = Column(DateTime(timezone=True))


class ManagedBrokerEvent(Base):
    __tablename__ = 'managed_broker_events'
    __table_args__ = (
        ForeignKeyConstraint(['user_id', 'account_id'], ['managed_broker_accounts.user_id', 'managed_broker_accounts.id']),
        Index('ix_managed_broker_events_owner_account', 'user_id', 'account_id', 'created_at'),
    )
    id = Column(String(36), primary_key=True, default=ident)
    user_id = Column(String(36), nullable=False)
    account_id = Column(String(36), nullable=False)
    event = Column(String(40), nullable=False)
    consent_version = Column(String(30))
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)


class ManagedDhanApp(Base):
    __tablename__ = 'managed_dhan_apps'
    __table_args__ = (UniqueConstraint('user_id', 'client_identity'),)

    id = Column(String(36), primary_key=True, default=ident)
    user_id = Column(String(36), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    client_identity = Column(String(100), nullable=False)
    masked_client_id = Column(String(8), nullable=False)
    nickname = Column(String(80), nullable=False)
    ciphertext = Column(Text, nullable=False)
    attempt_id = Column(String(64))
