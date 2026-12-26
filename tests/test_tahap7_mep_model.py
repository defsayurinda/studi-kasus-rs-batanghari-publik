"""Uji 7.9 model MEP: hasil IFC dan ringkasannya (tanpa membangun ulang), plus fungsi ukuran."""
import json
import sys
from pathlib import Path

import pytest

AKAR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AKAR / "skrip"))
import tahap7_mep_model as m  # noqa: E402

ifcopenshell = pytest.importorskip("ifcopenshell")


@pytest.fixture(scope="module")
def ifc():
    return ifcopenshell.open(str(m.IFC))


@pytest.fixture(scope="module")
def js():
    return json.loads(m.JSN.read_text(encoding="utf-8"))


def test_ukuran():
    assert m.duct(0.35, 0.2) == 0.40            # 0,35/(4,5 x 0,2) = 0,389 m
    assert m.duct(1.4, 0.4) == 0.50             # 1,4/(7,0 x 0,4) = 0,50 m
    assert m.dn(1.0, 1.8) == 32 and m.dn(35, 2.4, maks=200) == 150   # d perlu 26,6 mm dan 136 mm


def test_jumlah_dan_sistem(ifc, js):
    el = ifc.by_type("IfcDistributionElement")
    assert len(el) == js["jumlah_unsur"] > 10000
    assert len(ifc.by_type("IfcDistributionSystem")) == len(m.SISTEM)
    assert all(e.ContainedInStructure for e in el)
    assert len({e.GlobalId for e in el}) == len(el)


def test_tiap_unsur_satu_sistem(ifc):
    n = sum(len(r.RelatedObjects) for r in ifc.by_type("IfcRelAssignsToGroup"))
    assert n == len(ifc.by_type("IfcDistributionElement"))


def test_alat_sesuai_data(ifc):
    """Jumlah alat = Data Beban MEP Rinci (M-10 4, M-11 4, M-12 3, M-13 4, M-14 2, M-15 6, M-05 6, M-06 6 + 1 usulan)."""
    tag = {e.Tag for e in ifc.by_type("IfcDistributionElement") if e.Tag}
    for awal, n in {"M-10-": 4, "M-11-": 4, "M-12-": 3, "M-13-": 4, "M-14-": 2, "M-15-": 6, "M-05-": 6, "M-06-": 7, "M-03-": 3, "E-01-": 2, "E-03-": 2}.items():
        assert sum(t.startswith(awal) for t in tag) == n, awal


def test_clash_dan_beban(js):
    assert js["clash_mep_mep"] <= 90
    assert len(js["clash_mep_str"]) <= 4
    assert js["beban_dingin_kW"] < js["kapasitas_chiller_kW"] * 0.85
    assert min(js["sisa_plafon_mm"].values()) > 0
    assert max(js["kecepatan_maks_m_s"].values()) <= 7.05


def test_tumpang_kenari():
    """Pemeriksa harus menangkap silangan nyata dan melepas duct yang sudah dipipihkan."""
    duct = {"padat": [("k", 0, 0, 0, 4, .4, .4)], "b": [0, 0, 0, 4, .4, .4], "data": {}}
    pipa = {"padat": [("p", "y", 2, -1, .34, 3, .05)], "b": [1.95, -1, .29, 2.05, 2, .39], "data": {}}
    assert m.tumpang(duct, pipa) > .05
    assert m.pipihkan(duct, 0, 1.85, 2.15, 0, .278)
    assert m.tumpang(duct, pipa) == 0
    k = duct["padat"][1]
    assert abs((k[5] - k[2]) * (k[6] - k[3]) - .16) < 1e-3   # luas penampang tetap 0,16 m2
