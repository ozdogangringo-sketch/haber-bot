"""
test_video_sureleri.py — Video slayt sürelerinin içerik yoğunluğuna göre dinamik hesaplanma testleri.
"""

from pathlib import Path
import sys

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

from src.video import slayt_surelerini_hesapla


def test_slayt_sureleri_bos_ve_tekli():
    """Boş veya tek slayt durumlarında beklenen süreler dönmeli."""
    assert slayt_surelerini_hesapla(0) == []
    assert slayt_surelerini_hesapla(1) == [4.2]
    assert slayt_surelerini_hesapla(1, varsayilan_kapak_suresi=5.0) == [5.0]


def test_slayt_sureleri_varsayilan_haber_olmadan():
    """Haber listesi verilmediğinde varsayılan hızlı detay süreleri (2.8-3.5s) hesaplanmalı."""
    # 3 slayt: 1 Kapak (4.2s) + 2 Detay (~3.12s her biri)
    sureler = slayt_surelerini_hesapla(3)
    assert len(sureler) == 3
    assert sureler[0] == 4.2
    for s in sureler[1:]:
        assert 2.8 <= s <= 3.5
    toplam = sum(sureler)
    assert 9.8 <= toplam <= 11.2


def test_slayt_sureleri_kisa_metin():
    """Kısa metinli haberlerde minimum taban süre (2.8s) uygulanmalı."""
    haberler = [{
        "detay_metni": "Kısa bir haber metni. Birkaç kelimeden ibaret.",
    }]
    sureler = slayt_surelerini_hesapla(3, haberler=haberler)
    assert len(sureler) == 3
    assert sureler[0] == 4.2
    # Çok az kelime olsa bile 2.8 saniyenin altına inmemeli
    for s in sureler[1:]:
        assert s >= 2.8
        assert s <= 3.5


def test_slayt_sureleri_uzun_metin():
    """Çok uzun ve veri dolu detay metinlerinde tavan süre (3.5s) aşılmamalı."""
    uzun_paragraf = " ".join(["kelime"] * 120)
    haberler = [{
        "detay_metni": f"{uzun_paragraf}\n\n{uzun_paragraf}",
    }]
    sureler = slayt_surelerini_hesapla(4, haberler=haberler)
    assert len(sureler) == 4
    assert sureler[0] == 4.2
    for s in sureler[1:]:
        assert s <= 3.5
    toplam = sum(sureler)
    # Sessiz/müzikli 4 slaytlık temel süre toplamı ~14.7s bandını aşmamalı
    assert toplam <= 15.0
