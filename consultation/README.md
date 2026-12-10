# JalurBelajar — API Konsultasi Tatap Muka

API publik read-only untuk cabang/tempat demonstrasi, ulasan SpillSpot, dan parkir sekitar dari ParkirKita. Setelah migrasi, layanan berjalan sebagai container `jalurbelajar-consultation-1` pada STB, bukan Mac. Semua akses publik melalui Nginx dan Cloudflare Tunnel yang sama dengan layanan belajar.

## Alamat produksi

Base: https://pawm-tst-jaya.stei.site/api

- Web: https://pawm-tst-jaya.stei.site/api/app/
- Swagger konsultasi: https://pawm-tst-jaya.stei.site/api/consultation/docs
- OpenAPI konsultasi: https://pawm-tst-jaya.stei.site/api/consultation/openapi.json
- Swagger belajar (tetap): https://pawm-tst-jaya.stei.site/api/docs

Tidak membutuhkan Tailscale/API key untuk endpoint konsultasi publik. Mac dan URL trycloudflare lama tidak diperlukan; layanan/tunnel Mac lama telah dihentikan. STB dan koneksi internetnya tetap harus aktif. Halaman root domain masih mengikuti rute panel lama di Cloudflare; web sengaja memakai `/api/app/` yang sudah diteruskan ke gateway STB.

## Endpoint

| GET | Respons |
|---|---|
| `/api/branches` | `{items, total, demo_data}` daftar cabang |
| `/api/branches/{branch_id}` | Detail cabang, koordinat dan `parking_path` |
| `/api/branches/{branch_id}/reviews` | Ulasan SpillSpot dengan rating dinormalisasi |
| `/api/branches/{branch_id}/parking?radius_km=3` | Parkir sekitar dari katalog publik ParkirKita |
| `/api/places` | Direktori tempat milik JalurBelajar |
| `/api/places/{place_id}` | Detail tempat serta pemetaan ID mitra demo |
| `/api/consultation/health` | Kesehatan konsultasi, terpisah dari `/api/health` milik core belajar |

ID cabang: 1 Ganesha, 2 Dago, 3 Tamansari. ID tempat lokal: `jalurbelajar-branch-1`/2/3. Tempat diturunkan dari sumber data cabang yang sama, bukan data yang disalin dari SpillSpot.

```sh
curl https://pawm-tst-jaya.stei.site/api/branches
curl https://pawm-tst-jaya.stei.site/api/places/jalurbelajar-branch-1
curl https://pawm-tst-jaya.stei.site/api/branches/1/reviews
curl 'https://pawm-tst-jaya.stei.site/api/branches/1/parking?radius_km=3'
```

## SpillSpot

Request nyata ke `https://spillspot.alsy.online/api/review/{id}`. Pemetaan demonstrasi eksplisit: cabang 1->ID mitra `1`, 2->`2`, 3->`3`. Bukan bukti ulasan tentang cabang operasional. `place_id` JalurBelajar dan `spillspot_place_id` adalah namespace berbeda.

Respons berisi `branch_id`, `spillspot_place_id`, `source`, `source_url`, `retrieved_at` UTC, `rating`, `rating_raw`, `rating_max=5`, `total`, `items`, `demo_data=true`, dan `note`. Tiap item: `name`, `title`, `description`, `rating`, `rating_raw`. Nilai 0–50 dibagi 10 pada agregat maupun tiap ulasan. Tanpa ulasan, skor agregat `null`, bukan 0. Data ulasan penyedia saat ini masih contoh dan dilabeli sesuai keadaan.

## ParkirKita

Request nyata ke `https://kitamantap.stei.site/api/parking`, dengan koordinat cabang serta `radius_km` dan `limit=100`. Katalog memang publik, sehingga tidak memerlukan partner key. Radius >0 sampai 20 km. Tidak menjamin seluruh lokasi jika jumlahnya melampaui batas 100.

Respons mempertahankan `items`, `total`, `demo_data`; menambahkan `branch_id`, `radius_km`, `source`, `source_url`, `retrieved_at`, dan `note`. Item meliputi nama, koordinat, tarif, kapasitas, kendaraan, jam operasional, jarak, serta estimasi okupansi. Parkir sekitar bukan parkiran resmi cabang. Kapasitas bukan jumlah slot kosong; `unknown` berarti belum diketahui. Data demo penyedia bukan fasilitas nyata yang terverifikasi.

Gangguan mitra tidak diganti hasil kosong palsu. Cabang tidak dikenal: 404; radius tidak valid: 422; respons/koneksi mitra gagal: 502; timeout: 504. Cloudflare dapat mengganti body error origin dengan penjelasan error miliknya. Daftar/detail cabang tetap independen dari mitra. Saat verifikasi migrasi, SpillSpot berhasil; kemudian ParkirKita sendiri mengembalikan Cloudflare 1033 dari luar STB, sehingga panel parkir saat itu menampilkan kegagalan mitra.

## Deployment STB

Sumber: direktori `consultation/` pada repository ini.
Deployment: `/root/jalurbelajar/consultation`.
Compose utama: `/root/jalurbelajar/docker-compose.yml`.
Gateway: `/root/jalurbelajar/gateway/default.conf.template`.
Web statis: `/root/jalurbelajar/web`.

Container konsultasi berbasis Python 3.12 slim, berjalan sebagai UID non-root 65534, port 8000 hanya di jaringan Docker. Batas RAM 192 MiB/CPU 0,5, healthcheck `/api/consultation/health`, `restart: unless-stopped`. Status `/api/health` tetap milik core belajar. Tidak ada port baru yang dipublikasikan, database tetap tidak terbuka ke luar. RAM konsultasi teramati sekitar 38 MiB saat migrasi, bukan jaminan penggunaan puncak.

Lima layanan: db, core, consultation, gateway, tunnel. Gateway melayani `/api/branches`, `/api/places`, dan `/api/consultation/` dari consultation; `/api/app/` dari web statis; endpoint belajar lain tetap menuju core. Volume PostgreSQL dan `.env` lama dipertahankan. Backup sebelum migrasi: `docker-compose.before-consultation.yml` dan `gateway/default.conf.before-consultation.template`.

Setelah mengirim perubahan sumber ke direktori STB, jalankan di STB:

```sh
docker compose --project-directory /root/jalurbelajar -f /root/jalurbelajar/docker-compose.yml up -d --build --no-deps --wait consultation
docker exec jalurbelajar-gateway-1 nginx -t
```

Jika mengubah gateway/volume Compose, gunakan `docker compose ... up -d --no-deps --force-recreate gateway` dengan path Compose yang sama. Jangan menjalankan `down -v`, menghapus volume database, atau membuat ulang `.env` melalui setup.sh. Tunnel yang sudah berjalan tidak diubah.

## Pengembangan dan pengujian lokal

```sh
cd consultation
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v test_app
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

Lokal Swagger: `/api/consultation/docs`. Tidak perlu tunnel sementara untuk produksi. Regresi meliputi normalisasi rating, data invalid/non-finite, ulasan kosong, pemetaan ID, dan kegagalan mitra. Migrasi dibuktikan melalui browser domain utama setelah layanan API dan quick tunnel di Mac dimatikan. Reboot STB tidak dilakukan; kebijakan restart ditetapkan di Compose.
