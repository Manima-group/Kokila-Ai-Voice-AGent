"""Import all models so Alembic and SQLAlchemy see the full metadata."""

from app.agents.models import Agent, AgentTool, AgentVersion, KnowledgeDocument, KnowledgeSource
from app.appointments.models import Appointment, CalendarConnection
from app.assistant.models import AssistantAction, AssistantConversation, AssistantMessage, AssistantPreference, MemoryItem, Notification, Reminder
from app.audit.models import AuditLog, DataRetentionPolicy, DeletionRequest
from app.billing.models import Invoice, PaymentTransaction, Plan, Subscription, UsageRecord
from app.campaigns.models import CallAttempt, Campaign, CampaignContact
from app.connect.models import ConnectorConnection
from app.contacts.models import Contact, ContactConsent, Lead, LeadActivity, SuppressionEntry
from app.credits.models import CreditLedgerEntry
from app.db.base import Base
from app.developers.models import ApiKey, ApiRequestLog
from app.integrations.models import BackgroundJobFailure, IntegrationConnection, OutboxEvent, WebhookEvent
from app.leadsources.models import LeadIntake, LeadSource
from app.platform.models import PlanCapability, PlatformCapabilityControl, TenantCapabilityOverride
from app.telephony.models import Call, CallEvent, CallRecording, PhoneNumber, PlatformNumber, ProviderAccount
from app.tenants.models import PlatformSetting, RefreshToken, Tenant, TenantMembership, User

__all__ = [
    "Base",
    "ApiKey",
    "ApiRequestLog",
    "CreditLedgerEntry",
    "LeadIntake",
    "LeadSource",
    "Agent",
    "AgentTool",
    "AgentVersion",
    "KnowledgeDocument",
    "KnowledgeSource",
    "Appointment",
    "CalendarConnection",
    "AuditLog",
    "DataRetentionPolicy",
    "DeletionRequest",
    "Invoice",
    "PaymentTransaction",
    "Plan",
    "Subscription",
    "UsageRecord",
    "CallAttempt",
    "Campaign",
    "CampaignContact",
    "Contact",
    "ContactConsent",
    "Lead",
    "LeadActivity",
    "SuppressionEntry",
    "BackgroundJobFailure",
    "IntegrationConnection",
    "OutboxEvent",
    "WebhookEvent",
    "Call",
    "CallEvent",
    "CallRecording",
    "PhoneNumber",
    "PlatformNumber",
    "ProviderAccount",
    "PlatformSetting",
    "PlanCapability",
    "PlatformCapabilityControl",
    "TenantCapabilityOverride",
    "AssistantAction",
    "AssistantConversation",
    "AssistantMessage",
    "AssistantPreference",
    "MemoryItem",
    "Notification",
    "Reminder",
    "ConnectorConnection",
    "RefreshToken",
    "Tenant",
    "TenantMembership",
    "User",
]
