"""Bot berita: ambil RSS Indonesia + global, analisis dua sudut pandang
(positif dan negatif) dengan Ollama lokal, lalu buat dashboard.html.

Pakai:
    python bot.py                  # ambil + analisis + dashboard
    python bot.py --tanpa-ai       # hanya ambil berita (uji cepat)
    python bot.py --per-sumber 5 --model qwen2.5:7b --buka
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

DIR = Path(__file__).resolve().parent
DATA = DIR / "data"
CACHE = DATA / "cache.json"
RIWAYAT = DATA / "riwayat.json"
HASIL = DATA / "hasil.json"
TEMPLATE = DIR / "template.html"
DASHBOARD = DIR / "dashboard.html"

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODEL_DEFAULT = os.environ.get("BERITA_MODEL", "qwen2.5:3b")
UA = {"User-Agent": "Mozilla/5.0 (berita-bot)"}
ATOM = "{http://www.w3.org/2005/Atom}"

TOPIK = ["politik", "ekonomi", "konflik", "sosial", "teknologi",
         "lingkungan", "kesehatan", "hukum", "olahraga", "bencana", "lainnya"]

NADA = {"sangat negatif": -1.0, "negatif": -0.5, "agak negatif": -0.25, "netral": 0.0,
        "agak positif": 0.25, "positif": 0.5, "sangat positif": 1.0}

# Urutan field disengaja: model menulis ringkasan dan kedua lensa dulu,
# baru menilai nada, supaya penilaian berdasar isi.
PELUANG = ["sangat kecil", "kecil", "sedang", "besar"]
KONSEP = json.loads((DIR / "konsep.json").read_text(encoding="utf-8"))
TAK_ADA = "tidak ada yang cocok"
NAMA_KONSEP = list(KONSEP) + [TAK_ADA]


def daftar_konsep():
    return "\n".join(f"- {k} ({v['kategori']}): {v['arti']}" for k, v in KONSEP.items())


TEKS = {"type": "string"}
TIGA = {"type": "array", "items": TEKS, "minItems": 3, "maxItems": 3}

# Satu panggilan model per berita. Urutan field disengaja: ringkasan dan kedua lensa
# ditulis dulu, baru konsep, efek, skenario ekstrem, dan nada dinilai belakangan.
SKEMA = {
    "type": "object",
    "properties": {
        "ringkasan": TEKS,
        "topik": {"type": "string", "enum": TOPIK},
        "lensa_positif": TEKS,
        "argumen_positif": TIGA,
        "konsep_positif": {"type": "string", "enum": NAMA_KONSEP},
        "alasan_positif": TEKS,
        "lensa_negatif": TEKS,
        "argumen_negatif": TIGA,
        "konsep_negatif": {"type": "string", "enum": NAMA_KONSEP},
        "alasan_negatif": TEKS,
        "efek_tak_terduga": TEKS,
        "konsep_efek": {"type": "string", "enum": NAMA_KONSEP},
        "ekstrem_positif": TEKS,
        "peluang_positif": {"type": "string", "enum": PELUANG},
        "ekstrem_negatif": TEKS,
        "peluang_negatif": {"type": "string", "enum": PELUANG},
        "kunci_positif": TEKS,
        "kunci_negatif": TEKS,
        "emosi": TEKS,
        "nada": {"type": "string", "enum": list(NADA)},
    },
}
SKEMA["required"] = list(SKEMA["properties"])

# Bagian prompt yang selalu sama diletakkan di depan dan berita di paling akhir,
# supaya Ollama bisa memakai ulang cache prompt antarberita (jauh lebih cepat di CPU).
PROMPT = """Kamu analis media dan pemikir kritis yang tajam. Jawab dalam BAHASA INDONESIA, format JSON.

Aturan membaca:
- Pakai hanya fakta yang tertulis di judul dan isi. Jangan menambah jabatan, angka, atau peran orang yang tidak disebut.
- Judul berawalan "Cek fakta", "Hoaks", atau "[HOAKS]" berarti klaim di dalamnya TIDAK benar; ringkas sebagai bantahan hoaks.

Daftar konsep akademis yang boleh dipakai:
{konsep}

Isi field:
- ringkasan: 2-3 kalimat netral: apa yang terjadi, siapa yang terlibat, kenapa penting.
- topik: salah satu dari {topik}
- lensa_positif: 4 kalimat, cara orang optimis atau pendukung memandang berita ini: peluang, sisi baik,
  siapa yang diuntungkan, dampak baik jangka panjang.
- argumen_positif: tepat 3 alasan pendukung lensa positif, masing-masing 1 kalimat sebab-akibat yang konkret.
- konsep_positif: konsep dari daftar yang paling menggambarkan cara berpikir lensa positif (teori yang
  mendukungnya, atau bias/sesat pikir yang mungkin menjebaknya).
- alasan_positif: 1-2 kalimat kenapa konsep itu cocok.
- lensa_negatif: 4 kalimat, cara orang pesimis atau kritis memandang berita ini: risiko, kekhawatiran,
  siapa yang dirugikan, dampak buruk jangka panjang.
- argumen_negatif: tepat 3 alasan pendukung lensa negatif, masing-masing 1 kalimat sebab-akibat yang konkret.
- konsep_negatif, alasan_negatif: sama, untuk lensa negatif.
- efek_tak_terduga: 2-3 kalimat. Akibat lanjutan yang tidak disengaja, terutama bila kebijakan malah
  berbalik melawan tujuannya. Jelaskan rantai sebab-akibatnya. Contoh: penutupan lokalisasi bisa membuat
  prostitusi menyebar diam-diam ke kos dan aplikasi, sehingga makin sulit diawasi.
