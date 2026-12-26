import asyncio
import hashlib
import random
import time
from typing import Any,Optional

import httpx

from app.config import settings

class TmsError(Exception):
    """Base error for TMS calls"""

class TmsClientError(TmsError):
    """Non-retryable 4xx error (e.g., 400 bad payload, 404 unknown AWB)."""

    def __init__(self,status_code:int, message:str):
        super().__init__(f'TMS {status_code}:{message}')
        self.status_code = status_code

class TmsAmbiguousError(TmsError):
    """Raised when retries are exhausted due to 5xx, timeout, or dropped connection."""


def hash_api_key(api_key: str) -> str:
    """Caps outbound calls at 28 req/min and reserves headroom for interactive traffic."""
    return hashlib.sha256(api_key.encode('utf-8')).hexdigest()[:16]

class PriorityTokenBucket:
    """Caps outbound calls at 28 req/min and reserves headroom for interactive traffic."""
    def __init__(self, capacity: int = 28, refill_per_sec: float = 28 / 60.0, reserved_high: int = 8):
        self.capacity = float(capacity)
        self.tokens = float(capacity)
        self.refill_per_sec = refill_per_sec
        self.reserved_high = float(reserved_high)
        self.last_refill = time.monotonic()
        self._lock = asyncio.Lock()
    
    async def acquire(self,priority: str = 'high')->None:
        while True:
            wait_seconds = 0.0
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self.last_refill
                self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_per_sec)
                self.last_refill = now


                needed = 1.0 if priority == "high" else (1.0 + self.reserved_high)
                if self.tokens >= needed:
                    self.tokens -= 1.0
                    return
                
                deficlt = needed - self.tokens
                wait_seconds = max(0.05,deficlt/self.refill_per_sec)

            await asyncio.sleep()

class TmsClient:
    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        max_retries: int = 3,
        base_backoff: float = 0.35,
        timeout: float = 12.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.api_key = api_key
        self.key_hash = hash_api_key(api_key)
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.timeout = timeout
        self.transport = transport

        self.bucket = PriorityTokenBucket()
        self._pincode_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        priority: str = "high",
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        last_exc: Optional[Exception] = None

        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self.transport,
        ) as client:
            for attempt in range(self.max_retries + 1):
                await self.bucket.acquire(priority=priority)
                try:
                    resp = await client.request(
                        method,
                        path,
                        params=params,
                        json=json_body,
                        headers=headers,
                    )

                    if 200 <= resp.status_code < 300:
                        return resp.json() if resp.content else {}

                    # 429 Too Many Requests -> honor Retry-After header
                    if resp.status_code == 429:
                        if attempt == self.max_retries:
                            raise TmsAmbiguousError("Exhausted retries after HTTP 429")
                        retry_after = float(resp.headers.get("Retry-After", "1.0"))
                        await asyncio.sleep(min(retry_after, 5.0))
                        continue

                    # 5xx Server Error -> exponential backoff + full jitter
                    if resp.status_code >= 500:
                        if attempt == self.max_retries:
                            raise TmsAmbiguousError(f"Exhausted retries after HTTP {resp.status_code}")
                        delay = random.uniform(0, self.base_backoff * (2 ** attempt))
                        await asyncio.sleep(delay)
                        continue

                    # Any other 4xx -> caller/payload issue, do not retry blindly
                    raise TmsClientError(resp.status_code, resp.text[:300])

                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    if attempt == self.max_retries:
                        raise TmsAmbiguousError(f"Network/timeout after retries: {exc}") from exc
                    delay = random.uniform(0, self.base_backoff * (2 ** attempt))
                    await asyncio.sleep(delay)

        raise TmsAmbiguousError(f"Request failed unexpectedly: {last_exc}")

    # --- Read Endpoints ---

    async def list_ndrs(
        self,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: Optional[str] = None,
        priority: str = "low",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return await self.request("GET", "/v1/ndr", params=params, priority=priority)

    async def get_shipment(self, awb: str, priority: str = "high") -> dict[str, Any]:
        return await self.request("GET", f"/v1/shipments/{awb}", priority=priority)

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        now = time.monotonic()
        cached = self._pincode_cache.get(pincode)
        if cached and (now - cached[0]) < 86400:  # 24-hour cache
            return cached[1]

        data = await self.request("GET", f"/v1/pincodes/{pincode}", priority="high")
        self._pincode_cache[pincode] = (now, data)
        return data

    # --- Write Endpoint Helper (always takes an Idempotency-Key) ---

    async def post_write(
        self,
        path: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            path,
            json_body=payload,
            idempotency_key=idempotency_key,
            priority="high",
        )


# Tenant-isolated client registry keyed by sha256(api_key)
_CLIENTS: dict[str, TmsClient] = {}


def get_tms_client(api_key: Optional[str] = None) -> TmsClient:
    key = api_key or settings.tms_api_key
    if not key:
        raise ValueError("TMS API key is missing. Set TMS_API_KEY in backend/.env.")
    key_hash = hash_api_key(key)
    if key_hash not in _CLIENTS:
        _CLIENTS[key_hash] = TmsClient(api_key=key)
    return _CLIENTS[key_hash]


def get_tms_client_by_hash(key_hash: str) -> Optional[TmsClient]:
    """Looks up an active TmsClient registered for a specific tenant key hash."""
    return _CLIENTS.get(key_hash)
