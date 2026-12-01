import uuid

from sqlalchemy import BigInteger, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TenantMixin, TimestampMixin

ENTRY_TYPES = ("grant", "topup", "call", "number_rental", "adjustment", "refund")


class CreditLedgerEntry(IdMixin, TimestampMixin, TenantMixin, Base):
    """Append-only prepaid credit ledger (1 credit = Rs 1 = 100 paise). Positive = credit, negative = debit."""

    __tablename__ = "credit_ledger"
    __table_args__ = (UniqueConstraint("tenant_id", "reference"),)
    entry_type: Mapped[str] = mapped_column(String(20), index=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    balance_after_minor: Mapped[int] = mapped_column(BigInteger)
    reference: Mapped[str] = mapped_column(String(120))  # idempotency: call:<id>, payment:<id>, number:<id>:<yyyy-mm>, ...
    description: Mapped[str] = mapped_column(Text)
    call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