- konsep_efek: konsep dari daftar yang paling menjelaskan efek itu.
- ekstrem_positif: 1-2 kalimat, skenario terbaik PALING JAUH, jauh lebih dramatis dari lensa positif.
  Contoh untuk berita pembentukan badan baru: "Badan ini sukses besar dan menjadikan Indonesia pemain
  kelas dunia yang menyaingi negara maju."
- ekstrem_negatif: 1-2 kalimat, kecurigaan paling sinis atau skenario terburuk (akal-akalan, kepentingan
  tersembunyi, kegagalan total, krisis berantai). Contoh untuk berita yang sama: "Badan ini hanya
  akal-akalan untuk bagi-bagi jabatan dan memperlebar bisnis kelompok tertentu."
- peluang_positif, peluang_negatif: seberapa mungkin skenario ekstrem itu terjadi (sangat kecil, kecil, sedang, besar).
- kunci_positif, kunci_negatif: kueri pencarian jurnal ilmiah BAHASA INGGRIS 2-4 kata, tanpa koma, tanpa
  nama orang, tentang isu di balik tiap lensa (contoh: "fuel subsidy removal poverty").
- emosi: satu kata emosi dominan pada pembaca (harapan, cemas, marah, sedih, lega, bangga, takut, bingung, senang, prihatin).
- nada: nada keseluruhan berita menurut kebanyakan pembaca. Contoh: korban tewas atau perang = "sangat negatif";
  kasus korupsi = "negatif"; rapat atau pengumuman rutin = "netral"; kerja sama bisnis = "agak positif";
  penemuan medis atau prestasi = "positif"; perdamaian tercapai = "sangat positif".

Aturan:
- Kedua lensa wajib diisi. Dilarang menulis "tidak ada dampak negatif" atau "tidak ada sisi positif":
  selalu cari sudut pandang orang yang berpikir sebaliknya.
- Pilih konsep hanya dari daftar, berdasarkan artinya; bila tidak ada yang pas, pilih "{tak_ada}".
  Contoh di atas hanya ilustrasi: jangan menyalinnya kecuali memang paling cocok.
- Skenario ekstrem ditulis sebagai kemungkinan ("bisa jadi", "dikhawatirkan"), bukan fakta. Jangan menuduh
  orang yang disebut namanya; sebut institusi atau "pihak tertentu". Peluang harus jujur.

