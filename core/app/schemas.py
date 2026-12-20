from datetime import datetime

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModuleOut(BaseModel):
    id: int
    topic: str
    level: str
    title: str
    description: str


class QuestionOut(BaseModel):
    id: int
    text: str
    options: list[str]


class QuizOut(BaseModel):
    id: int
    module_id: int
    title: str
    questions: list[QuestionOut]


class AnswerIn(BaseModel):
    question_id: int
    answer_index: int = Field(ge=0)


class SubmitIn(BaseModel):
    student_id: str | None = Field(
        None, min_length=1, max_length=64,
        description="Wajib untuk X-API-Key. Untuk pengguna login diisi otomatis dari token.",
    )
    answers: list[AnswerIn] = Field(min_length=1)


class QuestionResult(BaseModel):
    question_id: int
    correct: bool


class SubmitOut(BaseModel):
    attempt_id: int
    student_id: str
    quiz_id: int
    score: int
    total: int
    percentage: int
    passed: bool
    results: list[QuestionResult]


class AttemptOut(BaseModel):
    attempt_id: int
    module_id: int
    module_title: str
    score: int
    total: int
    percentage: int
    passed: bool
    created_at: datetime


class ProgressOut(BaseModel):
    student_id: str
    attempts: list[AttemptOut]
    completed_modules: list[int]
    average_percentage: int


class RecommendationOut(BaseModel):
    module: ModuleOut
    reason: str


_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    email: str = Field(max_length=120, pattern=_EMAIL)
    password: str = Field(min_length=6, max_length=72)


    @field_validator("name", "email", mode="before")
    @classmethod
    def strip_identity(cls, value):
        return value.strip() if isinstance(value, str) else value

class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=120)
    password: str = Field(max_length=72)


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    student_id: str
    role: Literal["student", "mentor"]


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class MentorLocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    address: str = Field(min_length=1, max_length=500)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    description: str = Field(default="", max_length=2000)
    published: bool = Field(default=False, strict=True)


class MentorLocationOut(MentorLocationIn):
    id: int
    branch_id: int
    place_id: str
    mentor_name: str
    data_source: Literal["mentor"] = "mentor"
    demo_data: bool = False
    booking_available: bool = False
    consultation_type: Literal["tatap_muka"] = "tatap_muka"
    note: str = "Lokasi diterbitkan sendiri oleh mentor; belum diverifikasi JalurBelajar."


class MentorLocationList(BaseModel):
    items: list[MentorLocationOut]
    total: int


class PaymentPackageOut(BaseModel):
    duration_minutes: Literal[30, 60, 90]
    amount: int
    label: str


class PaymentConfigOut(BaseModel):
    provider: Literal["midtrans"] = "midtrans"
    configured: bool
    is_production: bool
    currency: Literal["IDR"] = "IDR"
    packages: list[PaymentPackageOut]


class BookingIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    location_id: int = Field(ge=1)
    scheduled_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    scheduled_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    duration_minutes: Literal[30, 60, 90] = 60
    topic: str = Field(min_length=3, max_length=200)
    notes: str = Field(default="", max_length=500)


class PaymentOut(BaseModel):
    id: int
    order_id: str
    provider: str
    is_production: bool
    amount: int
    currency: str
    status: Literal["creating", "pending", "paid", "failed", "expired", "cancelled"]
    snap_token: str | None = None
    redirect_url: str | None = None
    provider_transaction_id: str | None = None
    provider_status: str | None = None
    payment_type: str | None = None
    created_at: datetime
    updated_at: datetime
    settled_at: datetime | None = None


class BookingOut(BaseModel):
    id: int
    location_id: int
    location_name: str
    location_address: str
    mentor_name: str
    student_name: str
    scheduled_date: str
    scheduled_time: str
    duration_minutes: int
    topic: str
    notes: str
    amount: int
    currency: str
    status: Literal["pending_payment", "confirmed", "cancelled", "expired"]
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None = None
    payment: PaymentOut | None = None


class BookingListOut(BaseModel):
    items: list[BookingOut]
    total: int


class MidtransNotificationOut(BaseModel):
    status: Literal["ok"] = "ok"
    order_id: str
    payment_status: str
    booking_status: str
