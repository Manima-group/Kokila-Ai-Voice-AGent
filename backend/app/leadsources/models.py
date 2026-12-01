import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TenantMixin, TimestampMixin

SOURCE_KINDS = ("api", "website_form", "google_sheets", "webhook", "meta_lead_ads")


class LeadSource(IdMixin, TimestampMixin, TenantMixin, Base):
    """A keyed inbound channel for new enquiries (speed-to-lead)."""

    __tablename__ = "lead_sources"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | disabled
    # Only a SHA-256 of the intake key is stored; the key is shown once at creation/rotation.
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    purpose: Mapped[str] = mapped_column(String(60))  # consent purpose recorded for these enquiries
    consent_text: Mapped[str] = mapped_column(Text)  # the consent wording shown on the tenant's form
    instant_call: Mapped[bool] = mapped_column(Boolean, default=True)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("campaigns.id", ondelete="SET NULL"))
    config: Mapped[dict] = mapped_column(JSONB, default=dict)  # non-secret settings (e.g. Meta page/form ids)
    encrypted_secret: Mapped[str | None] = mapped_column(Text)  # Fernet: provider secrets (e.g. Meta app secret/page token)
    last_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LeadIntake(IdMixin, TimestampMixin, TenantMixin, Base):
    """One received enquiry. UNIQUE(source, dedupe_key) makes intake idempotent."""

    __tablename__ = "lead_intakes"
    __table_args__ = (UniqueConstraint("source_id", "dedupe_key"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lead_sources.id", ondelete="CASCADE"), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(200))
    external_id: Mapped[str | None] = mapped_column(String(200))
    phone_e164: Mapped[str | None] = mapped_column(String(20))
    name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    # received | queued | no_consent | suppressed | called_recently | invalid | pending_fetch | failed
    status: Mapped[str] = mapped_column(String(20), default="received", index=True)
    reason: Mapped[str | None] = mapped_column(String(200))
    contact_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("contacts.id", ondelete="SET NULL"))
    lead_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"))
    campaign_contact_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("campaign_contacts.id", ondelete="SET NULL"))
    remote_ip: Mapped[str | None] = mapped_column(String(64))
