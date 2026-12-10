from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

PARKING_URL = "https://kitamantap.stei.site/api/parking"
SPILLSPOT_ORIGIN = "https://spillspot.alsy.online"
# SpillSpot IDs belong to the provider's namespace, not the local place_id namespace.
# This explicit mapping is for demonstration only, not a verified branch/place match.
DEMO_SPILLSPOT_PLACE_IDS = {1: "1", 2: "2", 3: "3"}
BRANCH_NOTE = (
    "Cabang dan titik koordinat adalah simulasi untuk demonstrasi integrasi. "
    "Bukan cabang operasional dan belum menerima konsultasi atau pemesanan."
)
PARKING_NOTE = (
    "Parkir sekitar dari katalog ParkirKita, bukan parkiran resmi cabang. "
    "Data berlabel demo belum diverifikasi sebagai fasilitas nyata; "
    "okupansi adalah estimasi laporan warga, bukan jumlah slot kosong."
)
REVIEWS_NOTE = (
    "Ulasan diambil dari API SpillSpot dengan pemetaan ID demonstrasi, "
    "bukan bukti ulasan cabang nyata atau ulasan terverifikasi. "
    "Data mitra dapat berupa mock; rating asli 0–50 dibagi 10 menjadi 0–5."
)


class Branch(BaseModel):
    id: int
    name: str
    area: str
    address: str
    latitude: float
    longitude: float
    consultation_type: Literal["tatap_muka"] = "tatap_muka"
    booking_available: Literal[False] = False
    data_source: Literal["demo"] = "demo"
    note: str = BRANCH_NOTE
    parking_path: str


BRANCHES = {
    1: Branch(
        id=1, name="Cabang Demo Ganesha", area="Ganesha, Bandung",
        address="Titik simulasi area Ganesha; tidak ada kantor konsultasi nyata.",
        latitude=-6.8915, longitude=107.6107,
        parking_path="/api/branches/1/parking",
    ),
    2: Branch(
        id=2, name="Cabang Demo Dago", area="Dago, Bandung",
        address="Titik simulasi area Dago; tidak ada kantor konsultasi nyata.",
        latitude=-6.8853, longitude=107.613,
        parking_path="/api/branches/2/parking",
    ),
    3: Branch(
        id=3, name="Cabang Demo Tamansari", area="Tamansari, Bandung",
        address="Titik simulasi area Tamansari; tidak ada kantor konsultasi nyata.",
        latitude=-6.8972, longitude=107.6093,
        parking_path="/api/branches/3/parking",
    ),
}


class BranchList(BaseModel):
    items: list[Branch]
    total: int
    demo_data: Literal[True] = True


class Place(BaseModel):
    place_id: str = Field(description="ID tempat milik JalurBelajar, bukan ID SpillSpot")
    branch_id: int
    name: str
    address: str
    latitude: float
    longitude: float
    data_source: Literal["demo"] = "demo"
    note: str = BRANCH_NOTE
    spillspot_place_id: str = Field(
        description=(
            "ID dalam namespace SpillSpot: pemetaan demo cabang 1→1, 2→2, 3→3. "
            "Bukan kecocokan tempat terverifikasi atau place_id lokal."
        ),
    )


class Occupancy(BaseModel):
    status: str
    status_label: str
    score: float | None
    reports_considered: int = Field(ge=0)
    last_report_at: str | None


class Parking(BaseModel):
    id: int
    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    vehicle_type: Literal["motor", "car", "both"]
    capacity: int = Field(ge=0)
    official_fee: int = Field(ge=0)
    operating_hours: str
    data_source: str
    distance_km: float = Field(ge=0)
    occupancy: Occupancy


class ParkingCatalog(BaseModel):
    items: list[Parking]
    total: int = Field(ge=0)
    demo_data: bool


class BranchParking(ParkingCatalog):
    branch_id: int
    radius_km: float
    source: Literal["ParkirKita"] = "ParkirKita"
    source_url: str
    retrieved_at: datetime
    note: str = PARKING_NOTE


