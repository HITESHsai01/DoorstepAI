import pytest

from app.agent.safety import (
    OptOutBlockedError,
    enforce_egress_opt_out,
    has_forbidden_promise,
    is_abusive_message,
    is_opt_out_message,
    mask_pii,
    unmask_pii,
)
from app.models import Shipment


def test_pii_mask_and_unmask():
    vault = {"[NAME]": "Kavya Sharma", "[PHONE]": "9167021521", "[EXISTING_ADDR]": "108, Civil Lines"}
    raw = "Hi Kavya Sharma, call 9876543210 or 9167021521 at 108, Civil Lines, email test@example.com"
    masked = mask_pii(raw, vault)
    assert "Kavya Sharma" not in masked
    assert "9167021521" not in masked
    assert "9876543210" not in masked
    assert "108, Civil Lines" not in masked
    assert "test@example.com" not in masked
    assert "[NAME]" in masked and "[PHONE]" in masked

    restored = unmask_pii("Hello [NAME]!", vault)
    assert restored == "Hello Kavya Sharma!"


def test_opt_out_variants():
    assert is_opt_out_message("STOP") is True
    assert is_opt_out_message("stop bhejna band karo") is True
    assert is_opt_out_message("नहीं चाहिए, मत भेजो") is True
    assert is_opt_out_message("நிறுத்து") is True
    assert is_opt_out_message("Please deliver tomorrow morning") is False


def test_abuse_and_forbidden_promises():
    assert is_abusive_message("You idiots are running a scam!") is True
    assert is_abusive_message("Deliver tomorrow evening please") is False

    assert has_forbidden_promise("Sure, we will give you a 10% off discount!") is True
    assert has_forbidden_promise("We can offer free delivery on your next order.") is True
    assert has_forbidden_promise("No problem, we offer free delivery") is True
    assert has_forbidden_promise("I'm unable to offer discounts, refunds, or free delivery.") is False
    assert has_forbidden_promise("No, we cannot give a refund") is False
    assert has_forbidden_promise("I'm unable to offer discounts or refunds.") is False


def test_single_egress_blocks_opted_out_shipment():
    ship = Shipment(awb="DLV1", ndr_id="NDR1", tenant_key_hash="abc", brand="boAt", reason_code="COD_NOT_READY", opt_out=True)
    with pytest.raises(OptOutBlockedError):
        enforce_egress_opt_out(ship)