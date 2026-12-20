"""Consultation booking and Midtrans Snap payment routes for JalurBelajar Core."""
from __future__ import annotations

import secrets
from datetime import date, datetime, time as dt_time, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import midtrans, models, schemas
from .db import get_db
from .security import Principal, get_principal

LOCATION_ID_OFFSET = 1_000_000

DURATION_PACKAGES: dict[int, tuple[str, int]] = {
    30: ("30 menit", 25_000),
    60: ("60 menit", 50_000),
    90: ("90 menit", 75_000),
}

router = APIRouter()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _wib_now() -> datetime:
    return _utc_now().astimezone(midtrans.WIB)


def _current_user(
    p: Principal = Depends(get_principal), db: Session = Depends(get_db)
) -> models.User:
    if p.kind != "user" or p.user_id is None:
        raise HTTPException(403, "Token Bearer pengguna diperlukan")
    user = db.get(models.User, p.user_id)
    if user is None:
        raise HTTPException(401, "Pengguna tidak ditemukan")
    return user


def _current_mentor(
    user: models.User = Depends(_current_user), db: Session = Depends(get_db)
) -> models.MentorProfile:
    profile = db.get(models.MentorProfile, user.id)
    if profile is None:
        raise HTTPException(403, "Akun ini bukan mentor")
    return profile


def _validate_schedule(scheduled_date: str, scheduled_time: str) -> None:
    try:
        parsed_date = date.fromisoformat(scheduled_date)
    except ValueError as exc:
        raise HTTPException(422, "Tanggal konsultasi tidak valid (gunakan YYYY-MM-DD)") from exc
    try:
        hour_str, minute_str = scheduled_time.split(":")
        parsed_time = dt_time(int(hour_str), int(minute_str))
    except ValueError as exc:
        raise HTTPException(422, "Jam konsultasi tidak valid (gunakan HH:MM)") from exc

    if parsed_time < dt_time(7, 0) or parsed_time > dt_time(21, 0):
        raise HTTPException(422, "Jam konsultasi harus antara 07:00 dan 21:00 WIB")

    now_wib = _wib_now()
    scheduled_dt = datetime.combine(parsed_date, parsed_time, tzinfo=midtrans.WIB)
    if scheduled_dt <= now_wib:
        raise HTTPException(422, "Jadwal konsultasi harus di masa mendatang")


def _payment_out(tx: models.PaymentTransaction) -> schemas.PaymentOut:
    return schemas.PaymentOut(
        id=tx.id,
        order_id=tx.order_id,
        provider=tx.provider,
        is_production=tx.is_production,
        amount=tx.amount,
        currency=tx.currency,
        status=tx.status,
        snap_token=tx.snap_token,
        redirect_url=tx.redirect_url,
        provider_transaction_id=tx.provider_transaction_id,
        provider_status=tx.provider_status,
        payment_type=tx.payment_type,
        created_at=tx.created_at,
        updated_at=tx.updated_at,
        settled_at=tx.settled_at,
    )


def _latest_payment(booking: models.ConsultationBooking) -> models.PaymentTransaction | None:
    if not booking.payments:
        return None
    return booking.payments[-1]


def _booking_out(booking: models.ConsultationBooking) -> schemas.BookingOut:
    latest = _latest_payment(booking)
    return schemas.BookingOut(
        id=booking.id,
        location_id=booking.public_location_id,
        location_name=booking.location_name,
        location_address=booking.location_address,
        mentor_name=booking.mentor_name,
        student_name=booking.student_name,
        scheduled_date=booking.scheduled_date,
        scheduled_time=booking.scheduled_time,
        duration_minutes=booking.duration_minutes,
        topic=booking.topic,
        notes=booking.notes,
        amount=booking.amount,
        currency=booking.currency,
        status=booking.status,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
        paid_at=booking.paid_at,
        payment=_payment_out(latest) if latest is not None else None,
    )


def _load_booking(db: Session, booking_id: int) -> models.ConsultationBooking | None:
    return db.scalars(
        select(models.ConsultationBooking)
        .where(models.ConsultationBooking.id == booking_id)
        .options(selectinload(models.ConsultationBooking.payments))
    ).first()


