import asyncio
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.agent.orchestrator import _get_vault_map, _save_bot_message, get_conversation_lock, start_conversation
from app.agent.templates import REMINDER_REPLIES
from app.config import settings
from app.db import SessionLocal
from app.models import Conversation, Message, Shipment, SyncState, utc_now
from app.tms.client import TmsClient, get_tms_client
from app.tms.outbox import log_timeline


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def run_reminder_sweep(db: Session, *, now: Optional[datetime] = None) -> int:
    """Sends at most one reminder for unanswered web chats past next_reminder_at."""
    current = _as_utc(now or utc_now())
    candidates = (
        db.query(Conversation)
        .filter(
            Conversation.state == "OUTREACH_SENT",
            Conversation.mode == "bot",
            Conversation.reminder_count == 0,
            Conversation.next_reminder_at.isnot(None),
        )
        .all()
    )

    sent_count = 0
    for conv in candidates:
        async with get_conversation_lock(conv.id):
            db.refresh(conv)
            shipment = db.query(Shipment).filter_by(awb=conv.awb).first()
            if not shipment or shipment.opt_out:
                continue
            if conv.mode != "bot" or conv.state != "OUTREACH_SENT" or conv.reminder_count != 0:
                continue
            if conv.next_reminder_at is None or _as_utc(conv.next_reminder_at) > current:
                continue

            has_customer_reply = (
                db.query(Message.id)
                .filter_by(conversation_id=conv.id, sender="customer")
                .first()
                is not None
            )
            if has_customer_reply:
                continue

            vault_map = _get_vault_map(db, shipment.awb)
            template = REMINDER_REPLIES.get(conv.language, REMINDER_REPLIES["en"])
            reply_text = template.format(brand=shipment.brand)

            _save_bot_message(db, conv, shipment, reply_text, vault_map)
            conv.reminder_count += 1
            conv.state = "REMINDER_SENT"
            conv.next_reminder_at = None
            log_timeline(
                db,
                shipment.awb,
                "reminder_sent",
                {"reminder_count": conv.reminder_count},
                conv.id,
            )
            db.commit()
            sent_count += 1

    return sent_count


async def run_ndr_poll_cycle(
    db: Session,
    *,
    tms_client: Optional[TmsClient] = None,
    max_per_cycle: Optional[int] = None,
) -> int:
    """Reads all pages of open NDRs and starts at most max_per_cycle new conversations."""
    if tms_client is None:
        if not settings.tms_api_key:
            return 0
        client = get_tms_client()
    else:
        client = tms_client

    cap = max_per_cycle if max_per_cycle is not None else settings.ndr_poll_max_per_cycle
    seen_awbs = {row[0] for row in db.query(Shipment.awb).all()}
    seen_awbs.update(row[0] for row in db.query(Conversation.awb).all())

    started = 0
    page = 1
    last_page = 1
    while True:
        resp = await client.list_ndrs(status="open", page=page, per_page=50, priority="low")
        items = resp.get("data") or []
        last_page = page

        for ndr in items:
            if started >= cap:
                break
            awb = ndr.get("awb")
            if not awb or awb in seen_awbs:
                continue
            await start_conversation(db, awb=awb, tms_client=client)
            seen_awbs.add(awb)
            started += 1

        if not resp.get("next_page") or not items:
            break
        page += 1

    sync = db.query(SyncState).filter_by(cursor_key="ndr_poll").first()
    if sync:
        sync.last_page = last_page
        sync.last_polled_at = utc_now()
    else:
        db.add(SyncState(cursor_key="ndr_poll", last_page=last_page, last_polled_at=utc_now()))
    db.commit()
    return started


async def background_worker_loop() -> None:
    """Periodic loop for due reminders and optional NDR polling."""
    while True:
        db = SessionLocal()
        try:
            await run_reminder_sweep(db)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[BACKGROUND WARNING] Reminder sweep failed: {type(exc).__name__}: {exc!r}")
        finally:
            db.close()

        if settings.enable_ndr_polling:
            db = SessionLocal()
            try:
                await run_ndr_poll_cycle(db)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[BACKGROUND WARNING] NDR poll cycle failed: {type(exc).__name__}: {exc!r}")
            finally:
                db.close()

        await asyncio.sleep(max(10, int(settings.ndr_poll_interval_seconds or 60)))
