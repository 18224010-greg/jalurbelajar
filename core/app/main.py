import math
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from . import models, payments, schemas
from .db import Base, SessionLocal, engine, get_db
from .security import (
    JWT_EXPIRE_SECONDS,
    Principal,
    create_token,
    get_principal,
    hash_password,
    verify_password,
)
from .registrations import router as registrations_router
from .seed import seed_if_empty

PASS_PERCENTAGE = 70


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Database mungkin belum siap tepat saat container core menyala: coba ulang.
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
            break
        except OperationalError:
            if attempt == 29:
                raise
            time.sleep(2)
    with SessionLocal() as db:
        seed_if_empty(db)
    yield


app = FastAPI(
    title="JalurBelajar API",
    version="1.0.0",
    description=(
        "Layanan inti JalurBelajar: modul belajar, kuis, rekomendasi, dan progres siswa. "
        "Dua cara akses: (1) kelompok lain memakai header `X-API-Key`; "
        "(2) pengguna aplikasi mendaftar/login lewat `/auth/*` lalu memakai "
        "`Authorization: Bearer <token>`. Registrasi/login dan direktori "
        "`/mentor-locations` bersifat publik; pengelolaan lokasi hanya untuk mentor. "
        "Modul dan kuis berisi data uji."
    ),
    root_path=os.getenv("ROOT_PATH", ""),
    lifespan=lifespan,
)
app.include_router(registrations_router)
# Aplikasi mobile native tidak butuh CORS; ini hanya untuk uji lewat browser (Expo web).
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)
app.include_router(payments.router)


def _percentage(score: int, total: int) -> int:
    return round(score * 100 / total) if total else 0


def _module_out(m: models.Module) -> schemas.ModuleOut:
    return schemas.ModuleOut(
        id=m.id, topic=m.topic, level=m.level, title=m.title, description=m.description
    )


@app.get("/health", tags=["Sistem"])
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "service": "jalurbelajar-core"}



def _student_id(user_id: int) -> str:
    return f"user-{user_id}"


def _user_out(u: models.User, db: Session) -> schemas.UserOut:
    return schemas.UserOut(
        id=u.id, name=u.name, email=u.email, student_id=_student_id(u.id),
        role="mentor" if db.get(models.MentorProfile, u.id) is not None else "student",
    )


