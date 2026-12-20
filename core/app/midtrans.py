"""Midtrans Snap client and signature/status verification for JalurBelajar."""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlparse

import httpx

SNAP_REDIRECT_PATH_RE = re.compile(
    r"^/snap/v[1-9][0-9]*/(?:vtweb|redirection)/[A-Za-z0-9_-]+/?$"
)
WIB = timezone(timedelta(hours=7))


class MidtransError(Exception):
    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class MidtransConfig:
    server_key: str
    is_production: bool
    notification_url: str | None


def load_config(
    env: dict[str, str] | None = None,
    *,
    expected_production: bool | None = None,
) -> MidtransConfig:
    source = os.environ if env is None else env
    raw_mode = source.get("MIDTRANS_IS_PRODUCTION")
    if raw_mode not in (None, "", "false", "true"):
        raise MidtransError("Konfigurasi MIDTRANS_IS_PRODUCTION tidak valid.", 503)
    is_production = raw_mode == "true"

    server_key = source.get("MIDTRANS_SERVER_KEY")
    if (
        not isinstance(server_key, str)
        or not server_key.strip()
        or server_key != server_key.strip()
        or any(ch.isspace() or ch == ":" for ch in server_key)
    ):
        raise MidtransError("Pembayaran online Midtrans belum dikonfigurasi.", 503)

    if expected_production is not None and is_production != expected_production:
        raise MidtransError(
            "Lingkungan pembayaran Midtrans berbeda dengan transaksi ini.", 503
        )

    raw_notify = source.get("MIDTRANS_NOTIFICATION_URL")
    notification_url: str | None = None
    if raw_notify is not None and raw_notify != "":
        parsed = urlparse(raw_notify)
        if (
            len(raw_notify) > 2048
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise MidtransError(
                "MIDTRANS_NOTIFICATION_URL harus berupa URL HTTPS yang valid.", 503
            )
        notification_url = raw_notify

    return MidtransConfig(
        server_key=server_key,
        is_production=is_production,
        notification_url=notification_url,
    )


def is_configured(env: dict[str, str] | None = None) -> tuple[bool, bool]:
    """Return (configured, is_production) without leaking secrets."""
    source = os.environ if env is None else env
    is_prod = source.get("MIDTRANS_IS_PRODUCTION") == "true"
    try:
        cfg = load_config(source)
        return True, cfg.is_production
    except MidtransError:
        return False, is_prod


def validate_redirect_url(value: Any, is_production: bool) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise MidtransError("Alamat pembayaran Midtrans tidak valid.", 502)
    parsed = urlparse(value)
    expected_host = "app.midtrans.com" if is_production else "app.sandbox.midtrans.com"
    if (
        parsed.scheme != "https"
        or parsed.hostname != expected_host
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not SNAP_REDIRECT_PATH_RE.match(parsed.path)
    ):
        raise MidtransError("Alamat pembayaran Midtrans tidak valid.", 502)
    return value


def compute_signature(
    order_id: str, status_code: str, gross_amount: str, server_key: str
) -> str:
    payload = f"{order_id}{status_code}{gross_amount}{server_key}".encode("utf-8")
    return hashlib.sha512(payload).hexdigest()


def verify_signature(
    order_id: Any,
    status_code: Any,
    gross_amount: Any,
    signature_key: Any,
    server_key: str,
) -> bool:
    if not all(
        isinstance(v, str) and v
        for v in (order_id, status_code, gross_amount, signature_key)
    ):
        return False
    expected = compute_signature(order_id, status_code, gross_amount, server_key)
    return hmac.compare_digest(expected, signature_key.lower())


def parse_idr_amount(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, (float, str)):
        try:
            value = float(raw)
        except ValueError:
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        rounded = round(value)
        if abs(value - rounded) > 1e-6:
            return None
        return int(rounded)
    return None


def classify_status(
    payload: dict[str, Any],
    *,
    expected_order_id: str,
    expected_amount: int,
) -> tuple[str, str | None, str | None, str | None, str | None]:
    """Validate Midtrans status payload and map to internal payment status.

    Returns (internal_status, provider_status, fraud_status, payment_type, provider_tx_id).
    """
    if not isinstance(payload, dict):
        raise MidtransError("Respons status Midtrans tidak valid.", 502)

    if payload.get("order_id") != expected_order_id:
        raise MidtransError("ID order dari Midtrans tidak cocok.", 502)

    gross_amount = parse_idr_amount(payload.get("gross_amount"))
    if gross_amount != expected_amount:
        raise MidtransError("Nominal transaksi dari Midtrans tidak cocok.", 502)

    currency = payload.get("currency")
    if currency is not None and currency != "IDR":
        raise MidtransError("Mata uang transaksi dari Midtrans tidak cocok.", 502)

    tx_status = str(payload.get("transaction_status") or "").lower()
    fraud_status = (
        str(payload["fraud_status"]).lower()
        if payload.get("fraud_status") is not None
        else None
    )
    payment_type = (
        str(payload["payment_type"])
        if payload.get("payment_type") is not None
        else None
    )
    tx_id = (
        str(payload["transaction_id"])
        if payload.get("transaction_id") is not None
        else None
    )

    if tx_status == "settlement":
        internal = "paid"
    elif tx_status == "capture":
        if fraud_status in (None, "", "accept"):
            internal = "paid"
        elif fraud_status == "challenge":
            internal = "pending"
        else:
            internal = "failed"
    elif tx_status == "pending":
        internal = "pending"
    elif tx_status == "expire":
        internal = "expired"
    elif tx_status == "cancel":
        internal = "cancelled"
    elif tx_status in ("deny", "failure", "refund", "partial_refund", "chargeback"):
        internal = "failed"
    else:
        raise MidtransError(
            f"Status transaksi Midtrans tidak dikenal: {tx_status or 'kosong'}.", 502
        )

    return internal, tx_status, fraud_status, payment_type, tx_id


def _basic_auth_header(server_key: str) -> str:
    encoded = base64.b64encode(f"{server_key}:".encode("utf-8")).decode("ascii")
    return f"Basic {encoded}"


class MidtransClient:
    def __init__(self, *, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    def create_snap_transaction(
        self,
        *,
        order_id: str,
        amount: int,
        item_id: str,
        item_name: str,
        customer_name: str,
        customer_email: str,
        created_at: datetime,
        is_production: bool,
        expiry_minutes: int = 60,
    ) -> tuple[str, str]:
        cfg = load_config(expected_production=is_production)
        origin = (
            "https://app.midtrans.com"
            if cfg.is_production
            else "https://app.sandbox.midtrans.com"
        )
        start_time = created_at.astimezone(WIB).strftime("%Y-%m-%d %H:%M:%S +0700")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": _basic_auth_header(cfg.server_key),
            "Idempotency-Key": order_id,
        }
        if cfg.notification_url:
            headers["X-Override-Notification"] = cfg.notification_url

        body = {
            "transaction_details": {
                "order_id": order_id,
                "gross_amount": amount,
            },
            "item_details": [
                {
                    "id": item_id[:50],
                    "price": amount,
                    "quantity": 1,
                    "name": item_name[:50],
                }
            ],
            "customer_details": {
                "first_name": customer_name[:50],
                "email": customer_email[:100],
            },
            "credit_card": {"secure": True},
            "expiry": {
                "start_time": start_time,
                "unit": "minutes",
                "duration": expiry_minutes,
            },
        }
        try:
            with httpx.Client(
                timeout=self.timeout_seconds, follow_redirects=False
            ) as client:
                response = client.post(
                    f"{origin}/snap/v1/transactions", headers=headers, json=body
                )
        except httpx.HTTPError as exc:
            raise MidtransError(
                "Midtrans belum dapat dihubungi. Periksa status sebelum mencoba lagi.",
                503,
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise MidtransError("Respons Midtrans bukan JSON yang valid.", 502) from exc

        if response.status_code >= 400 or not isinstance(data, dict):
            raise MidtransError(
                "Midtrans belum dapat memproses pembayaran. Coba lagi sebentar lagi.",
                503,
            )

        token = data.get("token")
        redirect_url = validate_redirect_url(
            data.get("redirect_url"), cfg.is_production
        )
        if not isinstance(token, str) or not token.strip():
            raise MidtransError("Token Snap Midtrans tidak valid.", 502)
        return token.strip(), redirect_url

    def get_transaction_status(
        self, *, order_id: str, is_production: bool
    ) -> dict[str, Any] | None:
        cfg = load_config(expected_production=is_production)
        origin = (
            "https://api.midtrans.com"
            if cfg.is_production
            else "https://api.sandbox.midtrans.com"
        )
        headers = {
            "Accept": "application/json",
            "Authorization": _basic_auth_header(cfg.server_key),
        }
        try:
            with httpx.Client(
                timeout=self.timeout_seconds, follow_redirects=False
            ) as client:
                response = client.get(
                    f"{origin}/v2/{quote(order_id, safe='')}/status", headers=headers
                )
        except httpx.HTTPError as exc:
            raise MidtransError(
                "Midtrans belum dapat dihubungi untuk memeriksa status pembayaran.", 503
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise MidtransError("Respons status Midtrans bukan JSON yang valid.", 502) from exc

        if isinstance(data, dict) and str(data.get("status_code")) == "404":
            return None
        if response.status_code == 404:
            return None
        if response.status_code >= 400 or not isinstance(data, dict):
            raise MidtransError(
                "Midtrans belum dapat memeriksa status pembayaran. Coba lagi sebentar lagi.",
                503,
            )
        return data


default_midtrans_client = MidtransClient()
