from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)

from app.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Shipment(Base):
    __tablename__ = "shipments"

    awb = Column(String(64), primary_key=True, index=True)
    ndr_id = Column(String(64), unique=True, index=True, nullable=False)
    tenant_key_hash = Column(String(64), index=True, nullable=False)

    brand = Column(String(128), index=True, nullable=False)
    reason_code = Column(String(64), index=True, nullable=False)
    courier_remark = Column(String(255), nullable=True)
    attempt_no = Column(Integer, default=1)
    attempted_at = Column(String(64), nullable=True)

    payment_mode = Column(String(32), default="COD")
    cod_amount = Column(Float, default=0.0)
    items_json = Column(JSON, default=list)

    # Non-PII geographic/language fields only (name/phone/line1 live in pii_vault)
    city = Column(String(100), nullable=True)
    pincode = Column(String(16), nullable=True)
    preferred_language = Column(String(16), nullable=True)

    status = Column(String(32), default="OPEN", index=True)
    opt_out = Column(Boolean, default=False, index=True)

    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class PiiVault(Base):
    """Stores raw PII strictly isolated from LLM prompts and application logs."""
    __tablename__ = "pii_vault"

    awb = Column(String(64), ForeignKey("shipments.awb"), primary_key=True)
    token_map_json = Column(JSON, default=dict)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(String(64), primary_key=True, index=True)
    awb = Column(String(64), ForeignKey("shipments.awb"), index=True, nullable=False)
    tenant_key_hash = Column(String(64), index=True, nullable=False)

    state = Column(String(32), default="OPEN", index=True)
    language = Column(String(16), default="en")       # en | hinglish | hi | ta
    mode = Column(String(16), default="bot")          # bot | human
    assigned_agent = Column(String(64), nullable=True)

    reminder_count = Column(Integer, default=0)
    next_reminder_at = Column(DateTime(timezone=True), nullable=True)

    draft_outcome_json = Column(JSON, nullable=True)
    final_action = Column(String(32), nullable=True)  # reattempt | address_update | prepaid | rto | opt_out

    llm_cost_inr = Column(Float, default=0.0)
    token_in = Column(Integer, default=0)
    token_out = Column(Integer, default=0)

    created_at = Column(DateTime(timezone=True), default=utc_now)
    resolved_at = Column(DateTime(timezone=True), nullable=True)


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(64), ForeignKey("conversations.id"), index=True, nullable=False)
    sender = Column(String(16), nullable=False)  # bot | customer | human_ops | system
    text = Column(Text, nullable=False)
    sanitized_text = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class WriteOutbox(Base):
    """Durable record of every mutating TMS call so retries reuse the same Idempotency-Key."""
    __tablename__ = "write_outbox"

    id = Column(Integer, primary_key=True, autoincrement=True)
    idempotency_key = Column(String(64), unique=True, index=True, nullable=False)
    awb = Column(String(64), ForeignKey("shipments.awb"), index=True, nullable=False)
    action_type = Column(String(32), nullable=False)
    payload_json = Column(JSON, default=dict)

    status = Column(String(24), default="pending", index=True)  # pending|in_flight|succeeded|ambiguous|failed
    attempts = Column(Integer, default=0)
    last_error = Column(Text, nullable=True)
    response_json = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class TimelineEvent(Base):
    """Append-only, PII-scrubbed forensic history for the Ops Console."""
    __tablename__ = "timeline_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    awb = Column(String(64), ForeignKey("shipments.awb"), index=True, nullable=False)
    conversation_id = Column(String(64), index=True, nullable=True)
    event_type = Column(String(64), index=True, nullable=False)
    metadata_json = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class BrandConfig(Base):
    __tablename__ = "brand_configs"

    brand_id = Column(String(128), primary_key=True)
    display_name = Column(String(128), nullable=False)
    tone = Column(String(32), default="warm")  # warm | formal | concise
    allowed_actions_json = Column(JSON, default=lambda: ["reattempt", "address_update", "prepaid", "rto"])
    default_language = Column(String(16), default="en")
    supported_languages_json = Column(JSON, default=lambda: ["en", "hinglish", "hi", "ta"])
    escalation_contact = Column(String(128), default="support@dellivery-ops.in")


class SyncState(Base):
    __tablename__ = "sync_state"

    cursor_key = Column(String(64), primary_key=True)
    last_page = Column(Integer, default=1)
    last_polled_at = Column(DateTime(timezone=True), default=utc_now)