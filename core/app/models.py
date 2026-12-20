from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

LEVELS = ["pemula", "menengah", "lanjut"]

# ID publik lokasi mentor = id database + offset ini (sama dengan main.LOCATION_ID_OFFSET).
LOCATION_ID_OFFSET = 1_000_000
# Status pendaftaran siswa. "diterima" = menunggu pembayaran (pembayaran ditambahkan terpisah).
REGISTRATION_STATUSES = ["menunggu", "diterima", "ditolak", "dibatalkan"]
ACTIVE_REGISTRATION = ("menunggu", "diterima")


def _now():
    return datetime.now(timezone.utc)


class Module(Base):
    __tablename__ = "modules"
    id: Mapped[int] = mapped_column(primary_key=True)
    topic: Mapped[str] = mapped_column(String(50), index=True)
    level: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500))
    position: Mapped[int] = mapped_column(Integer, default=0)
    quiz: Mapped["Quiz"] = relationship(back_populates="module", uselist=False)


class Quiz(Base):
    __tablename__ = "quizzes"
    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id"), unique=True)
    module: Mapped[Module] = relationship(back_populates="quiz")
    questions: Mapped[list["Question"]] = relationship(
        back_populates="quiz", order_by="Question.id"
    )


class Question(Base):
    __tablename__ = "questions"
    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id"), index=True)
    text: Mapped[str] = mapped_column(String(300))
    options: Mapped[list] = mapped_column(JSON)
    answer_index: Mapped[int] = mapped_column(Integer)
    quiz: Mapped[Quiz] = relationship(back_populates="questions")


class Attempt(Base):
    __tablename__ = "attempts"
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[str] = mapped_column(String(64), index=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id"), index=True)
    score: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    email: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MentorProfile(Base):
    __tablename__ = "mentor_profiles"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    user: Mapped[User] = relationship()


class MentorLocation(Base):
    __tablename__ = "mentor_locations"
    # Public IDs add 1,000,000 to this generated key, outside the demo namespace.
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    mentor_id: Mapped[int] = mapped_column(ForeignKey("mentor_profiles.user_id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    description: Mapped[str] = mapped_column(String(2000), default="")
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    mentor: Mapped[MentorProfile] = relationship()
    # Menghapus lokasi ikut menghapus pendaftaran yang menempel padanya.
    registrations: Mapped[list["Registration"]] = relationship(
        back_populates="location", cascade="all, delete-orphan"
    )


class Registration(Base):
    """Pendaftaran siswa ke lokasi mentor. Alur: menunggu -> diterima | ditolak; siswa dapat membatalkan."""

    __tablename__ = "registrations"
    # Satu siswa hanya boleh punya satu pendaftaran aktif per lokasi (dijaga database, bukan hanya kode).
    __table_args__ = (
        Index(
            "uq_registration_active", "location_id", "student_user_id", unique=True,
            postgresql_where=text("status IN ('menunggu', 'diterima')"),
            sqlite_where=text("status IN ('menunggu', 'diterima')"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("mentor_locations.id", ondelete="CASCADE"), index=True
    )
    student_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    note: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default="menunggu", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    location: Mapped[MentorLocation] = relationship(back_populates="registrations")
    student: Mapped[User] = relationship()
