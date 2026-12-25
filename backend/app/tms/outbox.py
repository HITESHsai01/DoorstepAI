import hashlib
import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import TimelineEvent, WriteOutbox
from app.tms.client import TmsAmbiguousError, TmsClient, TmsClientError


ACTION_ENDPOINTS = {
    "reattempt": "/v1/shipments/{awb}/reattempt",
    "address_update": "/v1/shipments/{awb}/address",
    "prepaid": "/v1/shipments/{awb}/payment-mode",
    "rto": "/v1/shipments/{awb}/rto",
    "opt_out": "/v1/shipments/{awb}/opt-out",
}


def build_idempotency_key(
    awb: str,
    ndr_id: str,
    action_type: str,
    payload: dict[str, Any],
) -> str:
    """Deterministic SHA-256 key so retries never create duplicate bookings."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    raw = f"{awb}|{ndr_id}|{action_type}|{canonical}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def log_timeline(
    db: Session,
    awb: str,
    event_type: str,
    metadata: Optional[dict[str, Any]] = None,
    conversation_id: Optional[str] = None,
) -> None:
    db.add(
        TimelineEvent(
            awb=awb,
            conversation_id=conversation_id,
            event_type=event_type,
            metadata_json=metadata or {},
        )
    )


def _matches_tms_state(shipment_data: dict[str, Any], action_type: str, payload: dict[str, Any]) -> bool:
    """Check if a GET /v1/shipments/{awb} snapshot already contains our mutation."""
    blob = json.dumps(shipment_data).lower()

    if action_type == "reattempt":
        date_val = str(payload.get("date", "")).lower()
        slot_val = str(payload.get("slot", "")).lower()
        return bool(date_val and date_val in blob and (not slot_val or slot_val in blob))

    if action_type == "address_update":
        pincode = str(payload.get("pincode", "")).lower()
        return bool(pincode and pincode in blob and ("address" in blob))

    if action_type == "prepaid":
        return "prepaid" in blob

    if action_type == "rto":
        return "rto" in blob

    if action_type == "opt_out":
        return "opt_out" in blob or "opt-out" in blob or "opted_out" in blob

    return False


async def execute_tms_write(
    db: Session,
    client: TmsClient,
    *,
    awb: str,
    ndr_id: str,
    action_type: str,
    payload: dict[str, Any],
    conversation_id: Optional[str] = None,
) -> dict[str, Any]:
    if action_type not in ACTION_ENDPOINTS:
        raise ValueError(f"Unsupported TMS action_type: {action_type}")

    idem_key = build_idempotency_key(awb, ndr_id, action_type, payload)

    # 1. Check existing outbox row for local deduplication
    outbox = db.query(WriteOutbox).filter_by(idempotency_key=idem_key).first()
    if outbox and outbox.status == "succeeded":
        log_timeline(
            db,
            awb,
            "write_deduped",
            {"action_type": action_type, "idempotency_key": idem_key},
            conversation_id,
        )
        db.commit()
        return outbox.response_json or {"status": "deduped"}

    if not outbox:
        outbox = WriteOutbox(
            idempotency_key=idem_key,
            awb=awb,
            action_type=action_type,
            payload_json=payload,
            status="pending",
            attempts=0,
        )
        db.add(outbox)
        db.commit()

    # 2. Mark in-flight and execute with Idempotency-Key
    outbox.status = "in_flight"
    outbox.attempts += 1
    log_timeline(
        db,
        awb,
        "write_attempted",
        {"action_type": action_type, "attempt": outbox.attempts, "idempotency_key": idem_key},
        conversation_id,
    )
    db.commit()

    path = ACTION_ENDPOINTS[action_type].format(awb=awb)

    try:
        response = await client.post_write(path, payload, idempotency_key=idem_key)
        outbox.status = "succeeded"
        outbox.response_json = response
        outbox.last_error = None
        log_timeline(
            db,
            awb,
            "write_succeeded",
            {"action_type": action_type, "idempotency_key": idem_key},
            conversation_id,
        )
        db.commit()
        return response

    except TmsClientError as exc:
        outbox.status = "failed"
        outbox.last_error = str(exc)
        log_timeline(
            db,
            awb,
            "write_failed",
            {"action_type": action_type, "error": str(exc)},
            conversation_id,
        )
        db.commit()
        raise

    except TmsAmbiguousError as exc:
        # 3. Read-after-write reconciliation: check if TMS actually applied the write
        outbox.last_error = str(exc)
        try:
            shipment_snapshot = await client.get_shipment(awb)
            if _matches_tms_state(shipment_snapshot, action_type, payload):
                outbox.status = "succeeded"
                outbox.response_json = {"reconciled": True, "shipment": shipment_snapshot}
                log_timeline(
                    db,
                    awb,
                    "write_reconciled",
                    {"action_type": action_type, "idempotency_key": idem_key},
                    conversation_id,
                )
                db.commit()
                return outbox.response_json
        except Exception:
            pass

        # Still uncertain -> never fake success; escalate to human ops
        outbox.status = "ambiguous"
        log_timeline(
            db,
            awb,
            "write_ambiguous",
            {"action_type": action_type, "error": str(exc)},
            conversation_id,
        )
        db.commit()
        raise