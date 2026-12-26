"""7.9 Model MEP (IFC4) RS Tepian Batanghari: alat, jalur utama, cabang, dan terminal semua sistem.

DATA SIMULASI, tidak untuk konstruksi. Usulan desain untuk koordinasi BIM; belum diperiksa konsultan MEP.

Masukan  : model/RSTB-FED-T7.ifc (ruang, kolom, dinding, plafon, shaft) dan
           04 Struktur Atas/Data Owner/Data Beban MEP Rinci.xlsx (daftar alat, disalin ke ALAT di bawah).
Keluaran : model/RSTB-MEP-T7.ifc, 07 DED dan RKS/7.9 Model MEP.md, 07 DED dan RKS/7.9 Model MEP.json (ringkasan + clash).
Cara     : jalur dicari per lantai dengan Dijkstra di kisi 0,4 m (koridor murah, dinding mahal, kolom/inti/tangga tertutup);
           debit dijumlah dari terminal ke sumber, lalu tiap ruas diberi ukuran; tiap sistem punya lapis ketinggian sendiri
           di bawah balok supaya tidak saling memotong; clash dihitung dari kotak batas tiap unsur.

    .venv\\Scripts\\python.exe skrip/tahap7_mep_model.py [--tanpa-ifc]
"""
import collections
import itertools
import json
import math
import multiprocessing
import sys
import time
from pathlib import Path

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

AKAR = Path(__file__).resolve().parents[1]
FED = AKAR / "model" / "RSTB-FED-T7.ifc"
IFC = AKAR / "model" / "RSTB-MEP-T7.ifc"
MD = AKAR / "07 DED dan RKS" / "7.9 Model MEP.md"
JSN = AKAR / "07 DED dan RKS" / "7.9 Model MEP.json"
CACHE = AKAR / "cache" / "mep_fed_kotak.json"

LANTAI = ["LT1", "LT2", "LT3", "LT4", "LT5", "LT6"]
ELEV = {"B1": 9.05, "LT1": 12.85, "LT2": 17.35, "LT3": 21.85, "LT4": 26.05, "LT5": 30.25, "LT6": 34.45, "ATAP": 38.65}
ATAS = dict(zip(LANTAI, LANTAI[1:] + ["ATAP"]))
BALOK = 0.60          # tinggi balok tipikal BL-350x600 (4.6)
K = 0.4               # kisi pencarian jalur (m)
SUMBER = "7.9 model MEP (usulan desain, 26 Des 2026) [Asumsi]"

# kode: (nama, PredefinedType IfcDistributionSystem, kode RAB divisi VI, geser jalur x, y dalam m)
SISTEM = {
    "SA": ("Udara suplai", "AIRCONDITIONING", "M-AC", 0.0, 0.0),
    "EA": ("Udara buang", "EXHAUST", "M-AC", 0.0, 0.0),
    "CHWS": ("Air dingin suplai", "CHILLEDWATER", "M-AC", 0.07, -0.07),
    "CHWR": ("Air dingin balik", "CHILLEDWATER", "M-AC", -0.07, 0.07),
    "REF": ("Refrigeran VRF", "REFRIGERATION", "M-AC", 0.05, 0.05),
    "AB": ("Air bersih", "DOMESTICCOLDWATER", "M-UD", -0.10, -0.10),
    "AK": ("Air limbah", "SEWAGE", "M-UD", 0.10, 0.10),
    "SPR": ("Sprinkler dan hidran", "FIREPROTECTION", "M-KEBAKARAN", 0.0, 0.12),
    "LIS": ("Listrik daya", "ELECTRICAL", "M-LISTRIK", 0.0, 0.0),
    "PNR": ("Penerangan", "LIGHTING", "M-UD", 0.0, 0.0),
    "GM": ("Gas medik oksigen", "GAS", "M-GASMEDIS", 0.12, 0.0),
    "DA": ("Deteksi kebakaran", "FIREPROTECTION", "M-KEBAKARAN", 0.0, 0.0),
    "HE": ("Pipa quench MRI", "EXHAUST", "M-GASMEDIS", 0.0, 0.0),
}
# urutan lapis di bawah balok, dari atas
LAPIS = ["LIS", "CHWS", "CHWR", "SPR", "AB", "GM", "SA"]

SHAFT = {  # tahap4_bim.SHAFT: x0, x1, y0, y1, lantai pertama dan terakhir yang dilalui
    "SH-1": (25.0, 27.0, 36.6, 37.8, "LT1", "ATAP"), "SH-2": (41.0, 43.4, 44.6, 46.2, "LT1", "ATAP"),
    "SH-3": (64.6, 66.2, 44.4, 45.6, "LT1", "ATAP"), "SH-4": (60.6, 63.0, 43.6, 46.0, "LT2", "LT3"),
    "SH-5": (29.0, 31.0, 60.6, 61.8, "LT1", "LT4"), "SH-6": (82.1, 82.7, 54.7, 55.3, "LT1", "LT3"),
    "SH-7": (72.6, 74.4, 52.2, 53.2, "LT2", "LT3"), "LB-2": (58.0, 58.8, 69.0, 69.8, "LT2", "LT3")}

# pertukaran udara suplai per jam [Asumsi praktik umum ruang RS; wajib dicek konsultan MEP]. None = tanpa suplai AHU
ACH = [("Kamar operasi", 20), ("Resusitasi", 12), ("Tindakan bedah", 12), ("Isolasi", 12), ("ICU", 6), ("HCU", 6), ("NICU", 6),
       ("CSSD", 6), ("Koridor steril", 6), ("Persiapan dan", 6), ("bersalin", 8), ("Laboratorium", 6), ("Hemodialisis", 6),
       ("Dekontaminasi", 8), ("Pemulasaraan", 8), ("Radiologi", 5), ("Triase", 6), ("Toilet", None), ("Spoelhoek", None),
       ("Ruang AHU", None), ("Shaft", None), ("Tangga", None), ("Lift", None), ("Drop-off", None), ("Sirkulasi", 1), ("", 2)]
BUANG = [("Toilet", 10), ("Spoelhoek", 10), ("Isolasi", 13), ("Dekontaminasi", 10), ("Pemulasaraan", 10), ("CSSD", 4),
         ("Instalasi gizi", 10), ("Laundry", 8), ("Laboratorium", 6), ("Endoskopi", 6)]
BASAH = ("Toilet", "Spoelhoek", "Instalasi gizi", "Laundry", "CSSD", "Laboratorium", "scrub", "Hemodialisis", "Endoskopi",
         "Poliklinik", "tindakan", "Triase", "Resusitasi", "Dekontaminasi", "Pemulasaraan", "bersalin", "Nurse", "Kantin",
         "Farmasi", "VIP", "Kamar 2", "Kamar 4", "Ruang ganti", "Bank darah", "Observasi", "ICU", "HCU", "NICU", "Loker")
GAS = [("Kamar operasi", 4), ("ICU", 8), ("HCU", 6), ("NICU", 6), ("VIP", 1), ("Kamar 2", 2), ("Kamar 4", 4), ("Resusitasi", 3),
       ("Observasi", 5), ("Tindakan bedah", 2), ("tindakan", 1), ("bersalin", 1), ("Hemodialisis", 5), ("Persiapan dan", 4),
       ("Isolasi", 1), ("Triase", 2), ("Endoskopi", 1)]
TANPA = ("Tangga", "Lift", "Shaft MEP SH", "Drop-off", "Shaft MEP /")


def cari(tabel, nama):
    return next((v for k, v in tabel if k.lower() in nama.lower()), None)