class SpillSpotReview(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str = Field(alias="nama")
    title: str = Field(alias="judul")
    description: str = Field(alias="deskripsi")
    rating: float = Field(ge=0, le=50, allow_inf_nan=False)


class SpillSpotReviews(BaseModel):
    model_config = ConfigDict(strict=True)

    rating: float | None = Field(ge=0, le=50, allow_inf_nan=False)
    total: int = Field(alias="jumlah", ge=0)
    items: list[SpillSpotReview] = Field(alias="konten")

    @model_validator(mode="after")
    def validate_review_count(self):
        if self.total != len(self.items):
            raise ValueError("Jumlah ulasan tidak sesuai konten")
        if self.total > 0 and self.rating is None:
            raise ValueError("Rating agregat ulasan tidak tersedia")
        return self


class Review(BaseModel):
    name: str
    title: str
    description: str
    rating: float = Field(ge=0, le=5, allow_inf_nan=False)
    rating_raw: float = Field(ge=0, le=50, allow_inf_nan=False)


class BranchReviews(BaseModel):
    branch_id: int
    spillspot_place_id: str
    source: Literal["SpillSpot"] = "SpillSpot"
    source_url: str
    retrieved_at: datetime
    rating: float | None = Field(ge=0, le=5, allow_inf_nan=False)
    rating_raw: float | None = Field(ge=0, le=50, allow_inf_nan=False)
    rating_max: Literal[5] = 5
    total: int = Field(ge=0)
    items: list[Review]
    demo_data: Literal[True] = True
    note: str = REVIEWS_NOTE


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0),
        headers={"User-Agent": "JalurBelajar-Consultation/1.0"},
        follow_redirects=False,
    ) as client:
        app.state.parking_client = client
        app.state.spillspot_client = client
        yield


app = FastAPI(
    title="JalurBelajar — API Konsultasi Tatap Muka",
    version="1.1.0",
    docs_url="/api/consultation/docs",
    redoc_url=None,
    openapi_url="/api/consultation/openapi.json",
    description=(
        "API publik read-only untuk daftar/detail cabang demo, ulasan SpillSpot "
        "dengan pemetaan demonstrasi, dan parkir sekitar dari ParkirKita. Tidak membutuhkan API key. "
        "Tidak menyediakan booking, tutor, atau jadwal konsultasi nyata. " + BRANCH_NOTE
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["Accept"]
)


def get_branch(branch_id: int) -> Branch:
    branch = BRANCHES.get(branch_id)
    if branch is None:
        raise HTTPException(404, "Cabang tidak ditemukan")
    return branch


@app.get("/", include_in_schema=False)
def index():
    return {"service": app.title, "docs": "/api/consultation/docs", "branches": "/api/branches", "demo_data": True}


@app.get("/api/consultation/health", tags=["Sistem"])
def health():
    """Status layanan integrasi saja, bukan jaminan kesehatan API mitra."""
    return {"status": "ok", "service": "jalurbelajar-consultation"}


@app.get("/api/branches", response_model=BranchList, tags=["Cabang"])
def branches():
    """Daftar cabang simulasi beserta koordinat dan path informasi parkir."""
    return BranchList(items=list(BRANCHES.values()), total=len(BRANCHES))


@app.get("/api/branches/{branch_id}", response_model=Branch, tags=["Cabang"])
def branch_detail(branch_id: int):
    """Detail cabang; gunakan parking_path untuk mengambil parkir sekitar."""
    return get_branch(branch_id)


def _place_from_branch(branch: Branch) -> Place:
    return Place(
        place_id=f"jalurbelajar-branch-{branch.id}",
        branch_id=branch.id,
        name=branch.name,
        address=branch.address,
        latitude=branch.latitude,
        longitude=branch.longitude,
        spillspot_place_id=DEMO_SPILLSPOT_PLACE_IDS[branch.id],
    )


class PlaceList(BaseModel):
    items: list[Place]
    total: int
    demo_data: Literal[True] = True


@app.get("/api/places", response_model=PlaceList, tags=["Tempat"])
def places():
    """Direktori tempat milik JalurBelajar, memakai sumber data cabang yang sama."""
    items = [_place_from_branch(branch) for branch in BRANCHES.values()]
    return PlaceList(items=items, total=len(items))


@app.get(
    "/api/places/{place_id}", response_model=Place, tags=["Tempat"],
    responses={404: {"description": "ID tempat JalurBelajar tidak ditemukan"}},
)
def place_detail(place_id: str):
    """Detail tempat lokal dengan pemetaan demonstrasi ke namespace SpillSpot."""
    for branch in BRANCHES.values():
        if place_id == f"jalurbelajar-branch-{branch.id}":
            return _place_from_branch(branch)
    raise HTTPException(404, "Tempat JalurBelajar tidak ditemukan")


@app.get(
    "/api/branches/{branch_id}/parking", response_model=BranchParking,
    tags=["Integrasi ParkirKita"],
    responses={
        404: {"description": "Cabang tidak ditemukan"},
        502: {"description": "API ParkirKita gagal atau respons tidak sesuai kontrak"},
        504: {"description": "API ParkirKita melewati batas waktu"},
    },
)
async def branch_parking(
    branch_id: int, request: Request,
    radius_km: Annotated[float, Query(gt=0, le=20)] = 3,
):
    """Cari parkir dengan koordinat cabang, diurutkan menurut jarak oleh ParkirKita.

    Data diambil langsung dari mitra, bukan dibuat oleh JalurBelajar. Kegagalan
    mitra menghasilkan 502/504, tidak disamarkan menjadi daftar parkir kosong.
    """
    branch = get_branch(branch_id)
    try:
        response = await request.app.state.parking_client.get(
            PARKING_URL,
            params={
                "lat": branch.latitude, "lon": branch.longitude,
                "radius_km": radius_km, "limit": 100,
            },
        )
        response.raise_for_status()
        catalog = ParkingCatalog.model_validate(response.json())
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "ParkirKita tidak merespons dalam batas waktu; coba lagi nanti") from exc
    except (httpx.HTTPError, ValueError, ValidationError) as exc:
        raise HTTPException(502, "Informasi parkir dari ParkirKita sedang tidak tersedia") from exc
    return BranchParking(
        **catalog.model_dump(), branch_id=branch.id, radius_km=radius_km,
        source_url=str(response.request.url), retrieved_at=datetime.now(timezone.utc),
    )


