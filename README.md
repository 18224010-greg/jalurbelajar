# JalurBelajar

Microservice backend JalurBelajar (Tugas Besar TST × PWAM, tema Education & Learning Tools).
Siswa memilih topik, mengerjakan kuis per modul, dan menerima rekomendasi modul berikutnya berdasarkan hasil kuis.

- Kelompok: PAWM TST Jaya (K02)
- URL publik: https://pawm-tst-jaya.stei.site/api
- Dokumentasi interaktif (Swagger): https://pawm-tst-jaya.stei.site/api/docs
- Repositori aplikasi mobile (klien layanan ini): https://github.com/18224010-greg/jalurbelajar-app
- Aplikasi web: https://pawm-tst-jaya.stei.site/api/app/
- Dokumentasi konsultasi: https://pawm-tst-jaya.stei.site/api/consultation/docs

## Arsitektur

```
Internet -> Cloudflare Tunnel -> gateway (Nginx) -> core (FastAPI: API key / JWT) -> db (PostgreSQL)
                                           -> consultation -> core (lokasi terbit) / SpillSpot / ParkirKita
                                           -> web statis (/api/app/)
```

| Container | Fungsi | Batas sumber daya |
|---|---|---|
| gateway | Pintu masuk tunggal, menandai `X-API-Key` yang valid | 64 MB, 0.25 CPU |
| core | Logika JalurBelajar dan autentikasi (FastAPI) | 256 MB, 0.5 CPU |
| db | PostgreSQL, tidak dibuka ke luar | 256 MB, 0.5 CPU |
| tunnel | Cloudflare Tunnel (profil `tunnel`) | 128 MB, 0.25 CPU |
| consultation | Direktori lokasi mentor dan demo, ulasan dan parkir sekitar | 192 MB, 0.5 CPU |

Semua container memakai `restart: unless-stopped`. Modul/kuis awal adalah contoh; akun, progres, dan lokasi mentor disimpan di PostgreSQL.

Konsultasi menggunakan container terpisah di STB dengan endpoint publik read-only:
`/api/branches`, `/api/branches/{id}`, `/api/branches/{id}/reviews`,
`/api/branches/{id}/parking`, `/api/places`, dan `/api/consultation/health`.
Tidak membutuhkan API key. Direktori menggabungkan lokasi mentor yang sudah dipublikasikan
dengan tiga cabang demonstrasi. Lokasi diterbitkan sendiri oleh mentor, bukan hasil verifikasi;
pemetaan SpillSpot hanya berlaku untuk demo. Tidak ada booking, pembayaran, atau jadwal.
Lihat [kontrak konsultasi](consultation/README.md).

## Menjalankan (di STB atau komputer apa pun yang punya Docker)

Perintah `setup.sh` hanya untuk instalasi baru. Jangan membuat ulang `.env` atau
menjalankan `docker compose down -v` pada deployment yang sudah berisi data.

```
sh setup.sh                 # membuat .env berisi password dan API key acak
docker compose up -d --build
curl http://localhost/api/health
```

Tunnel ke internet (setelah `TUNNEL_TOKEN` diisi di `.env`):

```
docker compose --profile tunnel up -d
```

## Cara mendapat akses API belajar

1. Cari entri `pawm-tst-jaya` di API Registry kelas (spreadsheet bersama) untuk URL dan dokumentasinya.
2. Minta **API key** ke kelompok PAWM TST Jaya (K02) lewat kontak anggota yang tercantum di API Registry atau grup kelas. API key tidak dicantumkan di dokumen ini.
3. Sertakan header `X-API-Key: <API key>` pada endpoint belajar. Health/docs, registrasi/login siswa atau mentor, serta direktori publik `/api/mentor-locations` tidak memerlukan key.
4. Tanpa key atau dengan key yang salah, layanan menjawab `401 Unauthorized`.

Pengguna aplikasi tidak memakai API key. Mereka mendaftar lewat `POST /api/auth/register`, masuk lewat `POST /api/auth/login`, lalu mengirim `Authorization: Bearer <token>` (JWT, berlaku 7 hari). Pengguna login hanya dapat mengakses data miliknya sendiri; `student_id` diisi otomatis dari token (atau gunakan `me`).

Untuk menguji di Postman atau REST Client: impor kontrak OpenAPI dari `https://pawm-tst-jaya.stei.site/api/openapi.json`, atau buka Swagger di `/api/docs`.

## Endpoint

Base URL: `https://pawm-tst-jaya.stei.site/api`