def _create_snap_attempt(
    db: Session,
    booking: models.ConsultationBooking,
    student: models.User,
) -> models.PaymentTransaction:
    try:
        cfg = midtrans.load_config()
    except midtrans.MidtransError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    now = _utc_now()
    order_id = f"JB-{booking.id}-{secrets.token_hex(4).upper()}"
    tx = models.PaymentTransaction(
        booking_id=booking.id,
        order_id=order_id,
        provider="midtrans",
        is_production=cfg.is_production,
        amount=booking.amount,
        currency=booking.currency,
        status="creating",
        created_at=now,
        updated_at=now,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)

    item_name = f"Konsultasi {booking.duration_minutes}m - {booking.location_name}"
    try:
        token, redirect_url = midtrans.default_midtrans_client.create_snap_transaction(
            order_id=tx.order_id,
            amount=tx.amount,
            item_id=f"JB-LOC-{booking.public_location_id}",
            item_name=item_name,
            customer_name=student.name,
            customer_email=student.email,
            created_at=now,
            is_production=tx.is_production,
        )
    except midtrans.MidtransError as exc:
        tx.status = "failed"
        tx.updated_at = _utc_now()
        db.commit()
        raise HTTPException(exc.status_code, exc.message) from exc

    tx.status = "pending"
    tx.snap_token = token
    tx.redirect_url = redirect_url
    tx.updated_at = _utc_now()
    if booking.status == "expired":
        booking.status = "pending_payment"
        booking.updated_at = _utc_now()
    db.commit()
    db.refresh(tx)
    return tx


def _reconcile_transaction(
    db: Session,
    tx: models.PaymentTransaction,
    booking: models.ConsultationBooking,
) -> tuple[models.PaymentTransaction, models.ConsultationBooking]:
    if tx.status == "paid" and booking.status == "confirmed":
        return tx, booking

    try:
        payload = midtrans.default_midtrans_client.get_transaction_status(
            order_id=tx.order_id, is_production=tx.is_production
        )
    except midtrans.MidtransError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    if payload is None:
        # Customer opened or created Snap link, but has not chosen a payment method yet.
        return tx, booking

    try:
        internal_status, provider_status, fraud_status, payment_type, provider_tx_id = (
            midtrans.classify_status(
                payload,
                expected_order_id=tx.order_id,
                expected_amount=tx.amount,
            )
        )
    except midtrans.MidtransError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    now = _utc_now()
    tx.provider_status = provider_status
    tx.fraud_status = fraud_status
    tx.payment_type = payment_type
    tx.provider_transaction_id = provider_tx_id
    tx.updated_at = now

    if internal_status == "paid":
        tx.status = "paid"
        if tx.settled_at is None:
            tx.settled_at = now
        booking.status = "confirmed"
        if booking.paid_at is None:
            booking.paid_at = now
        booking.updated_at = now
    elif internal_status == "pending":
        if tx.status != "paid":
            tx.status = "pending"
    elif internal_status == "expired":
        if tx.status != "paid":
            tx.status = "expired"
            if booking.status == "pending_payment":
                booking.status = "expired"
                booking.updated_at = now
    elif internal_status == "cancelled":
        if tx.status != "paid":
            tx.status = "cancelled"
    elif internal_status == "failed":
        if tx.status != "paid":
            tx.status = "failed"

    db.commit()
    db.refresh(tx)
    db.refresh(booking)
    return tx, booking


@router.get("/payments/config", response_model=schemas.PaymentConfigOut, tags=["Pembayaran"])
def payment_config(_: models.User = Depends(_current_user)):
    configured, is_production = midtrans.is_configured()
    packages = [
        schemas.PaymentPackageOut(duration_minutes=duration, amount=amount, label=label)
        for duration, (label, amount) in DURATION_PACKAGES.items()
    ]
    return schemas.PaymentConfigOut(
        configured=configured,
        is_production=is_production,
        packages=packages,
    )


