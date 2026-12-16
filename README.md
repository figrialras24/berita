# Bot Berita Dua Sudut Pandang

Ambil berita terbaru dari media Indonesia dan global lewat RSS, lalu Ollama
(AI lokal, gratis, offline) menulis untuk tiap berita:

- ringkasan netral (2-3 kalimat)
- **lensa positif**: cara orang optimis/pendukung memandangnya (4-5 kalimat + 3 argumen)
- **lensa negatif**: cara orang pesimis/kritis memandangnya (4-5 kalimat + 3 argumen)
- skor nada (-1 sampai +1), topik, emosi dominan
- **efek tak terduga**: akibat lanjutan yang bisa berbalik melawan tujuan (misal penutupan
  lokalisasi membuat prostitusi menyebar diam-diam)
- **konsep akademis** per lensa dan per efek (bias kognitif, sesat pikir, efek kebijakan),
  dipilih dari daftar tetap di `konsep.json` beserta artinya; daftar bisa ditambah sendiri
- **benang merah hari ini**: hubungan antarberita berlabel sebab-akibat langsung atau faktor ketiga
  (ingat contoh serangan hiu dan penjualan es krim yang sama-sama dipicu musim panas). Tiap usulan
  diperiksa ulang, jadi bagian ini sering kosong bila tak ada hubungan yang kuat
- **kemungkinan paling ekstrem** ke dua arah (skenario terbaik paling jauh dan kecurigaan
  paling sinis) beserta perkiraan peluangnya; ini spekulasi, bukan fakta
- untuk 5 berita teratas (viral/paling banyak diliput): **apa kata riset** per lensa (jurnal ilmiah dari
  [OpenAlex](https://openalex.org), judul/penulis/DOI asli dari database) dan **kesimpulan** berimbang

Hasilnya `dashboard.html`: suasana hari ini, Indonesia vs global, per topik,
tren harian, dan saringan wilayah/topik/nada.

## Persiapan (sekali)

1. Pasang Ollama: `winget install Ollama.Ollama` (atau dari ollama.com).
2. Unduh model: `ollama pull qwen2.5:3b` (sekitar 1,9 GB).

Python 3.9+ saja, tanpa paket tambahan.

## Pakai

```
python bot.py --buka                 # ambil, analisis, buka dashboard
python bot.py --per-sumber 5         # lebih banyak berita per sumber
python bot.py --model qwen2.5:7b     # model lebih pintar, lebih lambat
python bot.py --tanpa-ai             # hanya ambil berita
python bot.py --cpu                  # paksa CPU (otomatis bila GPU crash)
python bot.py --riset 10             # jumlah berita yang dicarikan jurnal (0 = mati)
```

Di laptop ini GPU (driver NVIDIA lama) membuat Ollama crash, jadi bot jalan di CPU:
sekitar 45 detik per berita.

Hasil analisis disimpan di `data/cache.json`, jadi berita yang sama tidak
dianalisis ulang. `data/riwayat.json` mencatat suasana per hari untuk grafik tren.

Tambah/hapus sumber di `feeds.json` (`wilayah`: `indonesia` atau `global`).
Sumber viral: `jenis: tren_x` (topik trending X dari trends24.in, lalu beritanya dicari
di Google News; topik tanpa berita dilewati) dan `jenis: tren_google` (RSS Google Trends
Indonesia). `batas` = jumlah topik yang diambil. Threads tidak punya data trending publik.

## Riset jurnal

Tiap kandidat jurnal dinilai relevansinya 1-5 oleh model; yang di bawah 3 dibuang.
Ringkasan riset ditulis model AI kecil dari abstrak, jadi bisa keliru menafsirkan.
Klik judul jurnal untuk membaca aslinya. Tanpa key, OpenAlex memberi jatah sekitar
100 pencarian per hari per alamat IP. Untuk jatah sendiri, daftar gratis di
https://openalex.org/settings/api lalu isi env `OPENALEX_KEY` (lokal) atau secret
`OPENALEX_KEY` di GitHub.

## Jalan otomatis di cloud (tanpa PC)

`.github/workflows/berita.yml` menjalankan bot di GitHub Actions tiap 3 jam
(jadwal GitHub bisa telat; data menumpuk sepanjang hari), menyimpan `data/` kembali ke repo (untuk grafik tren), lalu menerbitkan
dashboard ke GitHub Pages. Bisa dibuka dari HP kapan saja.
Jalankan manual: tab **Actions** > **Berita harian** > **Run workflow**.

Bila bot juga dijalankan di PC, jalankan `git pull` dulu agar data tidak bentrok.