| Method | Path | Fungsi |
|---|---|---|
| GET | `/health` | Cek layanan hidup (tanpa key) |
| POST | `/auth/register` | Daftar akun pengguna (tanpa key) |
| POST | `/auth/login` | Masuk, menerima token JWT (tanpa key) |
| GET | `/auth/me` | Profil pengguna yang sedang login (Bearer) |
| POST | `/auth/mentor/register` | Daftar akun mentor baru (tanpa key) |
| POST | `/auth/mentor/login` | Masuk sebagai mentor, menerima JWT (tanpa key) |
| GET | `/mentor/locations` | `{items,total}` semua lokasi milik mentor, termasuk draft (Bearer mentor) |
| POST | `/mentor/locations` | Buat lokasi sendiri, default draft (Bearer mentor, 201) |
| PUT | `/mentor/locations/{id}` | Ganti isi lokasi sendiri (Bearer mentor) |
| DELETE | `/mentor/locations/{id}` | Hapus lokasi sendiri (Bearer mentor, 204 tanpa body) |
| GET | `/mentor-locations` | `{items,total}` lokasi mentor yang dipublikasikan (publik) |
| GET | `/mentor-locations/{id}` | Detail lokasi terbit; draft/hilang 404 (publik) |
| GET | `/modules?topic=&level=` | Daftar modul. `level`: pemula, menengah, lanjut |
| GET | `/modules/{id}/quiz` | Kuis sebuah modul (tanpa kunci jawaban) |
| POST | `/quizzes/{id}/submit` | Kirim jawaban, terima skor |
| GET | `/recommendations?topic=&student_id=` | Modul yang disarankan berikutnya |
| GET | `/students/{id}/progress` | Riwayat kuis dan modul tuntas (lulus = skor 70% ke atas) |

Contoh:

```
curl -H "X-API-Key: KUNCI" "https://pawm-tst-jaya.stei.site/api/modules?topic=python"

curl -X POST -H "X-API-Key: KUNCI" -H "Content-Type: application/json" \
  -d '{"student_id":"siswa-1","answers":[{"question_id":1,"answer_index":1},{"question_id":2,"answer_index":0},{"question_id":3,"answer_index":2}]}' \
  https://pawm-tst-jaya.stei.site/api/quizzes/1/submit
```

Contoh jawaban `GET /api/modules?topic=python`:

```
[{"id":1,"topic":"python","level":"pemula","title":"Variabel dan Tipe Data",
  "description":"Menyimpan nilai dalam variabel dan mengenal int, float, str, bool."}, ...]
```

Contoh jawaban `POST /api/quizzes/1/submit`:

```
{"attempt_id":1,"student_id":"siswa-1","quiz_id":1,"score":3,"total":3,
 "percentage":100,"passed":true,
 "results":[{"question_id":1,"correct":true}, ...]}
```

Kode status: `200` berhasil, `201` akun dibuat, `401` API key atau token salah atau tidak ada,
`403` pengguna login mengakses data milik orang lain, `404` data tidak ditemukan,
`409` email sudah terdaftar, `422` parameter atau isi permintaan tidak valid.

Kontrak lengkap (OpenAPI) tersedia di `/api/openapi.json`.

## Akun mentor dan penerbitan lokasi

Registrasi siswa dan mentor menerima `{name,email,password}` tanpa field tambahan.
Nama di-trim, tidak boleh kosong, maksimal 60 karakter; email di-trim/dijadikan huruf kecil
dan maksimal 120 karakter; password 6–72 karakter memakai scrypt yang sama.
Email unik di seluruh akun; duplikat menghasilkan 409 tanpa membuat profil mentor.
`role` dari input ditolak (422), bukan cara mengubah akun siswa menjadi mentor.
Login menerima hanya `{email,password}`. Login mentor menolak akun siswa (403);
login umum tetap dapat dipakai mentor. Semua respons pengguna (`/auth/me`, registrasi,
`TokenOut.user`) menambahkan `role: "student" | "mentor"` dari profil mentor tersimpan,
bukan klaim JWT. JWT tetap berlaku tujuh hari. API key tidak dapat mengelola lokasi.

Contoh body POST/PUT `/mentor/locations`:

```json
{"name":"Ruang Belajar","address":"Jalan Belajar 12","latitude":-6.9,"longitude":107.6,"description":"Belajar bersama","published":true}
```