BERITA YANG DIANALISIS:
Judul: {judul}
Isi singkat: {isi}
Sumber: {sumber}"""


def ambil(url, timeout=20, coba=3):
    req = urllib.request.Request(url, headers=UA)
    for i in range(coba):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if i == coba - 1:
                raise
            time.sleep(1 + i)


def bersih(teks):
    teks = re.sub(r"<[^>]+>", " ", teks or "")
    teks = html.unescape(teks)
    return re.sub(r"\s+", " ", teks).strip()


def tanggal(teks):
    if not teks:
        return None
    try:
        d = parsedate_to_datetime(teks)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(teks.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat()


HT = "{https://trends.google.com/trending/rss}"


def berita_google(kata):
    """Cari berita 24 jam terakhir tentang `kata` lewat RSS pencarian Google News (Indonesia)."""
    q = urllib.parse.urlencode({"q": f"{kata} when:1d", "hl": "id", "gl": "ID", "ceid": "ID:id"})
    root = ET.fromstring(ambil("https://news.google.com/rss/search?" + q))
    hasil = []
    for it in root.findall(".//item"):
        sumber = it.findtext("source") or "Google News"
        judul = bersih(it.findtext("title"))
        if judul.endswith(" - " + sumber):
            judul = judul[: -len(sumber) - 3]
        hasil.append({"judul": judul, "link": (it.findtext("link") or "").strip(),
                      "isi": "", "waktu": tanggal(it.findtext("pubDate")), "sumber": sumber})
    return hasil


def baca_tren_google(feed, batas):
    root = ET.fromstring(ambil(feed["url"]))
    hasil = []
    for it in root.findall(".//item"):
        kata = it.findtext("title") or ""
        berita = it.find(f"{HT}news_item")
        if berita is None:
            continue
        hasil.append({
            "judul": bersih(berita.findtext(f"{HT}news_item_title")),
            "link": (berita.findtext(f"{HT}news_item_url") or "").strip(),
            "isi": bersih(berita.findtext(f"{HT}news_item_snippet") or ""),
            "waktu": tanggal(it.findtext("pubDate")),
            "sumber": berita.findtext(f"{HT}news_item_source") or "Google Trends",
            "viral": {"platform": "Google", "kata": kata, "volume": it.findtext(f"{HT}approx_traffic") or ""},
        })
        if len(hasil) >= batas:
            break
    return hasil


def baca_tren_x(feed, batas):
    """Ambil nama topik trending X dari trends24 (jam terakhir), lalu cari beritanya.
    Topik tanpa berita (biasanya tagar fandom/promo) dilewati."""
    halaman = ambil(feed["url"]).decode("utf-8", errors="ignore")
    blok = halaman.split('class=trend-card__list', 2)
    topik = re.findall(r'class=trend-link[^>]*>([^<]+)<', blok[1] if len(blok) > 1 else halaman)
    hasil, dicoba = [], 0
    for t in dict.fromkeys(html.unescape(x).strip() for x in topik):
        if len(hasil) >= batas or dicoba >= 15:
            break
        dicoba += 1
        kata = t.lstrip("#$")
        berita = berita_google(kata)
        if not berita:
            continue
        b = berita[0]
        b["viral"] = {"platform": "X", "kata": t, "volume": ""}
        hasil.append(b)
    return hasil


def baca_feed(feed, batas):
    jenis = feed.get("jenis", "rss")
    batas = feed.get("batas", batas)
    if jenis in ("tren_google", "tren_x"):
        hasil = (baca_tren_google if jenis == "tren_google" else baca_tren_x)(feed, batas)
        for h in hasil:
            h["wilayah"] = feed["wilayah"]
        return [h for h in hasil if h["judul"] and h["link"]]
    root = ET.fromstring(ambil(feed["url"]))
    items = root.findall(".//item")
    hasil = []
    if items:
        for it in items:
            hasil.append({
                "judul": bersih(it.findtext("title")),
                "link": (it.findtext("link") or "").strip(),
                "isi": bersih(it.findtext("description"))[:600],
                "waktu": tanggal(it.findtext("pubDate")),
            })
    else:
        for it in root.findall(f".//{ATOM}entry"):
            link = it.find(f"{ATOM}link")
            hasil.append({
                "judul": bersih(it.findtext(f"{ATOM}title")),
                "link": link.get("href", "") if link is not None else "",
                "isi": bersih(it.findtext(f"{ATOM}summary"))[:600],
                "waktu": tanggal(it.findtext(f"{ATOM}updated")),
            })
    hasil = [h for h in hasil if h["judul"] and h["link"]]
    hasil.sort(key=lambda h: h["waktu"] or "", reverse=True)
    for h in hasil:
        h["sumber"] = feed["nama"]
        h["wilayah"] = feed["wilayah"]
    return hasil[:batas]


STOP = set("""yang dengan untuk dari dalam akan pada para oleh atau juga tidak sudah masih bisa
jadi lagi ini itu kata soal usai saat hingga antara kembali terkait tahun warga pemerintah indonesia
says after with from that this have will over amid their about into what more than been were they
said news world""".split())


def kata(judul):
    return {w for w in re.findall(r"\w+", judul.lower()) if len(w) > 3 and w not in STOP}


def mirip(ka, kb):
    """Overlap coefficient judul; minimal 2 kata penting yang sama."""
    sama = ka & kb
    if len(sama) < 2:
        return 0.0
    return len(sama) / min(len(ka), len(kb))


def kelompokkan(artikel):
    """Gabung artikel yang membahas peristiwa sama. Artikel pertama jadi kartu utama,
    sisanya masuk 'terkait' (tidak dianalisis ulang)."""
    grup = []
    for a in artikel:
        k = kata(a["judul"])
        induk = next((g for g in grup if any(mirip(k, x) >= 0.5 for x in g["_kata"])), None)
        if induk:
            induk["_kata"].append(k)
            if a.get("viral"):
                induk.setdefault("viral", a["viral"])
            induk.setdefault("terkait", []).append(
                {"sumber": a["sumber"], "wilayah": a["wilayah"], "judul": a["judul"], "link": a["link"]})
        else:
            a["_kata"] = [k]
            grup.append(a)
    for g in grup:
        g.pop("_kata", None)
    return grup


def cek_ollama(model):
    try:
        data = json.loads(ambil(f"{OLLAMA_URL}/api/tags", timeout=5))
    except Exception:
        sys.exit(f"Ollama tidak jalan di {OLLAMA_URL}. Buka aplikasi Ollama dulu, "
                 f"atau pakai --tanpa-ai.")
    nama = [m["name"] for m in data.get("models", [])]
    if not any(n == model or n.split(":")[0] == model for n in nama):
        sys.exit(f"Model '{model}' belum diunduh. Jalankan: ollama pull {model}")


PAKAI_CPU = os.environ.get("BERITA_CPU") == "1"


def kirim(body):
    req = urllib.request.Request(f"{OLLAMA_URL}/api/generate",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def tanya(prompt, skema, model, suhu=0.3):
    """Kirim prompt ke Ollama, minta JSON sesuai skema. Pindah ke CPU bila GPU crash."""
    global PAKAI_CPU
    body = {"model": model, "prompt": prompt, "format": skema, "stream": False,
            "options": {"temperature": suhu, "num_ctx": 8192}, "keep_alive": "30m"}
    if PAKAI_CPU:
        body["options"]["num_gpu"] = 0
    try:
        hasil = kirim(body)
    except urllib.error.HTTPError as e:
        # GPU dengan driver lama bisa membuat llama-server crash; ulangi di CPU.
        if PAKAI_CPU or "terminated" not in e.read().decode(errors="ignore"):
            raise
        print("  GPU gagal, pindah ke CPU (lebih lambat).")
        PAKAI_CPU = True
        body["options"]["num_gpu"] = 0
        hasil = kirim(body)
    return json.loads(hasil["response"])


def normal(t):
    return re.sub(r"\W+", " ", str(t).lower()).strip()


def cacat(j):
    """Tanda model mengulang diri: argumen kembar/sama dengan lensa, atau konsep sama semua."""
    for sisi in ("positif", "negatif"):
        args = [normal(x) for x in j.get(f"argumen_{sisi}", [])]
        if len(set(args)) < 3 or normal(j.get(f"lensa_{sisi}", "")) in args:
            return True
    k = {j.get("konsep_positif"), j.get("konsep_negatif"), j.get("konsep_efek")}
    return len(k) == 1 and TAK_ADA not in k


def bersihkan(j):
    """Buang argumen kembar yang masih tersisa setelah diulang."""
    for sisi in ("positif", "negatif"):
        lensa, unik = normal(j[f"lensa_{sisi}"]), []
        for x in j[f"argumen_{sisi}"]:
            if normal(x) != lensa and normal(x) not in map(normal, unik):
                unik.append(x)
        j[f"argumen_{sisi}"] = unik
    return j


def analisis(artikel, model):
    prompt = PROMPT.format(judul=artikel["judul"], isi=artikel["isi"] or "-", sumber=artikel["sumber"],
                           topik=", ".join(TOPIK), konsep=daftar_konsep(), tak_ada=TAK_ADA)
    j = tanya(prompt, SKEMA, model, suhu=0.5)
    if cacat(j):
        print("  jawaban berulang, diulang sekali...")
        j = tanya(prompt + "\n\nPENTING: tiga argumen tiap sisi harus berbeda satu sama lain dan berbeda "
                  "dari kalimat lensa. Konsep positif, negatif, dan efek sebaiknya berbeda.", SKEMA, model, suhu=0.8)
    j = bersihkan(j)

    def konsep(nama, alasan=""):
        return {"nama": nama, **KONSEP[nama], "alasan": alasan} if nama in KONSEP else None

    peluang = lambda x: x if x in PELUANG else "kecil"
    return {
        "ringkasan": j["ringkasan"],
        "topik": j["topik"] if j.get("topik") in TOPIK else "lainnya",
        "lensa_positif": j["lensa_positif"],
        "argumen_positif": j["argumen_positif"],
        "lensa_negatif": j["lensa_negatif"],
        "argumen_negatif": j["argumen_negatif"],
        "emosi": j["emosi"],
        "nada": j["nada"],
        "skor": NADA.get(j.get("nada"), 0.0),
        "nalar": {
            "efek": j["efek_tak_terduga"],
            "konsep_efek": konsep(j["konsep_efek"]),
            "positif": konsep(j["konsep_positif"], j["alasan_positif"]),
            "negatif": konsep(j["konsep_negatif"], j["alasan_negatif"]),
            "kunci": {"positif": j["kunci_positif"], "negatif": j["kunci_negatif"]},
        },
        "ekstrem": {
            "ekstrem_positif": j["ekstrem_positif"], "peluang_positif": peluang(j["peluang_positif"]),
            "ekstrem_negatif": j["ekstrem_negatif"], "peluang_negatif": peluang(j["peluang_negatif"]),
        },
        "_dianalisis": datetime.now(timezone.utc).isoformat(),
    }


# ---------- Riset jurnal (OpenAlex) ----------

OPENALEX_KEY = os.environ.get("OPENALEX_KEY", "")

SKEMA_KUNCI = {
    "type": "object",
    "properties": {"kunci_positif": {"type": "string"}, "kunci_negatif": {"type": "string"}},
    "required": ["kunci_positif", "kunci_negatif"],
}

PROMPT_KUNCI = """Berita: {judul}
Ringkasan: {ringkasan}
Lensa positif: {pos}
Lensa negatif: {neg}