def _register(body: schemas.RegisterIn, db: Session, *, mentor: bool):
    user = models.User(
        name=body.name, email=body.email.lower(),
        password_hash=hash_password(body.password),
    )
    db.add(user)
    try:
        db.flush()
        if mentor:
            db.add(models.MentorProfile(user_id=user.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Email sudah terdaftar")
    return _user_out(user, db)


@app.post("/auth/register", response_model=schemas.UserOut, status_code=201, tags=["Akun"])
def register(body: schemas.RegisterIn, db: Session = Depends(get_db)):
    return _register(body, db, mentor=False)


@app.post("/auth/mentor/register", response_model=schemas.UserOut, status_code=201, tags=["Akun"])
def register_mentor(body: schemas.RegisterIn, db: Session = Depends(get_db)):
    return _register(body, db, mentor=True)


def _login(body: schemas.LoginIn, db: Session, *, mentor: bool):
    user = db.scalars(
        select(models.User).where(models.User.email == body.email.strip().lower())
    ).first()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Email atau password salah")
    user_out = _user_out(user, db)
    if mentor and user_out.role != "mentor":
        raise HTTPException(403, "Akun ini bukan mentor")
    return schemas.TokenOut(
        access_token=create_token(user.id), expires_in=JWT_EXPIRE_SECONDS, user=user_out,
    )


@app.post("/auth/login", response_model=schemas.TokenOut, tags=["Akun"])
def login(body: schemas.LoginIn, db: Session = Depends(get_db)):
    return _login(body, db, mentor=False)


@app.post("/auth/mentor/login", response_model=schemas.TokenOut, tags=["Akun"])
def login_mentor(body: schemas.LoginIn, db: Session = Depends(get_db)):
    return _login(body, db, mentor=True)


@app.get("/auth/me", response_model=schemas.UserOut, tags=["Akun"])
def me(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if p.kind != "user":
        raise HTTPException(403, "Endpoint ini hanya untuk pengguna yang login")
    user = db.get(models.User, p.user_id)
    if user is None:
        raise HTTPException(401, "Pengguna tidak ditemukan")
    return _user_out(user, db)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # The JSON parser accepts bare NaN/Infinity; don't echo non-JSON floats in 422.
    errors = exc.errors()
    nonfinite = False
    for error in errors:
        value = error.get("input")
        if isinstance(value, float) and not math.isfinite(value):
            error["input"] = str(value)
            nonfinite = True
    if nonfinite:
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})
    return await request_validation_exception_handler(request, exc)


def _mentor(
    p: Principal = Depends(get_principal), db: Session = Depends(get_db),
) -> models.MentorProfile:
    if p.kind != "user":
        raise HTTPException(403, "Token Bearer mentor diperlukan")
    profile = db.get(models.MentorProfile, p.user_id)
    if profile is None:
        raise HTTPException(403, "Akun ini bukan mentor")
    return profile


LOCATION_ID_OFFSET = 1_000_000


def _location_out(location: models.MentorLocation) -> schemas.MentorLocationOut:
    public_id = location.id + LOCATION_ID_OFFSET
    return schemas.MentorLocationOut(
        id=public_id, branch_id=public_id, place_id=f"jalurbelajar-branch-{public_id}",
        name=location.name, address=location.address,
        latitude=location.latitude, longitude=location.longitude,
        description=location.description, published=location.published,
        booking_available=location.published,
        mentor_name=location.mentor.user.name,
    )


def _location_list(db: Session, *conditions):
    locations = db.scalars(
        select(models.MentorLocation).where(*conditions)
        .options(selectinload(models.MentorLocation.mentor).selectinload(models.MentorProfile.user))
        .order_by(models.MentorLocation.id)
    )
    items = [_location_out(location) for location in locations]
    return schemas.MentorLocationList(items=items, total=len(items))


@app.get("/mentor/locations", response_model=schemas.MentorLocationList, tags=["Lokasi mentor"])
def own_locations(mentor: models.MentorProfile = Depends(_mentor), db: Session = Depends(get_db)):
    return _location_list(db, models.MentorLocation.mentor_id == mentor.user_id)


@app.post("/mentor/locations", response_model=schemas.MentorLocationOut, status_code=201, tags=["Lokasi mentor"])
def create_location(
    body: schemas.MentorLocationIn,
    mentor: models.MentorProfile = Depends(_mentor), db: Session = Depends(get_db),
):
    location = models.MentorLocation(mentor_id=mentor.user_id, **body.model_dump())
    db.add(location)
    db.commit()
    return _location_out(location)


def _owned_location(location_id: int, mentor: models.MentorProfile, db: Session):
    location = db.scalars(select(models.MentorLocation).where(
        models.MentorLocation.id == location_id - LOCATION_ID_OFFSET,
        models.MentorLocation.mentor_id == mentor.user_id,
    )).first()
    if location is None:
        raise HTTPException(404, "Lokasi mentor tidak ditemukan")
    return location


@app.put("/mentor/locations/{location_id}", response_model=schemas.MentorLocationOut, tags=["Lokasi mentor"])
def update_location(
    location_id: int, body: schemas.MentorLocationIn,
    mentor: models.MentorProfile = Depends(_mentor), db: Session = Depends(get_db),
):
    location = _owned_location(location_id, mentor, db)
    for key, value in body.model_dump().items():
        setattr(location, key, value)
    db.commit()
    return _location_out(location)


@app.delete("/mentor/locations/{location_id}", status_code=204, tags=["Lokasi mentor"])
def delete_location(
    location_id: int, mentor: models.MentorProfile = Depends(_mentor), db: Session = Depends(get_db),
):
    location = _owned_location(location_id, mentor, db)
    db.execute(
        update(models.ConsultationBooking)
        .where(models.ConsultationBooking.location_id == location.id)
        .values(location_id=None)
    )
    db.delete(location)
    db.commit()


@app.get("/mentor-locations", response_model=schemas.MentorLocationList, tags=["Direktori publik"])
def public_locations(db: Session = Depends(get_db)):
    return _location_list(db, models.MentorLocation.published.is_(True))


@app.get("/mentor-locations/{location_id}", response_model=schemas.MentorLocationOut, tags=["Direktori publik"])
def public_location(location_id: int, db: Session = Depends(get_db)):
    location = db.scalars(select(models.MentorLocation).where(
        models.MentorLocation.id == location_id - LOCATION_ID_OFFSET,
        models.MentorLocation.published.is_(True),
    )).first()
    if location is None:
        raise HTTPException(404, "Lokasi mentor tidak ditemukan")
    return _location_out(location)


def _resolve_student(p: Principal, supplied: str | None, *, required: bool) -> str | None:
    """Pengguna login hanya boleh bertindak atas dirinya; X-API-Key wajib menyebut student_id."""
    if p.kind == "user":
        own = _student_id(p.user_id)
        if supplied not in (None, "me", own):
            raise HTTPException(403, "Pengguna hanya boleh mengakses data miliknya sendiri")
        return own
    if supplied in (None, "me"):
        if required:
            raise HTTPException(422, "student_id wajib diisi saat memakai X-API-Key")
        return None
    return supplied


@app.get("/modules", response_model=list[schemas.ModuleOut], tags=["Modul"])
def list_modules(
    p: Principal = Depends(get_principal),
    topic: str | None = Query(None, description="Contoh: python, matematika"),
    level: str | None = Query(None, description="pemula | menengah | lanjut"),
    db: Session = Depends(get_db),
):
    if level is not None and level not in models.LEVELS:
        raise HTTPException(422, f"level harus salah satu dari {models.LEVELS}")
    stmt = select(models.Module).order_by(models.Module.position)
    if topic:
        stmt = stmt.where(models.Module.topic == topic)
    if level:
        stmt = stmt.where(models.Module.level == level)
    return [_module_out(m) for m in db.scalars(stmt)]


@app.get("/modules/{module_id}/quiz", response_model=schemas.QuizOut, tags=["Kuis"])
def get_quiz(
    module_id: int, p: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    stmt = (
        select(models.Quiz)
        .where(models.Quiz.module_id == module_id)
        .options(selectinload(models.Quiz.questions), selectinload(models.Quiz.module))
    )
    quiz = db.scalars(stmt).first()
    if quiz is None:
        raise HTTPException(404, "Kuis untuk modul ini tidak ditemukan")
    return schemas.QuizOut(
        id=quiz.id,
        module_id=quiz.module_id,
        title=quiz.module.title,
        questions=[
            schemas.QuestionOut(id=q.id, text=q.text, options=q.options)
            for q in quiz.questions
        ],
    )


@app.post("/quizzes/{quiz_id}/submit", response_model=schemas.SubmitOut, tags=["Kuis"])
def submit_quiz(
    quiz_id: int,
    body: schemas.SubmitIn,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    student_id = _resolve_student(p, body.student_id, required=True)
    quiz = db.scalars(
        select(models.Quiz)
        .where(models.Quiz.id == quiz_id)
        .options(selectinload(models.Quiz.questions))
    ).first()
    if quiz is None:
        raise HTTPException(404, "Kuis tidak ditemukan")

    key = {q.id: q.answer_index for q in quiz.questions}
    given = {a.question_id: a.answer_index for a in body.answers}
    unknown = set(given) - set(key)
    if unknown:
        raise HTTPException(422, f"question_id bukan bagian kuis ini: {sorted(unknown)}")

    results = [
        schemas.QuestionResult(question_id=qid, correct=given.get(qid) == ans)
        for qid, ans in key.items()
    ]
    score = sum(r.correct for r in results)
    total = len(key)
    attempt = models.Attempt(
        student_id=student_id, quiz_id=quiz.id, score=score, total=total
    )
    db.add(attempt)
    db.commit()
    pct = _percentage(score, total)
    return schemas.SubmitOut(
        attempt_id=attempt.id,
        student_id=student_id,
        quiz_id=quiz.id,
        score=score,
        total=total,
        percentage=pct,
        passed=pct >= PASS_PERCENTAGE,
        results=results,
    )


def _attempts(db: Session, student_id: str):
    stmt = (
        select(models.Attempt, models.Module)
        .join(models.Quiz, models.Quiz.id == models.Attempt.quiz_id)
        .join(models.Module, models.Module.id == models.Quiz.module_id)
        .where(models.Attempt.student_id == student_id)
        .order_by(models.Attempt.created_at, models.Attempt.id)
    )
    return db.execute(stmt).all()


@app.get(
    "/students/{student_id}/progress",
    response_model=schemas.ProgressOut,
    tags=["Progres"],
)
def student_progress(
    student_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)
):
    student_id = _resolve_student(p, student_id, required=True)
    rows = _attempts(db, student_id)
    attempts = [
        schemas.AttemptOut(
            attempt_id=a.id,
            module_id=m.id,
            module_title=m.title,
            score=a.score,
            total=a.total,
            percentage=_percentage(a.score, a.total),
            passed=_percentage(a.score, a.total) >= PASS_PERCENTAGE,
            created_at=a.created_at,
        )
        for a, m in rows
    ]
    completed = sorted({x.module_id for x in attempts if x.passed})
    avg = round(sum(x.percentage for x in attempts) / len(attempts)) if attempts else 0
    return schemas.ProgressOut(
        student_id=student_id,
        attempts=attempts,
        completed_modules=completed,
        average_percentage=avg,
    )


@app.get(
    "/recommendations",
    response_model=list[schemas.RecommendationOut],
    tags=["Rekomendasi"],
)
def recommendations(
    topic: str = Query(..., description="Topik yang ingin dipelajari"),
    student_id: str | None = Query(None, description="Jika kosong, mulai dari level pemula"),
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    student_id = _resolve_student(p, student_id, required=False)
    modules = list(
        db.scalars(
            select(models.Module)
            .where(models.Module.topic == topic)
            .order_by(models.Module.position)
        )
    )
    if not modules:
        raise HTTPException(404, "Topik tidak ditemukan")

    best: dict[int, int] = {}
    if student_id:
        for a, m in _attempts(db, student_id):
            best[m.id] = max(best.get(m.id, 0), _percentage(a.score, a.total))

    # Rekomendasikan modul belum tuntas pada level terendah yang masih ada sisanya.
    for level in models.LEVELS:
        pending = [
            m for m in modules
            if m.level == level and best.get(m.id, -1) < PASS_PERCENTAGE
        ]
        if pending:
            return [
                schemas.RecommendationOut(
                    module=_module_out(m),
                    reason=(
                        f"Skor terbaikmu {best[m.id]}%, ulangi sampai {PASS_PERCENTAGE}%"
                        if m.id in best
                        else f"Belum dicoba, cocok untuk level {level}"
                    ),
                )
                for m in pending
            ]
    return []  # semua modul pada topik ini sudah tuntas
