"""Proyek SO - satu file, kompatibel Windows dan Linux.

Jalankan:
    python -m pip install pandas matplotlib aiohttp psutil
    python proyek_so.py

Catatan Windows:
- Process worker memakai metode "spawn", jadi seluruh fungsi tugas berada di level
  modul dan kode utama berada di dalam main() dengan guard __main__.
- ProcessPoolExecutor di Windows dibatasi maksimal 61 worker.
- Penghitung context switch memakai psutil bila modul resource tidak tersedia.
"""
import asyncio
import hashlib
import importlib
import importlib.util
import inspect
import json
import multiprocessing as mp
import os
import platform
import random
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
from functools import partial
from pathlib import Path


class _Lazy:
    """Impor modul saat pertama dipakai. Process worker hasil "spawn" mengimpor ulang file ini;
    tanpa lazy-import, tiap worker ikut memuat pandas/matplotlib/aiohttp (lambat dan boros RAM),
    sehingga pengukuran V3/V4b malah mengukur biaya impor, bukan kerja tugasnya."""

    def __init__(self, nama):
        self._nama = nama
        self._mod = None

    def __getattr__(self, atribut):
        if self._mod is None:
            self._mod = importlib.import_module(self._nama)
        return getattr(self._mod, atribut)


aiohttp = _Lazy("aiohttp")
pd = _Lazy("pandas")
plt = _Lazy("matplotlib.pyplot")
psutil = _Lazy("psutil")
PAKET_WAJIB = {"pandas": "pandas", "matplotlib": "matplotlib", "aiohttp": "aiohttp", "psutil": "psutil"}


def cek_dependensi():
    hilang = [pkg for mod, pkg in PAKET_WAJIB.items() if importlib.util.find_spec(mod) is None]
    if hilang:
        raise SystemExit("Paket belum terpasang: " + ", ".join(hilang) +
                         "\nJalankan: python -m pip install " + " ".join(hilang))


try:
    import resource  # hanya ada di Linux/macOS
except ImportError:
    resource = None  # Windows: context switch diambil lewat psutil

# Agar karakter non-ASCII tidak membuat error di konsol Windows.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

BASE_DIR = Path(__file__).resolve().parent
TAMPILKAN_GRAFIK = True  # False bila hanya ingin menyimpan PNG tanpa membuka jendela

# ===========================================================================
# 1. Platform, identitas, dan konfigurasi
# ===========================================================================
IS_WINDOWS = sys.platform.startswith("win")
assert sys.platform.startswith(("win", "linux")), "Skrip ini mendukung Windows dan Linux."

MAX_WORKER = 61 if IS_WINDOWS else 128                             # batas ProcessPoolExecutor di Windows
METODE_TERSEDIA = ("spawn",) if IS_WINDOWS else ("spawn", "fork")  # Windows tidak punya fork

NOMOR_KELOMPOK = 9
ANGGOTA = [
    ("Satya Hanindito", "26031554065"),
    ("Lintang Kirana", "26031554099"),
    ("Naura Kamilatun Nisa'", "26031554141"),
]
assert isinstance(NOMOR_KELOMPOK, int) and ANGGOTA, "Isi NOMOR_KELOMPOK dan ANGGOTA."

SPEK = {}  # diisi oleh isi_spek() di main()


def isi_spek():
    SPEK.update({
        "python": platform.python_version(),
        "os": platform.platform(),
        "cpu_logis": os.cpu_count(),
        "cpu_fisik": psutil.cpu_count(logical=False),
        "ram_gb": round(psutil.virtual_memory().total / 1e9, 1),
        "gil_aktif": getattr(sys, "_is_gil_enabled", lambda: True)(),
    })


KONFIG = {
    "seed": 9099,               # NOMOR_KELOMPOK * 1000 + angka pilihan 0-999
    # W1: unduh file dari server lokal
    "n_file": 200,              # 200 - 1000
    "delay_ms": (20, 21),       # (min, maks), 20 - 300
    "ukuran_kb": (10, 11),      # (min, maks), 10 - 200
    # W2: olah gambar
    "n_gambar": 200,            # 200 - 1000
    "sisi_gambar": 64,          # 64 - 192
    "ambang": 1,                # 0 - 255
    # Eksperimen
    "worker": [1, 2, 4, 8, 16, 32, 60],  # 64 diganti 60 (batas Windows 61)
    "ulangan": 5,
    "metode_start": "spawn",    # di Windows hanya "spawn"
    "mode_uji_cepat": True,     # ubah ke False untuk eksperimen akhir minggu 3
}