@app.get(
    "/api/branches/{branch_id}/reviews", response_model=BranchReviews,
    tags=["Integrasi SpillSpot"],
    responses={
        404: {"description": "Cabang tidak ditemukan"},
        502: {"description": "API SpillSpot gagal atau respons tidak sesuai kontrak"},
        504: {"description": "API SpillSpot melewati batas waktu"},
    },
)
async def branch_reviews(branch_id: int, request: Request):
    """Ulasan mitra dengan pemetaan demo, bukan ulasan cabang terverifikasi.

    Rating 0–50 dinormalisasi menjadi 0–5; kegagalan mitra bukan daftar kosong.
    """
    branch = get_branch(branch_id)
    spillspot_place_id = DEMO_SPILLSPOT_PLACE_IDS[branch.id]
    try:
        response = await request.app.state.spillspot_client.get(
            f"{SPILLSPOT_ORIGIN}/api/review/{spillspot_place_id}",
        )
        response.raise_for_status()
        reviews = SpillSpotReviews.model_validate(response.json())
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "SpillSpot tidak merespons dalam batas waktu; coba lagi nanti") from exc
    except (httpx.HTTPError, ValueError, ValidationError) as exc:
        raise HTTPException(502, "Ulasan dari SpillSpot sedang tidak tersedia") from exc
    return BranchReviews(
        branch_id=branch.id, spillspot_place_id=spillspot_place_id,
        source_url=str(response.request.url), retrieved_at=datetime.now(timezone.utc),
        rating=reviews.rating / 10 if reviews.total else None,
        rating_raw=reviews.rating,
        total=reviews.total,
        items=[
            Review(
                name=review.name, title=review.title, description=review.description,
                rating=review.rating / 10, rating_raw=review.rating,
            )
            for review in reviews.items
        ],
    )