Tulis dua kueri pencarian jurnal ilmiah dalam BAHASA INGGRIS.
Tiap kueri 2-4 kata saja, TANPA koma, tanpa nama orang, tanpa tanggal. Nama negara boleh.
Cari pola atau isu umum di balik berita ini.
- kunci_positif: isu yang mendukung lensa positif.
- kunci_negatif: isu yang mendukung lensa negatif.
Contoh bagus: "misinformation ethnic violence", "fuel subsidy removal poverty", "US Israel relations",
"coalition government stability". Contoh buruk: "diplomatic relations, policy continuity, strategic partnership"."""

SKEMA_RISET = {
    "type": "object",
    "properties": {
        "riset_positif": {"type": "string"},
        "riset_negatif": {"type": "string"},
        "kesimpulan": {"type": "string"},
    },
    "required": ["riset_positif", "riset_negatif", "kesimpulan"],
}

PROMPT_RISET = """Kamu peneliti yang jujur. Jawab dalam BAHASA INDONESIA, format JSON.

Berita: {judul}
Ringkasan: {ringkasan}
Lensa positif: {pos}
Lensa negatif: {neg}

Jurnal untuk lensa positif:
{jurnal_pos}

Jurnal untuk lensa negatif:
{jurnal_neg}

Isi field:
- riset_positif: 3-4 kalimat, apa kata jurnal [P1]/[P2] dan bagaimana temuannya mendukung atau
  melemahkan lensa positif. Sebut kodenya, misal "[P1] menemukan ...".
- riset_negatif: 3-4 kalimat, sama untuk jurnal [N1]/[N2] dan lensa negatif.
- kesimpulan: 3-4 kalimat berimbang: lensa mana yang lebih didukung bukti dan kenapa, apa yang masih
  belum pasti, dan apa yang perlu diamati ke depan.

Aturan:
- Hanya pakai isi abstrak di atas. Jangan mengarang temuan, angka, negara, atau jurnal lain.
- Bila jurnal membahas negara atau kasus lain, sebut itu ("Studi di Rwanda ...") dan jangan menulisnya seolah tentang berita ini.
- Bila jurnal tidak relevan dengan beritanya, tulis terus terang "Riset yang ditemukan kurang relevan".
- Kesimpulan tidak boleh lebih yakin daripada buktinya. Bila jurnal kurang relevan, katakan bukti belum cukup.
- Timbang kedua sisi setara. Jangan otomatis memilih lensa positif; pilih sisi yang jurnalnya lebih relevan dan temuannya lebih kuat."""


PROMPT_NILAI = """Berita: {judul}
Ringkasan: {ringkasan}
Lensa positif: {pos}
Lensa negatif: {neg}

Kandidat jurnal untuk lensa positif:
{daftar_pos}

Kandidat jurnal untuk lensa negatif:
{daftar_neg}

