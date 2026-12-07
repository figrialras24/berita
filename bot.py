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
SKEMA = {
    "type": "object",
    "properties": {
        "ringkasan": {"type": "string"},
        "topik": {"type": "string", "enum": TOPIK},
        "lensa_positif": {"type": "string"},
        "argumen_positif": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3},
        "lensa_negatif": {"type": "string"},
        "argumen_negatif": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3},
        "emosi": {"type": "string"},
        "nada": {"type": "string", "enum": list(NADA)},
    },
    "required": ["ringkasan", "topik", "lensa_positif", "argumen_positif", "lensa_negatif",
                 "argumen_negatif", "emosi", "nada"],
}

PROMPT = """Kamu analis media. Baca berita berikut lalu jawab dalam BAHASA INDONESIA, format JSON.

Judul: {judul}
Isi singkat: {isi}
Sumber: {sumber}

Aturan membaca:
- Pakai hanya fakta yang tertulis di judul dan isi. Jangan menambah jabatan, angka, atau peran orang yang tidak disebut.
- Judul berawalan "Cek fakta", "Hoaks", atau "[HOAKS]" berarti klaim di dalamnya TIDAK benar; ringkas sebagai bantahan hoaks.

Isi field:
- ringkasan: 2-3 kalimat netral: apa yang terjadi, siapa yang terlibat, kenapa penting.
- topik: salah satu dari {topik}
- lensa_positif: 4-5 kalimat, cara orang yang optimis atau pendukung memandang berita ini: peluang,
  sisi baik, siapa yang diuntungkan, dan dampak baik jangka panjangnya.
- argumen_positif: tepat 3 alasan pendukung lensa positif, masing-masing 1 kalimat yang konkret
  (mekanisme sebab-akibat, bukan slogan).
- lensa_negatif: 4-5 kalimat, cara orang yang pesimis atau kritis memandang berita ini: risiko,
  kekhawatiran, siapa yang dirugikan, dan dampak buruk jangka panjangnya.
- argumen_negatif: tepat 3 alasan pendukung lensa negatif, masing-masing 1 kalimat yang konkret.
- emosi: satu kata emosi dominan yang dipicu pada pembaca (harapan, cemas, marah, sedih, lega, bangga, takut, bingung, senang, prihatin).
- nada: nada keseluruhan berita menurut kebanyakan pembaca. Contoh: korban tewas atau perang = "sangat negatif"; kasus korupsi = "negatif"; rapat atau pengumuman rutin = "netral"; kerja sama bisnis = "agak positif"; penemuan medis atau prestasi = "positif"; perdamaian tercapai = "sangat positif".

Kedua lensa wajib diisi walau beritanya jelas baik atau jelas buruk. Dilarang menulis
"tidak ada dampak negatif" atau "tidak ada sisi positif": selalu cari sudut pandang orang yang
berpikir sebaliknya (misal untuk kerja sama sponsor: uang mengalir ke luar negeri, konsumen membayar
biaya iklan). Panjang lensa wajib 4-5 kalimat."""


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
            "options": {"temperature": suhu}}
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


def analisis(artikel, model):
    jawab = tanya(PROMPT.format(judul=artikel["judul"], isi=artikel["isi"] or "-",
                                sumber=artikel["sumber"], topik=", ".join(TOPIK)), SKEMA, model)
    jawab["skor"] = NADA.get(jawab.get("nada"), 0.0)
    if jawab.get("topik") not in TOPIK:
        jawab["topik"] = "lainnya"
    jawab["_dianalisis"] = datetime.now(timezone.utc).isoformat()
    return jawab


# ---------- Skenario ekstrem ----------

PELUANG = ["sangat kecil", "kecil", "sedang", "besar"]

KONSEP = json.loads((DIR / "konsep.json").read_text(encoding="utf-8"))
TAK_ADA = "tidak ada yang cocok"
NAMA_KONSEP = list(KONSEP) + [TAK_ADA]


def daftar_konsep():
    return "\n".join(f"- {k} ({v['kategori']}): {v['arti']}" for k, v in KONSEP.items())