# ------------------------------------------------------------------ data bangunan dari IFC federasi
def baca_fed():
    st = FED.stat()
    kunci = [st.st_size, int(st.st_mtime)]
    if CACHE.exists():
        d = json.loads(CACHE.read_text(encoding="utf-8"))
        if d["kunci"] == kunci:
            return d
    import ifcopenshell
    import ifcopenshell.geom
    f = ifcopenshell.open(str(FED))
    s = ifcopenshell.geom.settings()
    s.set("use-world-coords", True)
    kelas = ("IfcSpace", "IfcColumn", "IfcWall", "IfcBeam", "IfcSlab", "IfcFooting", "IfcCovering", "IfcDistributionElement", "IfcPile", "IfcDoor")
    it = ifcopenshell.geom.iterator(s, f, multiprocessing.cpu_count() // 2 or 1, include=[e for k in kelas for e in f.by_type(k)])
    d = {"kunci": kunci, "unsur": []}
    it.initialize()
    while True:
        g = it.get()
        e = f.by_guid(g.guid)
        v = np.asarray(g.geometry.verts).reshape(-1, 3)
        lt = None
        if e.is_a("IfcSpace"):
            lt = e.Decomposes[0].RelatingObject.Name if e.Decomposes else None
        elif e.ContainedInStructure:
            lt = e.ContainedInStructure[0].RelatingStructure.Name
        d["unsur"].append({"id": g.guid, "kelas": e.is_a(), "nama": e.LongName if e.is_a("IfcSpace") else e.Name, "no": e.Name,
                           "tipe": e.ObjectType or "", "lt": lt, "b": [round(float(x), 3) for x in (*v.min(0), *v.max(0))]})
        if not it.next():
            break
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return d


# ------------------------------------------------------------------ kisi dan pencarian jalur
class Kisi:
    def __init__(self, x0, y0, x1, y1, k=K):
        self.x0, self.y0, self.k = x0, y0, k
        self.nx, self.ny = int(round((x1 - x0) / k)), int(round((y1 - y0) / k))
        self.X, self.Y = np.meshgrid(x0 + (np.arange(self.nx) + .5) * k, y0 + (np.arange(self.ny) + .5) * k)

    def sel(self, x, y):
        i = min(max(int((x - self.x0) / self.k), 0), self.nx - 1)
        j = min(max(int((y - self.y0) / self.k), 0), self.ny - 1)
        return j * self.nx + i

    def xy(self, c):
        return round(self.x0 + (c % self.nx + .5) * self.k, 3), round(self.y0 + (c // self.nx + .5) * self.k, 3)

    def kotak(self, b, t=0.0):
        """Sel yang tersentuh kotak b = x0,y0,x1,y1 yang dilebarkan t."""
        h = self.k / 2
        return (self.X + h > b[0] - t) & (self.X - h < b[2] + t) & (self.Y + h > b[1] - t) & (self.Y - h < b[3] + t)

    def titik_di(self, b, t=0.0):
        return (self.X > b[0] - t) & (self.X < b[2] + t) & (self.Y > b[1] - t) & (self.Y < b[3] + t)


def rute(ks, biaya, akar, target):
    """Hutan jalur dari sel akar ke semua target. -> induk {sel: sel sebelumnya}, tak_sampai [target]."""
    n = ks.nx * ks.ny
    b = biaya.ravel()
    ada = np.isfinite(b)
    idx = np.arange(n).reshape(ks.ny, ks.nx)
    baris, kolom, nilai = [], [], []
    for d, (a, z) in enumerate(((idx[:, :-1], idx[:, 1:]), (idx[:-1], idx[1:]))):
        a, z = a.ravel(), z.ravel()
        ok = ada[a] & ada[z]
        a, z = a[ok], z[ok]
        w = (b[a] + b[z]) / 2 * ks.k
        baris += [a * 2 + d, z * 2 + d]
        kolom += [z * 2 + d, a * 2 + d]
        nilai += [w, w]
    c = np.flatnonzero(ada)
    belok = np.full(len(c), 1.3)
    baris += [c * 2, c * 2 + 1]
    kolom += [c * 2 + 1, c * 2]
    nilai += [belok, belok]
    g = csr_matrix((np.concatenate(nilai), (np.concatenate(baris), np.concatenate(kolom))), shape=(2 * n, 2 * n))
    induk = {a: None for a in akar}
    sisa, gagal = list(dict.fromkeys(t for t in target if t not in induk)), []
    while sisa:
        pohon = np.fromiter(induk, dtype=np.int64)
        d, pra, _ = dijkstra(g, indices=np.concatenate([pohon * 2, pohon * 2 + 1]), min_only=True, return_predecessors=True)
        jr = np.minimum(d[np.array(sisa) * 2], d[np.array(sisa) * 2 + 1])
        # ambil beberapa target terdekat sekaligus selama jalurnya tidak saling mengubah banyak
        for i in np.argsort(jr)[:max(1, len(sisa) // 12)]:
            t = sisa[i]
            if not np.isfinite(jr[i]):
                gagal.append(t)
                continue
            s = t * 2 if d[t * 2] <= d[t * 2 + 1] else t * 2 + 1
            jalur = [t]
            while jalur[-1] not in induk:
                s = pra[s]
                if s // 2 != jalur[-1]:
                    jalur.append(int(s // 2))
            for anak, ibu in zip(jalur, jalur[1:]):
                induk[anak] = ibu
        ambil = set(gagal)
        sisa = [t for t in sisa if t not in induk and t not in ambil]
    return induk, gagal


def debit_pohon(induk, beban):
    """Jumlah beban dari ujung ke akar: {sel: beban yang lewat ruas induk->sel}."""
    anak = collections.defaultdict(list)
    for c, p in induk.items():
        if p is not None:
            anak[p].append(c)
    urut, tumpuk = [], [c for c, p in induk.items() if p is None]
    while tumpuk:
        c = tumpuk.pop()
        urut.append(c)
        tumpuk += anak[c]
    q = {c: beban.get(c, 0.0) for c in induk}
    for c in reversed(urut):
        if induk[c] is not None:
            q[induk[c]] += q[c]
    return q, anak


def ruas_pohon(induk, q, anak, ukur):
    """Gabung sel searah dan seukuran menjadi ruas (sel a, sel z, ukuran, debit); simpul = belokan, cabang, ganti ukuran."""
    ruas, simpul = [], set()
    for c0, p0 in induk.items():
        for a in anak[c0]:
            arah, u = a - c0, ukur(q[a])
            if p0 is not None and c0 - p0 == arah and ukur(q[c0]) == u:
                continue   # sudah bagian ruas sebelumnya
            z = a
            while True:
                lanjut = [n for n in anak[z] if n - z == arah and ukur(q[n]) == u]
                if not lanjut:
                    break
                z = lanjut[0]
            ruas.append((c0, z, u, q[a]))
        if p0 is not None and anak[c0] and (len(anak[c0]) > 1 or anak[c0][0] - c0 != c0 - p0 or ukur(q[anak[c0][0]]) != ukur(q[c0])):
            simpul.add(c0)
    return ruas, simpul


# ------------------------------------------------------------------ ukuran
PIPA = {15: .0213, 20: .0267, 25: .0334, 32: .0422, 40: .0483, 50: .0603, 65: .0730, 80: .0889, 100: .1143, 125: .1413, 150: .1683, 200: .2191, 250: .2730}


def dn(q_ls, v, mulai=25, maks=250):
    """DN terkecil dengan kecepatan <= v m/s; q dalam L/s (diameter dalam ~ OD - 2 x 3,5 mm)."""
    for d, od in PIPA.items():
        if d >= mulai and (q_ls / 1000 / (math.pi / 4 * (od - .007) ** 2) <= v or d >= maks):
            return d


def duct(q, h, v=7.0):
    """Lebar duct (m) untuk debit q m3/s dan tinggi h; kelipatan 50 mm, minimum 150 mm."""
    v = v if q > .35 else 4.5
    return round(max(.15, math.ceil(q / v / h / .05 - 1e-9) * .05), 2)


# ------------------------------------------------------------------ unsur
class Model:
    def __init__(self):
        self.u = []

    def tambah(self, sis, kelas, jenis, tipe, lantai, padat, hulu=None, **data):
        """padat: list ('k', x0,y0,z0,x1,y1,z1) atau ('p', sumbu, x,y,z awal, panjang, jari-jari)."""
        kot = []
        for p in padat:
            if p[0] == "k":
                kot.append(p[1:])
            else:
                _, s, x, y, z, L, r = p
                e = [r, r, r]
                e["xyz".index(s)] = 0
                a = [x - e[0], y - e[1], z - e[2]]
                b = [x + e[0], y + e[1], z + e[2]]
                b["xyz".index(s)] += L
                kot.append((*a, *b))
        k = np.array(kot)
        self.u.append({"sis": sis, "kelas": kelas, "jenis": jenis, "tipe": tipe, "lt": lantai, "padat": padat, "hulu": hulu,
                       "b": [*k[:, :3].min(0).round(4).tolist(), *k[:, 3:].max(0).round(4).tolist()], "data": data})
        return len(self.u) - 1

    def pipa(self, sis, a, z, d, lantai, bahan, kelas="IfcPipeSegment", hulu=None, **data):
        """Ruas lurus sejajar sumbu dari titik a ke z."""
        a, z = np.array(a, float), np.array(z, float)
        s = int(np.argmax(np.abs(z - a)))
        L = float(abs(z[s] - a[s]))
        if L < .02:
            return hulu
        m = np.minimum(a, z)
        m[[i for i in range(3) if i != s]] = a[[i for i in range(3) if i != s]]
        return self.tambah(sis, kelas, "RIGIDSEGMENT", f"{sis}-{bahan} DN{d}", lantai, [("p", "xyz"[s], *m.round(4).tolist(), round(L, 4), PIPA[d] / 2)], hulu,
                           panjang=round(L, 3), dn=d, **data)

    def balok(self, sis, a, z, w, h, lantai, tipe, kelas, jenis, hulu=None, **data):
        """Ruas penampang persegi (duct, rak kabel) dari a ke z; w lebar datar, h tinggi. a, z = garis tengah."""
        a, z = np.array(a, float), np.array(z, float)
        s = int(np.argmax(np.abs(z - a)))
        L = float(abs(z[s] - a[s]))
        if L < .02:
            return hulu
        e = np.array([w / 2, w / 2, h / 2])
        if s == 2:
            e = np.array([w / 2, h / 2, 0])
        else:
            e[s] = 0
        lo, hi = np.minimum(a, z) - e, np.maximum(a, z) + e
        return self.tambah(sis, kelas, jenis, tipe, lantai, [("k", *lo.round(4).tolist(), *hi.round(4).tolist())], hulu, panjang=round(L, 3), lebar=w, tinggi=h, **data)


# ------------------------------------------------------------------ satu lantai (dijalankan paralel)
def siapkan_lantai(d, lt):
    ks = Kisi(12, 27, 84, 75)
    if lt in ("LT1", "LT2"):
        sah = np.ones_like(ks.X, bool)
    elif lt == "LT3":
        sah = ~((ks.X > 36) & (ks.Y > 51))
    else:
        sah = (ks.X > 20) & (ks.Y < 51)
    un = [u for u in d["unsur"] if u["lt"] == lt and u["b"][0] < 85]
    ruang = [u for u in un if u["kelas"] == "IfcSpace" and u["tipe"] != "SHAFT" and u["b"][0] >= 11.9 and u["b"][3] <= 84.1]
    tutup = ~sah
    for u in un:
        if u["kelas"] == "IfcColumn" and u["b"][5] - u["b"][2] > 2:
            tutup |= ks.kotak([u["b"][i] for i in (0, 1, 3, 4)], .02)
        if u["kelas"] == "IfcWall" and u["tipe"].startswith("DG"):
            tutup |= ks.kotak([u["b"][i] for i in (0, 1, 3, 4)], .02)
    for r in ruang:
        if r["nama"].startswith(("Tangga", "Lift")):
            tutup |= ks.titik_di([r["b"][i] for i in (0, 1, 3, 4)], .25)
    for x0, x1, y0, y1, a, z in SHAFT.values():
        tutup |= ks.kotak((x0, y0, x1, y1), .0)
    dinding = np.zeros_like(tutup)
    for u in un:
        if u["kelas"] == "IfcWall" and not u["tipe"].startswith("DG"):
            dinding |= ks.titik_di([u["b"][i] for i in (0, 1, 3, 4)], .1)
    milik = np.full(ks.X.shape, -1)
    for i, r in sorted(enumerate(ruang), key=lambda x: -((x[1]["b"][3] - x[1]["b"][0]) * (x[1]["b"][4] - x[1]["b"][1]))):
        milik[ks.titik_di([r["b"][j] for j in (0, 1, 3, 4)], -.05)] = i   # ruang kecil menang atas selasar
    milik[~sah] = -1
    kor = np.array([r["nama"].startswith("Sirkulasi") for r in ruang] + [False])[milik]
    biaya = np.where(kor, 1.0, 1.7) + dinding * 3.0
    for u in d["unsur"]:                       # balok lebih tinggi dari 600 mm: sebisanya tidak dilintasi
        if u["kelas"] == "IfcBeam" and u["lt"] == ATAS[lt] and u["b"][5] - u["b"][2] > BALOK + .02:
            biaya += ks.titik_di([u["b"][i] for i in (0, 1, 3, 4)], .2) * 8.0
    biaya[tutup] = np.inf
    plafon = {}
    for i, r in enumerate(ruang):
        c = [u["b"][2] for u in un if u["kelas"] == "IfcCovering" and abs(u["b"][0] - r["b"][0]) < .6 and abs(u["b"][1] - r["b"][1]) < .6 and abs(u["b"][3] - r["b"][3]) < .6]
        plafon[i] = min(c) if c else ELEV[lt] + 2.8   # selasar tanpa plafon di IFC: 2,80 m [Asumsi]
    return ks, ruang, milik, biaya, tutup, dinding, plafon


def sebar(ks, milik, i, bebas, jarak, awal=0.5):
    """Titik terminal merata di ruang i (jarak maks antar-titik), hanya di sel bebas. -> list sel."""
    m = (milik == i) & bebas
    if not m.any():
        return []
    xs, ys = ks.X[milik == i], ks.Y[milik == i]
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    nx, ny = max(1, math.ceil((x1 - x0 + ks.k) / jarak)), max(1, math.ceil((y1 - y0 + ks.k) / jarak))
    X, Y, idx = ks.X[m], ks.Y[m], np.flatnonzero(m.ravel())
    hasil = []
    for a in range(nx):
        for b in range(ny):
            px, py = x0 - ks.k / 2 + (a + awal) * (x1 - x0 + ks.k) / nx, y0 - ks.k / 2 + (b + .5) * (y1 - y0 + ks.k) / ny
            r = np.hypot(X - px, Y - py)
            j = int(np.argmin(r))
            if r[j] < jarak * .45:
                hasil.append(int(idx[j]))
    hasil = list(dict.fromkeys(hasil))
    kurang = np.ones(len(X), bool)
    for c in hasil:
        x, y = ks.xy(c)
        kurang &= np.hypot(X - x, Y - y) > jarak * .8
    while kurang.any():   # bagian ruang berlekuk yang belum terlayani
        j = int(np.flatnonzero(kurang)[0])
        hasil.append(int(idx[j]))
        kurang &= np.hypot(X - X[j], Y - Y[j]) > jarak * .8
    return hasil


def tepi(ks, ruang, milik, i, bebas, n, jarak=.7):
    """Paling banyak n sel di tepi dinding ruang i, tersebar, berjarak minimal `jarak`."""
    m = (milik == i)
    p = np.pad(m, 1)
    dalam = p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
    c = np.flatnonzero((m & ~dalam & bebas).ravel())
    if not len(c):
        c = np.flatnonzero((m & bebas).ravel())
    if not len(c):
        return []
    x, y = ks.X.ravel()[c], ks.Y.ravel()[c]
    urut = np.argsort(np.arctan2(y - y.mean(), x - x.mean()))
    hasil = []
    for k in range(min(n, len(c))):
        s = int(c[urut[int((k + .5) * len(c) / n)]])
        if all(math.dist(ks.xy(s), ks.xy(h)) >= jarak for h in hasil):
            hasil.append(s)
    return hasil


def sel_shaft(ks, nama, slot):
    x0, x1, y0, y1, *_ = SHAFT[nama]
    m = ks.titik_di((x0, y0, x1, y1), .05)
    c = np.flatnonzero(m.ravel())
    return int(c[slot % len(c)])


# slot sel tiap sistem di shaft: supaya pipa tegak tidak bertabrakan
MASUK = {"SPR": 83.4, "LIS": 82.6, "GM": 81.8, "AB": 81.0}      # x pipa masuk di fasad timur laut (y 75), LT1
KELUAR_AK = (83.0, 30.2)                                          # pipa limbah lantai atas turun di fasad timur
CHW_LT3 = (45.4, 50.6)                                            # pipa induk air dingin masuk rongga plafon LT3 dari atap podium
SLOT = {"SH-1": {"LIS": 0, "EA": 9, "AB": 12, "AK": 5, "REF": 14}, "SH-2": {"SPR": 21, "CHW": 3, "CHWR": 5, "AB": 7, "AK": 14, "EA": 25},
        "SH-3": {"GM": 0, "EA": 12, "AK": 3}, "SH-5": {"AB": 0, "AK": 4, "EA": 14, "REF": 9},
        "SH-7": {"SA": 7}, "SH-4": {"SA": 10, "SA2": 31}, "LB-2": {"AB": 0}, "SH-6": {"HE": 0}}
AHU = {  # lantai: [(kode, x, y tengah, panjang x, panjang y)]
    "LT1": [("M-13-1", 38.9, 48.7, 1.8, 3.6), ("M-13-2", 41.3, 48.7, 1.8, 3.6), ("M-13-3", 43.7, 48.7, 1.8, 3.6), ("M-13-4", 46.1, 48.7, 1.8, 3.6)],
    "LT2": [("M-14-1", 14.6, 29.2, 3.6, 1.8), ("M-14-2", 18.9, 29.2, 3.6, 1.8)],
    "LT4": [("M-15-1", 22.6, 29.6, 3.8, 1.8), ("M-15-2", 22.6, 33.0, 3.8, 1.8)]}
AHU["LT5"] = [(k.replace("15-1", "15-3").replace("15-2", "15-4"), *r) for k, *r in AHU["LT4"]]
AHU["LT6"] = [(k.replace("15-1", "15-5").replace("15-2", "15-6"), *r) for k, *r in AHU["LT4"]]


def alat_basah(d, lt):
    """Letak kloset dan wastafel (sel): tidak di atas balok/sloof/cap, tidak menyentuh dinding. -> [(sel, ruang, jenis)]"""
    ks, ruang, milik, biaya, *_ = siapkan_lantai(d, lt)
    ok = np.isfinite(biaya)
    for u in d["unsur"]:
        b = [u["b"][i] for i in (0, 1, 3, 4)]
        if b[0] > 85:
            continue
        if u["lt"] == lt and (u["kelas"] == "IfcBeam" or u["kelas"] in ("IfcColumn", "IfcWall") and u["b"][5] > ELEV[lt] + 2):
            ok &= ~ks.titik_di(b, .22 if u["kelas"] == "IfcBeam" else .32)
        elif lt == "LT1" and u["kelas"] in ("IfcFooting", "IfcPile"):
            ok &= ~ks.titik_di(b, .25)
    hasil = []
    for i, r in enumerate(ruang):
        n = r["nama"]
        if any(k in n for k in TANPA) or not any(k.lower() in n.lower() for k in BASAH):
            continue
        jml = 5 if "Toilet" in n else 3 if any(k in n for k in ("gizi", "Laundry", "Laboratorium", "CSSD", "ICU")) else 1
        for j, c in enumerate(tepi(ks, ruang, milik, i, ok, jml)):
            x, y = ks.xy(c)
            ok &= ~ks.titik_di((x, y, x, y), .65)
            hasil.append((c, i, "WC" if "Toilet" in n and j < 3 else "WT"))
    return hasil


def kerja_lantai(arg):
    d, lt = arg
    ks, ruang, milik, biaya, tutup, dinding, plafon = siapkan_lantai(d, lt)
    z0, soffit = ELEV[lt], ELEV[ATAS[lt]] - BALOK
    H = {"LT1": .40, "LT2": .40, "LT3": .25}.get(lt, .20)
    luas = [float((milik == i).sum()) * ks.k ** 2 for i in range(len(ruang))]
    hidup = [i for i, r in enumerate(ruang) if luas[i] > 1 and not any(k in r["nama"] for k in TANPA)]
    halang = [[u["b"][i] for i in (0, 1, 3, 4)] for u in d["unsur"] if u["lt"] == lt and u["b"][0] < 85 and
              (u["kelas"] in ("IfcColumn", "IfcWall") and u["b"][5] > z0 + 2)]
    terpakai, cache = [], {}

    def lega(r):
        """Sel yang badan terminal selebar 2r tidak menyentuh dinding, kolom, atau terminal lain."""
        if r not in cache:
            m = np.isfinite(biaya)
            for b in halang:
                m &= ~ks.titik_di(b, r + .02)
            cache[r] = [m, 0]
        m, n = cache[r]
        for x, y, t in terpakai[n:]:
            m &= ~ks.titik_di((x, y, x, y), r + t + .03)
        cache[r][1] = len(terpakai)
        return m
    keluar = {"lt": lt, "sis": {}, "term": [], "ruang": len(hidup), "luas": sum(luas[i] for i in hidup)}

    def ambil(sel, r):
        terpakai.extend((*ks.xy(c), r) for c in sel)
        return sel
    dekat_kolom = np.zeros(ks.X.shape, bool)
    for b in halang:
        if min(b[2] - b[0], b[3] - b[1]) > .3:
            dekat_kolom |= ks.titik_di(b, .5)

    def jalur(sis, akar, beban, tambahan=None):
        b = biaya.copy()
        if tambahan is not None:
            b = b + tambahan
        for a in akar:
            b.ravel()[a] = 2.0
            # sel shaft di sekitar akar ikut dibuka supaya bisa keluar shaft
            for x0, x1, y0, y1, *_ in SHAFT.values():
                m = ks.kotak((x0, y0, x1, y1), 0)
                if m.ravel()[a]:
                    b[m & ~np.isfinite(b)] = 6.0
        ind, gagal = rute(ks, b, akar, list(beban))
        q, anak = debit_pohon(ind, beban)
        keluar["sis"][sis] = {"induk": ind, "q": q, "anak": dict(anak), "gagal": len(gagal), "akar": akar}
        return ind

    basah = alat_basah(d, lt)
    dari_atas = [c for c, *_ in alat_basah(d, ATAS[lt])] if lt != "LT6" else []     # pipa buang lantai atas turun di sel ini
    mahal = dekat_kolom * 9.0
    for c, r in [(c, .3) for c, *_ in basah] + [(c, .25) for c in dari_atas]:
        x, y = ks.xy(c)
        mahal = mahal + ks.titik_di((x, y, x, y), r) * 25.0
    ambil([c for c, *_ in basah] + dari_atas, .16)
    for kode, x, y, px, py in AHU.get(lt, []):                                       # duct tegak di atas AHU
        halang.append([x - px / 2, y - py / 2, x + px / 2, y + py / 2])
    if lt == "LT3":
        halang.append([46.2, 44.7, 62.9, 46.2])                                       # duct M-11 ke SH-4
        halang.append([46.1, 44.1, 58.2, 48.9])                                       # tapak AHU M-11
        halang.append([42.0, 44.4, 46.2, 51.0])                                       # pipa induk air dingin ke SH-2
    # --- udara suplai
    beban, info = {}, {}
    if lt != "LT3":   # LT3 tidak punya AHU di data alat: hanya VRF/FCU dan udara buang
        for i in hidup:
            a = cari(ACH, ruang[i]["nama"])
            if not a:
                continue
            Q = luas[i] * 2.8 * a / 3600
            t = ambil(sebar(ks, milik, i, lega(.3), 5.0 if a < 12 else 3.2), .3)
            for c in t:
                beban[c] = Q / len(t)
                info[c] = i
        akar = []
        for kode, x, y, px, py in AHU[lt]:
            akar.append(ks.sel(x + (px / 2 - .5 if px > py else 0), y + (py / 2 - .5 if py > px else 0)))
        if lt == "LT2":
            akar += [sel_shaft(ks, "SH-7", 7), sel_shaft(ks, "SH-4", 10), sel_shaft(ks, "SH-4", 31)]
        ind = jalur("SA", akar, beban, mahal)
        keluar["term"] += [("SA", c, info[c], beban[c]) for c in beban if c in ind]
        lebar = np.zeros(ks.X.shape, bool)
        q = keluar["sis"]["SA"]["q"]
        for c in ind:
            w = duct(q[c], H) / 2 + .12
            x, y = ks.xy(c)
            lebar |= ks.titik_di((x, y, x, y), w)
    else:
        lebar = np.zeros(ks.X.shape, bool)
    # --- udara buang
    beban, info = {}, {}
    for i in hidup:
        a = cari(BUANG, ruang[i]["nama"])
        if a:
            Q = luas[i] * 2.8 * a / 3600
            t = ambil(sebar(ks, milik, i, lega(.2) & ~lebar, 5.0, .3), .2)
            for c in t:
                beban[c], info[c] = Q / len(t), i
    if beban:
        sh = ["SH-1", "SH-3"] + (["SH-2", "SH-5"] if lt in ("LT1", "LT2", "LT3") else [])
        ind = jalur("EA", [sel_shaft(ks, s, SLOT[s]["EA"]) for s in sh], beban, lebar * 60.0 + mahal)
        keluar["term"] += [("EA", c, info[c], beban[c]) for c in beban if c in ind]
        q = keluar["sis"]["EA"]["q"]
        for c in ind:
            x, y = ks.xy(c)
            lebar |= ks.titik_di((x, y, x, y), duct(q[c], H) / 2 + .12)
    bebas = ~lebar             # titik turun menembus lapis duct hanya di luar duct
    # --- FCU (air dingin) atau VRF di LT3 barat; badan 0,84 m harus bebas dari duct
    p = np.pad(lebar, 1)
    dekat = np.logical_or.reduce([p[1 + a:p.shape[0] - 1 + a, 1 + b:p.shape[1] - 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1)])
    luang = bebas & ~dekat
    chw, ref, info = {}, {}, {}
    for i in hidup:
        n = ruang[i]["nama"]
        if any(k in n for k in ("Toilet", "Spoelhoek", "Ruang AHU", "Shaft", "Gudang", "Kamar operasi", "Isolasi", "Sirkulasi", "CSSD", "Koridor")):
            continue
        for c in ambil(sebar(ks, milik, i, luang & lega(.47), 6.5, .62), .47):
            if lt == "LT3" and any(k in n for k in ("Kantor", "Aula", "rapat")) or n == "Ruang server":
                ref[c] = 6.0
            else:
                chw[c] = 5.0 if lt in ("LT4", "LT5", "LT6") else 6.0      # kW per unit [Asumsi]
            info[c] = i
    # --- lampu dan detektor
    for i in hidup:
        for c in ambil(sebar(ks, milik, i, lega(.3) & (bebas | (plafon[i] < z0 + 2.9)), 3.2), .3):
            keluar["term"].append(("PNR", c, i, 0.036))
        for c in ambil(sebar(ks, milik, i, lega(.06) & (bebas | (plafon[i] < z0 + 2.9)), 8.5, .42), .06):
            keluar["term"].append(("DA", c, i, 0))
    # --- sprinkler: jarak kepala maks 4,6 m (bahaya ringan) [Asumsi NFPA 13]
    beban = {}
    for i in hidup:
        if any(k in ruang[i]["nama"] for k in ("MRI", "Ruang server")):
            continue
        for c in ambil(sebar(ks, milik, i, bebas & lega(.17), 4.4), .17):
            beban[c] = 1.0
            info[c] = i
    if lt == "LT1":
        beban[sel_shaft(ks, "SH-2", SLOT["SH-2"]["SPR"])] = 500.0       # kepala lantai atas (perkiraan jumlah, hanya untuk ukuran)
    ind = jalur("SPR", [ks.sel(MASUK["SPR"], 74.8)] if lt == "LT1" else [sel_shaft(ks, "SH-2", SLOT["SH-2"]["SPR"])], beban)
    beban.pop(sel_shaft(ks, "SH-2", SLOT["SH-2"]["SPR"]), None)
    keluar["term"] += [("SPR", c, info[c], 1) for c in beban if c in ind]
    for kode, x, y, *px in AHU.get(lt, []):
        m = ks.titik_di((x - px[0] / 2, y - px[1] / 2, x + px[0] / 2, y + px[1] / 2), -.1) & np.isfinite(biaya)
        m = m & bebas if (m & bebas).any() else m
        c = int(np.argmin(np.where(m, np.hypot(ks.X - x, ks.Y - y), 1e9)))
        chw[c] = {"M-13": 95.0, "M-14": 90.0, "M-15": 40.0}[kode[:4]]   # kW koil [Asumsi]
        info[c] = kode
    keluar["chw"], keluar["ref"], keluar["info"] = chw, ref, info
    # --- air bersih dan air limbah
    keluar["ab"] = {c: 1.0 for c, *_ in basah}
    for c, i, jenis in basah:
        info[c] = i
        keluar["term"].append((jenis, c, i, 1.0))
    # --- gas medik
    gm = {}
    for i in hidup:
        n = cari(GAS, ruang[i]["nama"])
        if n:
            for c in ambil(tepi(ks, ruang, milik, i, bebas & lega(.52), n, 1.1), .5):
                gm[c] = 10.0      # L/menit per titik [Asumsi]
                info[c] = i
                keluar["term"].append(("GM", c, i, 10.0))
    if gm:
        if lt == "LT1":
            gm[sel_shaft(ks, "SH-3", 0)] = 1500.0                       # titik LT2-LT6 (perkiraan)
        jalur("GM", [ks.sel(MASUK["GM"], 74.8)] if lt == "LT1" else [sel_shaft(ks, "SH-3", 0)], gm)
    # --- listrik: panel per zona dan rak kabel sepanjang selasar
    lis = {}
    kor = [i for i in hidup if ruang[i]["nama"].startswith("Sirkulasi")]
    for i in kor:
        for c in sebar(ks, milik, i, bebas & lega(.2), 14.0):
            lis[c] = 0.0
    for i in hidup:
        if any(k in ruang[i]["nama"] for k in ("Ruang AHU", "Nurse", "Radiologi: ruang kontrol", "Ruang server", "CSSD", "Kantor", "gizi", "Farmasi pusat", "Laboratorium", "Resus")):
            for c in ambil(tepi(ks, ruang, milik, i, bebas & lega(.4), 1), .4):
                lis[c] = 25.0      # kVA per panel [Asumsi]
                info[c] = i
                keluar["term"].append(("LP", c, i, 25.0))
    if lt == "LT1":
        lis[sel_shaft(ks, "SH-1", 0)] = 1500.0
    jalur("LIS", [ks.sel(MASUK["LIS"], 74.8)] if lt == "LT1" else [sel_shaft(ks, "SH-1", 0)], lis)
    # hidran gedung di dekat tangga
    for i, r in enumerate(ruang):
        if r["nama"].startswith("Tangga"):
            x, y = (r["b"][0] + r["b"][3]) / 2, (r["b"][1] + r["b"][4]) / 2
            m = np.where(bebas & lega(.4) & (milik >= 0), np.hypot(ks.X - x, ks.Y - y), 1e9)
            c = int(np.argmin(m))
            ambil([c], .4)
            keluar["term"].append(("HYD", c, i, 0))
    keluar.update(ks=(12, 27, 84, 75), z0=z0, soffit=soffit, H=H, plafon=plafon, ruang_nama=[r["nama"] for r in ruang], ruang_no=[r["no"] for r in ruang],
                  biaya=biaya, lebar=lebar, luas_ruang=luas)
    hindar = np.zeros(ks.X.shape, bool)         # badan FCU dan pipa turun kepala sprinkler
    for c in [*chw, *ref]:
        x, y = ks.xy(c)
        hindar |= ks.titik_di((x, y, x, y), .62)
    for t in keluar["term"]:
        if t[0] in ("SPR", "GM", "WT", "WC"):
            hindar.ravel()[t[1]] = True
    keluar["hindar"] = hindar
    return keluar


def jalur_tunda(arg):
    """Pipa yang bebannya bergantung lantai lain (air dingin, air bersih, air limbah), setelah semua lantai selesai."""
    hasil, sis, akar, beban, duct_mahal = arg
    ks = Kisi(*hasil["ks"])
    b = hasil["biaya"].copy()
    if duct_mahal:
        b = b + hasil["lebar"] * 60.0 + hasil["hindar"] * 15.0
    for x0, x1, y0, y1, *_ in SHAFT.values():
        m = ks.kotak((x0, y0, x1, y1), 0)
        if any(m.ravel()[c] for c in [*akar, *beban]):
            b[m & ~np.isfinite(b)] = 6.0
    ind, gagal = rute(ks, b, akar, list(beban))
    q, anak = debit_pohon(ind, beban)
    return hasil["lt"], sis, {"induk": ind, "q": q, "anak": dict(anak), "gagal": len(gagal), "akar": akar}


# ------------------------------------------------------------------ alat (bentuk sederhana tetapi bukan kotak tunggal)
def b_ahu(x, y, px, py, z, tinggi=2.2):
    """AHU: rangka dudukan, badan bersekat, pintu servis, kipas; panjang = sisi terpanjang."""
    x0, y0 = x - px / 2, y - py / 2
    p = [("k", x0, y0, z + .05, x0 + px, y0 + py, z + .15), ("k", x0, y0, z + .15, x0 + px, y0 + py, z + tinggi)]
    n = 4
    for i in range(1, n):
        if px > py:
            s = x0 + px * i / n
            p.append(("k", s - .02, y0 - .02, z + .15, s + .02, y0 + py + .02, z + tinggi + .02))
        else:
            s = y0 + py * i / n
            p.append(("k", x0 - .02, s - .02, z + .15, x0 + px + .02, s + .02, z + tinggi + .02))
    for i in range(n):
        if px > py:
            s = x0 + px * (i + .5) / n
            p.append(("k", s - .22, y0 - .04, z + .4, s + .22, y0, z + tinggi - .3))
        else:
            s = y0 + py * (i + .5) / n
            p.append(("k", x0 - .04, s - .22, z + .4, x0, s + .22, z + tinggi - .3))
    return p


def b_pompa(x, y, z, L=1.4):
    return [("k", x - L / 2, y - .3, z, x + L / 2, y + .3, z + .15), ("p", "x", x - L * .42, y, z + .5, L * .45, .2), ("p", "x", x + .03, y, z + .5, L * .12, .07),
            ("p", "x", x + L * .16, y, z + .5, .16, .27), ("p", "z", x + L * .22, y, z + .5, .5, .07)]


def b_lemari(x, y, z, px, py, h, n):
    """Panel listrik atau UPS: n lemari berjajar dengan celah dan kaki."""
    p = [("k", x - px / 2, y - py / 2, z, x + px / 2, y + py / 2, z + .1)]
    for i in range(n):
        if px >= py:
            a = x - px / 2 + px * i / n
            p += [("k", a + .01, y - py / 2 + .02, z + .1, a + px / n - .01, y + py / 2, z + h), ("k", a + px / n - .12, y - py / 2 - .01, z + h * .5, a + px / n - .09, y - py / 2 + .02, z + h * .62)]
        else:
            a = y - py / 2 + py * i / n
            p += [("k", x - px / 2 + .02, a + .01, z + .1, x + px / 2, a + py / n - .01, z + h), ("k", x - px / 2 - .01, a + py / n - .12, z + h * .5, x - px / 2 + .02, a + py / n - .09, z + h * .62)]
    return p


def b_trafo(x, y, z):
    p = [("k", x - 1.1, y - .7, z, x + 1.1, y + .7, z + .15), ("k", x - 1.0, y - .35, z + .15, x + 1.0, y + .35, z + .4), ("k", x - 1.0, y - .35, z + 1.7, x + 1.0, y + .35, z + 1.95)]
    return p + [("p", "z", x + i * .68, y, z + .4, 1.3, .3) for i in (-1, 0, 1)]


def b_genset(x, y, z):
    return [("k", x - 3.25, y - 1.0, z, x + 3.25, y + 1.0, z + .35), ("k", x - 1.6, y - .65, z + .35, x + 1.4, y + .65, z + 1.7), ("p", "x", x + 1.4, y, z + 1.05, 1.5, .6),
            ("k", x - 3.2, y - 1.1, z + .35, x - 1.8, y + 1.1, z + 2.5), ("k", x - 3.25, y - .95, z + .5, x - 3.2, y + .95, z + 2.35), ("p", "x", x - 1.4, y - .35, z + 1.95, 2.4, .2),
            ("k", x + 2.2, y - .3, z + 1.6, x + 2.9, y + .3, z + 2.1)]


def b_tangki_tegak(x, y, z, r, h):
    p = [("k", x - r - .8, y - r - .8, z - .3, x + r + .8, y + r + .8, z), ("p", "z", x, y, z + .7, h - .7, r), ("p", "z", x, y, z + h, .15, r * .7)]
    return p + [("k", x + sx * r * .72 - .08, y + sy * r * .72 - .08, z, x + sx * r * .72 + .08, y + sy * r * .72 + .08, z + .9) for sx in (-1, 1) for sy in (-1, 1)]


def b_kipas(x, y, z):
    return [("k", x - .6, y - .6, z, x + .6, y + .6, z + .25), ("p", "z", x, y, z + .25, .45, .42), ("p", "z", x, y, z + .7, .12, .55)]


def b_vrf(x, y, z):
    return [("k", x - .4, y - .95, z + .1, x + .4, y + .95, z + 1.65), ("k", x - .35, y - .9, z, x + .35, y + .9, z + .1), ("p", "z", x, y - .45, z + 1.65, .08, .34), ("p", "z", x, y + .45, z + 1.65, .08, .34)]


def b_terminal(jenis, x, y, zc, zatas):
    """Terminal di plafon zc; leher/pipa turun dari zatas."""
    if jenis in ("SA", "EA"):
        s = .3 if jenis == "SA" else .2
        return [("k", x - s, y - s, zc - .03, x + s, y + s, zc), ("k", x - s * .55, y - s * .55, zc - .045, x + s * .55, y + s * .55, zc - .03), ("k", x - .1, y - .1, zc, x + .1, y + .1, max(zatas, zc + .05))]
    if jenis == "SPR":
        return [("p", "z", x, y, zc - .02, max(zatas - zc + .02, .05), .0134), ("p", "z", x, y, zc - .03, .012, .04), ("p", "z", x, y, zc - .075, .006, .03)]
    if jenis == "PNR":
        return [("k", x - .3, y - .3, zc - .02, x + .3, y + .3, zc + .05)]
    if jenis == "DA":
        return [("p", "z", x, y, zc - .025, .03, .055), ("p", "z", x, y, zc - .055, .03, .035)]
    if jenis == "FCU":
        return [("k", x - .47, y - .47, zc - .03, x + .47, y + .47, zc), ("k", x - .42, y - .42, zc, x + .42, y + .42, zc + .20)]
    raise KeyError(jenis)


def b_wc(x, y, z):
    return [("p", "z", x, y, z, .38, .17), ("k", x - .19, y - .24, z + .36, x + .19, y + .24, z + .42), ("k", x - .2, y + .2, z + .36, x + .2, y + .36, z + .8)]


def b_wastafel(x, y, z):
    return [("k", x - .28, y - .22, z + .72, x + .28, y + .22, z + .86), ("p", "z", x, y, z, .72, .07), ("p", "z", x, y + .15, z + .86, .16, .015)]


# ------------------------------------------------------------------ rakit semua lantai
def pilih_paralel(fn, arg):
    with multiprocessing.Pool(min(len(arg), max(2, multiprocessing.cpu_count() - 4))) as p:
        return p.map(fn, arg, chunksize=1)


def ukur_sis(sis, H=.2):
    if sis in ("SA", "EA"):
        return lambda q: duct(q, H)
    if sis in ("CHWS", "CHWR"):
        return lambda q: dn(q / 23.05, 1.8 if q < 400 else 2.6, 25, 200)     # kW -> L/s, dT 5,5 K
    if sis == "REF":
        return lambda q: 25 if q <= 40 else 40
    if sis == "AB":
        return lambda q: dn(.25 * math.sqrt(q), 1.5, 20)
    if sis == "AK":
        return lambda q: 50 if q <= 1 else 80 if q <= 4 else 100 if q <= 60 else 150
    if sis == "SPR":                                    # pipa kecil menurut jumlah kepala; utama DN80 dihitung hidraulik [Asumsi]
        return lambda q: next(d for n, d in ((2, 25), (3, 32), (5, 40), (10, 50), (30, 65), (1e9, 80)) if q <= n)
    if sis == "GM":
        return lambda q: 15 if q <= 40 else 20 if q <= 200 else 25
    return lambda q: .30 if q <= 200 else .40           # LIS: lebar rak kabel


def debit_teks(sis, q):
    if sis in ("SA", "EA"):
        return {"debit_m3_s": round(q, 3)}
    if sis in ("CHWS", "CHWR"):
        return {"debit_L_s": round(q / 23.05, 2), "beban_kW": round(q, 1)}
    if sis == "AB":
        return {"debit_L_s": round(.25 * math.sqrt(q), 2)}
    if sis == "SPR":
        return {"jumlah_kepala": int(q)}
    if sis == "GM":
        return {"debit_L_menit": round(q, 1)}
    if sis == "LIS":
        return {"beban_kVA": round(q, 1)}
    if sis == "AK":
        return {"unit_alat": round(q, 1)}
    return {"beban_kW": round(q, 1)}


KELAS_RUAS = {"SA": ("IfcDuctSegment", "RIGIDSEGMENT"), "EA": ("IfcDuctSegment", "RIGIDSEGMENT"), "LIS": ("IfcCableCarrierSegment", "CABLETRAYSEGMENT")}
BAHAN_PIPA = {"CHWS": "Baja hitam isolasi", "CHWR": "Baja hitam isolasi", "REF": "Tembaga", "AB": "PPR", "AK": "PVC", "SPR": "Baja hitam Sch 40", "GM": "Tembaga medis", "HE": "Baja tahan karat"}


def rakit(d):
    t0 = time.time()
    L = {h["lt"]: h for h in pilih_paralel(kerja_lantai, [(d, lt) for lt in LANTAI])}
    ks = Kisi(12, 27, 84, 75)
    ss = lambda s, k: sel_shaft(ks, s, SLOT[s][k])  # noqa: E731
    print(f"  jalur tahap 1 {time.time() - t0:.0f} s", flush=True)
    # beban lintas lantai
    tot = lambda lt: sum(L[lt]["chw"].values())  # noqa: E731
    kerja = []
    for lt in LANTAI:
        kerja.append((L[lt], "CHWS", [ss("SH-2", "CHW")], L[lt]["chw"], False))
    kerja.append((L["LT3"], "REF", [ss("SH-1", "REF")], L["LT3"]["ref"], False))
    if L["LT1"]["ref"]:
        kerja.append((L["LT1"], "REF", [ss("SH-5", "REF")], L["LT1"]["ref"], False))
    n_ab = {lt: float(len(L[lt]["ab"])) for lt in LANTAI}
    for lt in ("LT4", "LT5", "LT6", "LT3", "LT1"):
        akar = [ss("SH-2", "AB")] + ([ss("SH-5", "AB")] if lt in ("LT1", "LT3") else [])
        kerja.append((L[lt], "AB", akar, L[lt]["ab"], False))
    kerja.append((L["LT2"], "AB", [ss("LB-2", "AB")], {**L["LT2"]["ab"], ss("SH-2", "AB"): sum(n_ab[x] for x in ("LT1", "LT4", "LT5", "LT6")), ss("SH-5", "AB"): n_ab["LT3"] + n_ab["LT1"] * .4}, False))
    for bawah, atas in zip(LANTAI, LANTAI[1:]):       # limbah lantai atas dikumpulkan di rongga plafon lantai bawah
        if bawah == "LT1":
            continue
        akar = [ss("SH-2", "AK"), ss("SH-3", "AK"), ss("SH-1", "AK")] + ([ss("SH-5", "AK")] if bawah in ("LT2", "LT3") else [])
        kerja.append((L[bawah], "AK", akar, L[atas]["ab"], True))
    nk = sum(n_ab[x] for x in LANTAI[2:])
    kerja.append((L["LT1"], "AK", [ks.sel(*KELUAR_AK)], {**L["LT2"]["ab"], **{ss(x, "AK"): nk / 4 for x in ("SH-1", "SH-2", "SH-3", "SH-5")}}, True))
    for lt, sis, h in pilih_paralel(jalur_tunda, kerja):
        L[lt]["sis"][sis] = h
        if sis == "CHWS":
            L[lt]["sis"]["CHWR"] = h
    print(f"  jalur tahap 2 {time.time() - t0:.0f} s", flush=True)

    M = Model()
    z_lapis, peta = {}, {}
    for lt in LANTAI:
        h = L[lt]
        z = h["soffit"] - .012
        for sis in LAPIS:
            if sis == "SA":
                z_lapis[lt, "SA"] = z_lapis[lt, "EA"] = z - h["H"] / 2
                z_lapis[lt, "AK"] = z - .075
                h["dasar"] = z - h["H"]
                continue
            if sis not in h["sis"]:
                z_lapis[lt, sis] = z
                continue
            q = h["sis"][sis]["q"]
            t = .05 if sis == "LIS" else max(PIPA[ukur_sis(sis)(v)] for c, v in q.items())
            z_lapis[lt, sis] = round(z - t / 2, 4)
            if sis == "GM" or (sis == "CHWS" and "REF" in h["sis"]):
                pass
            z -= t + .012
        z_lapis[lt, "REF"] = z_lapis[lt, "CHWS"]
    for lt in LANTAI:
        h = L[lt]
        for sis, s in h["sis"].items():
            _, _, _, gx, gy = SISTEM[sis]
            uk, zs = ukur_sis(sis, h["H"]), z_lapis[lt, sis]
            ruas, simpul = ruas_pohon(s["induk"], s["q"], s["anak"], uk)
            sel = {}
            for a, z, u, q in ruas:
                (xa, ya), (xz, yz) = ks.xy(a), ks.xy(z)
                A, Z = (xa + gx, ya + gy, zs), (xz + gx, yz + gy, zs)
                hulu = sel.get(a)
                if sis in ("SA", "EA"):
                    v = q / (u * h["H"])
                    i = M.balok(sis, A, Z, u, h["H"], lt, f"{sis}-Duct {u * 1000:.0f}x{h['H'] * 1000:.0f}", *KELAS_RUAS[sis], hulu, kecepatan_m_s=round(v, 2), **debit_teks(sis, q))
                elif sis == "LIS":
                    i = M.balok(sis, A, Z, u, .05, lt, f"LIS-Rak kabel {u * 1000:.0f}x50", *KELAS_RUAS[sis], hulu, **debit_teks(sis, q))
                else:
                    i = M.pipa(sis, A, Z, u, lt, BAHAN_PIPA[sis], hulu=hulu, **debit_teks(sis, q))
                lang = (1 if z > a else -1) * (1 if abs(z - a) < ks.nx else ks.nx)
                for c in range(a, z + lang, lang):
                    if c != a or c not in sel:
                        sel[c] = i
            for c in simpul:                                # belokan, cabang, pengecil
                x, y = ks.xy(c)
                u = uk(s["q"][c])
                n = len(s["anak"][c])
                jn = "JUNCTION" if n > 1 else "BEND" if s["anak"][c][0] - c != c - s["induk"][c] else "TRANSITION"
                if sis in ("SA", "EA"):
                    e = u / 2 + .02
                    M.tambah(sis, "IfcDuctFitting", jn, f"{sis}-Sambungan {u * 1000:.0f}", lt, [("k", x - e, y - e, zs - h["H"] / 2 - .005, x + e, y + e, zs + h["H"] / 2 + .005)], sel.get(c))
                elif sis == "LIS":
                    M.tambah(sis, "IfcCableCarrierFitting", {"JUNCTION": "TEE", "BEND": "BEND", "TRANSITION": "REDUCER"}[jn], "LIS-Sambungan rak", lt, [("k", x - u / 2, y - u / 2, zs - .027, x + u / 2, y + u / 2, zs + .006)], sel.get(c))
                else:
                    r = PIPA[u] / 2 + .006
                    M.tambah(sis, "IfcPipeFitting", jn, f"{sis}-Sambungan DN{u}", lt, [("p", "x", x + gx - r * 1.5, y + gy, zs, r * 3, r), ("p", "y", x + gx, y + gy - r * 1.5, zs, r * 3, r)], sel.get(c))
            peta[lt, sis] = sel
    # ---------------- terminal
    nomor = collections.Counter()
    for lt in LANTAI:
        h = L[lt]
        zc = lambda i: h["plafon"][i]  # noqa: E731,B023
        for jenis, c, i, beban in h["term"]:
            x, y = ks.xy(c)
            rg = {"ruang": h["ruang_no"][i], "nama_ruang": h["ruang_nama"][i]}
            hulu = peta.get((lt, {"WC": "AB", "WT": "AB", "LP": "LIS"}.get(jenis, jenis)), {}).get(c)
            if jenis in ("SA", "EA"):
                M.tambah(jenis, "IfcAirTerminal", "DIFFUSER" if jenis == "SA" else "GRILLE", "SA-Difuser 600x600" if jenis == "SA" else "EA-Gril buang 400x400", lt,
                         b_terminal(jenis, x, y, zc(i), h["dasar"]), hulu, debit_m3_s=round(beban, 3), **rg)
            elif jenis == "SPR":
                M.tambah("SPR", "IfcFireSuppressionTerminal", "SPRINKLER", "SPR-Kepala pendent DN15 68C", lt, b_terminal("SPR", x, y + .12, zc(i), z_lapis[lt, "SPR"]), hulu, **rg)
            elif jenis == "PNR":
                M.tambah("PNR", "IfcLightFixture", "DIRECTIONSOURCE", "PNR-Panel LED 600x600 36 W", lt, b_terminal("PNR", x, y, zc(i), 0), None, daya_W=36, **rg)
            elif jenis == "DA":
                M.tambah("DA", "IfcSensor", "SMOKESENSOR", "DA-Detektor asap", lt, b_terminal("DA", x, y, zc(i), 0), None, **rg)
            elif jenis in ("WC", "WT"):
                gx, gy = SISTEM["AB"][3:]
                t = M.tambah("AB", "IfcSanitaryTerminal", "TOILETPAN" if jenis == "WC" else "WASHHANDBASIN", "AB-Kloset duduk" if jenis == "WC" else "AB-Wastafel", lt, (b_wc if jenis == "WC" else b_wastafel)(x, y, h["z0"] + .05), hulu, **rg)
                M.pipa("AB", (x + gx, y + gy, h["z0"] + (.8 if jenis == "WC" else .9)), (x + gx, y + gy, z_lapis[lt, "AB"]), 20, lt, "PPR", hulu=hulu, hilir=t, **debit_teks("AB", 1))
                gx, gy = SISTEM["AK"][3:]
                bw = LANTAI[LANTAI.index(lt) - 1] if lt != "LT1" else None
                zb = z_lapis[bw, "AK"] if bw else 10.6
                M.pipa("AK", (x + gx, y + gy, zb), (x + gx, y + gy, h["z0"] + .1), 100 if jenis == "WC" else 50, bw or "LT1", "PVC", hulu=t, unit_alat=1)
            elif jenis == "GM":
                gx, gy = SISTEM["GM"][3:]
                t = M.tambah("GM", "IfcValve", "GASTAP", "GM-Panel kepala tempat tidur O2", lt, [("k", x - .5 + gx, y - .06, h["z0"] + 1.35, x + .5 + gx, y + .06, h["z0"] + 1.55), ("p", "z", x + gx, y, h["z0"] + 1.3, .05, .02)], hulu, **rg)
                M.pipa("GM", (x + gx, y + gy, h["z0"] + 1.55), (x + gx, y + gy, z_lapis[lt, "GM"]), 15, lt, "Tembaga medis", hulu=hulu, hilir=t, debit_L_menit=beban)
            elif jenis == "LP":
                M.tambah("LIS", "IfcElectricDistributionBoard", "DISTRIBUTIONBOARD", "LIS-Panel distribusi lantai", lt, b_lemari(x, y, h["z0"] + .05, .8, .3, 1.9, 1), hulu, beban_kVA=beban, **rg)
                M.balok("LIS", (x, y, h["z0"] + 1.95), (x, y, z_lapis[lt, "LIS"]), .2, .05, lt, "LIS-Rak kabel 200x50", *KELAS_RUAS["LIS"], hulu)
            elif jenis == "HYD":
                M.tambah("SPR", "IfcFireSuppressionTerminal", "HOSEREEL", "SPR-Kotak hidran gedung", lt, [("k", x - .4, y - .12, h["z0"] + .7, x + .4, y + .12, h["z0"] + 1.7), ("k", x - .37, y - .13, h["z0"] + .73, x + .37, y - .12, h["z0"] + 1.67)], None, **rg)
        for beban, sis, kode in ((h["chw"], "CHWS", "FCU"), (h["ref"], "REF", "VRF")):
            for c, kw in beban.items():
                i = h["info"][c]
                x, y = ks.xy(c)
                if isinstance(i, str):                      # koil AHU
                    ujung, z1 = None, h["z0"] + 2.28
                else:
                    ujung = M.tambah("CHWS" if kode == "FCU" else "REF", "IfcUnitaryEquipment", "SPLITSYSTEM" if kode == "VRF" else "AIRCONDITIONINGUNIT", f"{sis}-{kode} kaset {kw:.0f} kW", lt, b_terminal("FCU", x, y, zc(i), 0),
                                     peta.get((lt, sis), {}).get(c), beban_kW=kw, ruang=h["ruang_no"][i], nama_ruang=h["ruang_nama"][i])
                    z1 = zc(i) + .20
                for s2 in ((sis, "CHWR") if sis == "CHWS" else (sis,)):
                    gx, gy = SISTEM[s2][3:]
                    M.pipa(s2, (x + gx, y + gy, z1), (x + gx, y + gy, z_lapis[lt, s2]), ukur_sis(s2)(kw), lt, BAHAN_PIPA[s2], hulu=peta.get((lt, s2), {}).get(c), hilir=ujung, **debit_teks(s2, kw))
        # --- AHU lantai + duct tegak
        for kode, x, y, px, py in AHU.get(lt, []):
            a = ks.sel(x + (px / 2 - .5 if px > py else 0), y + (py / 2 - .5 if py > px else 0))
            q = h["sis"]["SA"]["q"][a]
            i = M.tambah("SA", "IfcUnitaryEquipment", "AIRHANDLER", f"{kode} AHU", lt, b_ahu(x, y, px, py, h["z0"] + .05), None, debit_m3_s=round(q, 2), tag=kode)
            if q > 0:
                w = min(duct(q, .5), 1.6)
                ax, ay = ks.xy(a)
                M.balok("SA", (ax, ay, h["z0"] + 2.25), (ax, ay, h["dasar"]), w, .5, lt, f"SA-Duct {w * 1000:.0f}x500", *KELAS_RUAS["SA"], i, debit_m3_s=round(q, 3), kecepatan_m_s=round(q / w / .5, 2))
    tegak(M, L, ks, z_lapis, peta, ss)
    atap(M, L, ks, z_lapis, ss)
    halaman(M, L, d, ks, z_lapis, ss)
    utilitas(M)
    selaras(M, d)
    return M, L, z_lapis


def tegak(M, L, ks, zl, peta, ss):
    """Pipa dan duct tegak di shaft, dipecah per lantai."""
    def naik(sis, shaft, slot, awal, akhir, ukuran, geser=True, z_awal=None, z_akhir=None, **data):
        c = sel_shaft(ks, shaft, slot)
        x, y = ks.xy(c)
        gx, gy = SISTEM[sis][3:] if geser else (0, 0)
        i0, i1 = LANTAI.index(awal), LANTAI.index(akhir)
        hulu = peta.get((awal, sis), {}).get(c)
        z = z_awal if z_awal is not None else zl[awal, sis]
        for i in range(i0, i1 + 1):
            lt = LANTAI[i]
            z2 = z_akhir if i == i1 and z_akhir is not None else zl[lt, sis] if i == i1 else ELEV[ATAS[lt]]
            if z2 - z < .05:
                z = max(z, z2)
                continue
            if isinstance(ukuran, tuple):
                kls = KELAS_RUAS[sis]
                hulu = M.balok(sis, (x + gx, y + gy, z), (x + gx, y + gy, z2), *ukuran, lt, f"{sis}-{'Rak kabel' if sis == 'LIS' else 'Duct'} {ukuran[0] * 1000:.0f}x{ukuran[1] * 1000:.0f}", *kls, hulu, tegak=True, **data)
            else:
                hulu = M.pipa(sis, (x + gx, y + gy, z), (x + gx, y + gy, z2), ukuran, lt, BAHAN_PIPA[sis], hulu=hulu, tegak=True, **data)
            z = z2
    S = SLOT
    kw = {lt: sum(L[lt]["chw"].values()) for lt in LANTAI}
    for s in ("CHWS", "CHWR"):
        slot = S["SH-2"]["CHW" if s == "CHWS" else "CHWR"]
        for awal, akhir, q in (("LT1", "LT2", kw["LT1"]), ("LT2", "LT3", kw["LT1"] + kw["LT2"]), ("LT3", "LT6", kw["LT4"] + kw["LT5"] + kw["LT6"])):
            naik(s, "SH-2", slot, awal, akhir, dn(q / 23.05, 2.4), **debit_teks(s, q))
        if s == "CHWR":                                        # pohon balik berakar di sel suplai: sambung ke pipa tegak balik
            (xa, ya), (xb, _) = ks.xy(ss("SH-2", "CHW")), ks.xy(sel_shaft(ks, "SH-2", slot))
            for lt in LANTAI:
                M.pipa(s, (xa + SISTEM[s][3], ya + SISTEM[s][4], zl[lt, s]), (xb + SISTEM[s][3], ya + SISTEM[s][4], zl[lt, s]), dn(kw[lt] / 23.05, 2.4), lt, BAHAN_PIPA[s])
    naik("LIS", "SH-1", 0, "LT1", "LT6", (.3, .1))
    naik("SPR", "SH-2", S["SH-2"]["SPR"], "LT1", "LT6", 100)
    naik("GM", "SH-3", 0, "LT1", "LT6", 25)
    nab = {lt: len(L[lt]["ab"]) for lt in LANTAI}
    naik("AB", "SH-2", S["SH-2"]["AB"], "LT1", "LT6", 80, **debit_teks("AB", sum(nab.values())))
    naik("AB", "SH-5", S["SH-5"]["AB"], "LT1", "LT3", 50, **debit_teks("AB", nab["LT3"]))
    naik("AB", "LB-2", 0, "LT2", "LT2", 100, z_akhir=22.3)
    for s, akhir in (("SH-1", "LT5"), ("SH-2", "LT5"), ("SH-3", "LT5"), ("SH-5", "LT3")):
        naik("AK", s, S[s]["AK"], "LT1", akhir, 150)
    naik("REF", "SH-1", 14, "LT3", "LT3", 40, z_akhir=26.6)
    for s, akhir, za in (("SH-1", "LT6", 38.95), ("SH-3", "LT6", 38.95), ("SH-5", "LT3", 26.5)):
        q = sum(L[lt]["sis"]["EA"]["q"].get(ss(s, "EA"), 0) for lt in LANTAI if "EA" in L[lt]["sis"])
        t = .75 if q > 3 else .5
        w = duct(q, t)
        naik("EA", s, S[s]["EA"], "LT1", akhir, (w, t), z_akhir=za, debit_m3_s=round(q, 2), kecepatan_m_s=round(q / w / t, 1))
    q = sum(L[lt]["sis"]["EA"]["q"].get(ss("SH-2", "EA"), 0) for lt in ("LT1", "LT2", "LT3"))
    naik("EA", "SH-2", S["SH-2"]["EA"], "LT1", "LT6", (.6, .4), z_akhir=38.95, debit_m3_s=round(q, 2), kecepatan_m_s=round(q / .24, 1))
    # LT2 disuplai dari AHU LT3 (SH-4) dan AHU atap podium (SH-7)
    for shaft, slot, z2, w, h in (("SH-7", 7, 22.5, 1.6, .8), ("SH-4", 10, 24.2, 1.6, .8), ("SH-4", 31, 24.2, 1.6, .8)):
        q = L["LT2"]["sis"]["SA"]["q"].get(sel_shaft(ks, shaft, slot), 0)
        naik("SA", shaft, slot, "LT2", "LT3", (w, h), z_akhir=z2, debit_m3_s=round(q, 2), kecepatan_m_s=round(q / w / h, 1))


def atap(M, L, ks, zl, ss):
    """Alat atap podium (LT3 di IFC), ruang AHU LT3, atap LT3 barat, dan atap menara."""
    z = 22.0
    # AHU ruang operasi dan CSSD/lab: data alat menaruhnya di LT3 x 63-83 (kini dapur dan laundry), diusulkan ke atap podium
    x7, y7 = ks.xy(ss("SH-7", "SA"))
    kepala = M.balok("SA", (46.0, 53.0, 22.75), (74.6, 53.0, 22.75), 1.2, .5, "LT3", "SA-Duct 1200x500", *KELAS_RUAS["SA"])
    for i in range(4):
        x = 64.2 + 3.1 * i
        a = M.tambah("SA", "IfcUnitaryEquipment", "AIRHANDLER", f"M-10-{i + 1} AHU ruang operasi HEPA", "LT3", b_ahu(x, 57.6, 2.2, 5.2, z + .1, 2.3), None, tag=f"M-10-{i + 1}")
        M.balok("SA", (x, 55.0, 22.75), (x, 53.6, 22.75), .6, .5, "LT3", "SA-Duct 600x500", *KELAS_RUAS["SA"], a)
    for i in range(3):
        x = 47.0 + 3.2 * i
        a = M.tambah("SA", "IfcUnitaryEquipment", "AIRHANDLER", f"M-12-{i + 1} AHU CSSD, lab, hemodialisis", "LT3", b_ahu(x, 56.6, 1.8, 4.0, z + .1), None, tag=f"M-12-{i + 1}")
        M.balok("SA", (x, 54.6, 22.75), (x, 53.6, 22.75), .6, .5, "LT3", "SA-Duct 600x500", *KELAS_RUAS["SA"], a)
    M.tambah("SA", "IfcDuctFitting", "JUNCTION", "SA-Sambungan 1600", "LT3", [("k", x7 - .82, 52.38, 22.48, x7 + .82, 53.62, 23.02)], kepala)
    x4 = [ks.xy(sel_shaft(ks, "SH-4", s)) for s in (10, 31)]
    for i in range(4):                                       # M-11 di ruang AHU LT3
        x = 47.2 + 3.3 * i
        a = M.tambah("SA", "IfcUnitaryEquipment", "AIRHANDLER", f"M-11-{i + 1} AHU ICU, HCU, NICU, isolasi", "LT3", b_ahu(x, 46.5, 2.0, 4.6, 21.95), None, tag=f"M-11-{i + 1}")
        M.balok("SA", (x, 45.4, 24.15), (x, 45.4, 24.23), .6, .5, "LT3", "SA-Duct 600x500", *KELAS_RUAS["SA"], a)
    M.balok("SA", (46.8, 45.4, 24.4), (x4[1][0] + .6, 45.4, 24.4), 1.2, .35, "LT3", "SA-Duct 1200x350", *KELAS_RUAS["SA"])
    for (x, y) in x4:
        M.balok("SA", (x, 45.4, 24.4), (x, y, 24.4), 1.2, .35, "LT3", "SA-Duct 1200x350", *KELAS_RUAS["SA"])
    # air dingin: chiller (y 63,5 ke utara) -> pipa induk y 61,6 -> pompa -> SH-7
    for s, y, zz in (("CHWS", 61.0, 22.6), ("CHWR", 61.4, 23.05)):
        gx, gy = SISTEM[s][3:]
        ind = M.pipa(s, (67.0, y, zz), (82.4, y, zz), 250, "LT3", BAHAN_PIPA[s], beban_kW=4923, catatan="4 x 350 TR")
        for i in range(4):
            x = 69.1 + 3.5 * i + (0 if s == "CHWS" else .8)
            M.pipa(s, (x, y, zz), (x, 63.5, zz), 150, "LT3", BAHAN_PIPA[s], hulu=ind, beban_kW=1231)
        xc, yc = ks.xy(sel_shaft(ks, "SH-2", SLOT["SH-2"]["CHW" if s == "CHWS" else "CHWR"]))   # ke SH-2 lewat dinding menara y 51
        zl3, xm = (25.0 if s == "CHWS" else 24.76), 45.4 + (0 if s == "CHWS" else .5)
        M.pipa(s, (xm, 51.6, zz), (xm, y, zz), 200, "LT3", BAHAN_PIPA[s], hulu=ind)
        M.pipa(s, (xm, 51.6, zz), (xm, 51.6, zl3), 200, "LT3", BAHAN_PIPA[s], hulu=ind, tegak=True)
        M.pipa(s, (xm, yc + gy, zl3), (xm, 51.6, zl3), 200, "LT3", BAHAN_PIPA[s], hulu=ind)
        M.pipa(s, (xc + gx, yc + gy, zl3), (xm, yc + gy, zl3), 200, "LT3", BAHAN_PIPA[s], hulu=ind)
        for i in range(7):                                    # koil AHU atap
            x = 64.2 + 3.1 * i if i < 4 else 47.0 + 3.2 * (i - 4)
            yb = 60.2 if i < 4 else 58.6
            xx = x + (-.3 if s == "CHWS" else .3)
            if i < 4:
                M.pipa(s, (xx, yb, zz), (xx, y, zz), 80, "LT3", BAHAN_PIPA[s], hulu=ind, beban_kW=140)
            else:
                M.pipa(s, (xx, yb, zz), (xx, y, zz), 65, "LT3", BAHAN_PIPA[s], hulu=ind, beban_kW=90)
        M.pipa(s, (45.2, y, zz), (67.0, y, zz), 200, "LT3", BAHAN_PIPA[s], hulu=ind)
        for i in range(4):                                    # pompa primer ke pipa induk
            x = 61.0 + 2.0 * i
            M.pipa(s, (x + (0 if s == "CHWS" else .5), y, zz), (x + (0 if s == "CHWS" else .5), 62.0, zz), 150, "LT3", BAHAN_PIPA[s], hulu=ind)
    # booster air bersih M-03 dan sambungan tangki atap ke LB-2
    xb, yb = ks.xy(ss("LB-2", "AB"))
    for i in range(3):
        M.tambah("AB", "IfcPump", "ENDSUCTION", f"M-03-{i + 1} Pompa booster 7,5 kW", "LT3", b_pompa(55.8, 67.6 + 1.1 * i, z + .1, 1.2), None, tag=f"M-03-{i + 1}")
    gx, gy = SISTEM["AB"][3:]
    M.pipa("AB", (xb + gx, yb + gy, 22.3), (59.95, yb + gy, 22.3), 100, "LT3", "PPR")
    M.pipa("AB", (56.6, yb + gy, 22.3), (xb + gx, yb + gy, 22.3), 100, "LT3", "PPR")
    M.pipa("AB", (56.6, 67.3, 22.3), (56.6, 70.2, 22.3), 100, "LT3", "PPR")
    # VRF di atap LT3 barat (taman atap) dan pipa refrigeran ke SH-1
    xr, yr = ks.xy(ss("SH-1", "REF"))
    gx, gy = SISTEM["REF"][3:]
    for i in range(6):
        y = 29.5 + 3.0 * i
        M.tambah("REF", "IfcUnitaryEquipment", "SPLITSYSTEM", f"M-05-{i + 1} Unit luar VRF", "LT4", b_vrf(13.6, y, 26.25), None, tag=f"M-05-{i + 1}")
        M.pipa("REF", (14.0, y, 26.6), (15.0, y, 26.6), 25, "LT4", "Tembaga")
    M.pipa("REF", (15.0, 29.5, 26.6), (15.0, 44.5, 26.6), 40, "LT4", "Tembaga")
    M.pipa("REF", (15.0, 35.2, 26.6), (xr + gx, 35.2, 26.6), 40, "LT4", "Tembaga", catatan="tembus dinding menara dan ruang AHU LT4 ke SH-1")
    M.pipa("REF", (xr + gx, 35.2, 26.6), (xr + gx, yr + gy, 26.6), 40, "LT4", "Tembaga")
    # kipas buang di atap menara (data alat M-06), di luar dek helipad x 35,35-68,65
    kipas = [("SH-1", 23.0), ("SH-1", 28.4), ("SH-2", 32.4), ("SH-3", 70.4), ("SH-3", 73.4), ("SH-3", 76.4)]
    for i, (s, x) in enumerate(kipas):
        xa, ya = ks.xy(ss(s, "EA"))
        f = M.tambah("EA", "IfcFan", "CENTRIFUGALBACKWARDINCLINEDCURVED", f"M-06-{i + 1} Kipas buang", "ATAP", b_kipas(x, ya, 38.8), None, tag=f"M-06-{i + 1}")
        M.balok("EA", (xa, ya, 38.98), (x + (.6 if x < xa else -.6), ya, 38.98), .35, .3, "ATAP", "EA-Duct 350x300", *KELAS_RUAS["EA"], f)
    xa, ya = ks.xy(ss("SH-5", "EA"))
    M.tambah("EA", "IfcFan", "CENTRIFUGALBACKWARDINCLINEDCURVED", "M-06-7 Kipas buang podium barat [Asumsi]", "LT4", b_kipas(xa, ya, 26.45), None, tag="M-06-7")
    # MRI: pipa quench helium dari magnet ke SH-6 lalu ke atap podium
    xq, yq = ks.xy(sel_shaft(ks, "SH-6", 0))
    zq = 16.0
    a = M.pipa("HE", (80.5, 57.0, 15.2), (80.5, 57.0, zq), 200, "LT1", BAHAN_PIPA["HE"])
    a = M.pipa("HE", (80.5, yq, zq), (80.5, 57.0, zq), 200, "LT1", BAHAN_PIPA["HE"], hulu=a)
    a = M.pipa("HE", (80.5, yq, zq), (xq, yq, zq), 200, "LT1", BAHAN_PIPA["HE"], hulu=a)
    a = M.pipa("HE", (xq, yq, zq), (xq, yq, 17.35), 200, "LT1", BAHAN_PIPA["HE"], hulu=a)
    a = M.pipa("HE", (xq, yq, 17.35), (xq, yq, 21.85), 200, "LT2", BAHAN_PIPA["HE"], hulu=a)
    M.pipa("HE", (xq, yq, 21.85), (xq, yq, 24.6), 200, "LT3", BAHAN_PIPA["HE"], hulu=a)


VIE = (88.0, 84.0)           # tangki oksigen: data awal (15; 70) kini di dalam gedung; diusulkan di timur laut, dekat jalan truk
IPAL = (96.0, 30.0, 108.0, 38.0)
HIDRAN = [(8.0, 22.0), (48.0, 22.0), (88.0, 24.0), (78.0, 82.0), (24.0, 82.0)]


def halaman(M, L, d, ks, zl, ss):
    """Pipa tanam antara gedung utilitas, IPAL, tangki oksigen, dan kaki shaft; menghindari pile cap."""
    kh = Kisi(0, 0, 140, 90, .5)
    b = np.ones_like(kh.X)
    for u in d["unsur"]:                         # pipa di bawah cap tipikal (dasar +10,85): hanya Cap E dan tiang bor yang menghalangi
        if u["kelas"] == "IfcFooting" and u["b"][2] < 10.7:
            b[kh.kotak([u["b"][i] for i in (0, 1, 3, 4)], .05)] = np.inf
        elif u["kelas"] == "IfcPile":
            b[kh.titik_di([u["b"][i] for i in (0, 1, 3, 4)], .22)] = np.inf
    def jalan(sis, akar, target, z, fn, geser=(0, 0), kelas=None):
        bb = b.copy()
        for x, y in [akar, *target]:
            bb.ravel()[kh.sel(x, y)] = 1.0
        ind, gagal = rute(kh, bb, [kh.sel(*akar)], {kh.sel(x, y): q for (x, y), q in target.items()})
        q, anak = debit_pohon(ind, {kh.sel(x, y): v for (x, y), v in target.items()})
        ruas, _ = ruas_pohon(ind, q, anak, fn)
        sel = {}
        for a, zz, u, qq in ruas:
            (xa, ya), (xz, yz) = kh.xy(a), kh.xy(zz)
            if sis == "LIS":
                i = M.balok(sis, (xa, ya, z), (xz, yz, z), .6, .2, "LT1", "LIS-Jalur kabel tanam 600x200", "IfcCableCarrierSegment", "CABLETRUNKINGSEGMENT", sel.get(a), tanam=True, **debit_teks(sis, qq))
            else:
                i = M.pipa(sis, (xa, ya, z), (xz, yz, z), u, "LT1", BAHAN_PIPA[sis], hulu=sel.get(a), tanam=True, **debit_teks(sis, qq))
            sel[zz] = i
        for (x, y) in target:                      # sambungan datar dari sel kisi halaman ke sel shaft
            X, Y = kh.xy(kh.sel(x, y))
            gx, gy = SISTEM[sis][3:]
            if sis != "LIS":
                M.pipa(sis, (X, Y, z), (x + gx, Y, z), fn(1), "LT1", BAHAN_PIPA[sis], tanam=True)
                M.pipa(sis, (x + gx, Y, z), (x + gx, y + gy, z), fn(1), "LT1", BAHAN_PIPA[sis], tanam=True)
        return len(gagal)
    kaki = lambda s, k: ks.xy(ss(s, k))  # noqa: E731
    g = {}
    # limbah: tumpukan shaft + alat LT1 -> IPAL
    ak = {ks.xy(c): 1.0 for c in L["LT1"]["ab"]}
    ak[84.6, KELUAR_AK[1]] = sum(len(L[lt]["ab"]) for lt in LANTAI[1:])
    g["AK"] = jalan("AK", (97.0, 34.0), ak, 10.6, lambda q: 100 if q <= 20 else 150 if q <= 120 else 200)
    gx, gy = SISTEM["AK"][3:]
    xk, yk = ks.xy(ks.sel(*KELUAR_AK))
    M.pipa("AK", (xk + gx, yk + gy, zl["LT1", "AK"]), (84.6 + gx, yk + gy, zl["LT1", "AK"]), 150, "LT1", "PVC", catatan="keluar fasad timur")
    M.pipa("AK", (84.6 + gx, yk + gy, 10.6), (84.6 + gx, yk + gy, zl["LT1", "AK"]), 150, "LT1", "PVC", tegak=True)
    yf, yl, zcap = 75.4, 76.4, 12.25                                  # muka fasad; di luar pile cap tepi; di atas cap (+12,05)
    g["LIS"] = jalan("LIS", (100.5, 66.0), {(MASUK["LIS"], yl): 2257.0}, 11.35, lambda q: .3)
    g["SPR"] = jalan("SPR", (121.5, 53.0), {(MASUK["SPR"], yl): 1.0, **{h: 1.0 for h in HIDRAN}}, 11.05, lambda q: 150 if q > 1 else 100)
    g["GM"] = jalan("GM", VIE, {(MASUK["GM"], yl): 1.0}, 11.6, lambda q: 25)
    g["AB"] = jalan("AB", (121.5, 55.0), {(MASUK["AB"], yl): 60.0}, 11.2, lambda q: 80)
    for sis, z1, d_ in (("SPR", 11.05, 150), ("GM", 11.6, 25)):      # naik di fasad timur laut lalu masuk rongga plafon LT1
        gx, gy = SISTEM[sis][3:]
        x, y = ks.xy(ks.sel(MASUK[sis], 74.8))
        M.pipa(sis, (MASUK[sis] + gx, yl + gy, z1), (MASUK[sis] + gx, yl + gy, zcap), d_, "LT1", BAHAN_PIPA[sis])
        M.pipa(sis, (MASUK[sis] + gx, yf + gy, zcap), (MASUK[sis] + gx, yl + gy, zcap), d_, "LT1", BAHAN_PIPA[sis])
        M.pipa(sis, (MASUK[sis] + gx, yf + gy, zcap), (MASUK[sis] + gx, yf + gy, zl["LT1", sis]), d_, "LT1", BAHAN_PIPA[sis], tegak=True)
        M.pipa(sis, (MASUK[sis] + gx, y + gy, zl["LT1", sis]), (MASUK[sis] + gx, yf + gy, zl["LT1", sis]), d_, "LT1", BAHAN_PIPA[sis])
    x, y = ks.xy(ks.sel(MASUK["LIS"], 74.8))
    M.balok("LIS", (x, yl, 11.35), (x, yl, zcap + .07), .4, .15, "LT1", "LIS-Rak kabel 400x150", *KELAS_RUAS["LIS"])
    M.balok("LIS", (x, yf - .07, zcap), (x, yl, zcap), .4, .15, "LT1", "LIS-Rak kabel 400x150", *KELAS_RUAS["LIS"])
    M.balok("LIS", (x, yf, zcap), (x, yf, zl["LT1", "LIS"]), .4, .15, "LT1", "LIS-Rak kabel 400x150", *KELAS_RUAS["LIS"], tegak=True)
    M.balok("LIS", (x, y, zl["LT1", "LIS"]), (x, yf, zl["LT1", "LIS"]), .4, .05, "LT1", "LIS-Rak kabel 400x50", *KELAS_RUAS["LIS"])
    gx, gy = SISTEM["AB"][3:]                     # air baku: pompa transfer -> fasad timur laut -> atap podium -> tangki M-02
    xa, ya = MASUK["AB"] + gx, yf + gy
    M.pipa("AB", (xa, yl + gy, 11.2), (xa, yl + gy, zcap), 80, "LT1", "PPR")
    M.pipa("AB", (xa, ya, zcap), (xa, yl + gy, zcap), 80, "LT1", "PPR")
    for lt, z1, z2 in (("LT1", zcap, 17.35), ("LT2", 17.35, 22.35)):
        M.pipa("AB", (xa, ya, z1), (xa, ya, z2), 80, lt, "PPR", tegak=True, catatan="pipa transfer ke tangki atap")
    M.pipa("AB", (xa, 74.85, 22.35), (xa, ya, 22.35), 80, "LT3", "PPR")
    M.pipa("AB", (68.05, 74.85, 22.35), (xa, 74.85, 22.35), 80, "LT3", "PPR")
    for i, (x, y) in enumerate(HIDRAN):
        X, Y = kh.xy(kh.sel(x, y))
        M.pipa("SPR", (X, Y, 11.05), (X, Y, 12.0), 100, "LT1", BAHAN_PIPA["SPR"])
        M.tambah("SPR", "IfcFireSuppressionTerminal", "FIREHYDRANT", f"SPR-Hidran halaman {i + 1}", "LT1", [("p", "z", X, Y, 11.95, .75, .11), ("p", "z", X, Y, 12.7, .1, .15), ("p", "x", X - .24, Y, 12.45, .48, .05), ("p", "z", X, Y, 11.95, .04, .19)])
    M.tambah("GM", "IfcTank", "STORAGE", "G-01 Tangki oksigen cair VIE 10 m3", "LT1", b_tangki_tegak(*VIE, 12.25, 1.1, 7.5), None, tag="G-01")
    M.tambah("GM", "IfcUnitaryEquipment", "NOTDEFINED", "G-01 Penguap (vaporizer)", "LT1", [("k", 84.2 + .3 * i, 83.2, 12.1, 84.32 + .3 * i, 84.8, 14.6) for i in range(5)], None, tag="G-01")
    M.pipa("GM", (*kh.xy(kh.sel(*VIE)), 11.3), (*kh.xy(kh.sel(*VIE)), 12.9), 25, "LT1", BAHAN_PIPA["GM"])
    x0, y0, x1, y1 = IPAL
    M.tambah("AK", "IfcTank", "BASIN", "M-07 IPAL biofilter 150 m3/hari", "LT1", [("k", x0, y0, 8.1, x1, y1, 11.9)] + [("k", x0 + 1.2 + 3.2 * i, y0 + 1, 11.9, x0 + 2.2 + 3.2 * i, y0 + 2, 11.98) for i in range(4)] +
             [("k", x0 + .3, y1 - 2.2, 11.9, x0 + 3.3, y1 - .3, 13.9)], None, tag="M-07")
    M.gagal_halaman = g


def utilitas(M):
    """Gedung utilitas: ruang mesin LT1 dan proteksi/penerangan dek parkir (jaringan sisir sederhana)."""
    z = 12.95
    for i in range(2):
        M.tambah("LIS", "IfcTransformer", "VOLTAGE", f"E-01-{i + 1} Trafo kering 1.600 kVA", "LT1", b_trafo(102.2 + 3.4 * i, 63.4, z), None, tag=f"E-01-{i + 1}")
        M.tambah("LIS", "IfcElectricGenerator", "ENGINEGENERATOR", f"E-03-{i + 1} Genset 1.250 kVA", "LT1", b_genset(106.0, 50.6 + 4.6 * i, z), None, tag=f"E-03-{i + 1}")
        M.tambah("LIS", "IfcTank", "STORAGE", f"E-04-{i + 1} Tangki solar harian 2.000 L", "LT1", [("p", "x", 112.6, 50.6 + 4.6 * i, z + .75, 2.0, .5), ("k", 112.8, 50.3 + 4.6 * i, z, 113.0, 50.9 + 4.6 * i, z + .4), ("k", 114.2, 50.3 + 4.6 * i, z, 114.4, 50.9 + 4.6 * i, z + .4)], None, tag=f"E-04-{i + 1}")
        y = 50.25 + 4.6 * i
        M.pipa("LIS", (99.6, y, z + 3.0), (106.0, y, z + 3.0), 250, "LT1", "Cerobong baja")
        M.pipa("LIS", (106.0, y, z + 2.0), (106.0, y, z + 3.0), 250, "LT1", "Cerobong baja")
        M.pipa("LIS", (99.6, y, z + 3.0), (99.6, y, 32.2), 250, "LT1", "Cerobong baja", tegak=True)
    M.tambah("LIS", "IfcElectricDistributionBoard", "SWITCHBOARD", "E-02 Panel TM 5 sel dan LVMDP", "LT1", b_lemari(107.2, 70.6, z, 9.0, 1.2, 2.2, 10), None, tag="E-02")
    M.tambah("LIS", "IfcElectricFlowStorageDevice", "UPS", "E-06 UPS dan baterai 2 x 200 kVA", "LT1", b_lemari(107.2, 67.0, z, 6.0, 1.0, 2.0, 6), None, tag="E-06")
    M.balok("LIS", (101.0, 69.2, z + 3.2), (113.0, 69.2, z + 3.2), .6, .1, "LT1", "LIS-Rak kabel 600x100", *KELAS_RUAS["LIS"])
    M.balok("LIS", (101.0, 62.0, z + 3.2), (101.0, 69.2, z + 3.2), .6, .1, "LT1", "LIS-Rak kabel 600x100", *KELAS_RUAS["LIS"])
    for i, n in enumerate(("listrik 750 gpm", "diesel 750 gpm", "jokey")):
        M.tambah("SPR", "IfcPump", "SPLITCASE", f"M-20-{i + 1} Pompa kebakaran {n}", "LT1", b_pompa(124.0, 50.2 + 1.7 * i, z, 2.2 if i < 2 else 1.0), None, tag=f"M-20-{i + 1}")
        M.pipa("SPR", (124.4, 50.2 + 1.7 * i, z + 1.0), (124.4, 50.2 + 1.7 * i, z + 1.4), 100, "LT1", BAHAN_PIPA["SPR"])
    M.pipa("SPR", (124.4, 50.2, z + 1.4), (124.4, 54.4, z + 1.4), 150, "LT1", BAHAN_PIPA["SPR"])
    M.pipa("SPR", (121.75, 53.25, z + 1.4), (124.4, 53.25, z + 1.4), 150, "LT1", BAHAN_PIPA["SPR"])
    M.pipa("SPR", (121.75, 53.25, 11.05), (121.75, 53.25, z + 1.4), 150, "LT1", BAHAN_PIPA["SPR"], tegak=True)
    for i in range(2):
        M.tambah("AB", "IfcPump", "ENDSUCTION", f"M-05T-{i + 1} Pompa transfer air bersih", "LT1", b_pompa(124.0, 56.2 + 1.2 * i, z, 1.2), None, tag=f"M-05T-{i + 1}")
    M.pipa("AB", (121.75, 55.25, 11.2), (121.75, 55.25, z + .5), 80, "LT1", "PPR", tegak=True)
    M.pipa("AB", (121.75, 55.25, z + .5), (123.4, 55.25, z + .5), 80, "LT1", "PPR")
    for i in range(3):
        M.tambah("GM", "IfcCompressor" if i < 2 else "IfcTank", "NOTDEFINED", ["G-02 Kompresor udara medis", "G-02 Pompa vakum medis", "G-02 Tabung udara tekan"][i], "LT1",
                 b_pompa(127.2, 63.4 + 1.6 * i, z, 1.8) if i < 2 else [("p", "z", 126.6 + .9 * k, 67.2, z + .1, 2.0, .38) for k in range(3)], None, tag="G-02")
    M.tambah("GM", "IfcFlowController", "NOTDEFINED", "G-02 Manifold tabung cadangan 2 x 10", "LT1", [("p", "z", 126.4 + .32 * (k % 10), 69.6 + .5 * (k // 10), z, 1.4, .115) for k in range(20)] + [("p", "x", 126.2, 69.85, z + 1.7, 3.3, .02)], None, tag="G-02")
    # dek parkir dan ruang mesin GU: sprinkler sisir + lampu
    xr, yr = 131.6, 59.8
    M.pipa("SPR", (124.4, 54.4, z + 1.4), (124.4, yr, z + 1.4), 150, "LT1", BAHAN_PIPA["SPR"])
    M.pipa("SPR", (124.4, yr, z + 1.4), (xr, yr, z + 1.4), 150, "LT1", BAHAN_PIPA["SPR"])
    zlama = z + 1.4
    for lt in ("LT1", "LT2", "LT3", "LT4"):
        zz = ELEV[lt] + 3.45
        riser = M.pipa("SPR", (xr, yr, zlama), (xr, yr, zz), 150, lt, BAHAN_PIPA["SPR"], tegak=True)
        zlama = zz
        utama = M.pipa("SPR", (101.8, yr, zz), (xr, yr, zz), 100, lt, BAHAN_PIPA["SPR"], hulu=riser, jumlah_kepala=72)
        for i in range(9):
            x = 101.8 + 3.7 * i
            cab = M.pipa("SPR", (x, 45.8, zz), (x, 74.2, zz), 50, lt, BAHAN_PIPA["SPR"], hulu=utama, jumlah_kepala=8)
            for j in range(8):
                y = 45.8 + 28.4 * j / 7
                M.tambah("SPR", "IfcFireSuppressionTerminal", "SPRINKLER", "SPR-Kepala upright DN15 68C", lt, [("p", "z", x, y, zz, .12, .0134), ("p", "z", x, y, zz + .12, .012, .04)], cab, nama_ruang="Gedung utilitas")
        for i, j in itertools.product(range(8), range(5)):
            x, y = 103.65 + 3.7 * i, 47.2 + 6.1 * j
            M.tambah("PNR", "IfcLightFixture", "DIRECTIONSOURCE", "PNR-LED linier 1200 kedap 40 W", lt, [("k", x - .6, y - .06, zz - .32, x + .6, y + .06, zz - .24), ("p", "z", x - .4, y, zz - .24, .5, .008), ("p", "z", x + .4, y, zz - .24, .5, .008)], None, daya_W=40, nama_ruang="Gedung utilitas")


# ------------------------------------------------------------------ koordinasi
def kotak_padat(p):
    """Kotak batas satu padatan unsur."""
    if p[0] == "k":
        return p[1:]
    _, s, x, y, z, L, r = p
    e = [r, r, r]
    e["xyz".index(s)] = 0
    b = [x + e[0], y + e[1], z + e[2]]
    b["xyz".index(s)] += L
    return (x - e[0], y - e[1], z - e[2], *b)


def tumpang(u, v, T=.005):
    """Tumpang terbesar (m) antar-padatan dua unsur; 0 bila tidak bertemu > T."""
    besar = 0.
    for p in u["padat"]:
        a = kotak_padat(p)
        for q in v["padat"]:
            b = kotak_padat(q)
            t = min(min(a[k + 3], b[k + 3]) - max(a[k], b[k]) for k in range(3))
            if t > T:
                besar = max(besar, t)
    return besar


def pipihkan(u, s, a, b, z0, z1):
    """Ganti potongan [a, b] sepanjang sumbu s dengan penampang z0..z1 yang luasnya tetap. False bila rasio sisi > 6."""
    for n, p in enumerate(u["padat"]):
        k = list(p[1:])
        if not (k[s] + .05 < a and b < k[s + 3] - .05) or z1 - z0 < .09:
            continue
        o = 1 - s
        w = (k[o + 3] - k[o]) * (k[5] - k[2]) / (z1 - z0)
        if w / (z1 - z0) > 6:
            return False
        c = (k[o] + k[o + 3]) / 2
        A, B, C = k[:], k[:], k[:]
        A[s + 3], B[s], C[s], C[s + 3] = a, b, a, b
        C[o], C[o + 3], C[2], C[5] = c - w / 2, c + w / 2, z0, z1
        u["padat"][n:n + 1] = [("k", *(round(x, 4) for x in t)) for t in (A, C, B)]
        semua = np.array([kotak_padat(q) for q in u["padat"]])
        u["b"] = [*semua[:, :3].min(0).tolist(), *semua[:, 3:].max(0).tolist()]
        u["data"]["catatan"] = "dipipihkan di silangan, luas penampang tetap"
        return True
    return False


def selaras(M, d):
    """Selesaikan silangan setempat: duct dipipihkan (luas tetap) di bawah pipa limbah atau berbagi tinggi dengan duct lain;
    lampu, detektor, kepala sprinkler, dan FCU digeser <= 0,6 m di ruang yang sama. Perubahan yang menambah clash dibatalkan."""
    import copy
    el = [u for u in d["unsur"] if u["kelas"] in ("IfcColumn", "IfcBeam", "IfcWall")]
    D = np.array([u["b"] for u in el])

    def lawan(i):                                          # jumlah tabrakan unsur i terhadap MEP lain, struktur, dan dinding
        b, u = np.array(M.u[i]["b"]), M.u[i]
        A = np.array([x["b"] for x in M.u])
        ok = (A[:, :3] < b[3:] - .005).all(1) & (A[:, 3:] > b[:3] + .005).all(1)
        n = sum(1 for j in np.flatnonzero(ok) if j != i and M.u[j]["sis"] != u["sis"] and M.u[j]["hulu"] != i and u["hulu"] != j and u["data"].get("hilir") != j and M.u[j]["data"].get("hilir") != i and tumpang(u, M.u[j]))
        return n + int(((D[:, :3] < b[3:] - .005).all(1) & (D[:, 3:] > b[:3] + .005).all(1)).sum())
    lurus = lambda u: u["kelas"] == "IfcDuctSegment" and not u["data"].get("tegak") and u["b"][5] - u["b"][2] < .6  # noqa: E731
    sumbu = lambda u: int(u["b"][4] - u["b"][1] > u["b"][3] - u["b"][0])  # noqa: E731
    selesai = collections.Counter()
    for putaran in range(2):
        for i, j, _ in clash(M, d, struktur=False)["MEP-MEP"]:
            for a, b in ((i, j), (j, i)):
                u, v = M.u[a], M.u[b]
                if not tumpang(u, v):
                    break
                lama = [(x, copy.deepcopy(M.u[x])) for x in (a, b)]
                awal = lawan(a) + lawan(b)
                kode = None
                if lurus(u) and v["kelas"] == "IfcPipeSegment" and v["sis"] in ("AK", "SPR") and v["b"][5] - v["b"][2] < .2:
                    s = sumbu(u)
                    if pipihkan(u, s, v["b"][s] - .1, v["b"][s + 3] + .1, u["b"][2], v["b"][2] - .012):
                        kode = "duct dipipihkan"
                elif lurus(u) and lurus(v) and sumbu(u) != sumbu(v):
                    s, zt = sumbu(u), (u["b"][2] + u["b"][5]) / 2
                    ub, vb = u["b"][:], v["b"][:]
                    lu, lv = [(x["b"][4 - sumbu(x)] - x["b"][1 - sumbu(x)]) * (x["b"][5] - x["b"][2]) / ((x["b"][5] - x["b"][2]) / 2 - .01) / 2 + .1 for x in (u, v)]
                    cu, cv = (vb[s] + vb[s + 3]) / 2, (ub[1 - s] + ub[4 - s]) / 2
                    if pipihkan(u, s, cu - lv, cu + lv, ub[2], zt - .01) and pipihkan(v, 1 - s, cv - lu, cv + lu, zt + .01, vb[5]):
                        kode = "duct berbagi tinggi"
                elif u["kelas"] in ("IfcLightFixture", "IfcSensor", "IfcFireSuppressionTerminal") or "FCU" in u["tipe"]:
                    for r, t in itertools.product((.12, .25, .4, .6), range(8)):
                        dx, dy = r * math.cos(t * math.pi / 4), r * math.sin(t * math.pi / 4)
                        x = copy.deepcopy(lama[0][1])
                        x["padat"] = [(q[0], q[1] + dx, q[2] + dy, q[3], q[4] + dx, q[5] + dy, q[6]) if q[0] == "k" else (q[0], q[1], q[2] + dx, q[3] + dy, *q[4:]) for q in x["padat"]]
                        x["b"] = [x["b"][0] + dx, x["b"][1] + dy, x["b"][2], x["b"][3] + dx, x["b"][4] + dy, x["b"][5]]
                        M.u[a] = x
                        if lawan(a) == 0:
                            kode = "terminal digeser"
                            break
                        M.u[a] = lama[0][1]
                if kode and lawan(a) + lawan(b) < awal:
                    selesai[kode] += 1
                    break
                for x, y in lama:
                    M.u[x] = y
    M.selaras = dict(selesai)


# ------------------------------------------------------------------ clash
def clash(M, d, struktur=True):
    """Pasangan kotak batas yang tumpang > 5 mm di ketiga arah. -> dict kelompok: list (i, j/unsur, tumpang)."""
    A = np.array([u["b"] for u in M.u])
    sis = np.array([u["sis"] for u in M.u])
    T = .005
    hasil = {"MEP-MEP": [], "MEP-STR": [], "tembus dinding": [], "tembus pelat": [], "tembus pondasi": []}
    urut = np.argsort(A[:, 0])
    B = A[urut]
    for n, i in enumerate(urut):
        m = n + 1 + np.searchsorted(B[n + 1:, 0], A[i, 3] - T)
        c = B[n + 1:m]
        ok = (c[:, 1] < A[i, 4] - T) & (c[:, 4] > A[i, 1] + T) & (c[:, 2] < A[i, 5] - T) & (c[:, 5] > A[i, 2] + T)
        for j in urut[n + 1:m][ok]:
            if sis[i] != sis[j] and not {M.u[i]["hulu"], M.u[i]["data"].get("hilir")} & {j} and not {M.u[j]["hulu"], M.u[j]["data"].get("hilir")} & {i}:
                t = tumpang(M.u[i], M.u[j], T)
                if t:
                    hasil["MEP-MEP"].append((int(i), int(j), round(t, 3)))
    if not struktur:
        return hasil
    for u in d["unsur"]:
        k, b = u["kelas"], u["b"]
        str_ = u["tipe"][:3] in ("BL-", "KL-", "DG-", "PL-", "SL-", "BP-", "PC-", "PIT", "DP-", "HEB")
        if k not in ("IfcColumn", "IfcBeam", "IfcWall", "IfcSlab", "IfcFooting", "IfcPile") or (k == "IfcSlab" and not u["tipe"].startswith("PL-")):
            continue
        ok = (A[:, 0] < b[3] - T) & (A[:, 3] > b[0] + T) & (A[:, 1] < b[4] - T) & (A[:, 4] > b[1] + T) & (A[:, 2] < b[5] - T) & (A[:, 5] > b[2] + T)
        for i in np.flatnonzero(ok):
            t = np.minimum(A[i, 3:], b[3:]) - np.maximum(A[i, :3], b[:3])
            if k == "IfcSlab":
                x, y = (A[i, 0] + A[i, 3]) / 2, (A[i, 1] + A[i, 4]) / 2
                if any(x0 - .1 <= x <= x1 + .1 and y0 - .1 <= y <= y1 + .1 for x0, x1, y0, y1, *_ in SHAFT.values()) and not u["tipe"].startswith("PL-250"):
                    continue                                 # lubang shaft sudah ada di STR 7.3
                hasil["tembus pelat"].append((int(i), u["id"], round(float(t.min()), 3)))
            elif k in ("IfcFooting", "IfcPile") or u["tipe"].startswith(("SL-", "BP-", "PIT")):
                hasil["tembus pondasi"].append((int(i), u["id"], round(float(t.min()), 3)))
            elif k == "IfcWall" and not u["tipe"].startswith("DG"):
                hasil["tembus dinding"].append((int(i), u["id"], round(float(t.min()), 3)))
            else:
                hasil["MEP-STR"].append((int(i), u["id"], round(float(t.min()), 3)))
    return hasil


# ------------------------------------------------------------------ tulis IFC
JENIS_BEBAS = {"IfcUnitaryEquipment", "IfcFlowController"}
PSET_KUNCI = {"debit_m3_s": ("Debit_m3_s", "IfcReal"), "debit_L_s": ("Debit_L_s", "IfcReal"), "debit_L_menit": ("Debit_L_menit", "IfcReal"), "kecepatan_m_s": ("Kecepatan_m_s", "IfcReal"),
              "beban_kW": ("Beban_kW", "IfcReal"), "beban_kVA": ("Beban_kVA", "IfcReal"), "daya_W": ("Daya_W", "IfcReal"), "dn": ("DN_mm", "IfcInteger"), "jumlah_kepala": ("Jumlah_kepala_dilayani", "IfcInteger"),
              "unit_alat": ("Unit_alat_saniter", "IfcReal"), "ruang": ("Nomor_ruang", "IfcLabel"), "nama_ruang": ("Nama_ruang", "IfcLabel"), "tag": ("Kode_alat", "IfcLabel"), "catatan": ("Catatan", "IfcText")}


def tulis_ifc(M, path=IFC):
    """IFC4: proyek, tapak, gedung, lantai, tipe, sistem distribusi, Pset, Qto, dan sambungan port antar-ruas."""
    import ifcopenshell
    import ifcopenshell.guid
    f = ifcopenshell.file(schema="IFC4")
    c = f.create_entity
    ruang = __import__("uuid").UUID("6b1f2c5e-7a90-4e0f-9b61-52535442204d")
    nomor = itertools.count()

    def gid(kunci=None):                                   # GlobalId tetap antar-bangun: dari nama unsur
        return ifcopenshell.guid.compress(__import__("uuid").uuid5(ruang, str(kunci if kunci is not None else f"rel-{next(nomor)}")).hex)
    P = lambda x, y, z=0.0: c("IfcCartesianPoint", (float(x), float(y), float(z)))  # noqa: E731
    P2 = lambda x, y: c("IfcCartesianPoint", (float(x), float(y)))  # noqa: E731
    X, Y, Z = (c("IfcDirection", v) for v in ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.)))
    nol = c("IfcAxis2Placement3D", P(0, 0), None, None)
    org = c("IfcOrganization", Name="Studi kasus akademik RS Tepian Batanghari")
    apl = c("IfcApplication", org, "1.0", "tahap7_mep_model.py (IfcOpenShell)", "RSTB-MEP")
    orang = c("IfcPersonAndOrganization", c("IfcPerson", FamilyName="Yurinda", GivenName="Defsa"), org)
    oh = c("IfcOwnerHistory", orang, apl, None, "ADDED", None, None, None, 1798243200)
    ctx = c("IfcGeometricRepresentationContext", None, "Model", 3, 1e-5, nol, None)
    body = c("IfcGeometricRepresentationSubContext", "Body", "Model", None, None, None, None, ctx, None, "MODEL_VIEW", None)
    satuan = c("IfcUnitAssignment", (c("IfcSIUnit", None, "LENGTHUNIT", "MILLI", "METRE"), c("IfcSIUnit", None, "AREAUNIT", None, "SQUARE_METRE"), c("IfcSIUnit", None, "VOLUMEUNIT", None, "CUBIC_METRE"), c("IfcSIUnit", None, "PLANEANGLEUNIT", None, "RADIAN")))
    proyek = c("IfcProject", gid("proyek"), oh, "RS Tepian Batanghari", "Model MEP. DATA SIMULASI untuk studi kasus portofolio, tidak untuk konstruksi.", None, None, "Tahap 7 DED", (ctx,), satuan)
    letak = lambda rel, x=0., y=0., z=0.: c("IfcLocalPlacement", rel, c("IfcAxis2Placement3D", P(x, y, z), None, None))  # noqa: E731
    tapak = c("IfcSite", gid("tapak"), oh, "Tapak RSTB", None, None, letak(None), None, None, "ELEMENT")
    gedung = c("IfcBuilding", gid("gedung"), oh, "RS Tepian Batanghari", None, None, letak(tapak.ObjectPlacement), None, None, "ELEMENT")
    lantai = {n: c("IfcBuildingStorey", gid(f"lantai-{n}"), oh, n, None, None, letak(gedung.ObjectPlacement, 0, 0, e * 1000), None, None, "ELEMENT", e * 1000.) for n, e in ELEV.items()}
    for a, b in ((proyek, [tapak]), (tapak, [gedung]), (gedung, list(lantai.values()))):
        c("IfcRelAggregates", gid(), oh, None, None, a, b)
    warna = {"SA": (.25, .55, .85), "EA": (.55, .6, .66), "CHWS": (.1, .35, .8), "CHWR": (.35, .65, .9), "REF": (.75, .5, .3), "AB": (.1, .65, .6), "AK": (.45, .33, .2), "SPR": (.8, .12, .1),
             "LIS": (.95, .6, .1), "PNR": (1., .95, .75), "GM": (.15, .6, .25), "DA": (.9, .9, .9), "HE": (.7, .72, .75)}
    gaya = {k: c("IfcSurfaceStyle", f"RSTB {k}", "BOTH", (c("IfcSurfaceStyleRendering", c("IfcColourRgb", None, *map(float, v)), 0., None, None, None, None, None, None, "NOTDEFINED"),)) for k, v in warna.items()}
    profil = {}

    def padat(p, o, sis):
        if p[0] == "k":
            x0, y0, z0, x1, y1, z1 = p[1:]
            w, h, t = (round((b - a) * 1000, 1) for a, b in ((x0, x1), (y0, y1), (z0, z1)))
            pr = profil.setdefault((w, h), None) or profil.__setitem__((w, h), c("IfcRectangleProfileDef", "AREA", None, None, w, h)) or profil[w, h]
            pos = c("IfcAxis2Placement3D", P(((x0 + x1) / 2 - o[0]) * 1000, ((y0 + y1) / 2 - o[1]) * 1000, (z0 - o[2]) * 1000), None, None)
            s = c("IfcExtrudedAreaSolid", pr, pos, Z, max(t, .1))
        else:
            _, sb, x, y, z, L, r = p
            r = round(r * 1000, 2)
            pr = profil.setdefault(r, None) or profil.__setitem__(r, c("IfcCircleProfileDef", "AREA", None, None, r)) or profil[r]
            pos = c("IfcAxis2Placement3D", P((x - o[0]) * 1000, (y - o[1]) * 1000, (z - o[2]) * 1000), *{"x": (X, Y), "y": (Y, Z), "z": (Z, X)}[sb])
            s = c("IfcExtrudedAreaSolid", pr, pos, Z, max(L * 1000, .1))
        c("IfcStyledItem", s, (gaya[sis],), None)
        return s
    isi, tipe, anggota, port = collections.defaultdict(list), {}, collections.defaultdict(list), {}
    umum, psets = {}, collections.defaultdict(list)
    hit = collections.Counter()
    skema = ifcopenshell.schema_by_name("IFC4")
    for i, u in enumerate(M.u):
        o = u["b"][:3]
        hit[u["sis"], u["lt"]] += 1
        nama = u["data"].get("tag") or f"{u['sis']}-{u['lt']}-{hit[u['sis'], u['lt']]:04d}"
        u["nama"] = nama
        rep = c("IfcProductDefinitionShape", None, None, (c("IfcShapeRepresentation", body, "Body", "SweptSolid", [padat(p, o, u["sis"]) for p in u["padat"]]),))
        e = c(u["kelas"], gid(f"{i}-{nama}"), oh, nama, None, u["tipe"], letak(lantai[u["lt"]].ObjectPlacement, o[0] * 1000, o[1] * 1000, (o[2] - ELEV[u["lt"]]) * 1000), rep, u["data"].get("tag"))
        u["id"] = e.GlobalId
        if u["jenis"] != "NOTDEFINED" and hasattr(e, "PredefinedType"):
            e.PredefinedType = u["jenis"]
        isi[u["lt"]].append(e)
        anggota[u["sis"]].append(e)
        tipe.setdefault((u["kelas"], u["tipe"], u["jenis"]), []).append(e)
        pr = [c("IfcPropertySingleValue", PSET_KUNCI[k][0], None, c(PSET_KUNCI[k][1], v), None) for k, v in u["data"].items() if k in PSET_KUNCI and v is not None]
        if pr:
            c("IfcRelDefinesByProperties", gid(), oh, None, None, (e,), c("IfcPropertySet", gid(), oh, "Pset_RSTB_MEP", None, pr))
        kunci = u["sis"]
        psets[kunci].append(e)
        if "panjang" in u["data"]:
            q = [c("IfcQuantityLength", "Length", None, None, u["data"]["panjang"] * 1000)]
            nq = {"IfcPipeSegment": "Qto_PipeSegmentBaseQuantities", "IfcDuctSegment": "Qto_DuctSegmentBaseQuantities"}.get(u["kelas"], "Qto_CableCarrierSegmentBaseQuantities")
            if u["kelas"] == "IfcDuctSegment":
                q.append(c("IfcQuantityArea", "OuterSurfaceArea", None, None, round(2 * (u["data"]["lebar"] + u["data"]["tinggi"]) * u["data"]["panjang"], 3)))
            c("IfcRelDefinesByProperties", gid(), oh, None, None, (e,), c("IfcElementQuantity", gid(), oh, nq, None, None, q))
        u["e"] = e
    for sis, el in psets.items():
        n, *_ = SISTEM[sis]
        c("IfcRelDefinesByProperties", gid(), oh, None, None, el, c("IfcPropertySet", gid(), oh, "Pset_RSTB_Umum", None, [c("IfcPropertySingleValue", a, None, c("IfcLabel", b), None) for a, b in
          (("RSTB_Sumber", SUMBER), ("RSTB_Tahap", "7"), ("RSTB_Sistem", f"{sis} {n}"), ("RSTB_RAB", f"VI/{SISTEM[sis][2]}"), ("RSTB_LOD", "300 (jalur dan ukuran), belum diperiksa konsultan MEP"))]))
    for lt, el in isi.items():
        c("IfcRelContainedInSpatialStructure", gid(), oh, None, None, el, lantai[lt])
    for (kls, nm, jn), el in tipe.items():
        if kls == "IfcFlowController":
            continue
        try:
            t = c(kls + "Type", gid(f"tipe-{kls}-{nm}-{jn}"), oh, nm, None, None, None, None, None, None, jn)
        except Exception:
            continue
        c("IfcRelDefinesByType", gid(), oh, None, None, el, t)
    for sis, el in anggota.items():
        n, jn, rab, *_ = SISTEM[sis]
        st = c("IfcDistributionSystem", gid(f"sistem-{sis}"), oh, f"{sis} {n}", f"RAB VI/{rab}", None, sis, jn)
        c("IfcRelAssignsToGroup", gid(), oh, None, None, el, None, st)
        c("IfcRelServicesBuildings", gid(), oh, None, None, st, (gedung,))
    aliran = {"SA": "AIRCONDITIONING", "EA": "EXHAUST"}
    for u in M.u:                                          # port: keluar di hulu -> masuk di hilir
        if u["hulu"] is None:
            continue
        a, b = M.u[u["hulu"]]["e"], u["e"]
        pt = {"LIS": "CABLECARRIER", "SA": "DUCT", "EA": "DUCT"}.get(u["sis"], "PIPE")
        p1 = c("IfcDistributionPort", gid(), oh, None, None, None, None, None, "SOURCE", pt, SISTEM[u["sis"]][1])
        p2 = c("IfcDistributionPort", gid(), oh, None, None, None, None, None, "SINK", pt, SISTEM[u["sis"]][1])
        port.setdefault(a, []).append(p1)
        port.setdefault(b, []).append(p2)
        c("IfcRelConnectsPorts", gid(), oh, None, None, p1, p2, None)
    for e, ps in port.items():
        c("IfcRelNests", gid(), oh, None, None, e, ps)
    f.header.file_name.name = path.name
    f.write(str(path))
    return f


# ------------------------------------------------------------------ dokumen
URUT_KELOMPOK = {("AK", "SA"): "Pipa limbah memotong duct suplai di lapis yang sama", ("EA", "SA"): "Duct buang memotong duct suplai di lapis yang sama"}


def ringkas(M, L, c, d, zl):
    U = {u["id"]: u for u in d["unsur"]}
    kel = collections.defaultdict(list)
    for i, j, t in c["MEP-MEP"]:
        a, b = sorted((M.u[i]["sis"], M.u[j]["sis"]))
        A, B = np.array(M.u[i]["b"]), np.array(M.u[j]["b"])
        titik = ((np.maximum(A[:3], B[:3]) + np.minimum(A[3:], B[3:])) / 2).round(2).tolist()
        kel[a, b].append({"a": i, "b": j, "tumpang_m": t, "titik": titik, "lantai": M.u[i]["lt"]})
    kel_str = [{"a": i, "b_id": j, "b_tipe": U[j]["tipe"], "tumpang_m": t, "titik": [round((M.u[i]["b"][k] + M.u[i]["b"][k + 3]) / 2, 2) for k in range(3)], "lantai": M.u[i]["lt"]} for i, j, t in c["MEP-STR"]]
    panjang = collections.Counter()
    jml = collections.defaultdict(collections.Counter)
    for u in M.u:
        panjang[u["sis"]] += u["data"].get("panjang", 0)
        jml[u["sis"]][u["kelas"]] += 1
    kw = sum(sum(h["chw"].values()) for h in L.values())
    atap = 4 * 140 + 3 * 90 + 4 * 90
    dasar = {lt: round((h["dasar"] - ELEV[lt] - 2.8) * 1000) for lt, h in L.items()}
    dinding = len({(i, j) for i, j, _ in c["tembus dinding"]})
    return {"jumlah": len(M.u), "panjang": {k: round(v, 1) for k, v in panjang.items()}, "jenis": {k: dict(v) for k, v in jml.items()}, "kelompok": kel, "str": kel_str,
            "tembus_dinding": dinding, "tembus_pelat": len(c["tembus pelat"]), "tembus_pondasi": len(c["tembus pondasi"]), "beban_dingin_kW": round(kw + atap), "sisa_plafon_mm": dasar,
            "kecepatan": {s: max((u["data"].get("kecepatan_m_s", 0) for u in M.u if u["sis"] == s), default=0) for s in ("SA", "EA")},
            "lampu_W": sum(u["data"].get("daya_W", 0) for u in M.u)}


def tulis_dokumen(M, r):
    nama = lambda i: M.u[i]["nama"]  # noqa: E731
    k_urut = sorted(r["kelompok"].items(), key=lambda x: -len(x[1]))
    kelompok = []
    for n, ((a, b), l) in enumerate(k_urut, 1):
        kelompok.append({"kode": f"CM-{n:02d}", "sistem": [a, b], "uraian": URUT_KELOMPOK.get((a, b), f"{SISTEM[a][0]} bertemu {SISTEM[b][0].lower()}"), "jumlah": len(l), "tumpang_maks_m": max(x["tumpang_m"] for x in l),
                         "contoh": [{"a": M.u[x["a"]]["id"], "b": M.u[x["b"]]["id"], "nama_a": nama(x["a"]), "nama_b": nama(x["b"]), "tumpang_m": x["tumpang_m"], "titik": x["titik"], "lantai": x["lantai"]} for x in sorted(l, key=lambda x: -x["tumpang_m"])]})
    js = {"status": "usulan desain, 26 Des 2026, belum diperiksa konsultan MEP", "jumlah_unsur": r["jumlah"], "panjang_m": r["panjang"], "clash_mep_mep": sum(k["jumlah"] for k in kelompok), "kelompok": kelompok,
          "clash_mep_str": [{**x, "a": M.u[x["a"]]["id"], "nama_a": nama(x["a"])} for x in r["str"]], "tembus_dinding": r["tembus_dinding"], "tembus_pelat_luar_shaft": r["tembus_pelat"], "tembus_pondasi": r["tembus_pondasi"],
          "beban_dingin_kW": r["beban_dingin_kW"], "kapasitas_chiller_kW": 4923, "sisa_plafon_mm": r["sisa_plafon_mm"], "kecepatan_maks_m_s": r["kecepatan"],
          "sistem": {k: {"nama": v[0], "rab": f"VI/{v[2]}", "unsur": sum(r["jenis"].get(k, {}).values()), "panjang_m": r["panjang"].get(k, 0)} for k, v in SISTEM.items()}}
    JSN.write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")
    koma = lambda x, n=0: f"{x:,.{n}f}".replace(",", "_").replace(".", ",").replace("_", ".")  # noqa: E731
    b = ["# 7.9 Model MEP (IFC4, LOD 300 jalur dan ukuran)", "",
         "Status: **usulan desain, dibuat atas permintaan Defsa 26 Des 2026, belum diperiksa konsultan MEP**. DATA SIMULASI untuk studi kasus portofolio, tidak untuk konstruksi.", "",
         "Skrip: `skrip/tahap7_mep_model.py`. Model: `model/RSTB-MEP-T7.ifc`. Data: `07 DED dan RKS/7.9 Model MEP.json`. Uji: `tests/test_tahap7_mep_model.py`.", "",
         "Melengkapi 7.6 (yang hanya mencadangkan ruang MEP): alat dari Data Beban MEP Rinci, jalur utama dan cabang, sampai terminal di tiap ruang.", "", "## 1. Isi model", "",
         "| Kode | Sistem | Unsur | Panjang jalur (m) | RAB |", "|---|---|---|---|---|"]
    b += [f"| {k} | {v['nama']} | {koma(v['unsur'])} | {koma(v['panjang_m']) if v['panjang_m'] else '-'} | {v['rab']} |" for k, v in js["sistem"].items()]
    b += [f"| | **Jumlah** | **{koma(r['jumlah'])}** | **{koma(sum(r['panjang'].values()))}** | |", "", "## 2. Dasar ukuran", "",
          "| Butir | Nilai | Dasar |", "|---|---|---|",
          "| Udara suplai | 2 kali/jam umum (udara primer, beban ruang dilayani FCU), 6 ICU, 12 isolasi, 20 kamar operasi | [Asumsi praktik umum, PERLU REFERENSI] |",
          "| Kecepatan duct | ≤ 7,0 m/s utama dan tegak, ≤ 4,5 m/s cabang; duct yang dipipihkan mempertahankan luas (rasio sisi ≤ 6) | [Asumsi] |", "| Air dingin | ΔT 5,5 K, ≤ 1,8 m/s cabang, ≤ 2,6 m/s utama | [Asumsi] |",
          "| Sprinkler | jarak kepala ≤ 4,4 m; DN25-DN80 menurut jumlah kepala, pipa utama dihitung ulang secara hidraulik | [Asumsi bahaya ringan, PERLU REFERENSI] |",
          "| Air bersih | 0,25 √(unit alat) L/s, ≤ 1,5 m/s | [Asumsi] |", "| Gas medik | 10 L/menit per titik | [Asumsi] |", "| Penerangan | panel LED 36 W tiap ±3,2 m | [Asumsi] |", "",
          f"Cek kewajaran: beban koil terpasang {koma(r['beban_dingin_kW'])} kW terhadap kapasitas 4 chiller 350 TR = 4.923 kW ({koma(r['beban_dingin_kW'] / 4923 * 100)} %, satu unit cadangan). Kecepatan maksimum suplai {koma(r['kecepatan']['SA'], 1)} m/s dan buang {koma(r['kecepatan']['EA'], 1)} m/s.", "",
          "Ketinggian: tiap sistem punya lapis sendiri di bawah balok 600 mm (rak kabel, air dingin suplai, air dingin balik, sprinkler, air bersih, gas medik, lalu duct). Sisa antara dasar duct dan plafon +2,80 m: " +
          ", ".join(f"{lt} {v} mm" for lt, v in r["sisa_plafon_mm"].items()) + ".", "", "## 3. Clash", "", "Kotak batas tiap padatan, tumpang > 5 mm, dua sistem berbeda (sambungan sendiri tidak dihitung). Silangan setempat diselesaikan skrip (fungsi `selaras`): " + ", ".join(f"{k} {v}" for k, v in M.selaras.items()) + ". Riwayat rancangan: 1.095 → 385 → 287 → 115 → 102 → "
          f"**{js['clash_mep_mep']}** pasangan.", "", "| Kode | Sistem | Uraian | Pasangan | Tumpang maks (mm) | Status |", "|---|---|---|---|---|---|"]
    b += [f"| {k['kode']} | {k['sistem'][0]} × {k['sistem'][1]} | {k['uraian']} | {k['jumlah']} | {koma(k['tumpang_maks_m'] * 1000)} | terbuka |" for k in kelompok]
    b += ["", f"- MEP terhadap struktur: {len(r['str'])} pasangan terbuka (" + "; ".join(f"{nama(x['a'])} × {x['b_tipe']}" for x in r["str"]) + ").",
          f"- Tembusan dinding bata: {koma(r['tembus_dinding'])} titik, perlu lubang dan penahan api (bukan clash, daftar lubang untuk arsitek).",
          f"- Tembusan pelat di luar shaft: {r['tembus_pelat']} titik pipa buang, perlu selongsong. Tembusan tepi pile cap: {r['tembus_pondasi']}.", "", "## 4. Temuan untuk konsultan MEP dan struktur", "",
          "1. Data alat menaruh M-10, M-11, M-12 di LT3 x 63-83; di model arsitektur 7.1 daerah itu kini dapur dan laundry. Usulan: M-11 di ruang AHU LT3, M-10 dan M-12 di atap podium. **Beban 188 kN pindah ke atap podium, wajib dicek struktur.**",
          "2. LT3 tidak punya AHU udara segar di data alat; hanya VRF, FCU, dan udara buang yang dimodelkan.",
          "3. Tangki oksigen data awal (15; 70) kini di dalam gedung. Usulan (88; 84), dekat jalan truk; jarak aman ke bangunan dan solar wajib dicek.",
          "4. SH-7 dan SH-4 dipakai penuh oleh duct ke LT2; tidak ada ruang cadangan.",
          "5. Pipa masuk air, gas, listrik, dan hidran naik di fasad timur laut (x 81-83,4), di luar pile cap; perlu penutup arsitektur.",
          "6. Kemiringan pipa limbah 1-2 % belum digambar (pipa datar); ruang turunnya dicek saat gambar kerja.", ""]
    MD.write_text("\n".join(b), encoding="utf-8", newline="\n")
    return js


def main(argv):
    t0 = time.time()
    d = baca_fed()
    M, L, zl = rakit(d)
    c = clash(M, d)
    r = ringkas(M, L, c, d, zl)
    print(f"  {r['jumlah']} unsur, clash MEP-MEP {len(c['MEP-MEP'])}, MEP-STR {len(c['MEP-STR'])}, beban dingin {r['beban_dingin_kW']} kW")
    if "--tanpa-ifc" in argv:
        return
    tulis_ifc(M)
    tulis_dokumen(M, r)
    print(f"Selesai {time.time() - t0:.0f} s -> {IFC.name} {IFC.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main(sys.argv[1:])