Beri nilai relevansi tiap jurnal (P untuk lensa positif, N untuk lensa negatif), angka bulat 1-5:
1 = topik lain sama sekali (hanya kebetulan sama kata, misal "data" di jurnal drone untuk berita data PHK)
2 = bidang berbeda, hubungannya jauh
3 = isu yang sama di negara atau konteks lain
4 = isu yang sama dan konteksnya mirip
5 = langsung membahas isu dan konteks berita ini
Bersikap ketat. Jawab JSON dengan kunci kode jurnal."""


def nilai_relevansi(isi, j_pos, j_neg, model):
    """Model menilai relevansi semua kandidat 1-5 dalam satu panggilan; buang yang < 3,
    sisakan 2 terbaik per sisi."""
    kode = [f"P{i}" for i in range(1, len(j_pos) + 1)] + [f"N{i}" for i in range(1, len(j_neg) + 1)]
    if not kode:
        return [], []
    skema = {"type": "object", "properties": {k: {"type": "integer"} for k in kode}, "required": kode}
    nilai = tanya(PROMPT_NILAI.format(**isi, daftar_pos=teks_jurnal(j_pos, "P"),
                                      daftar_neg=teks_jurnal(j_neg, "N")), skema, model, suhu=0.0)

    def saring(jurnal, awalan):
        for i, j in enumerate(jurnal, 1):
            j["relevansi"] = max(1, min(5, int(nilai.get(f"{awalan}{i}", 1))))
        return sorted((j for j in jurnal if j["relevansi"] >= 3), key=lambda j: -j["relevansi"])[:2]

    return saring(j_pos, "P"), saring(j_neg, "N")


class KuotaHabis(Exception):
    pass


def abstrak(inv):
    if not inv:
        return ""
    pos = sorted((p, k) for k, v in inv.items() for p in v)
    return " ".join(k for _, k in pos)


def openalex(saring):
    q = {
        "filter": saring + ",has_abstract:true,type:article,from_publication_date:2005-01-01",
        "per_page": "5",
        "select": "title,publication_year,doi,id,cited_by_count,primary_location,"
                  "authorships,abstract_inverted_index",
    }
    if OPENALEX_KEY:
        q["api_key"] = OPENALEX_KEY
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(q)
    try:
        return json.loads(ambil(url, coba=2)).get("results", [])
    except urllib.error.HTTPError as e:
        if e.code in (402, 403, 429):
            raise KuotaHabis(f"OpenAlex {e.code}")
        raise


def cari_jurnal(kueri, jumlah=2):
    """Cari jurnal di OpenAlex: kata kunci di judul/abstrak, urut relevansi.
    Utamakan yang sudah dikutip minimal 5 kali; bila kosong, longgarkan."""
    kueri = re.sub(r"[,;:]", " ", kueri).strip()
    kunci = "title_and_abstract.search:" + kueri
    hasil = openalex(kunci + ",cited_by_count:>4") or openalex(kunci)
    if not hasil and len(kueri.split()) > 3:
        hasil = openalex("title_and_abstract.search:" + " ".join(kueri.split()[:3]))
    umum = {"new", "the", "and", "for", "with", "effects", "effect", "impact", "role", "study"}
    kata_kunci = [w[:6] for w in re.findall(r"[a-z]+", kueri.lower()) if len(w) > 2 and w not in umum]
    perlu = max(1, -(-len(kata_kunci) * 3 // 4))  # minimal 75% kata kunci muncul

    def relevan(w):
        teks = ((w.get("title") or "") + " " + abstrak(w.get("abstract_inverted_index"))).lower()
        return sum(k in teks for k in kata_kunci) >= perlu

    hasil = [w for w in hasil if relevan(w)][:jumlah]
    jurnal = []
    for w in hasil:
        sumber = ((w.get("primary_location") or {}).get("source") or {}).get("display_name", "")
        penulis = [x["author"]["display_name"] for x in w.get("authorships", [])[:3]]
        jurnal.append({
            "judul": w.get("title") or "",
            "tahun": w.get("publication_year"),
            "penulis": penulis,
            "terbitan": sumber,
            "dikutip": w.get("cited_by_count") or 0,
            "link": w.get("doi") or w.get("id"),
            "abstrak": abstrak(w.get("abstract_inverted_index"))[:900],
        })
    return jurnal


def teks_jurnal(jurnal, awalan):
    if not jurnal:
        return "(tidak ada jurnal ditemukan)"
    return "\n".join(f"[{awalan}{i}] {j['judul']} ({j['tahun']}, {j['terbitan']}). Abstrak: {j['abstrak']}"
                     for i, j in enumerate(jurnal, 1))


BUKTI_KURANG = ("Belum ditemukan jurnal yang cukup relevan untuk menilai berita ini, "
                "jadi kedua lensa belum bisa dibandingkan dengan bukti ilmiah.")


def riset(artikel, model):
    an = artikel["analisis"]
    isi = dict(judul=artikel["judul"], ringkasan=an["ringkasan"],
               pos=an["lensa_positif"], neg=an["lensa_negatif"])
    simpanan = (an.get("nalar") or {}).get("kunci")
    if simpanan:
        kunci = {"kunci_positif": simpanan["positif"], "kunci_negatif": simpanan["negatif"]}
    else:
        kunci = tanya(PROMPT_KUNCI.format(**isi), SKEMA_KUNCI, model, suhu=0.2)
    j_pos, j_neg = nilai_relevansi(isi, cari_jurnal(kunci["kunci_positif"], 4),
                                   cari_jurnal(kunci["kunci_negatif"], 4), model)
    if not j_pos and not j_neg:
        kosong = "Tidak ditemukan jurnal yang relevan."
        return {"positif": {"kueri": kunci["kunci_positif"], "teks": kosong, "jurnal": []},
                "negatif": {"kueri": kunci["kunci_negatif"], "teks": kosong, "jurnal": []},
                "kesimpulan": BUKTI_KURANG}
    jawab = tanya(PROMPT_RISET.format(**isi, jurnal_pos=teks_jurnal(j_pos, "P"),
                                      jurnal_neg=teks_jurnal(j_neg, "N")), SKEMA_RISET, model)
    for j in j_pos + j_neg:
        j.pop("abstrak", None)
    if not j_pos:
        jawab["riset_positif"] = "Tidak ditemukan jurnal yang relevan."
    if not j_neg:
        jawab["riset_negatif"] = "Tidak ditemukan jurnal yang relevan."
    if not j_pos or not j_neg:
        jawab["kesimpulan"] = ("Bukti jurnal hanya ditemukan untuk satu sisi, jadi belum cukup untuk "
                               "menyimpulkan lensa mana yang lebih kuat. " + jawab["kesimpulan"])
    return {
        "positif": {"kueri": kunci["kunci_positif"], "teks": jawab["riset_positif"], "jurnal": j_pos},
        "negatif": {"kueri": kunci["kunci_negatif"], "teks": jawab["riset_negatif"], "jurnal": j_neg},
        "kesimpulan": jawab["kesimpulan"],
    }


def prioritas(a):
    """Berita viral, lalu yang diliput banyak media, lalu yang nadanya paling kuat diriset lebih dulu."""
    return (bool(a.get("viral")), len(a.get("terkait", [])), abs(a["analisis"]["skor"]))


# ---------- Benang merah antarberita ----------

BENANG = DATA / "benang.json"
JENIS = ["sebab-akibat langsung", "faktor ketiga"]
STATUS = ["tertulis di berita", "sangat mungkin", "dipaksakan", "tidak"]
LOLOS = STATUS[:2]

PROMPT_BENANG = """Kamu analis yang sangat skeptis soal korelasi dan sebab-akibat. Jawab dalam BAHASA INDONESIA,
format JSON.