def validasi_konfig(k):
    salah = []

    def cek(syarat, pesan):
        if not syarat:
            salah.append(pesan)

    cepat = bool(k.get("mode_uji_cepat", False))
    bawah_n = 10 if cepat else 200
    bawah_sisi = 16 if cepat else 64
    cek(isinstance(k["seed"], int) and k["seed"] // 1000 == NOMOR_KELOMPOK,
        "seed harus NOMOR_KELOMPOK * 1000 + (0-999)")
    for kunci in ("n_file", "n_gambar"):
        cek(isinstance(k[kunci], int) and bawah_n <= k[kunci] <= 1000, f"{kunci} harus {bawah_n}-1000")
    d = k["delay_ms"]
    cek(all(isinstance(x, (int, float)) for x in d) and 20 <= d[0] < d[1] <= 300,
        "delay_ms harus (min, maks) dengan 20 <= min < maks <= 300")
    u = k["ukuran_kb"]
    cek(all(isinstance(x, int) for x in u) and 10 <= u[0] <= u[1] <= 200,
        "ukuran_kb harus (min, maks) dengan 10 <= min <= maks <= 200")
    cek(isinstance(k["sisi_gambar"], int) and bawah_sisi <= k["sisi_gambar"] <= 192,
        f"sisi_gambar harus {bawah_sisi}-192")
    cek(isinstance(k["ambang"], int) and 0 <= k["ambang"] <= 255, "ambang harus 0-255")
    w = k["worker"]
    cek(all(isinstance(x, int) and 1 <= x <= MAX_WORKER for x in w) and {1, 2, 4, 8, 16} <= set(w),
        f"worker wajib memuat 1, 2, 4, 8, 16 dan setiap nilai 1-{MAX_WORKER}")
    cek(isinstance(k["ulangan"], int) and k["ulangan"] >= (1 if cepat else 5), "ulangan minimal 5")
    cek(k["metode_start"] in METODE_TERSEDIA,
        f"metode_start harus salah satu dari {METODE_TERSEDIA} di platform ini")
    if salah:
        raise ValueError("Konfigurasi belum valid:\n- " + "\n- ".join(salah))


def hitung_konfig_id():
    return hashlib.sha256(json.dumps(KONFIG, sort_keys=True).encode()).hexdigest()[:8]


