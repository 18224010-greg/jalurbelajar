# JalurBelajar — API Konsultasi Tatap Muka

API publik read-only untuk lokasi mentor yang dipublikasikan sendiri, cabang demonstrasi, ulasan SpillSpot, dan parkir sekitar dari ParkirKita. Layanan berjalan sebagai container konsultasi pada STB. Akses publik melalui Nginx dan Cloudflare Tunnel yang sama dengan layanan belajar; tidak ada booking, pembayaran, atau jadwal.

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
| `/api/branches/{branch_id}/reviews` | Ulasan demo SpillSpot atau metadata kosong `unmapped` untuk mentor |
| `/api/branches/{branch_id}/parking?radius_km=3` | Parkir sekitar dari katalog publik ParkirKita |
| `/api/places` | Direktori tempat milik JalurBelajar |
| `/api/places/{place_id}` | Detail tempat; pemetaan ID mitra nullable untuk mentor |
| `/api/consultation/health` | Kesehatan konsultasi, terpisah dari `/api/health` milik core belajar |

ID demo: 1 Ganesha, 2 Dago, 3 Tamansari. Lokasi mentor memiliki ID >=1.000.000.
ID tempat lokal selalu `jalurbelajar-branch-{id}`. Daftar tempat/cabang memakai sumber
yang sama: tiga demo dan registry publik core `/mentor-locations`.

Setiap lokasi memiliki `data_source` (`demo` atau `mentor`), `demo_data` boolean,
`booking_available=false`, dan `consultation_type="tatap_muka"`. Lokasi mentor memuat
`mentor_name`, `description`, koordinat dan alamat yang diterbitkan sendiri, serta
catatan belum diverifikasi. Tidak ada email/password pemilik dalam direktori publik.
`demo_data` pada daftar berarti terdapat item demo; label masing-masing item menentukan
sumbernya. Lokasi mentor tidak dilabeli demo, cabang resmi, atau terverifikasi.

Registry dibaca setiap request lewat `CORE_URL` (default `http://core:8000`), tanpa
token/key, dengan timeout 10 detik. Hanya lokasi terbit boleh diterima. Gagal koneksi,
timeout, status gagal, atau bentuk data tidak valid menghasilkan 502 eksplisit;
bukan fallback daftar demo yang menyembunyikan data mentor. Registry kosong yang valid
tetap menghasilkan tiga demo. Draft/lokasi dihapus tidak muncul dan detailnya 404.

```sh
curl https://pawm-tst-jaya.stei.site/api/branches
curl https://pawm-tst-jaya.stei.site/api/places/jalurbelajar-branch-1
curl https://pawm-tst-jaya.stei.site/api/branches/1/reviews
curl 'https://pawm-tst-jaya.stei.site/api/branches/1/parking?radius_km=3'
```

## SpillSpot

Request nyata ke `https://spillspot.alsy.online/api/review/{id}`. Pemetaan demonstrasi eksplisit: cabang 1->ID mitra `1`, 2->`2`, 3->`3`. Bukan bukti ulasan tentang cabang operasional. `place_id` JalurBelajar dan `spillspot_place_id` adalah namespace berbeda.

Respons demo berisi `branch_id`, `spillspot_place_id`, `mapping_status="demo"`, `source`, `source_url`, `retrieved_at` UTC, `rating`, `rating_raw`, `rating_max=5`, `total`, `items`, `demo_data=true`, dan `note`. Tiap item: `name`, `title`, `description`, `rating`, `rating_raw`. Nilai 0–50 dibagi 10 pada agregat maupun tiap ulasan. Tanpa ulasan, skor agregat `null`, bukan 0. Data ulasan penyedia dapat berupa contoh dan dilabeli demikian.

Lokasi mentor **tidak** menggunakan pemetaan demo atau ID mitra buatan. Tanpa pemetaan
SpillSpot, `/reviews` menjawab 200 dengan `mapping_status="unmapped"`, `items=[]`,
`total=0`, `demo_data=false`; `spillspot_place_id`, `source`, `source_url`,
`retrieved_at`, `rating`, dan `rating_raw` semuanya null. Catatan menjelaskan bahwa
belum ada pemetaan/ulasan mitra, bukan penilaian lokasi. SpillSpot tidak dipanggil.