Tugas: cari hubungan NYATA antara dua berita yang peristiwanya BERBEDA. Kebanyakan berita dalam satu hari
memang tidak berhubungan, jadi daftar kosong adalah jawaban yang benar bila tak ada yang kuat.

Hanya ada dua jenis hubungan:
- "faktor ketiga": satu penyebab konkret memicu KEDUA peristiwa. Contoh: serangan hiu dan penjualan es krim
  sama-sama naik karena musim panas.
- "sebab-akibat langsung": peristiwa di satu berita menyebabkan peristiwa di berita lain, dan langkahnya
  bisa dijelaskan.

JANGAN usulkan:
- dua liputan tentang peristiwa yang sama;
- berita yang hanya bertema mirip (sama-sama politik, perang, kejahatan, atau bencana);
- faktor yang terlalu umum, misalnya "situasi politik", "masalah ekonomi", "konflik", "hubungan internasional".

Daftar berita:
{daftar}

Isi "benang" dengan 0 sampai 4 usulan. Untuk tiap usulan:
- faktor: 2-6 kata, penyebab konkret yang disebut atau jelas tersirat di berita.
- jenis: salah satu dari {jenis}.
- artikel: tepat 2 nomor berita yang dipicu faktor itu. Untuk sebab-akibat langsung, nomor penyebab
  ditulis lebih dulu."""

PROMPT_PERIKSA = """Kamu pemeriksa fakta yang skeptis. Seseorang mengklaim dua berita ini berhubungan. Anggap klaim itu
salah sampai isi berita mendukungnya. Jawab dalam BAHASA INDONESIA, format JSON.

Berita A: {a}
Berita B: {b}

Klaim ({jenis}): {klaim}

Isi berurutan:
- peristiwa_sama: true bila A dan B meliput peristiwa yang sama.
- penyebab_a: penyebab peristiwa A menurut isi berita, atau "tidak disebut".
- penyebab_b: penyebab peristiwa B menurut isi berita, atau "tidak disebut".
- status_a: {tanya_a}
- status_b: {tanya_b}
  Pilihan status: "tertulis di berita", "sangat mungkin" (mekanismenya jelas dan lazim),
  "dipaksakan" (butuh lompatan logika), "tidak".