SKEMA_DALAM = {
    "type": "object",
    "properties": {
        "efek_tak_terduga": {"type": "string"},
        "konsep_efek": {"type": "string", "enum": NAMA_KONSEP},
        "konsep_positif": {"type": "string", "enum": NAMA_KONSEP},
        "alasan_positif": {"type": "string"},
        "konsep_negatif": {"type": "string", "enum": NAMA_KONSEP},
        "alasan_negatif": {"type": "string"},
        "ekstrem_positif": {"type": "string"},
        "peluang_positif": {"type": "string", "enum": PELUANG},
        "ekstrem_negatif": {"type": "string"},
        "peluang_negatif": {"type": "string", "enum": PELUANG},
        "kunci_positif": {"type": "string"},
        "kunci_negatif": {"type": "string"},
    },
    "required": ["efek_tak_terduga", "konsep_efek", "konsep_positif", "alasan_positif",
                 "konsep_negatif", "alasan_negatif", "ekstrem_positif", "peluang_positif",
                 "ekstrem_negatif", "peluang_negatif", "kunci_positif", "kunci_negatif"],
}

PROMPT_DALAM = """Kamu pemikir kritis yang tajam. Jawab dalam BAHASA INDONESIA, format JSON.

Berita: {judul}
Ringkasan: {ringkasan}
Lensa positif: {pos}
Lensa negatif: {neg}

Daftar konsep akademis yang boleh dipakai:
{konsep}

Isi field:
- efek_tak_terduga: 3-4 kalimat. Jelaskan rantai sebab-akibatnya langkah demi langkah. Akibat lanjutan yang tidak disengaja dan tidak terlihat sekilas,
  terutama bila kebijakan malah berbalik melawan tujuannya. Contoh: penutupan lokalisasi bisa membuat
  prostitusi menyebar diam-diam ke kos dan aplikasi, sehingga makin sulit diawasi dan diperiksa kesehatannya.
- konsep_efek: konsep dari daftar yang paling menjelaskan efek itu (contoh tadi: "Balloon effect").
- konsep_positif: konsep dari daftar yang paling menggambarkan cara berpikir pendukung lensa positif,
  bisa teori yang mendukungnya atau bias/sesat pikir yang mungkin menjebaknya.
- alasan_positif: 2 kalimat kenapa konsep itu cocok untuk lensa positif berita ini.
- konsep_negatif: sama, untuk cara berpikir pengkritik lensa negatif.
- alasan_negatif: 2 kalimat kenapa konsep itu cocok untuk lensa negatif berita ini.
- ekstrem_positif: 2-3 kalimat, skenario terbaik PALING JAUH, jauh lebih dramatis dari lensa positif.
  Contoh untuk berita pembentukan badan baru: "Badan ini sukses besar dan menjadikan Indonesia
  pemain kelas dunia yang menyaingi negara maju."
- peluang_positif: seberapa mungkin (sangat kecil, kecil, sedang, besar).
- ekstrem_negatif: 2-3 kalimat, kecurigaan paling sinis atau skenario terburuk (akal-akalan,
  kepentingan tersembunyi, kegagalan total, krisis berantai). Contoh untuk berita yang sama:
  "Badan ini hanya akal-akalan untuk bagi-bagi jabatan dan memperlebar bisnis kelompok tertentu."
- peluang_negatif: seberapa mungkin (sangat kecil, kecil, sedang, besar).
- kunci_positif: kueri pencarian jurnal ilmiah BAHASA INGGRIS 2-4 kata, tanpa koma, tanpa nama orang,
  tentang isu di balik lensa positif (contoh: "fuel subsidy removal poverty", "US Israel relations").
- kunci_negatif: sama, untuk lensa negatif.

Aturan: pilih konsep hanya dari daftar; bila tidak ada yang pas, pilih "{tak_ada}".
Contoh di atas hanya ilustrasi: jangan memilih konsep atau menyalin kalimat contoh kecuali memang
paling cocok untuk berita ini. Pilih konsep berdasarkan artinya, bukan karena terkenal.
Skenario ekstrem ditulis sebagai kemungkinan ("bisa jadi", "dikhawatirkan"), bukan fakta.
Jangan menuduh orang yang disebut namanya; sebut institusi atau "pihak tertentu".
Peluang harus jujur: skenario yang sangat jauh diberi "sangat kecil"."""