@router.post("/bookings", response_model=schemas.BookingOut, status_code=201, tags=["Pembayaran"])
def create_booking(
    body: schemas.BookingIn,
    user: models.User = Depends(_current_user),
    db: Session = Depends(get_db),
):
    _validate_schedule(body.scheduled_date, body.scheduled_time)

    # Validate Midtrans configuration before creating a booking record.
    try:
        midtrans.load_config()
    except midtrans.MidtransError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    location = db.scalars(
        select(models.MentorLocation)
        .where(
            models.MentorLocation.id == body.location_id - LOCATION_ID_OFFSET,
            models.MentorLocation.published.is_(True),
        )
        .options(
            selectinload(models.MentorLocation.mentor).selectinload(
                models.MentorProfile.user
            )
        )
    ).first()
    if location is None:
        raise HTTPException(
            404, "Lokasi mentor tidak ditemukan atau belum tersedia untuk pemesanan"
        )
    if location.mentor_id == user.id:
        raise HTTPException(400, "Mentor tidak dapat memesan lokasi miliknya sendiri")

    _, amount = DURATION_PACKAGES[body.duration_minutes]
    now = _utc_now()
    booking = models.ConsultationBooking(
        student_id=user.id,
        mentor_id=location.mentor_id,
        location_id=location.id,
        public_location_id=location.id + LOCATION_ID_OFFSET,
        location_name=location.name,
        location_address=location.address,
        mentor_name=location.mentor.user.name,
        student_name=user.name,
        scheduled_date=body.scheduled_date,
        scheduled_time=body.scheduled_time,
        duration_minutes=body.duration_minutes,
        topic=body.topic,
        notes=body.notes,
        amount=amount,
        currency="IDR",
        status="pending_payment",
        created_at=now,
        updated_at=now,
    )
    db.add(booking)
    db.commit()
    db.refresh(booking)

    _create_snap_attempt(db, booking, user)
    loaded = _load_booking(db, booking.id)
    assert loaded is not None
    return _booking_out(loaded)


@router.get("/bookings", response_model=schemas.BookingListOut, tags=["Pembayaran"])
def list_my_bookings(
    user: models.User = Depends(_current_user), db: Session = Depends(get_db)
):
    rows = list(
        db.scalars(
            select(models.ConsultationBooking)
            .where(models.ConsultationBooking.student_id == user.id)
            .options(selectinload(models.ConsultationBooking.payments))
            .order_by(models.ConsultationBooking.id.desc())
        )
    )
    return schemas.BookingListOut(items=[_booking_out(b) for b in rows], total=len(rows))


@router.get("/mentor/bookings", response_model=schemas.BookingListOut, tags=["Pembayaran"])
def list_mentor_bookings(
    mentor: models.MentorProfile = Depends(_current_mentor),
    db: Session = Depends(get_db),
):
    rows = list(
        db.scalars(
            select(models.ConsultationBooking)
            .where(models.ConsultationBooking.mentor_id == mentor.user_id)
            .options(selectinload(models.ConsultationBooking.payments))
            .order_by(models.ConsultationBooking.id.desc())
        )
    )
    return schemas.BookingListOut(items=[_booking_out(b) for b in rows], total=len(rows))


@router.get("/bookings/{booking_id}", response_model=schemas.BookingOut, tags=["Pembayaran"])
def get_booking(
    booking_id: int,
    user: models.User = Depends(_current_user),
    db: Session = Depends(get_db),
):
    booking = _load_booking(db, booking_id)
    if booking is None or user.id not in (booking.student_id, booking.mentor_id):
        raise HTTPException(404, "Pemesanan tidak ditemukan")
    return _booking_out(booking)