`name` dan `address` di-trim dan wajib tidak kosong; batasnya 120 dan 500 karakter.
`description` adalah string maksimal 2000 karakter, default `""` (bukan null).
Latitude harus finite di [-90,90], longitude di [-180,180]. `published` boolean,
default false; PUT mengganti seluruh isi dengan default yang sama. Field lain seperti
`owner`, `mentor_id`, `mentor_name`, `id`, atau `role` ditolak dengan 422.
Mentor hanya dapat melihat/mengubah/menghapus lokasi sendiri; ID milik mentor lain
menghasilkan 404. Siswa/API key ditolak 403; tanpa token ditolak 401.

Respons lokasi mencakup `id`, `branch_id` yang sama, `place_id` berbentuk
`jalurbelajar-branch-{id}`, isi lokasi, `mentor_name`, `data_source="mentor"`,
`demo_data=false`, `booking_available=false`, `consultation_type="tatap_muka"`,
dan catatan belum diverifikasi. ID mentor >=1.000.000, terpisah dari demo 1–3.
Direktori publik tidak memuat email/password/ID pemilik; draft dan lokasi yang dihapus
tidak muncul. Data tersimpan lintas restart. Tidak ada booking, pembayaran, atau jadwal.

## Pembaruan backend tanpa menghapus data

Cadangkan database dan sumber deployment terlebih dahulu. Startup core memakai
`Base.metadata.create_all` untuk menambah tabel `mentor_profiles` dan `mentor_locations`.
Tidak ada perubahan/ALTER/DROP tabel `users`, reset pengguna/progres/kuis, atau migrasi
role pada akun lama. Akun lama tetap siswa tanpa profil mentor. Pertahankan volume
`db_data`, `.env`, dan JWT_SECRET lama; jangan jalankan `setup.sh` atau `down -v`.

Compose mengatur konsultasi `CORE_URL=http://core:8000` dan menunggu core sehat.
Konsultasi membaca `/mentor-locations` tanpa autentikasi, timeout 10 detik; kegagalan
registry menghasilkan 502, bukan diam-diam menyembunyikan lokasi nyata.
Setelah menyalin sumber, rebuild/recreate hanya layanan yang berubah:

```sh
docker compose up -d --build --no-deps --wait core
docker compose up -d --build --no-deps --wait consultation
```

Tidak memerlukan port baru atau reset database.


## Aturan penilaian kuis

Satu kuis memiliki beberapa pertanyaan pilihan ganda. Skor adalah jumlah jawaban benar.
Siswa dinyatakan lulus modul bila persentase 70% ke atas. Rekomendasi menampilkan modul belum tuntas
pada level terendah yang masih tersisa dalam topik yang diminta (pemula, menengah, lanjut).

## Catatan keamanan

- `.env` berisi rahasia dan tidak ikut GitHub (`.gitignore`).
- Port database tidak dipublikasikan.
- API konsultasi dan web statis dijalankan di STB; server pengembangan Expo tidak diperlukan untuk akses publik.

## Build aplikasi web

Build dilakukan di laptop pada repository `jalurbelajar-app`, bukan pada STB:

```sh
npm ci
npx expo export --platform web --output-dir dist-stb
cp LUCIDE-LICENSE.txt dist-stb/
```

Salin isi `dist-stb/` ke direktori `web/` di samping `docker-compose.yml` sebelum
menjalankan gateway. `web/` tidak masuk Git karena merupakan hasil build, bukan
sumber aplikasi. Nginx menyajikan aset di `/api/app/`; prefix Expo sudah disesuaikan.
Halaman root domain masih memakai rute panel lama Cloudflare, jadi gunakan `/api/app/`.

Untuk pembaruan, cadangkan `web/`, kirim aset ber-hash terlebih dahulu, lalu ganti
`index.html` secara atomik. Jangan hapus bundle lama yang mungkin masih digunakan
sesi browser aktif. Perubahan web tidak perlu membuat ulang database atau core.

## Verifikasi integrasi

Core (SQLite sementara, tidak menggunakan database produksi):

```sh
cd core
python3 -m venv .venv-test
.venv-test/bin/pip install -r requirements-test.txt
.venv-test/bin/python -m unittest -v test_mentor
```

Konsultasi (semua HTTP memakai transport/dependency test, tanpa jaringan nyata):

```sh
cd consultation
python3 -m venv .venv-test
.venv-test/bin/pip install -r requirements.txt
.venv-test/bin/python -m unittest -v test_app test_mentor_registry
```

Healthcheck hanya menunjukkan proses/database lokal sehat, bukan kesehatan mitra.
Ketersediaan SpillSpot/ParkirKita tetap bergantung pada layanan mereka.