- penjelasan: 2-3 kalimat untuk pembaca awam tentang bagaimana keduanya terhubung. Sebut peristiwanya, jangan
  tulis "berita A" atau "berita B". Jangan menambah fakta di luar isi berita; bila dugaan, tulis "bisa jadi"."""


def periksa_benang(a, b, jenis, faktor, model):
    """Uji satu usulan hanya dengan dua beritanya. Kembalikan (hasil, alasan ditolak)."""
    if mirip(kata(a["judul"]), kata(b["judul"])) >= 0.5:
        return None, "peristiwa sama"
    if jenis == "faktor ketiga":
        klaim = f'keduanya dipicu oleh "{faktor}"'
        tanya_a = f'apakah "{faktor}" memicu peristiwa A?'
        tanya_b = f'apakah "{faktor}" memicu peristiwa B?'
    else:
        klaim = f'peristiwa A menyebabkan peristiwa B lewat "{faktor}"'
        tanya_a = f'apakah peristiwa A menimbulkan "{faktor}"?'
        tanya_b = f'apakah "{faktor}" dari peristiwa A itu menyebabkan peristiwa B?'
    status = {"type": "string", "enum": STATUS}
    sifat = {"peristiwa_sama": {"type": "boolean"}, "penyebab_a": TEKS, "penyebab_b": TEKS,
             "status_a": status, "status_b": status,
             "penjelasan": TEKS}
    isi_a, isi_b = (f"{x['judul']} - {x['analisis']['ringkasan']}" for x in (a, b))
    j = tanya(PROMPT_PERIKSA.format(a=isi_a, b=isi_b, jenis=jenis, klaim=klaim, tanya_a=tanya_a, tanya_b=tanya_b),
              {"type": "object", "properties": sifat, "required": list(sifat)}, model, suhu=0)
    if j["peristiwa_sama"]:
        return None, "peristiwa sama"
    # Model 7B terlalu murah hati soal sebab-akibat langsung, jadi akibatnya harus tertulis di berita.
    cukup_b = LOLOS if jenis == "faktor ketiga" else STATUS[:1]
    if j["status_a"] not in LOLOS or j["status_b"] not in cukup_b:
        return None, f"A {j['status_a']}, B {j['status_b']}"
    k = "Variabel pengganggu" if jenis == "faktor ketiga" else None
    return {
        "artikel": [{"judul": x["judul"], "link": x["link"]} for x in (a, b)],
        "jenis": jenis,
        "faktor": faktor,
        "penjelasan": j["penjelasan"],
        "yakin": "tinggi" if j["status_a"] == j["status_b"] == STATUS[0] else "sedang",
        "konsep": {"nama": k, **KONSEP[k]} if k in KONSEP else None,
    }, None


def gabung_benang(lama, baru):
    """Pertahankan temuan run sebelumnya di hari yang sama, asalkan sudah lolos pemeriksaan."""
    if lama.get("diperiksa"):
        kunci = {frozenset(r["link"] for r in x["artikel"]) for x in baru["benang"]}
        baru["benang"] += [x for x in lama["benang"] if frozenset(r["link"] for r in x["artikel"]) not in kunci]
    return baru


def benang_merah(daftar, model):
    """Usulkan hubungan antarberita, lalu simpan hanya yang lolos pemeriksaan (bisa kosong)."""
    ada = [a for a in daftar if "analisis" in a][:30]
    if len(ada) < 4:
        return None
    teks = "\n".join(f"[{i}] ({a['analisis']['topik']}) {a['judul']} - {a['analisis']['ringkasan']}"
                     for i, a in enumerate(ada, 1))
    skema = {"type": "object", "properties": {"benang": {
        "type": "array", "minItems": 0, "maxItems": 4,
        "items": {"type": "object", "properties": {
            "faktor": TEKS,
            "jenis": {"type": "string", "enum": JENIS},
            "artikel": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        }, "required": ["artikel", "jenis", "faktor"]}}},
        "required": ["benang"]}
    j = tanya(PROMPT_BENANG.format(daftar=teks, jenis=", ".join(JENIS)), skema, model, suhu=0.4)
    hasil, dilihat = [], set()
    for u in j.get("benang", []):
        nomor = u["artikel"]
        pasangan = frozenset(nomor)
        if len(pasangan) < 2 or pasangan in dilihat or not all(1 <= n <= len(ada) for n in nomor):
            continue
        dilihat.add(pasangan)
        a, b = (ada[n - 1] for n in nomor)
        lolos, alasan = periksa_benang(a, b, u["jenis"], u["faktor"], model)
        print(f"  {'LOLOS' if lolos else 'DITOLAK (' + alasan + ')'}: {u['jenis']} / {u['faktor']}: "
              f"{a['judul'][:60]} <> {b['judul'][:60]}")
        if lolos:
            hasil.append(lolos)
    return {"dibuat": datetime.now().strftime("%Y-%m-%d %H:%M"), "jumlah": len(ada), "benang": hasil,
            "diperiksa": True}


META = ("judul", "link", "isi", "waktu", "sumber", "wilayah", "viral", "terkait")


def berita_hari_ini(artikel, cache, jam=24):
    """Gabungkan berita yang baru diambil dengan berita yang dianalisis run sebelumnya
    dalam `jam` terakhir, supaya dashboard tidak kosong saat RSS sudah berganti isi."""
    batas = datetime.now(timezone.utc).timestamp() - jam * 3600
    ada = {a["link"] for a in artikel}
    daftar = list(artikel)
    for link, an in cache.items():
        meta = an.get("_meta")
        waktu = an.get("_dianalisis")
        if link in ada or not meta or not waktu or datetime.fromisoformat(waktu).timestamp() < batas:
            continue
        a = dict(meta)
        a["analisis"] = {k: v for k, v in an.items() if k != "_meta"}
        daftar.append(a)
    daftar.sort(key=lambda a: a.get("waktu") or "", reverse=True)
    return daftar


def muat(path, bawaan):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return bawaan


def simpan(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def pangkas_cache(cache, dipakai, hari=14):
    """Buang analisis lebih tua dari `hari` yang tidak tampil lagi, agar cache tidak membengkak."""
    sekarang = datetime.now(timezone.utc)
    batas = sekarang.timestamp() - hari * 86400
    for link in list(cache):
        waktu = cache[link].setdefault("_dianalisis", sekarang.isoformat())
        if link not in dipakai and datetime.fromisoformat(waktu).timestamp() < batas:
            del cache[link]
    simpan(CACHE, cache)


def rata(nilai):
    return round(sum(nilai) / len(nilai), 3) if nilai else None


def catat_riwayat(artikel):
    """Simpan rata-rata suasana hari ini per topik dan per wilayah."""
    riwayat = muat(RIWAYAT, {})
    hari = datetime.now().strftime("%Y-%m-%d")
    ada = [a for a in artikel if "analisis" in a]
    per_topik, per_wilayah = {}, {}
    for a in ada:
        per_topik.setdefault(a["analisis"]["topik"], []).append(a["analisis"]["skor"])
        per_wilayah.setdefault(a["wilayah"], []).append(a["analisis"]["skor"])
    riwayat[hari] = {
        "semua": rata([a["analisis"]["skor"] for a in ada]),
        "jumlah": len(ada),
        "topik": {k: rata(v) for k, v in per_topik.items()},
        "wilayah": {k: rata(v) for k, v in per_wilayah.items()},
    }
    simpan(RIWAYAT, riwayat)
    return riwayat


def buat_dashboard(artikel, riwayat, model, benang=None):
    data = {
        "benang": benang,
        "dibuat": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "model": model,
        "artikel": artikel,
        "riwayat": riwayat,
    }
    js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    halaman = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", js)
    DASHBOARD.write_text(halaman, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Bot berita dua sudut pandang")
    ap.add_argument("--per-sumber", type=int, default=2, help="artikel terbaru per sumber (default 2)")
    ap.add_argument("--model", default=MODEL_DEFAULT, help=f"model Ollama (default {MODEL_DEFAULT})")
    ap.add_argument("--tanpa-ai", action="store_true", help="lewati analisis, hanya ambil berita")
    ap.add_argument("--riset", type=int, default=5,
                    help="jumlah berita teratas yang punya riset jurnal (default 5, 0 = mati)")
    ap.add_argument("--batas-menit", type=int, default=0,
                    help="berhenti menambah pendalaman/riset setelah N menit, lalu tetap buat dashboard")
    ap.add_argument("--model-riset", default=os.environ.get("BERITA_MODEL_RISET"),
                    help="model Ollama khusus langkah riset (default sama dengan --model)")
    ap.add_argument("--cpu", action="store_true", help="paksa jalan di CPU (bila GPU crash)")
    ap.add_argument("--buka", action="store_true", help="buka dashboard di browser setelah selesai")
    args = ap.parse_args()

    global PAKAI_CPU
    PAKAI_CPU = PAKAI_CPU or args.cpu
    akhir = time.time() + args.batas_menit * 60 if args.batas_menit else None

    def habis_waktu():
        return akhir is not None and time.time() > akhir

    riset_mati = args.riset <= 0
    DATA.mkdir(exist_ok=True)
    feeds = json.loads((DIR / "feeds.json").read_text(encoding="utf-8"))

    artikel = []
    for f in feeds:
        try:
            dapat = baca_feed(f, args.per_sumber)
            artikel += dapat
            print(f"  {f['nama']:<15} {len(dapat)} artikel")
        except Exception as e:
            print(f"  {f['nama']:<15} GAGAL: {type(e).__name__}: {e}")
    artikel = kelompokkan(artikel)
    print(f"Total {len(artikel)} artikel unik.")

    cache = muat(CACHE, {})
    if not args.tanpa_ai:
        cek_ollama(args.model)
        if args.riset > 0 and args.model_riset:
            cek_ollama(args.model_riset)
        baru = [a for a in artikel if "nalar" not in cache.get(a["link"], {})
                or "argumen_positif" not in cache[a["link"]]]
        # berita viral dan yang diliput banyak media dianalisis lebih dulu
        baru.sort(key=lambda a: (bool(a.get("viral")), len(a.get("terkait", []))), reverse=True)
        print(f"Analisis {len(baru)} artikel baru dengan {args.model} "
              f"({len(artikel) - len(baru)} dari cache)...")
        for i, a in enumerate(baru, 1):
            if habis_waktu():
                print("  Batas waktu tercapai saat analisis.")
                break
            mulai = time.time()
            try:
                cache[a["link"]] = analisis(a, args.model)
                simpan(CACHE, cache)
                print(f"  [{i}/{len(baru)}] {time.time() - mulai:4.0f}s  {a['judul'][:70]}")
            except Exception as e:
                print(f"  [{i}/{len(baru)}] GAGAL {type(e).__name__}: {a['judul'][:60]}")
    for a in artikel:
        if a["link"] in cache:
            cache[a["link"]]["_meta"] = {k: a[k] for k in META if k in a}
            a["analisis"] = {k: v for k, v in cache[a["link"]].items() if k != "_meta"}
    simpan(CACHE, cache)
    artikel = berita_hari_ini(artikel, cache)
    print(f"Berita 24 jam terakhir di dashboard: {len(artikel)}")

    if not args.tanpa_ai and not riset_mati:
        calon = sorted((a for a in artikel if "analisis" in a and "riset" not in a["analisis"]),
                       key=prioritas, reverse=True)
        sudah = sum("riset" in a.get("analisis", {}) for a in artikel)
        calon = calon[:max(0, args.riset - sudah)]
        print(f"Riset jurnal untuk {len(calon)} berita teratas...")
        for i, a in enumerate(calon, 1):
            if habis_waktu():
                print("  Batas waktu tercapai; riset dilanjutkan di run berikutnya.")
                break
            mulai = time.time()
            try:
                a["analisis"]["riset"] = riset(a, args.model_riset or args.model)
                cache[a["link"]].update(a["analisis"])
                simpan(CACHE, cache)
                print(f"  [{i}/{len(calon)}] {time.time() - mulai:4.0f}s  {a['judul'][:70]}")
            except KuotaHabis as e:
                print(f"  Riset dihentikan: {e} (jatah gratis habis; isi OPENALEX_KEY).")
                break
            except Exception as e:
                print(f"  [{i}/{len(calon)}] GAGAL {type(e).__name__}: {a['judul'][:60]}")

    benang = muat(BENANG, {})
    hari = datetime.now().strftime("%Y-%m-%d")
    jumlah = sum("analisis" in a for a in artikel)
    if (not args.tanpa_ai and jumlah >= 4 and not habis_waktu()
            and abs(jumlah - benang.get(hari, {}).get("jumlah", 0)) >= 3):
        print("Mencari benang merah antarberita...")
        mulai = time.time()
        try:
            urut = sorted((a for a in artikel if "analisis" in a), key=prioritas, reverse=True)
            b = benang_merah(urut, args.model)
            if b:
                benang[hari] = gabung_benang(benang.get(hari, {}), b)
                simpan(BENANG, dict(sorted(benang.items())[-14:]))
                print(f"  {len(b['benang'])} benang merah, {time.time() - mulai:.0f}s")
        except Exception as e:
            print(f"  Benang merah GAGAL {type(e).__name__}: {e}")

    pangkas_cache(cache, {a["link"] for a in artikel})
    simpan(HASIL, artikel)
    riwayat = catat_riwayat(artikel) if not args.tanpa_ai else muat(RIWAYAT, {})
    buat_dashboard(artikel, riwayat, args.model, muat(BENANG, {}).get(hari))
    print(f"Dashboard: {DASHBOARD}")
    if args.buka:
        os.startfile(DASHBOARD)


if __name__ == "__main__":
    main()