# ===========================================================================
# 2. Hipotesis
# ===========================================================================
HIPOTESIS = {
    ("W1", "V2"):  {"prediksi": "lebih cepat", "speedup_4_worker": 5, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
    ("W1", "V3"):  {"prediksi": "sama", "speedup_4_worker": 3, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
    ("W1", "V4"):  {"prediksi": "lebih lambat", "speedup_4_worker": 3.5, "alasan": "Gak  gak mau tau dan gak perlu tau"},
    ("W2", "V2"):  {"prediksi": "lebih cepat", "speedup_4_worker": 1.5, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
    ("W2", "V3"):  {"prediksi": "sama", "speedup_4_worker": 2, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
    ("W2", "V4a"): {"prediksi": "lebih lambat", "speedup_4_worker": 2.9, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
    ("W2", "V4b"): {"prediksi": "lebih cepat", "speedup_4_worker": 3, "alasan": "Gak tau gak mau tau dan gak perlu tau"},
}
PILIHAN_PREDIKSI = {"lebih cepat", "sama", "lebih lambat"}


def kunci_hipotesis(h):
    salah = []
    for (wl, v), isi in h.items():
        if isi["prediksi"] not in PILIHAN_PREDIKSI:
            salah.append(f"{wl}-{v}: prediksi harus salah satu dari {sorted(PILIHAN_PREDIKSI)}")
        if not isinstance(isi["speedup_4_worker"], (int, float)) or isi["speedup_4_worker"] <= 0:
            salah.append(f"{wl}-{v}: speedup_4_worker harus angka > 0")
        if len(str(isi["alasan"]).strip()) < 20:
            salah.append(f"{wl}-{v}: alasan terlalu pendek")
    if salah:
        raise ValueError("Hipotesis belum lengkap:\n- " + "\n- ".join(salah))

    data = {f"{wl}-{v}": isi for (wl, v), isi in h.items()}
    sidik = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    berkas = Path("hipotesis.json")
    if berkas.exists():
        lama = json.loads(berkas.read_text(encoding="utf-8"))
        if lama["sidik"] != sidik:
            print(f"PERINGATAN: hipotesis berbeda dari versi yang dikunci pada {lama['waktu']}. "
                  "Versi terkunci tetap dipakai untuk analisis.")
        else:
            print(f"Hipotesis sama dengan versi terkunci ({lama['waktu']}). Sidik: {sidik}")
        return lama
    rekam = {"waktu": datetime.now().isoformat(timespec="seconds"), "sidik": sidik, "hipotesis": data}
    berkas.write_text(json.dumps(rekam, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Hipotesis dikunci pada {rekam['waktu']}. Sidik: {sidik}")
    return rekam


# ===========================================================================
# 3. Tugas W1 dan W2 (level modul agar bisa di-import process worker)
# ===========================================================================
def unduh(i, port):
    """W1: unduh file ke-i dari server lokal, kembalikan hash SHA-256 isinya."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/file/{i}", timeout=60) as resp:
        data = resp.read()
    return hashlib.sha256(data).hexdigest()


def buat_gambar(i, seed, sisi):
    """Gambar RGB sintetis deterministik: list baris berisi tuple (r, g, b)."""
    rng = random.Random(seed * 100_003 + i)
    cx, cy = rng.randrange(sisi), rng.randrange(sisi)
    skala = 255 / sisi
    gambar = []
    for y in range(sisi):
        baris = []
        for x in range(sisi):
            v = max(0, 255 - int((abs(x - cx) + abs(y - cy)) * skala))
            baris.append(((v + rng.randrange(48)) % 256,
                          (v // 2 + rng.randrange(48)) % 256,
                          (255 - v + rng.randrange(48)) % 256))
        gambar.append(baris)
    return gambar


def grayscale(gambar):
    """Luminance 0.299 R + 0.587 G + 0.114 B dengan aritmetika integer (hash stabil)."""
    return [[(299 * r + 587 * g + 114 * b + 500) // 1000 for (r, g, b) in baris] for baris in gambar]


def operasi_tambahan(gray):
    """Blur 3x3 (box filter) dengan penanganan tepi replikasi (clamp)."""
    tinggi = len(gray)
    lebar = len(gray[0]) if tinggi else 0
    hasil = []
    for y in range(tinggi):
        baris = []
        for x in range(lebar):
            total = 0
            for dy in (-1, 0, 1):
                yy = min(max(y + dy, 0), tinggi - 1)
                for dx in (-1, 0, 1):
                    xx = min(max(x + dx, 0), lebar - 1)
                    total += gray[yy][xx]
            baris.append((total + 4) // 9)
        hasil.append(baris)
    return hasil


def threshold(gray, ambang):
    """Piksel >= ambang menjadi 255, selain itu 0."""
    return [[255 if v >= ambang else 0 for v in baris] for baris in gray]


def olah_gambar(i, seed, sisi, ambang):
    """W2: pipeline lengkap, mengembalikan hash hasil agar antarvarian bisa dibandingkan."""
    g = grayscale(buat_gambar(i, seed, sisi))
    g = operasi_tambahan(g)
    biner = threshold(g, ambang)
    return hashlib.sha256(bytes(v for baris in biner for v in baris)).hexdigest()


def _cek_matriks(nama, mat, sisi):
    assert isinstance(mat, list) and len(mat) == sisi and all(isinstance(b, list) and len(b) == sisi for b in mat), \
        f"{nama} harus mengembalikan list {sisi} baris x {sisi} kolom"
    assert all(isinstance(v, int) and 0 <= v <= 255 for b in mat for v in b), \
        f"{nama} harus berisi bilangan bulat 0-255"


def uji_modul_tugas(sisi=24):
    """Uji fungsi tugas, lalu kembalikan waktu rata-rata olah satu gambar (detik)."""
    k = KONFIG
    g = grayscale(buat_gambar(0, k["seed"], sisi))
    _cek_matriks("grayscale", g, sisi)
    o = operasi_tambahan(g)
    _cek_matriks("operasi_tambahan", o, sisi)
    t = threshold(o, k["ambang"])
    _cek_matriks("threshold", t, sisi)
    assert {v for b in t for v in b} <= {0, 255}, "threshold harus hanya berisi 0 dan 255"
    a = olah_gambar(5, k["seed"], sisi, k["ambang"])
    assert a == olah_gambar(5, k["seed"], sisi, k["ambang"]), "olah_gambar harus deterministik"

    t0 = time.perf_counter()
    for i in range(3):
        olah_gambar(i, k["seed"], k["sisi_gambar"], k["ambang"])
    waktu = (time.perf_counter() - t0) / 3
    print(f"Modul tugas lolos uji. Waktu olah satu gambar {k['sisi_gambar']}x{k['sisi_gambar']}: "
          f"{waktu * 1000:.1f} ms")
    return waktu


# ===========================================================================
# 4. Server lokal
# ===========================================================================
SERVER_SRC = r"""
import json, random, sys, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

K = json.loads(sys.argv[1])

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        bagian = self.path.strip("/").split("/")
        if len(bagian) != 2 or bagian[0] != "file" or not bagian[1].isdigit():
            self.send_error(404)
            return
        i = int(bagian[1])
        rng = random.Random(K["seed"] * 7919 + i)
        jeda = rng.uniform(K["delay_ms"][0], K["delay_ms"][1]) / 1000
        ukuran = rng.randint(K["ukuran_kb"][0] * 1024, K["ukuran_kb"][1] * 1024)
        isi = rng.randbytes(ukuran)
        time.sleep(jeda)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(ukuran))
        self.end_headers()
        self.wfile.write(isi)

    def log_message(self, *args):
        pass

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 1024

srv = Server(("127.0.0.1", 0), Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
"""

# Wadah status proses/port (diisi di main, tetap None di process worker hasil spawn).
STATE = {"server": None, "pemantau": None, "port": None}


def hentikan(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def mulai_server():
    hentikan(STATE["server"])
    Path("server_lokal.py").write_text(SERVER_SRC, encoding="utf-8")
    arg = json.dumps({k: KONFIG[k] for k in ("seed", "delay_ms", "ukuran_kb")})
    proc = subprocess.Popen([sys.executable, "server_lokal.py", arg],
                            stdout=subprocess.PIPE, text=True, encoding="utf-8")
    STATE["server"] = proc
    STATE["port"] = int(proc.stdout.readline())
    unduh(0, STATE["port"])  # uji satu unduhan
    print(f"Server lokal aktif di port {STATE['port']} (PID {proc.pid}).")


# ===========================================================================
# 5. Workload dan varian V1-V4
# ===========================================================================
FUNGSI = {}
IDS = {}


def siapkan_workload():
    FUNGSI["W1"] = partial(unduh, port=STATE["port"])
    FUNGSI["W2"] = partial(olah_gambar, seed=KONFIG["seed"], sisi=KONFIG["sisi_gambar"], ambang=KONFIG["ambang"])
    IDS["W1"] = list(range(KONFIG["n_file"]))
    IDS["W2"] = list(range(KONFIG["n_gambar"]))


def _chunksize(n_item, n_worker):
    return max(1, n_item // (n_worker * 4))


def v1_sekuensial(fungsi, ids, n_worker=1):
    """V1: satu thread, satu process. n_worker diabaikan."""
    return [fungsi(i) for i in ids]


def v2_threading(fungsi, ids, n_worker):
    """V2: ThreadPoolExecutor. map() menjaga urutan hasil."""
    with ThreadPoolExecutor(max_workers=n_worker) as ex:
        return list(ex.map(fungsi, ids))


def v3_multiprocessing(fungsi, ids, n_worker):
    """V3: ProcessPoolExecutor. chunksize ~ n_item / (4 * worker): cukup besar untuk menekan
    overhead IPC, cukup kecil agar beban antarworker tetap seimbang."""
    ctx = mp.get_context(KONFIG["metode_start"])
    with ProcessPoolExecutor(max_workers=n_worker, mp_context=ctx) as ex:
        return list(ex.map(fungsi, ids, chunksize=_chunksize(len(ids), n_worker)))


async def v4_async_unduh(fungsi, ids, n_worker):
    """V4 (W1): asyncio + aiohttp, konkurensi dibatasi semaphore. Argumen fungsi tidak dipakai."""
    port = STATE["port"]
    sem = asyncio.Semaphore(n_worker)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as sesi:
        async def satu(i):
            async with sem:
                async with sesi.get(f"http://127.0.0.1:{port}/file/{i}") as resp:
                    data = await resp.read()
            return hashlib.sha256(data).hexdigest()

        return await asyncio.gather(*(satu(i) for i in ids))


async def v4a_async_coroutine(fungsi, ids, n_worker):
    """V4a (W2): coroutine memanggil fungsi CPU-bound langsung di event loop (tidak paralel)."""
    sem = asyncio.Semaphore(n_worker)

    async def satu(i):
        async with sem:
            await asyncio.sleep(0)
            return fungsi(i)

    return await asyncio.gather(*(satu(i) for i in ids))


async def v4b_async_executor(fungsi, ids, n_worker):
    """V4b (W2): asyncio + run_in_executor ke ProcessPoolExecutor (paralel sungguhan)."""
    loop = asyncio.get_running_loop()
    ctx = mp.get_context(KONFIG["metode_start"])
    with ProcessPoolExecutor(max_workers=n_worker, mp_context=ctx) as ex:
        return await asyncio.gather(*(loop.run_in_executor(ex, fungsi, i) for i in ids))


DAFTAR_VARIAN = {
    "W1": {"V1": v1_sekuensial, "V2": v2_threading, "V3": v3_multiprocessing, "V4": v4_async_unduh},
    "W2": {"V1": v1_sekuensial, "V2": v2_threading, "V3": v3_multiprocessing,
           "V4a": v4a_async_coroutine, "V4b": v4b_async_executor},
}
HARUS_ASYNC = {"V4", "V4a", "V4b"}


def _panggil(varian, fungsi, ids, n_worker):
    """Varian async dijalankan di event loop baru pada thread terpisah."""
    if inspect.iscoroutinefunction(varian):
        wadah = {}

        def pelari():
            try:
                wadah["hasil"] = asyncio.run(varian(fungsi, ids, n_worker))
            except BaseException as e:  # diteruskan ke thread pemanggil
                wadah["galat"] = e

        t = threading.Thread(target=pelari)
        t.start()
        t.join()
        if "galat" in wadah:
            raise wadah["galat"]
        return list(wadah["hasil"])
    return list(varian(fungsi, ids, n_worker))


# ===========================================================================
# 6. Pemantau (CPU per core, RSS puncak, context switch) di process terpisah
# ===========================================================================
PEMANTAU_SRC = r"""
import json, os, sys, threading, time
import psutil

target = psutil.Process(int(sys.argv[1]))
diri = os.getpid()


def baca_ctx(p):
    c = p.num_ctx_switches()
    return c.voluntary, c.involuntary


def sampel(st):
    t = time.perf_counter() - st["t0"]
    st["cpu"].append([t, psutil.cpu_percent(percpu=True)])
    rss = 0
    try:
        procs = [target] + target.children(recursive=True)
    except psutil.Error:
        procs = [target]
    for p in procs:
        if p.pid in st["kecuali"]:
            continue
        try:
            rss += p.memory_info().rss
            st["ctx"][p.pid] = baca_ctx(p)
        except psutil.Error:
            pass
    st["rss"] = max(st["rss"], rss)


st = None
for baris in sys.stdin:
    perintah = baris.split()
    if perintah[0] == "mulai":
        interval = float(perintah[1])
        st = {"cpu": [], "rss": 0, "ctx": {}, "ctx0": {},
              "kecuali": {diri, int(perintah[2])}, "henti": threading.Event()}
        try:
            st["ctx0"][target.pid] = baca_ctx(target)
        except psutil.Error:
            pass
        psutil.cpu_percent(percpu=True)
        st["t0"] = time.perf_counter()

        def loop(st=st, interval=interval):
            while not st["henti"].wait(interval):
                sampel(st)

        st["th"] = threading.Thread(target=loop, daemon=True)
        st["th"].start()
        print("ok", flush=True)
    elif perintah[0] == "henti":
        st["henti"].set()
        st["th"].join()
        sampel(st)
        vol = nonvol = 0
        for pid, (v, n) in st["ctx"].items():
            v0, n0 = st["ctx0"].get(pid, (0, 0))
            vol += max(0, v - v0)
            nonvol += max(0, n - n0)
        print(json.dumps({"cpu": st["cpu"], "rss": st["rss"], "ctx": [vol, nonvol]}), flush=True)
"""


def mulai_pemantau():
    hentikan(STATE["pemantau"])
    Path("pemantau_lokal.py").write_text(PEMANTAU_SRC, encoding="utf-8")
    STATE["pemantau"] = subprocess.Popen(
        [sys.executable, "pemantau_lokal.py", str(os.getpid())],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")


class Pemantau:
    """Meminta process pemantau mencatat CPU per core, RSS, dan ctx switch selama blok with."""

    def __init__(self, interval=0.2):
        self.interval = interval
        self.cpu, self.rss_puncak, self.ctx = [], 0, (0, 0)

    def __enter__(self):
        p = STATE["pemantau"]
        p.stdin.write(f"mulai {self.interval} {STATE['server'].pid}\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "ok", "Process pemantau tidak merespons."
        return self

    def __exit__(self, *exc):
        p = STATE["pemantau"]
        p.stdin.write("henti\n")
        p.stdin.flush()
        data = json.loads(p.stdout.readline())
        self.cpu, self.rss_puncak, self.ctx = data["cpu"], data["rss"], tuple(data["ctx"])


def baca_ctx_switch():
    """Contoh pembacaan context switch process ini (lintas platform lewat psutil)."""
    c = psutil.Process().num_ctx_switches()
    return {"voluntary": c.voluntary, "involuntary": c.involuntary}


def ukur(varian, fungsi, ids, n_worker, interval=0.2):
    if resource is not None:  # Linux/macOS: rusage mencakup semua thread dan child
        s0 = resource.getrusage(resource.RUSAGE_SELF)
        c0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    with Pemantau(interval) as pm:
        t0 = time.perf_counter()
        hasil = _panggil(varian, fungsi, ids, n_worker)
        waktu = time.perf_counter() - t0

    if resource is not None:
        s1 = resource.getrusage(resource.RUSAGE_SELF)
        c1 = resource.getrusage(resource.RUSAGE_CHILDREN)
        ctx_vol = (s1.ru_nvcsw - s0.ru_nvcsw) + (c1.ru_nvcsw - c0.ru_nvcsw)
        ctx_nonvol = (s1.ru_nivcsw - s0.ru_nivcsw) + (c1.ru_nivcsw - c0.ru_nivcsw)
    else:  # Windows: dari psutil lewat process pemantau
        ctx_vol, ctx_nonvol = pm.ctx

    # rata-rata CPU semua core, dibobot lama selang setiap sampel
    t_seb, bobot, total = 0.0, 0.0, 0.0
    for t, nilai in pm.cpu:
        total += (t - t_seb) * sum(nilai) / len(nilai)
        bobot += t - t_seb
        t_seb = t
    metrik = {
        "waktu_s": waktu,
        "ctx_vol": ctx_vol,
        "ctx_nonvol": ctx_nonvol,
        "rss_mb": pm.rss_puncak / 2**20,
        "cpu_rata_pct": total / bobot if bobot > 0 else float("nan"),
    }
    return metrik, hasil, pm.cpu


def rekam_cpu(workload, varian, n_worker):
    """Jalankan satu varian, kembalikan CPU per core terhadap waktu (DataFrame t, core, persen)."""
    m, _, sampel = ukur(DAFTAR_VARIAN[workload][varian], FUNGSI[workload], IDS[workload],
                        n_worker, interval=0.05)
    if m["waktu_s"] < 1:
        print(f"Catatan: {workload} {varian} hanya berjalan {m['waktu_s']:.2f} s, jadi sampel CPU sedikit.")
    return pd.DataFrame([{"t": t, "core": c, "persen": p} for t, nilai in sampel for c, p in enumerate(nilai)])


# ===========================================================================
# 7. Validasi varian dan estimasi durasi
# ===========================================================================
def validasi_varian(n_item=16, n_worker=4):
    baris = []
    for wl, daftar in DAFTAR_VARIAN.items():
        ids = IDS[wl][:n_item]
        acuan = v1_sekuensial(FUNGSI[wl], ids)
        for nama, fn in daftar.items():
            if (nama in HARUS_ASYNC) != inspect.iscoroutinefunction(fn):
                status = "SALAH BENTUK: " + ("harus async def" if nama in HARUS_ASYNC else "harus def biasa")
            else:
                try:
                    _, hasil, _ = ukur(fn, FUNGSI[wl], ids, n_worker)
                    status = "OK" if hasil == acuan else "HASIL BERBEDA dari V1"
                except NotImplementedError:
                    status = "BELUM DIISI"
                except Exception as e:
                    status = f"GALAT: {type(e).__name__}: {e}"
            baris.append({"workload": wl, "varian": nama, "status": status})
    return pd.DataFrame(baris)


def estimasi_durasi(waktu_per_gambar):
    k, core = KONFIG, SPEK["cpu_logis"]
    t1_w1 = k["n_file"] * (sum(k["delay_ms"]) / 2 / 1000) * 1.05
    t1_w2 = k["n_gambar"] * waktu_per_gambar
    total = t1_w1 + t1_w2                           # V1, sekali per ulangan
    for w in k["worker"]:
        total += 3 * max(t1_w1 / w, 0.5)            # V2, V3, V4 pada W1
        total += 2 * t1_w2                          # V2 dan V4a pada W2: tidak paralel
        total += 2 * (t1_w2 / min(w, core) + 0.5)   # V3 dan V4b pada W2
    return total * k["ulangan"] + t1_w1 + t1_w2     # + pemanasan


# ===========================================================================
# 8. Eksperimen
# ===========================================================================
FILE_HASIL = Path("hasil_mentah.csv")
KOLOM = ["konfig_id", "workload", "varian", "worker", "ulangan", "waktu_s", "ctx_vol", "ctx_nonvol",
         "rss_mb", "cpu_rata_pct", "benar", "metode_start", "mode_uji_cepat", "waktu_catat"]


def jalankan_eksperimen(konfig_id):
    selesai = set()
    if FILE_HASIL.exists():
        lama = pd.read_csv(FILE_HASIL)
        lain = (lama.konfig_id != konfig_id).sum()
        if lain:
            print(f"Catatan: {lain} baris berasal dari konfigurasi lain dan akan diabaikan di analisis.")
        lama = lama[lama.konfig_id == konfig_id]
        selesai = set(zip(lama.workload, lama.varian, lama.worker.astype(int), lama.ulangan.astype(int)))
        print(f"Melanjutkan: {len(selesai)} pengukuran sudah tercatat.")

    # Pemanasan dan referensi (disimpan agar tidak dihitung ulang saat melanjutkan)
    file_ref = Path(f"referensi_{konfig_id}.json")
    if file_ref.exists():
        referensi = json.loads(file_ref.read_text(encoding="utf-8"))
        for wl in FUNGSI:
            v1_sekuensial(FUNGSI[wl], IDS[wl][:20])
        print("Referensi dimuat dari file; pemanasan singkat selesai.")
    else:
        referensi = {}
        for wl in FUNGSI:
            t0 = time.perf_counter()
            referensi[wl] = v1_sekuensial(FUNGSI[wl], IDS[wl])
            print(f"Pemanasan dan referensi {wl}: {time.perf_counter() - t0:.1f} s")
        file_ref.write_text(json.dumps(referensi), encoding="utf-8")

    # Jadwal: urutan diacak per ulangan dengan seed kelompok
    rng = random.Random(KONFIG["seed"])
    jadwal = []
    for u in range(1, KONFIG["ulangan"] + 1):
        urutan = [(wl, v, w) for wl, daftar in DAFTAR_VARIAN.items() for v in daftar
                  for w in ([1] if v == "V1" else KONFIG["worker"])]
        rng.shuffle(urutan)
        jadwal += [(wl, v, w, u) for wl, v, w in urutan]
    sisa = [j for j in jadwal if j not in selesai]
    print(f"{len(sisa)} dari {len(jadwal)} pengukuran akan dijalankan.")

    for n, (wl, v, w, u) in enumerate(sisa, 1):
        m, hasil, _ = ukur(DAFTAR_VARIAN[wl][v], FUNGSI[wl], IDS[wl], w)
        baris = {"konfig_id": konfig_id, "workload": wl, "varian": v, "worker": w, "ulangan": u, **m,
                 "benar": hasil == referensi[wl], "metode_start": KONFIG["metode_start"],
                 "mode_uji_cepat": KONFIG["mode_uji_cepat"],
                 "waktu_catat": datetime.now().isoformat(timespec="seconds")}
        pd.DataFrame([baris])[KOLOM].to_csv(FILE_HASIL, mode="a", header=not FILE_HASIL.exists(), index=False)
        print(f"[{n}/{len(sisa)}] {wl} {v:<4} worker={w:<3} ulangan={u}: {m['waktu_s']:7.2f} s  "
              f"{'OK' if baris['benar'] else 'HASIL BERBEDA!'}")
    print("Eksperimen selesai.")


# ===========================================================================
# 9. Analisis
# ===========================================================================
TOLERANSI = 0.10


def ringkas(konfig_id):
    df = pd.read_csv(FILE_HASIL)
    df = df[df.konfig_id == konfig_id]
    if (~df.benar.astype(bool)).any():
        print("PERINGATAN: ada pengukuran yang hasilnya berbeda dari V1. Periksa implementasi varian.")
    ring = (df.groupby(["workload", "varian", "worker"])
              .agg(median_s=("waktu_s", "median"),
                   q1_s=("waktu_s", lambda s: s.quantile(0.25)),
                   q3_s=("waktu_s", lambda s: s.quantile(0.75)),
                   ctx_vol=("ctx_vol", "median"),
                   ctx_nonvol=("ctx_nonvol", "median"),
                   rss_mb=("rss_mb", "median"),
                   cpu_pct=("cpu_rata_pct", "median"),
                   n=("waktu_s", "size"))
              .reset_index())
    t1 = ring[ring.varian == "V1"].set_index("workload")["median_s"]
    ring["speedup"] = ring.workload.map(t1) / ring.median_s
    return ring, t1


def plot_speedup(ax, ring, t1, wl):
    d = ring[(ring.workload == wl) & (ring.varian != "V1")]
    for v, g in d.groupby("varian"):
        g = g.sort_values("worker")
        ax.plot(g.worker, g.speedup, marker="o", label=v)
        ax.fill_between(g.worker, t1[wl] / g.q3_s, t1[wl] / g.q1_s, alpha=0.15)
    w = sorted(d.worker.unique())
    ax.plot(w, w, ls=":", c="gray", label="ideal (S = p)")
    ax.axhline(1, c="black", lw=0.8)
    ax.axvline(SPEK["cpu_logis"], ls="--", c="gray", lw=0.8)
    ax.text(SPEK["cpu_logis"], 0.02, f" {SPEK['cpu_logis']} core", transform=ax.get_xaxis_transform(),
            va="bottom", fontsize=8, color="gray")
    ax.set_xscale("log", base=2)
    ax.set_yscale("log", base=2)
    ax.set_xticks(w)
    ax.set_xticklabels(w)
    ax.set_xlabel("Jumlah worker (skala log)")
    ax.set_ylabel("Speedup terhadap V1 (kali, skala log)")
    ax.set_title({"W1": "W1 unduh file (I/O-bound)", "W2": "W2 olah gambar (CPU-bound)"}[wl])
    ax.legend(fontsize=8)


def buat_grafik(ring, t1):
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5))
    for ax, wl in zip(axes, ("W1", "W2")):
        plot_speedup(ax, ring, t1, wl)
    fig.suptitle(f"Grafik 1. Speedup per varian (median, pita = Q1-Q3), kelompok {NOMOR_KELOMPOK}")
    fig.tight_layout()
    fig.savefig("grafik1_speedup.png", bbox_inches="tight")
    print("Grafik disimpan: grafik1_speedup.png")
    if TAMPILKAN_GRAFIK:
        plt.show()
    plt.close(fig)


def kategori(s):
    return "lebih cepat" if s > 1 + TOLERANSI else ("lebih lambat" if s < 1 - TOLERANSI else "sama")


def bandingkan_hipotesis(ring, hipotesis_terkunci):
    baris = []
    for kunci, h in hipotesis_terkunci["hipotesis"].items():
        wl, v = kunci.split("-")
        s = ring[(ring.workload == wl) & (ring.varian == v) & (ring.worker == 4)].speedup
        hasil_s = float(s.iloc[0]) if len(s) else float("nan")
        baris.append({"workload": wl, "varian": v, "prediksi": h["prediksi"],
                      "speedup_prediksi": h["speedup_4_worker"], "speedup_hasil": round(hasil_s, 2),
                      "kategori_hasil": kategori(hasil_s), "cocok": h["prediksi"] == kategori(hasil_s)})
    tabel = pd.DataFrame(baris)
    print(f"Prediksi tepat: {tabel.cocok.sum()} dari {len(tabel)}")
    return tabel


# ===========================================================================
# 10. Main (wajib di-guard agar worker "spawn" di Windows tidak menjalankan ulang)
# ===========================================================================
def main():
    cek_dependensi()
    os.chdir(BASE_DIR)  # semua berkas keluaran disimpan di folder skrip ini
    isi_spek()
    plt.rcParams.update({"figure.dpi": 110, "axes.grid": True, "grid.alpha": 0.3})
    print(pd.DataFrame([SPEK]).T.rename(columns={0: "nilai"}).to_string())

    validasi_konfig(KONFIG)
    KONFIG["worker"] = sorted(set(KONFIG["worker"]))
    konfig_id = hitung_konfig_id()
    Path("konfig_kelompok.json").write_text(json.dumps(
        {"kelompok": NOMOR_KELOMPOK, "anggota": ANGGOTA, "konfig": KONFIG,
         "konfig_id": konfig_id, "spek": SPEK},
        indent=2, ensure_ascii=False), encoding="utf-8")
    if KONFIG["mode_uji_cepat"]:
        print("Mode uji cepat AKTIF: hasil hanya untuk uji coba, bukan untuk laporan akhir.")
    print(f"Konfigurasi valid. ID konfigurasi: {konfig_id}")

    hipotesis_terkunci = kunci_hipotesis(HIPOTESIS)
    waktu_per_gambar = uji_modul_tugas()

    try:
        mulai_server()
        siapkan_workload()
        mulai_pemantau()
        print(f"Process pemantau aktif (PID {STATE['pemantau'].pid}).")
        print("Context switch process ini:", baca_ctx_switch())

        hasil_validasi = validasi_varian()
        print(hasil_validasi.to_string(index=False))
        if not (hasil_validasi.status == "OK").all():
            raise SystemExit("Masih ada varian yang belum lolos validasi. Perbaiki sebelum eksperimen.")
        print("Semua varian benar.")

        menit = estimasi_durasi(waktu_per_gambar) / 60
        print(f"Perkiraan durasi eksperimen: {menit:.0f} menit untuk {KONFIG['ulangan']} ulangan.")
        if menit > 120:
            print("PERINGATAN: lebih dari 2 jam. Pertimbangkan mengurangi n_file, n_gambar, atau worker terbesar.")

        jalankan_eksperimen(konfig_id)

        ring, t1 = ringkas(konfig_id)
        print(ring.round(3).to_string(index=False))
        buat_grafik(ring, t1)
        print(bandingkan_hipotesis(ring, hipotesis_terkunci).to_string(index=False))
    finally:
        hentikan(STATE["server"])
        hentikan(STATE["pemantau"])
        print("Server lokal dan process pemantau dihentikan.")


if __name__ == "__main__":
    mp.freeze_support()  # aman untuk Windows, dibutuhkan bila dibungkus jadi .exe
    main()