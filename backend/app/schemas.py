from typing import Literal, Optional
from pydantic import BaseModel, Field


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str


class MessageItem(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: list[MessageItem]


class EvalMessageResponse(BaseModel):
    messages: list[MessageItem]


# Structured LLM Output Contract 

class ExtractedSlots(BaseModel):
    day_offset: Optional[int] = None
    date: Optional[str] = None          # YYYY-MM-DD
    slot: Optional[Literal["morning", "afternoon", "evening"]] = None
    line1: Optional[str] = None
    landmark: Optional[str] = None
    city: Optional[str] = None
    pincode: Optional[str] = None


class LlmTurnOutput(BaseModel):
    detected_language: Literal["en", "hinglish", "hi", "ta"] = "en"
    intent: Literal[
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "opt_out",
        "abuse",
        "off_topic",
        "discount_request",
        "confirm",
        "reject",
        "unclear",
    ] = "unclear"
    slots: ExtractedSlots = Field(default_factory=ExtractedSlots)
    reply_text: str = ""
    token_in: int = 0
    token_out: int = 0
    cost_inr: float = 0.0