## ParkirKita

Request ke `https://kitamantap.stei.site/api/parking`, dengan koordinat lokasi terkini dari registry (atau koordinat demo), serta `radius_km` dan `limit=100`. Katalog publik tidak memerlukan partner key. Radius >0 sampai 20 km. Tidak menjamin seluruh lokasi jika jumlahnya melampaui batas 100.

Respons mempertahankan `items`, `total`, `demo_data`; menambahkan `branch_id`, `radius_km`, `source`, `source_url`, `retrieved_at`, dan `note`. Item meliputi nama, koordinat, tarif, kapasitas, kendaraan, jam operasional, jarak, serta estimasi okupansi. Parkir sekitar bukan parkiran resmi cabang. Kapasitas bukan jumlah slot kosong; `unknown` berarti belum diketahui. Data demo penyedia bukan fasilitas nyata yang terverifikasi.

Gangguan mitra tidak diganti hasil kosong palsu. Cabang tidak dikenal: 404; radius tidak valid: 422; respons/koneksi mitra gagal: 502; timeout ParkirKita/SpillSpot: 504. Timeout registry core: 502. Cloudflare dapat mengganti body error origin dengan penjelasannya. Daftar/detail lokasi tidak memanggil ParkirKita/SpillSpot, tetapi memerlukan registry core.

## Deployment STB

Sumber: direktori `consultation/` pada repository ini.
Deployment: `/root/jalurbelajar/consultation`.
Compose utama: `/root/jalurbelajar/docker-compose.yml`.
Gateway: `/root/jalurbelajar/gateway/default.conf.template`.
Web statis: `/root/jalurbelajar/web`.

Container konsultasi berbasis Python 3.12 slim, berjalan sebagai UID non-root 65534, port 8000 hanya di jaringan Docker. Batas RAM 192 MiB/CPU 0,5, healthcheck `/api/consultation/health`, `restart: unless-stopped`. Status `/api/health` tetap milik core belajar. Tidak ada port baru yang dipublikasikan, database tetap tidak terbuka ke luar. RAM konsultasi teramati sekitar 38 MiB saat migrasi, bukan jaminan penggunaan puncak.

Lima layanan: db, core, consultation, gateway, tunnel. Gateway melayani `/api/branches`, `/api/places`, dan `/api/consultation/` dari consultation; `/api/app/` dari web statis; endpoint belajar lain tetap menuju core. Volume PostgreSQL dan `.env` lama dipertahankan. Backup sebelum migrasi: `docker-compose.before-consultation.yml` dan `gateway/default.conf.before-consultation.template`.

Setelah mengirim sumber, rebuild core terlebih dahulu agar tabel tambahan dibuat;
lihat [petunjuk menjaga data dan kontrak mentor](../README.md). Lalu rebuild konsultasi:

```sh
docker compose --project-directory /root/jalurbelajar -f /root/jalurbelajar/docker-compose.yml up -d --build --no-deps --wait core
docker compose --project-directory /root/jalurbelajar -f /root/jalurbelajar/docker-compose.yml up -d --build --no-deps --wait consultation
```

Jika mengubah gateway/volume Compose, gunakan `docker compose ... up -d --no-deps --force-recreate gateway` dengan path Compose yang sama. Jangan menjalankan `down -v`, menghapus volume database, atau membuat ulang `.env` melalui setup.sh. Tunnel yang sudah berjalan tidak diubah.

## Pengembangan dan pengujian lokal

```sh
cd consultation
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v test_app test_mentor_registry
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

Lokal Swagger: `/api/consultation/docs`; arahkan `CORE_URL` ke layanan core lokal.
Regresi mengisolasi seluruh HTTP dengan dependency override/MockTransport, tidak perlu
core atau mitra nyata. Cakupan meliputi demo lama, registry kosong/gagal, lokasi mentor,
koordinat parkir dinamis, ulasan unmapped, normalisasi rating, dan data non-finite.
