"""Pendaftaran siswa ke lokasi mentor.

Alur status: menunggu -> diterima | ditolak (oleh mentor pemilik lokasi);
siswa dapat membatalkan selama menunggu/diterima. "diterima" berarti menunggu pembayaran;
pembayaran dan chat ditambahkan terpisah dan tidak ada di modul ini.
"""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from . import models
from .db import get_db
from .security import Principal, get_principal

router = APIRouter(tags=["Pendaftaran"])

Status = Literal["menunggu", "diterima", "ditolak", "dibatalkan"]


class RegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note: str = Field(default="", max_length=500, description="Pesan singkat untuk mentor (opsional)")


class RegistrationOut(BaseModel):
    id: int
    location_id: int
    location_name: str
    mentor_name: str
    student_name: str
    note: str
    status: Status
    created_at: datetime
    decided_at: datetime | None


class RegistrationList(BaseModel):
    items: list[RegistrationOut]
    total: int


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _user_id(p: Principal = Depends(get_principal)) -> int:
    # X-API-Key (server ke server) tidak punya identitas siswa/mentor, jadi tidak boleh masuk.
    if p.kind != "user":
        raise HTTPException(403, "Endpoint ini hanya untuk pengguna yang login")
    return p.user_id


def _is_mentor(db: Session, user_id: int) -> bool:
    return db.get(models.MentorProfile, user_id) is not None


def _student(user_id: int = Depends(_user_id), db: Session = Depends(get_db)) -> int:
    if _is_mentor(db, user_id):
        raise HTTPException(403, "Endpoint ini hanya untuk akun siswa")
    return user_id


def _mentor(user_id: int = Depends(_user_id), db: Session = Depends(get_db)) -> int:
    if not _is_mentor(db, user_id):
        raise HTTPException(403, "Endpoint ini hanya untuk akun mentor")
    return user_id


def _out(r: models.Registration) -> RegistrationOut:
    return RegistrationOut(
        id=r.id,
        location_id=r.location_id + models.LOCATION_ID_OFFSET,
        location_name=r.location.name,
        mentor_name=r.location.mentor.user.name,
        student_name=r.student.name,
        note=r.note,
        status=r.status,
        created_at=r.created_at,
        decided_at=r.decided_at,
    )


def _query(*conditions):
    return (
        select(models.Registration)
        .where(*conditions)
        .options(
            selectinload(models.Registration.student),
            selectinload(models.Registration.location)
            .selectinload(models.MentorLocation.mentor)
            .selectinload(models.MentorProfile.user),
        )
        .order_by(models.Registration.created_at.desc(), models.Registration.id.desc())
    )


def _listing(db: Session, *conditions) -> RegistrationList:
    items = [_out(r) for r in db.scalars(_query(*conditions))]
    return RegistrationList(items=items, total=len(items))


@router.post("/locations/{location_id}/registrations", response_model=RegistrationOut, status_code=201)
def register_to_location(
    location_id: int, body: RegistrationIn,
    student_id: int = Depends(_student), db: Session = Depends(get_db),
):
    """Siswa mendaftar ke lokasi mentor yang sudah diterbitkan. Status awal: menunggu."""
    location = db.scalars(select(models.MentorLocation).where(
        models.MentorLocation.id == location_id - models.LOCATION_ID_OFFSET,
        models.MentorLocation.published.is_(True),
    )).first()
    if location is None:
        raise HTTPException(404, "Lokasi tidak ditemukan atau belum diterbitkan")
    duplicate = db.scalars(select(models.Registration.id).where(
        models.Registration.location_id == location.id,
        models.Registration.student_user_id == student_id,
        models.Registration.status.in_(models.ACTIVE_REGISTRATION),
    )).first()
    if duplicate is not None:
        raise HTTPException(409, "Kamu sudah mendaftar di lokasi ini")
    registration = models.Registration(
        location_id=location.id, student_user_id=student_id, note=body.note,
    )
    db.add(registration)
    try:
        db.commit()
    except IntegrityError:  # dua permintaan bersamaan lolos pemeriksaan di atas
        db.rollback()
        raise HTTPException(409, "Kamu sudah mendaftar di lokasi ini")
    return _out(db.scalars(_query(models.Registration.id == registration.id)).one())


@router.get("/students/me/registrations", response_model=RegistrationList)
def my_registrations(student_id: int = Depends(_student), db: Session = Depends(get_db)):
    """Riwayat pendaftaran milik siswa yang login, terbaru dulu."""
    return _listing(db, models.Registration.student_user_id == student_id)


def _transition(db: Session, registration: models.Registration | None, allowed: tuple, new: str):
    if registration is None:
        raise HTTPException(404, "Pendaftaran tidak ditemukan")
    if registration.status not in allowed:
        raise HTTPException(409, f"Pendaftaran berstatus '{registration.status}' dan tidak dapat diubah ke '{new}'")
    registration.status = new
    registration.decided_at = _now()
    db.commit()
    return _out(db.scalars(_query(models.Registration.id == registration.id)).one())


@router.post("/registrations/{registration_id}/cancel", response_model=RegistrationOut)
def cancel_registration(
    registration_id: int, student_id: int = Depends(_student), db: Session = Depends(get_db),
):
    """Siswa membatalkan pendaftarannya sendiri selama masih menunggu atau diterima."""
    registration = db.scalars(select(models.Registration).where(
        models.Registration.id == registration_id,
        models.Registration.student_user_id == student_id,
    )).first()
    return _transition(db, registration, models.ACTIVE_REGISTRATION, "dibatalkan")


@router.get("/mentor/registrations", response_model=RegistrationList)
def mentor_registrations(
    status: Status | None = Query(None, description="Saring menurut status"),
    mentor_id: int = Depends(_mentor), db: Session = Depends(get_db),
):
    """Pendaftar di semua lokasi milik mentor yang login."""
    own_locations = select(models.MentorLocation.id).where(models.MentorLocation.mentor_id == mentor_id)
    conditions = [models.Registration.location_id.in_(own_locations)]
    if status is not None:
        conditions.append(models.Registration.status == status)
    return _listing(db, *conditions)


def _owned_registration(db: Session, registration_id: int, mentor_id: int):
    return db.scalars(select(models.Registration).where(
        models.Registration.id == registration_id,
        models.Registration.location_id.in_(
            select(models.MentorLocation.id).where(models.MentorLocation.mentor_id == mentor_id)
        ),
    )).first()


@router.post("/mentor/registrations/{registration_id}/accept", response_model=RegistrationOut)
def accept_registration(
    registration_id: int, mentor_id: int = Depends(_mentor), db: Session = Depends(get_db),
):
    """Mentor menerima siswa. Status menjadi 'diterima' (menunggu pembayaran)."""
    return _transition(db, _owned_registration(db, registration_id, mentor_id), ("menunggu",), "diterima")


@router.post("/mentor/registrations/{registration_id}/reject", response_model=RegistrationOut)
def reject_registration(
    registration_id: int, mentor_id: int = Depends(_mentor), db: Session = Depends(get_db),
):
    """Mentor menolak pendaftaran yang masih menunggu."""
    return _transition(db, _owned_registration(db, registration_id, mentor_id), ("menunggu",), "ditolak")