def pendalaman(artikel, model):
    """Efek tak terduga, konsep akademis per lensa, dan skenario paling ekstrem."""
    an = artikel["analisis"]
    j = tanya(PROMPT_DALAM.format(judul=artikel["judul"], ringkasan=an["ringkasan"],
                                  pos=an["lensa_positif"], neg=an["lensa_negatif"],
                                  konsep=daftar_konsep(), tak_ada=TAK_ADA),
              SKEMA_DALAM, model, suhu=0.6)

    def konsep(nama, alasan=""):
        if nama not in KONSEP:
            return None
        return {"nama": nama, **KONSEP[nama], "alasan": alasan}

    ekstrem = {k: j[k] for k in ("ekstrem_positif", "peluang_positif", "ekstrem_negatif", "peluang_negatif")}
    for k in ("peluang_positif", "peluang_negatif"):
        if ekstrem[k] not in PELUANG:
            ekstrem[k] = "kecil"
    nalar = {
        "efek": j["efek_tak_terduga"],
        "konsep_efek": konsep(j["konsep_efek"]),
        "positif": konsep(j["konsep_positif"], j["alasan_positif"]),
        "negatif": konsep(j["konsep_negatif"], j["alasan_negatif"]),
        "kunci": {"positif": j["kunci_positif"], "negatif": j["kunci_negatif"]},
    }
    return ekstrem, nalar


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


def buat_dashboard(artikel, riwayat, model):
    data = {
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
    ap.add_argument("--per-sumber", type=int, default=3, help="artikel terbaru per sumber (default 3)")
    ap.add_argument("--model", default=MODEL_DEFAULT, help=f"model Ollama (default {MODEL_DEFAULT})")
    ap.add_argument("--tanpa-ai", action="store_true", help="lewati analisis, hanya ambil berita")
    ap.add_argument("--riset", type=int, default=1000,
                    help="maksimal berita yang dicarikan jurnal per run (default semua, 0 = mati)")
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
        baru = [a for a in artikel if "argumen_positif" not in cache.get(a["link"], {})]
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
            a["analisis"] = cache[a["link"]]

    if not args.tanpa_ai:
        # Berita penting diproses tuntas dulu (pendalaman lalu riset), sampai batas waktu.
        model_dalam = args.model_riset or args.model
        urut = sorted((a for a in artikel if "analisis" in a), key=prioritas, reverse=True)
        sisa_riset = args.riset
        print(f"Pendalaman dan riset untuk {len(urut)} berita (urut prioritas)...")
        for i, a in enumerate(urut, 1):
            if habis_waktu():
                print("  Batas waktu tercapai; sisa berita diproses di run berikutnya.")
                break
            an, mulai, langkah = a["analisis"], time.time(), []
            try:
                if "nalar" not in an:
                    an["ekstrem"], an["nalar"] = pendalaman(a, model_dalam)
                    langkah.append("dalam")
                if "riset" not in an and sisa_riset > 0 and not riset_mati:
                    an["riset"] = riset(a, model_dalam)
                    sisa_riset -= 1
                    langkah.append("riset")
            except KuotaHabis as e:
                print(f"  Riset dihentikan: {e} (jatah gratis habis; isi OPENALEX_KEY).")
                riset_mati = True
            except Exception as e:
                print(f"  [{i}/{len(urut)}] GAGAL {type(e).__name__}: {a['judul'][:60]}")
            if langkah:
                cache[a["link"]] = an
                simpan(CACHE, cache)
                print(f"  [{i}/{len(urut)}] {time.time() - mulai:4.0f}s {'+'.join(langkah):<11} {a['judul'][:60]}")

    pangkas_cache(cache, {a["link"] for a in artikel})
    simpan(HASIL, artikel)
    riwayat = catat_riwayat(artikel) if not args.tanpa_ai else muat(RIWAYAT, {})
    buat_dashboard(artikel, riwayat, args.model)
    print(f"Dashboard: {DASHBOARD}")
    if args.buka:
        os.startfile(DASHBOARD)


if __name__ == "__main__":
    main()