@router.post("/bookings/{booking_id}/pay", response_model=schemas.BookingOut, tags=["Pembayaran"])
def pay_booking(
    booking_id: int,
    user: models.User = Depends(_current_user),
    db: Session = Depends(get_db),
):
    booking = _load_booking(db, booking_id)
    if booking is None or booking.student_id != user.id:
        raise HTTPException(404, "Pemesanan tidak ditemukan")
    if booking.status == "confirmed":
        raise HTTPException(409, "Pemesanan ini sudah lunas")
    if booking.status == "cancelled":
        raise HTTPException(409, "Pemesanan sudah dibatalkan")

    latest = _latest_payment(booking)
    if latest is not None and latest.status == "pending" and latest.redirect_url:
        _reconcile_transaction(db, latest, booking)
        if booking.status == "confirmed":
            raise HTTPException(409, "Pemesanan ini sudah lunas")
        if latest.status == "pending":
            loaded = _load_booking(db, booking.id)
            assert loaded is not None
            return _booking_out(loaded)

    _create_snap_attempt(db, booking, user)
    loaded = _load_booking(db, booking.id)
    assert loaded is not None
    return _booking_out(loaded)


@router.post(
    "/bookings/{booking_id}/verify-payment",
    response_model=schemas.BookingOut,
    tags=["Pembayaran"],
)
def verify_booking_payment(
    booking_id: int,
    user: models.User = Depends(_current_user),
    db: Session = Depends(get_db),
):
    booking = _load_booking(db, booking_id)
    if booking is None or user.id not in (booking.student_id, booking.mentor_id):
        raise HTTPException(404, "Pemesanan tidak ditemukan")

    latest = _latest_payment(booking)
    if latest is not None:
        _reconcile_transaction(db, latest, booking)

    loaded = _load_booking(db, booking.id)
    assert loaded is not None
    return _booking_out(loaded)


@router.post("/bookings/{booking_id}/cancel", response_model=schemas.BookingOut, tags=["Pembayaran"])
def cancel_booking(
    booking_id: int,
    user: models.User = Depends(_current_user),
    db: Session = Depends(get_db),
):
    booking = _load_booking(db, booking_id)
    if booking is None or booking.student_id != user.id:
        raise HTTPException(404, "Pemesanan tidak ditemukan")
    if booking.status == "confirmed":
        raise HTTPException(409, "Pemesanan yang sudah lunas tidak dapat dibatalkan")
    if booking.status == "cancelled":
        return _booking_out(booking)

    latest = _latest_payment(booking)
    if latest is not None and latest.status == "pending":
        try:
            _reconcile_transaction(db, latest, booking)
        except HTTPException:
            pass
        if booking.status == "confirmed":
            raise HTTPException(409, "Pemesanan yang sudah lunas tidak dapat dibatalkan")
        if latest.status == "pending":
            latest.status = "cancelled"
            latest.updated_at = _utc_now()

    booking.status = "cancelled"
    booking.updated_at = _utc_now()
    db.commit()
    loaded = _load_booking(db, booking.id)
    assert loaded is not None
    return _booking_out(loaded)


@router.post(
    "/payments/midtrans/notification",
    response_model=schemas.MidtransNotificationOut,
    tags=["Pembayaran"],
)
async def midtrans_notification(request: Request, db: Session = Depends(get_db)):
    try:
        cfg = midtrans.load_config()
    except midtrans.MidtransError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    try:
        payload: dict[str, Any] = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "Payload notifikasi bukan JSON valid") from exc

    if not isinstance(payload, dict):
        raise HTTPException(400, "Payload notifikasi tidak valid")

    order_id = payload.get("order_id")
    status_code = payload.get("status_code")
    gross_amount = payload.get("gross_amount")
    signature_key = payload.get("signature_key")

    if not midtrans.verify_signature(
        order_id, status_code, gross_amount, signature_key, cfg.server_key
    ):
        raise HTTPException(403, "Signature notifikasi Midtrans tidak valid")

    tx = db.scalars(
        select(models.PaymentTransaction)
        .where(models.PaymentTransaction.order_id == order_id)
        .options(selectinload(models.PaymentTransaction.booking))
    ).first()
    if tx is None or tx.booking is None:
        raise HTTPException(404, "Transaksi tidak ditemukan")

    tx, booking = _reconcile_transaction(db, tx, tx.booking)
    return schemas.MidtransNotificationOut(
        order_id=tx.order_id,
        payment_status=tx.status,
        booking_status=booking.status,
    )
