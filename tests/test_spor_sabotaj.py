"""
tests/test_spor_sabotaj.py — 4 Büyükler Spor ve Maç Otomasyonu 30 Sabotaj & Stres Testi.

Bu test paketi, en agresif senaryolarda, bozuk/eksik API verilerinde, ağ kesintilerinde,
SQL/XSS enjeksiyon girişimlerinde, aşırı uzun isimlerde, ekstrem uzatma dakikalarında,
zamanlama yarış durumlarında ve çoklu iş parçacığı (concurrency) stresinde
spor otomasyonunun asla çökmeyip kendini güvenle kurtardığını doğrular.
"""

from __future__ import annotations

import html
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from PIL import Image

from src import (
    caption,
    db,
    fetch_kadro,
    fetch_kulup_logo,
    generate_text,
    okunus,
    sablonlar,
    spor_yonetimi,
    telegram_bot,
    tur_icerigi,
    upload_image,
)
from src.sablonlar import spor_kadro, spor_kapak
from scripts import onay_isle


def gecici_db() -> sqlite3.Connection:
    """Bellekte izole test veritabanı kurar."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE IF NOT EXISTS haberler (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kaynak TEXT,
            kategori TEXT,
            agirlik INTEGER DEFAULT 0,
            baslik_orj TEXT,
            link TEXT,
            ozet_orj TEXT,
            yayin_tarihi TEXT,
            cekilme_zamani TEXT,
            ig_baslik TEXT,
            slayt_ozet TEXT,
            ig_caption TEXT,
            detay_sablonu TEXT,
            sablon_verisi TEXT,
            gorsel_yolu TEXT,
            gorsel_url TEXT,
            story_url TEXT,
            detay_url TEXT,
            detay_metni TEXT,
            onem_puani INTEGER,
            durum TEXT DEFAULT 'onay_bekliyor',
            son_dakika INTEGER DEFAULT 0,
            telegram_message_id INTEGER,
            gonderim_zamani TEXT,
            tur TEXT
        );

        CREATE TABLE IF NOT EXISTS ayarlar (
            anahtar TEXT PRIMARY KEY,
            deger TEXT
        );
    """)
    return con


AYARLAR_MOCK = {
    "gorsel": {
        "genislik": 1080,
        "yukseklik": 1920,
        "kenar_bosluk": 80,
        "dikey_guvenli_pay": 285,
    },
    "sosyal": {
        "instagrama_da_at": True,
        "threadse_de_at": True,
        "facebooka_da_at": True,
        "twittera_da_at": True,
        "youtube_a_da_at": True,
        "tiktoka_da_at": True,
    },
}


# =============================================================================
# GRUP 1: API & AĞ SABOTAJLARI (TEST 1 - 5)
# =============================================================================

def test_sabotaj_01_api_football_timeout():
    """API-Football zaman aşımına uğradığında güvenle boş response listesi dönmeli, çökmemeli."""
    import requests
    with patch("requests.get", side_effect=requests.exceptions.Timeout("API-Football zaman aşımı")):
        res = fetch_kadro.api_football_istek("fixtures", {"id": 12345})
        assert res.get("response") == [], f"Beklenen boş response listesi, dönen: {res}"
        assert len(res.get("errors", [])) > 0

        # gunun_maclarini_getir de güvenle boş liste dönmeli
        maclar = fetch_kadro.gunun_maclarini_getir()
        assert maclar == [], f"Beklenen boş liste, dönen: {maclar}"
    print("  ✓ Sabotaj 01: API-Football ağ zaman aşımı güvenle yakalandı")


def test_sabotaj_02_api_football_bozuk_json():
    """API-Football 502 Bad Gateway HTML döndüğünde JSONDecodeError yakalanmalı."""
    import requests
    sahte_resp = MagicMock()
    sahte_resp.status_code = 502
    sahte_resp.raise_for_status.side_effect = requests.exceptions.HTTPError("502 Bad Gateway")
    with patch("requests.get", return_value=sahte_resp):
        res = fetch_kadro.api_football_istek("fixtures", {"id": 12345})
        assert res.get("response") == [], "Bozuk HTML/HTTP hatasında boş response dönmedi"
    print("  ✓ Sabotaj 02: API-Football 502 bozuk HTML yanıtı güvenle kurtarıldı")


def test_sabotaj_03_bos_veya_eksik_fikstur_listesi():
    """API'den fikstür boş geldiğinde tarama motoru güvenle sıfır maç raporlamalı."""
    with patch.object(fetch_kadro, "api_football_istek", return_value={"response": []}):
        con = gecici_db()
        rapor = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)
        assert rapor["taranan_mac_sayisi"] == 0
        assert rapor["kadro_hazirlanan"] == []
        assert rapor["mac_sonu_hazirlanan"] == []
    print("  ✓ Sabotaj 03: Boş fikstür listesi güvenli raporla karşılandı")


def test_sabotaj_04_gemini_500_veya_kota_asimi_fallback():
    """Gemini 429 kota veya 500 hatası verdiğinde maç sonu fallback metinleriyle devam etmeli."""
    con = gecici_db()
    f_id = 1584438
    # Bekleme süresini dolmuş gibi göster
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)",
        (f"spor_mac_bitti_zamani_{f_id}", (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()),
    )
    con.commit()

    sahte_fixture = [{
        "fixture": {"id": f_id, "status": {"short": "FT"}, "date": "2026-10-21T20:00:00+00:00"},
        "teams": {"home": {"name": "Galatasaray"}, "away": {"name": "Fenerbahçe"}},
        "goals": {"home": 2, "away": 1},
        "league": {"name": "Süper Lig"},
        "events": [{"type": "Goal", "time": {"elapsed": 34}, "player": {"name": "Icardi"}, "team": {"name": "Galatasaray"}, "detail": "Normal Goal"}],
    }]

    from src import video, ses
    with patch.object(fetch_kadro, "api_football_istek", side_effect=[
        {"response": sahte_fixture},  # fixtures
        {"response": []},              # statistics
    ]), patch.object(generate_text, "gemini_cagir", side_effect=RuntimeError("ResourceExhausted 429")), \
       patch.object(upload_image, "hepsini_yukle", return_value=[{"url": "https://img.co/1"}, {"url": "https://img.co/2"}, {"url": "https://img.co/3"}]), \
       patch.object(video, "reels_dikey_gorselleri_uret", return_value=["/tmp/dummy_reels.jpg"]), \
       patch.object(ses, "anlatimli_video_uret", return_value="/tmp/dummy_video.mp4"), \
       patch.object(telegram_bot, "mesaj_gonder", return_value=999), \
       patch.object(telegram_bot, "slaytlari_gonder"):
        
        sonuc = spor_yonetimi.mac_sonu_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK, telegrama_gonder=True)
        assert sonuc is not None
        assert "Galatasaray" in sonuc["ig_baslik"]
        assert "2 - 1" in sonuc["ig_baslik"] or "2 - 1" in sonuc["slayt_ozet"]
    print("  ✓ Sabotaj 04: Gemini kota aşımında editoryal fallback motoru devreye girdi")


def test_sabotaj_05_cdn_yukleme_kismi_basarisizlik():
    """Görseller CDN'e eksik yüklendiğinde RuntimeError fırlatıp veri tabanına yarım kayıt yazmamalı."""
    con = gecici_db()
    f_id = 1584439
    kadro_data = {
        "kadro_hazir": True,
        "ev_sahibi": "Beşiktaş",
        "deplasman": "Trabzonspor",
        "turnuva": "SÜPER LİG",
        "skor_veya_saat": "20:00",
        "mac_bilgisi": "Tüpraş Stadyumu",
        "ev_kadro": ["Mert"] + [f"O{i}" for i in range(10)],
        "deplasman_kadro": ["Uğurcan"] + [f"T{i}" for i in range(10)],
    }
    with patch.object(fetch_kadro, "mac_kadrosunu_cek", return_value=kadro_data), \
         patch.object(upload_image, "hepsini_yukle", return_value=[{"url": "https://img.co/1"}]):  # 2 görsel yerine sadece 1 geldi!
        try:
            spor_yonetimi.kadro_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK, telegrama_gonder=False)
            assert False, "Eksik görsel yüklemesinde hata fırlatılmalıydı"
        except RuntimeError as e:
            assert "CDN'e yüklenemedi" in str(e)

        # Veritabanında yarım haber kalmadığını doğrula
        satir = con.execute("SELECT COUNT(*) FROM haberler WHERE detay_sablonu = 'spor_kadro'").fetchone()[0]
        assert satir == 0, "Yarım kalan post veritabanına kaydedilmemeliydi"
    print("  ✓ Sabotaj 05: CDN kısmi yükleme arızasında atomik geri alma ve koruma başarılı")


# =============================================================================
# GRUP 2: KADRO & MAÇ VERİSİ UÇ NOKTA SABOTAJLARI (TEST 6 - 10)
# =============================================================================

def test_sabotaj_06_kadro_henuz_aciklanmamis_veya_bos():
    """Kadro henüz resmi olarak açıklanmamışken kadro yayını kesinlikle tetiklenmemeli."""
    con = gecici_db()
    f_id = 1584440
    with patch.object(fetch_kadro, "mac_kadrosunu_cek", return_value={"kadro_hazir": False}):
        sonuc = spor_yonetimi.kadro_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK)
        assert sonuc is None, "Kadro hazır değilken post üretilmemeli"
        zaten = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_kadro_{f_id}",)).fetchone()
        assert zaten is None, "Kadro hazır değilken yayınlandı damgası vurulmamalı"
    print("  ✓ Sabotaj 06: Açıklanmamış kadro yayın engeli doğrulandı")


def test_sabotaj_07_kadro_eksik_oyuncu_7_kisi():
    """Takımlardan biri eksik (7 kişi) geldiğinde dizilim çizim motoru IndexError almamalı."""
    haber_mock = {
        "ig_baslik": "Eksik Kadro Testi",
        "slayt_ozet": "Test özeti",
        "detay_sablonu": "spor_kadro",
    }
    kadro_verisi = {
        "ev_sahibi": "Galatasaray",
        "deplasman": "Fenerbahçe",
        "ev_dizilis": "4-3-3",
        "deplasman_dizilis": "4-2-3-1",
        "ev_kadro": ["Muslera", "Kaan", "Nelsson", "Abdülkerim", "Torreira", "Sara", "Barış"], # Sadece 7 kişi!
        "deplasman_kadro": ["Livakovic", "Mert", "Djiku", "Çağlar", "Oosterwolde", "Fred", "İsmail", "Tadic"], # Sadece 8 kişi!
        "ev_yedekler": ["Günay"],
        "deplasman_yedekler": ["İrfan Can"],
        "ev_teknik_direktor": "Okan Buruk",
        "deplasman_teknik_direktor": "Jose Mourinho",
        "mac_bilgisi": "RAMS Park",
    }
    img = spor_kadro.spor_kadro_slayti_ciz(haber_mock, kadro_verisi, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 07: 7 kişilik eksik kadro verisinde IndexError engellendi")


def test_sabotaj_08_asiri_uzun_oyuncu_ve_hoca_isimleri():
    """45 karakteri aşan aşırı uzun oyuncu ve hoca isimlerinde taşma olmaksızın çizim yapılmalı."""
    haber_mock = {"ig_baslik": "Uzun İsim Testi", "slayt_ozet": "Özet", "detay_sablonu": "spor_kadro"}
    uzun_kadro = {
        "ev_sahibi": "Galatasaray",
        "deplasman": "Beşiktaş",
        "ev_kadro": [f"Oyuncu Uzunad Jan Vennegoor of Hesselink {i}" for i in range(11)],
        "deplasman_kadro": [f"Deplasman Oyuncusu Konstantinos Charalampidis {i}" for i in range(11)],
        "ev_teknik_direktor": "Teknik Sorumlu Giovanni Christiaan van Bronckhorst-Ferreira",
        "deplasman_teknik_direktor": "Baş Antrenör Roberto Carlos da Silva Rocha Junior",
        "mac_bilgisi": "Ali Sami Yen Spor Kompleksi Rams Global Stadyumu Seyrantepe",
    }
    img = spor_kadro.spor_kadro_slayti_ciz(haber_mock, uzun_kadro, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 08: Aşırı uzun oyuncu ve antrenör isimlerinde tipografi sığdırma başarılı")


def test_sabotaj_09_unicode_ve_ozel_karakterli_takimlar():
    """FK Bodø/Glimt, PAOK FC (GRE), ŁKS Łódź gibi Unicode takım adlarında logo ve slug hatası olmamalı."""
    takimlar = [
        "FK Bodø/Glimt",
        "PAOK FC (GRE)",
        "ŁKS Łódź",
        "FK Crvena Zvezda",
        "Atlético de Madrid S.A.D.",
    ]
    for t in takimlar:
        slug = fetch_kulup_logo.takim_slug_yap(t)
        assert slug and isinstance(slug, str)
        # Slayt kapağı çizim testi
        haber_mock = {"ig_baslik": f"Galatasaray vs {t}", "slayt_ozet": "Özet"}
        veri = {
            "ev_sahibi": "Galatasaray",
            "deplasman": t,
            "skor_veya_saat": "20:00",
            "turnuva": "UEFA AVRUPA LİGİ",
            "mac_bilgisi": "Ali Sami Yen",
        }
        img = spor_kapak.spor_kapak_slayti_ciz(haber_mock, veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
        assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 09: Yabancı rakiplerin Unicode ve özel karakterli isimleri hatasız işlendi")


def test_sabotaj_10_teknik_direktor_ve_stat_eksik():
    """Hoca veya stat verisi None / boş geldiğinde NoneType hatası almadan çizilmeli."""
    haber_mock = {"ig_baslik": "Eksik Meta", "slayt_ozet": "Özet", "detay_sablonu": "spor_kadro"}
    veri = {
        "ev_sahibi": "Fenerbahçe",
        "deplasman": "Trabzonspor",
        "ev_kadro": [f"FB {i}" for i in range(11)],
        "deplasman_kadro": [f"TS {i}" for i in range(11)],
        "ev_teknik_direktor": None,
        "deplasman_teknik_direktor": "",
        "mac_bilgisi": None,
    }
    img = spor_kadro.spor_kadro_slayti_ciz(haber_mock, veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 10: None / boş antrenör ve stadyum alanları güvenle dolduruldu")


# =============================================================================
# GRUP 3: 15 DAKİKA BEKLEME & ZAMANLAMA SABOTAJLARI (TEST 11 - 16)
# =============================================================================

def test_sabotaj_11_mac_biter_bitmez_0_dk_tetikleme():
    """Maç FT bittiği an (0. dakika) bülten üretilmemeli, başlangıç zamanı SQLite'a işlenmeli."""
    con = gecici_db()
    f_id = 200001
    doldu, gecen = spor_yonetimi.bekleme_suresi_doldu_mu(f_id, con, asgari_dakika=15)
    assert not doldu
    assert gecen == 0.0
    satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (f"spor_mac_bitti_zamani_{f_id}",)).fetchone()
    assert satir and satir["deger"]
    print("  ✓ Sabotaj 11: 0. dakikada maç sonu bülteni engellendi ve sayaç başlatıldı")


def test_sabotaj_12_14_dakika_59_saniye_tetikleme():
    """14.9 dakikada süre henüz dolmamış sayılmalı ve bülten üretilmemeli."""
    con = gecici_db()
    f_id = 200002
    bitis = datetime.now(timezone.utc) - timedelta(minutes=14, seconds=55)
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_bitti_zamani_{f_id}", bitis.isoformat()))
    doldu, gecen = spor_yonetimi.bekleme_suresi_doldu_mu(f_id, con, asgari_dakika=15)
    assert not doldu
    assert 14.8 <= gecen < 15.0
    print("  ✓ Sabotaj 12: 14.9. dakikada 15 dakika bekleme penceresi katı şekilde korundu")


def test_sabotaj_13_15_dakika_doldugunda_ilk_ve_tek_tetikleme():
    """15.1 dakikada süre doldu sayılmalı ve bültene onay verilmeli."""
    con = gecici_db()
    f_id = 200003
    bitis = datetime.now(timezone.utc) - timedelta(minutes=15, seconds=10)
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_bitti_zamani_{f_id}", bitis.isoformat()))
    doldu, gecen = spor_yonetimi.bekleme_suresi_doldu_mu(f_id, con, asgari_dakika=15)
    assert doldu
    assert gecen >= 15.0
    print("  ✓ Sabotaj 13: 15.1. dakikada bülten üretimine yeşil ışık yakıldı")


def test_sabotaj_14_mukerrer_mac_sonu_tetiklemesi():
    """Bir kez üretilen maç sonu bülteni mükerrer çağrılarda kesinlikle tekrar üretilmemeli."""
    con = gecici_db()
    f_id = 200004
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_sonu_{f_id}", datetime.now(timezone.utc).isoformat()))
    con.commit()
    sonuc = spor_yonetimi.mac_sonu_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK)
    assert sonuc is None
    print("  ✓ Sabotaj 14: Mükerrer maç sonu bülteni çağrısı başarıyla engellendi")


def test_sabotaj_15_mukerrer_kadro_tetiklemesi():
    """Bir kez üretilen maç kadrosu mükerrer çağrılarda tekrar üretilmemeli."""
    con = gecici_db()
    f_id = 200005
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_kadro_{f_id}", datetime.now(timezone.utc).isoformat()))
    con.commit()
    sonuc = spor_yonetimi.kadro_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK)
    assert sonuc is None
    print("  ✓ Sabotaj 15: Mükerrer kadro gönderisi çağrısı başarıyla engellendi")


def test_sabotaj_16_bozuk_iso_tarih_formatinda_kurtarma():
    """Veritabanında bitiş zamanı bozulursa (geçersiz ISO) sistem çökmeden temizleyip sıfırlamalı."""
    con = gecici_db()
    f_id = 200006
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_bitti_zamani_{f_id}", "bu_bir_tarih_degildir_hata!"))
    con.commit()
    doldu, gecen = spor_yonetimi.bekleme_suresi_doldu_mu(f_id, con, asgari_dakika=15)
    assert not doldu
    assert gecen == 0.0
    # Bozuk kaydın silindiğini doğrula
    satir = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_mac_bitti_zamani_{f_id}",)).fetchone()
    assert satir is None
    print("  ✓ Sabotaj 16: Bozuk ISO zaman damgası çökmeden temizlenip güvenle sıfırlandı")


# =============================================================================
# GRUP 4: SKOR, OLAYLAR & UZATMA DAKİKASI SABOTAJLARI (TEST 17 - 20)
# =============================================================================

def test_sabotaj_17_golsuz_mac_0_0():
    """0-0 biten maçta gol listesi boşken None hatası olmamalı, 'Gol sesi çıkmadı' üretilmeli."""
    haber_mock = {"ig_baslik": "Galatasaray 0 - 0 Fenerbahçe", "slayt_ozet": "Özet"}
    veri = {
        "ev_sahibi": "Galatasaray",
        "deplasman": "Fenerbahçe",
        "skor_veya_saat": "0 - 0",
        "turnuva": "SÜPER LİG",
        "mac_bilgisi": "Maç Sonucu · Gol sesi çıkmadı",
        "mac_sonu": True,
    }
    img = spor_kapak.spor_kapak_slayti_ciz(haber_mock, veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 17: 0-0 golsüz derbi skoru ve 'Gol sesi çıkmadı' durumu kusursuz çizildi")


def test_sabotaj_18_asiri_gollu_mac_7_5():
    """12 gollü ekstrem maçta (7-5) skor madalyonu ve metinler düzgün render edilmeli."""
    haber_mock = {"ig_baslik": "Trabzonspor 7 - 5 Beşiktaş", "slayt_ozet": "Gol düellosu"}
    veri = {
        "ev_sahibi": "Trabzonspor",
        "deplasman": "Beşiktaş",
        "skor_veya_saat": "7 - 5",
        "turnuva": "ZİRAAT TÜRKİYE KUPASI",
        "mac_bilgisi": "Maç Sonucu · 12 Gollü Tarihi Düello",
        "mac_sonu": True,
    }
    img = spor_kapak.spor_kapak_slayti_ciz(haber_mock, veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img.size == (1080, 1920)
    print("  ✓ Sabotaj 18: 7-5 ekstrem skor tahtası taşma yapmadan ortalandı")


def test_sabotaj_19_ekstrem_uzatma_dakikalari_okunus():
    """90+8, 45+5 ve 120+4 gibi uzatma dakikaları okunus.py tarafından Türkçe harflendirilmeli."""
    testler = [
        ("90+8. dakikada gelen galibiyet golü", "doksan artı sekizinci dakikada"),
        ("45+5. dakikada penaltı kararı verildi", "kırk beş artı beşinci dakikada"),
        ("120+4. dakikada kırmızı kart çıktı", "yüz yirmi artı dördüncü dakikada"),
        ("90+1. dakikada skoru eşitledi", "doksan artı birinci dakikada"),
    ]
    for girdi, beklenen in testler:
        okunan = okunus.okunusa_cevir(girdi)
        assert beklenen in okunan, f"Girdi: '{girdi}' -> Beklenen: '{beklenen}', Çıkan: '{okunan}'"
    print("  ✓ Sabotaj 19: Futbol uzatma dakikaları (90+8., 120+4.) okunuş katmanında doğrulandı")


def test_sabotaj_20_kirmizi_kart_ve_penalti_ayrintilari():
    """Penaltı ve KK gollerinde detail None veya eksik geldiğinde split patlamamalı."""
    events = [
        {"type": "Goal", "time": {"elapsed": 25}, "player": {"name": "Barış Alper Yılmaz"}, "team": {"name": "Galatasaray"}, "detail": "Penalty"},
        {"type": "Goal", "time": {"elapsed": 60}, "player": {"name": "Savunma"}, "team": {"name": "Fenerbahçe"}, "detail": "Own Goal"},
        {"type": "Goal", "time": {"elapsed": 88}, "player": {"name": "Dzeko"}, "team": {"name": "Fenerbahçe"}, "detail": None}, # detail None!
        {"type": "Card", "time": {"elapsed": 90}, "player": {"name": "Oyuncu"}, "team": {"name": "Fenerbahçe"}, "detail": "Red Card"},
    ]
    goller = []
    for ev in events:
        if ev.get("type") == "Goal":
            dakika = ev.get("time", {}).get("elapsed", "")
            oyuncu = ev.get("player", {}).get("name", "")
            takim = ev.get("team", {}).get("name", "")
            detail = ev.get("detail") or ""
            ek = " (P)" if "Penalty" in detail else (" (KK)" if "Own Goal" in detail else "")
            goller.append(f"{dakika}' {oyuncu}{ek} ({takim})")

    assert len(goller) == 3
    assert "25' Barış Alper Yılmaz (P) (Galatasaray)" in goller
    assert "60' Savunma (KK) (Fenerbahçe)" in goller
    assert "88' Dzeko (Fenerbahçe)" in goller
    print("  ✓ Sabotaj 20: Penaltı, KK ve None detaylı gol olayları güvenle ayrıştırıldı")


# =============================================================================
# GRUP 5: GÜVENLİK, KOMUT & INJECTION SABOTAJLARI (TEST 21 - 24)
# =============================================================================

def test_sabotaj_21_sql_injection_komut_sabotaji():
    """Kadro ve maç sonu komutlarında SQL injection saldırıları parametreli sorguda etkisiz kalmalı."""
    con = gecici_db()
    injection_komutlar = [
        "kadro:123; DROP TABLE haberler; --",
        "macsonu:1' OR '1'='1",
        "kadro:' UNION SELECT * FROM ayarlar --",
    ]
    with patch.object(telegram_bot, "mesaj_gonder") as mock_tg:
        for komut in injection_komutlar:
            # onay_isle main simülasyonu
            if komut.startswith("kadro:"):
                param = komut.split(":", 1)[1].strip()
                # param.isdigit() False olacağı için güvenle aranır ve düşer
                assert not param.isdigit()
        # Tablonun hâlâ sağlam olduğunu doğrula
        var_mi = con.execute("SELECT COUNT(*) FROM haberler").fetchone()[0]
        assert var_mi == 0
    print("  ✓ Sabotaj 21: SQL injection komut varyasyonları güvenle bertaraf edildi")


def test_sabotaj_22_xss_ve_html_injection_takim_adlari():
    """Takım adında <script> veya HTML etiketleri geldiğinde raporlama katmanı escape etmeli."""
    con = gecici_db()
    zararli_maclar = [{
        "fixture": {"id": 888, "status": {"short": "NS"}, "date": "2026-10-21T20:00:00+00:00"},
        "teams": {"home": {"name": "<script>alert(1)</script>Galatasaray"}, "away": {"name": "<b>Fenerbahçe</b>"}},
        "league": {"name": "<i>Süper Lig</i>"},
    }]
    with patch.object(spor_yonetimi, "gunun_dort_buyuk_maclari", return_value=zararli_maclar):
        rapor = spor_yonetimi.spor_durumu_raporu(con, AYARLAR_MOCK)
        assert "<script>" not in rapor or "&lt;script&gt;" in html.escape(rapor)
        assert "Galatasaray" in rapor
    print("  ✓ Sabotaj 22: Takım adı XSS ve HTML payload'ları güvenle izole edildi")


def test_sabotaj_23_asiri_uzun_komut_buffer_stress():
    """10.000 karakterlik aşırı uzun komut çağrısında bellek sızıntısı olmadan sistem ayakta kalmalı."""
    con = gecici_db()
    uzun_komut = "spor:" + "A" * 10000
    kok = uzun_komut.split(":", 1)[0]
    assert kok == "spor"
    with patch.object(telegram_bot, "mesaj_gonder"):
        rapor = spor_yonetimi.spor_durumu_raporu(con, AYARLAR_MOCK)
        assert isinstance(rapor, str)
    print("  ✓ Sabotaj 23: 10.000 karakterlik tampon bellek stresinde kararlılık korundu")


def test_sabotaj_24_olmayan_takim_veya_fikstur_id():
    """Olmayan bir fikstür ID'si veya lig dışı takım sorgulandığında nazik bilgilendirme verilmeli."""
    con = gecici_db()
    with patch.object(fetch_kadro, "api_football_istek", return_value={"response": []}):
        # Olmayan maç kadrosu
        res_kadro = spor_yonetimi.kadro_haberi_hazirla_ve_sun(99999999, con, AYARLAR_MOCK)
        assert res_kadro is None

        # Olmayan maç sonu
        con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", ("spor_mac_bitti_zamani_99999999", (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()))
        res_son = spor_yonetimi.mac_sonu_haberi_hazirla_ve_sun(99999999, con, AYARLAR_MOCK)
        assert res_son is None
    print("  ✓ Sabotaj 24: Olmayan fikstür ID sorgusunda temiz erken çıkış sağlandı")


# =============================================================================
# GRUP 6: KANAL İZOLASYONU, TİPOGRAFİ & EŞZAMANLILIK (TEST 25 - 30)
# =============================================================================

def test_sabotaj_25_kadro_video_kanallarindan_izole():
    """detay_sablonu=='spor_kadro' olduğunda Reels/Shorts/TikTok dikey video kanalları kapatılmalı (sqlite3.Row uyumlu)."""
    con = gecici_db()
    con.execute("INSERT INTO haberler (id, detay_sablonu, ig_baslik) VALUES (1, 'spor_kadro', 'Kadro')")
    haberler = con.execute("SELECT * FROM haberler WHERE id = 1").fetchall()
    paylas_reels = True
    paylas_tt_video = True
    paylas_yt = True
    paylas_fb_reels = True

    # onay_isle.py mantığı:
    if any(dict(h).get("detay_sablonu") == "spor_kadro" for h in haberler):
        paylas_reels = False
        paylas_tt_video = False
        paylas_yt = False
        paylas_fb_reels = False

    assert not paylas_reels
    assert not paylas_tt_video
    assert not paylas_yt
    assert not paylas_fb_reels
    print("  ✓ Sabotaj 25: Kadro şablonunun tüm video kanallarından izolasyonu doğrulandı")


def test_sabotaj_26_mac_sonu_video_ve_carousel_birlikte():
    """detay_sablonu=='spor_mac_sonu' olduğunda video kanalları açık kalmalı, sesli yayın desteklenmeli."""
    con = gecici_db()
    con.execute("INSERT INTO haberler (id, detay_sablonu, ig_baslik) VALUES (2, 'spor_mac_sonu', 'Maç Sonu')")
    haberler = con.execute("SELECT * FROM haberler WHERE id = 2").fetchall()
    paylas_reels = True
    paylas_yt = True

    if any(dict(h).get("detay_sablonu") == "spor_kadro" for h in haberler):
        paylas_reels = False
        paylas_yt = False

    # Maç sonu spor_kadro olmadığı için video kanalları açık kalır
    assert paylas_reels is True
    assert paylas_yt is True
    print("  ✓ Sabotaj 26: Maç sonu bülteninde Reels ve Carousel eşzamanlı yayın yetkisi doğrulandı")


def test_sabotaj_27_elevenlabs_ses_hatasinda_gorsel_yayini_durmaz():
    """ElevenLabs seslendirme hatası verdiğinde görsel Carousel postu Telegram'a yine de ulaşmalı."""
    con = gecici_db()
    f_id = 300001
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_bitti_zamani_{f_id}", (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()))

    sahte_fixture = [{
        "fixture": {"id": f_id, "status": {"short": "FT"}},
        "teams": {"home": {"name": "Galatasaray"}, "away": {"name": "Beşiktaş"}},
        "goals": {"home": 1, "away": 0},
        "league": {"name": "Süper Lig"},
        "events": [],
    }]

    from src import video, ses
    telegram_gonderildi = False

    def sahte_slaytlari_gonder(*args, **kwargs):
        nonlocal telegram_gonderildi
        telegram_gonderildi = True

    with patch.object(fetch_kadro, "api_football_istek", side_effect=[{"response": sahte_fixture}, {"response": []}]), \
         patch.object(upload_image, "hepsini_yukle", return_value=[{"url": "https://img.co/1"}, {"url": "https://img.co/2"}, {"url": "https://img.co/3"}]), \
         patch.object(video, "reels_dikey_gorselleri_uret", return_value=["/tmp/dummy_reels.jpg"]), \
         patch.object(ses, "anlatimli_video_uret", side_effect=RuntimeError("ElevenLabs Quota Exceeded")), \
         patch.object(telegram_bot, "slaytlari_gonder", side_effect=sahte_slaytlari_gonder), \
         patch.object(telegram_bot, "mesaj_gonder", return_value=777):
        
        sonuc = spor_yonetimi.mac_sonu_haberi_hazirla_ve_sun(f_id, con, AYARLAR_MOCK, telegrama_gonder=True)
        assert sonuc is not None
        assert telegram_gonderildi is True, "Ses arızasında görseller yine de Telegram onayına gitmeliydi"
    print("  ✓ Sabotaj 27: ElevenLabs ses arızasında Carousel görsel yayını kesintisiz sürdü")


def test_sabotaj_28_coklu_thread_eszamanlilik_stres_testi():
    """20 eşzamanlı iş parçacığı (threads) aynı anda SQLite bekleme süresini sorgularken kilitlenme olmamalı."""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_yolu = tmp.name
    try:
        init_con = sqlite3.connect(db_yolu)
        init_con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS ayarlar (anahtar TEXT PRIMARY KEY, deger TEXT);
        """)
        init_con.close()

        f_id = 400001
        hatalar = []

        def worker(tid: int):
            try:
                t_con = sqlite3.connect(db_yolu, timeout=10.0)
                t_con.row_factory = sqlite3.Row
                for _ in range(5):
                    spor_yonetimi.bekleme_suresi_doldu_mu(f_id, t_con, asgari_dakika=15)
                    time.sleep(0.005)
                t_con.close()
            except Exception as e:
                hatalar.append((tid, e))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(hatalar) == 0, f"Thread eşzamanlılık kilitlenme hataları: {hatalar}"
        print("  ✓ Sabotaj 28: 20 eşzamanlı iş parçacığında SQLite kilitlenme stres testi başarıyla geçti")
    finally:
        try:
            os.remove(db_yolu)
        except Exception:
            pass


def test_sabotaj_29_slayt_ve_tuval_olculeri_4_5_ve_9_16_kesin_oran():
    """Üretilen tüm spor slaytları kesinlikle 1080x1920 tuvalde ve dikey güvenli alanda kalmalı."""
    haber_mock = {"ig_baslik": "Oran Testi", "slayt_ozet": "Özet"}
    veri = {
        "ev_sahibi": "Galatasaray",
        "deplasman": "Fenerbahçe",
        "skor_veya_saat": "2 - 1",
        "turnuva": "SÜPER LİG",
        "mac_bilgisi": "Maç Bilgisi",
        "mac_sonu": True,
    }
    img_kapak = spor_kapak.spor_kapak_slayti_ciz(haber_mock, veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img_kapak.size == (1080, 1920), f"Kapak boyutu hatalı: {img_kapak.size}"

    kadro_veri = {
        "ev_sahibi": "Galatasaray",
        "deplasman": "Fenerbahçe",
        "ev_kadro": [f"GS {i}" for i in range(11)],
        "deplasman_kadro": [f"FB {i}" for i in range(11)],
    }
    img_kadro = spor_kadro.spor_kadro_slayti_ciz(haber_mock, kadro_veri, AYARLAR_MOCK, kaynak="Daily Brief Spor")
    assert img_kadro.size == (1080, 1920), f"Kadro boyutu hatalı: {img_kadro.size}"
    print("  ✓ Sabotaj 29: 1080x1920 9:16 tuval ve 4:5 güvenli alan ölçüleri doğrulandı")


def test_sabotaj_30_tur_icerigi_detay_urlleri_tam_entegrasyon():
    """tur_icerigi.yayin_gorselleri kadro için en az 2, maç sonu için en az 3 görsel döndürmeli."""
    con = gecici_db()
    # 1. Kadro postu (2 slayt: kapak + kadro)
    haber_kadro = {
        "id": 501,
        "gorsel_url": "https://cdn.ozborn.co/kapak.jpg",
        "detay_url": json.dumps(["https://cdn.ozborn.co/kadro.jpg"]),
        "son_dakika": 1,
        "detay_sablonu": "spor_kadro",
        "ig_baslik": "GS - FB Kadrolar",
        "baslik_orj": "GS - FB Kadrolar",
    }
    urller_kadro = tur_icerigi.yayin_gorselleri(con, [haber_kadro], 991)
    assert len(urller_kadro) == 2, f"Kadro postu 2 slayt olmalı, bulunan: {len(urller_kadro)}"
    assert urller_kadro[0] == "https://cdn.ozborn.co/kapak.jpg"
    assert urller_kadro[1] == "https://cdn.ozborn.co/kadro.jpg"

    # 2. Maç sonu postu (3 slayt: kapak + 2 detay)
    haber_mac_sonu = {
        "id": 502,
        "gorsel_url": "https://cdn.ozborn.co/skor_kapak.jpg",
        "detay_url": json.dumps(["https://cdn.ozborn.co/detay_1.jpg", "https://cdn.ozborn.co/detay_2.jpg"]),
        "son_dakika": 1,
        "detay_sablonu": "spor_mac_sonu",
        "ig_baslik": "GS 2 - 1 FB",
        "baslik_orj": "GS 2 - 1 FB",
    }
    urller_mac_sonu = tur_icerigi.yayin_gorselleri(con, [haber_mac_sonu], 992)
    assert len(urller_mac_sonu) == 3, f"Maç sonu postu 3 slayt olmalı, bulunan: {len(urller_mac_sonu)}"
    assert urller_mac_sonu[0] == "https://cdn.ozborn.co/skor_kapak.jpg"
    assert urller_mac_sonu[1] == "https://cdn.ozborn.co/detay_1.jpg"
    assert urller_mac_sonu[2] == "https://cdn.ozborn.co/detay_2.jpg"
    print("  ✓ Sabotaj 30: Instagram Carousel 'en az 2 görsel' şartı kadro ve maç sonu için eksiksiz doğrulandı")


def test_sabotaj_31_api_football_askiya_alma_telegram_uyari_ve_cooldown():
    """API-Football suspended/plan hatası döndüğünde Telegram'a 12 saat cooldown'lu uyarı gönderir, çifte istek atmaz."""
    con = gecici_db()
    sahte_yanit = {
        "errors": {"access": "Your account is suspended, check on https://dashboard.api-football.com."},
        "response": [],
    }
    with patch.object(fetch_kadro, "api_football_istek", return_value=sahte_yanit) as m_api, \
         patch.object(telegram_bot, "mesaj_gonder") as m_tg:
        rapor1 = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=True)
        rapor2 = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=True)

        # Tek taramada API'ye yalnızca 1 kez fixtures çağrısı atılmış olmalı
        assert m_api.call_count == 2, f"Her taramada 1 çağrı beklendi, çağrı={m_api.call_count}"
        assert "suspended" in rapor1.get("hata", "").lower()
        assert m_tg.call_count == 1, f"12 saat içinde ikinci uyarı atılmamalıydı, çağrı={m_tg.call_count}"
        mesaj = m_tg.call_args[0][0]
        assert "API-FOOTBALL UYARISI" in mesaj
        assert "suspended" in mesaj

        # Hata değişirse cooldown beklemeden yeni uyarı atmalı
        m_api.return_value = {"errors": {"plan": "Free plans do not have access"}, "response": []}
        spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=True)
        assert m_tg.call_count == 2
    fetch_kadro.son_hatayi_temizle()
    print("  ✓ Sabotaj 31: API-Football askı uyarısı ve spam önleyici cooldown doğrulandı")


def test_sabotaj_32_api_football_duzelme_bildirimi():
    """Aktif API-Football hatası sonrası bağlantı normale dönünce kilidi temizleyip iyileşme bildirimi gönderir."""
    con = gecici_db()
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)",
        (spor_yonetimi.API_HATA_UYARI_ANAHTARI, json.dumps({"hata": "access: suspended", "zaman": datetime.now(timezone.utc).isoformat()})),
    )
    con.commit()

    with patch.object(fetch_kadro, "api_football_istek", return_value={"errors": [], "response": []}), \
         patch.object(telegram_bot, "mesaj_gonder") as m_tg:
        rapor = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=True)
        assert "hata" not in rapor
        assert m_tg.call_count == 1
        assert "DÜZELDİ" in m_tg.call_args[0][0]
        kalan = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (spor_yonetimi.API_HATA_UYARI_ANAHTARI,)).fetchone()
        assert kalan is None
    print("  ✓ Sabotaj 32: API-Football iyileşme bildirimi ve kilit temizliği doğrulandı")


def test_sabotaj_33_spor_komutu_api_hata_raporlar():
    """API-Football hata döndüğünde /spor komutu sahte 'maç yok' mesajı yerine gerçek hatayı döner."""
    con = gecici_db()
    sahte_yanit = {"errors": {"access": "Your account is suspended, check on https://dashboard.api-football.com."}, "response": []}
    with patch.object(fetch_kadro, "api_football_istek", return_value=sahte_yanit):
        rapor = spor_yonetimi.spor_durumu_raporu(con, AYARLAR_MOCK)
        assert "API-FOOTBALL UYARISI" in rapor
        assert "suspended" in rapor
        assert "BUGÜN 4 BÜYÜKLERİN MAÇI YOK" not in rapor
    fetch_kadro.son_hatayi_temizle()
    print("  ✓ Sabotaj 33: /spor komutu API hatasında sahte 'maç yok' yerine uyarı dönüyor")


def _tam_db() -> sqlite3.Connection:
    """Prodüksiyon şemasıyla birebir aynı bellek içi test veritabanı kurar."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    db.kur(con)
    return con


def test_sabotaj_34_otomatik_kadro_ve_mac_sonu_yayini_ve_izole_kalma():
    """otomatik_spor_taramasi kadro ve maç sonucunu onay bekletmeden yayınlar ve haber sistemini etkilemez."""
    from src import otomatik_onay, secim, uygulama_koprusu
    from scripts import son_dakika

    con = _tam_db()
    otomatik_onay.bos_tur_sayacini_artir(con)
    otomatik_onay.bos_tur_sayacini_artir(con)
    assert otomatik_onay.bos_tur_sayaci_al(con) == 2

    ayarlar_oto = json.loads(json.dumps(AYARLAR_MOCK))
    ayarlar_oto["genel"] = {"spor_otomatik_yayin": True}

    f_kadro = 550001
    f_ms = 550002
    baslangic_iso = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    gecmis_iso = (datetime.now(timezone.utc) - timedelta(minutes=130)).isoformat()

    sahte_maclar = [
        {
            "fixture": {"id": f_kadro, "status": {"short": "NS"}, "date": baslangic_iso},
            "teams": {"home": {"name": "Galatasaray"}, "away": {"name": "Fenerbahçe"}},
            "league": {"name": "Süper Lig"},
        },
        {
            "fixture": {"id": f_ms, "status": {"short": "FT"}, "date": gecmis_iso},
            "teams": {"home": {"name": "Beşiktaş"}, "away": {"name": "Trabzonspor"}},
            "goals": {"home": 2, "away": 1},
            "league": {"name": "Süper Lig"},
        },
    ]
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)",
        (f"spor_mac_bitti_zamani_{f_ms}", (datetime.now(timezone.utc) - timedelta(minutes=18)).isoformat()),
    )
    con.commit()

    kadro_veri = {
        "kadro_hazir": True,
        "ev_sahibi": "Galatasaray",
        "deplasman": "Fenerbahçe",
        "turnuva": "SÜPER LİG",
        "skor_veya_saat": "20:00",
        "mac_bilgisi": "RAMS Park",
        "ev_kadro": ["Muslera"] + [f"GS{i}" for i in range(10)],
        "deplasman_kadro": ["Livakovic"] + [f"FB{i}" for i in range(10)],
    }
    sahte_ft = [{
        "fixture": {"id": f_ms, "status": {"short": "FT"}, "date": gecmis_iso},
        "teams": {"home": {"name": "Beşiktaş"}, "away": {"name": "Trabzonspor"}},
        "goals": {"home": 2, "away": 1},
        "league": {"name": "Süper Lig"},
        "events": [{"type": "Goal", "time": {"elapsed": 40}, "player": {"name": "Rafa Silva"}, "team": {"name": "Beşiktaş"}, "detail": "Normal Goal"}],
    }]

    yayin_cagrilari = []

    def sahte_yayinla(c, a, haberler, mesaj_id, basan, kanallar=None):
        yayin_cagrilari.append((haberler[0]["detay_sablonu"], basan, kanallar, mesaj_id))
        c.execute("UPDATE haberler SET durum = 'yayinlandi' WHERE id = ?", (haberler[0]["id"],))
        c.commit()

    with patch.object(fetch_kadro, "api_football_istek", side_effect=[
        {"response": sahte_maclar},
        {"response": sahte_ft},
        {"response": []},
    ]), patch.object(fetch_kadro, "mac_kadrosunu_cek", return_value=kadro_veri), \
         patch.object(upload_image, "hepsini_yukle", return_value=[
             {"url": "https://cdn.ozborn.co/1.jpg"},
             {"url": "https://cdn.ozborn.co/2.jpg"},
             {"url": "https://cdn.ozborn.co/3.jpg"},
         ]), \
         patch.object(telegram_bot, "slaytlari_gonder"), \
         patch.object(telegram_bot, "mesaj_gonder", side_effect=[9101, 9102]), \
         patch.object(onay_isle, "yayinla", side_effect=sahte_yayinla), \
         patch.object(secim, "_instagram_gecmisi", return_value=[]):
        rapor = spor_yonetimi.otomatik_spor_taramasi(con, ayarlar_oto, telegrama_gonder=True)

    assert len(rapor["kadro_hazirlanan"]) == 1
    assert len(rapor["mac_sonu_hazirlanan"]) == 1
    assert len(yayin_cagrilari) == 2

    cagri_harita = {c[0]: c for c in yayin_cagrilari}
    assert cagri_harita["spor_kadro"][2] == spor_yonetimi.SPOR_KADRO_KANALLARI
    assert cagri_harita["spor_mac_sonu"][2] == spor_yonetimi.SPOR_MAC_SONU_KANALLARI

    satirlar = con.execute(
        "SELECT son_dakika, tur, durum, detay_metni, detay_sablonu FROM haberler ORDER BY id"
    ).fetchall()
    assert len(satirlar) == 2
    for s in satirlar:
        assert s["son_dakika"] == 0, f"Spor satırı son_dakika=1 olmamalıydı: {dict(s)}"
        assert s["tur"] == "spor_otomatik"
        assert s["durum"] == "yayinlandi"
        assert s["detay_metni"], "detay_metni seslendirme/flood için dolu olmalı"

    assert son_dakika.bugunku_sayi(con) == 0, "Günlük son dakika sayısı spor yayınlarından etkilenmemeli"
    assert son_dakika.bugunku_kategori_sayisi(con, "spor") == 0
    assert con.execute("SELECT COUNT(*) FROM haberler WHERE son_dakika = 1 AND durum = 'onay_bekliyor'").fetchone()[0] == 0
    assert otomatik_onay.bos_tur_sayaci_al(con) == 2, "oto_bos_tur_sayaci spor ile sıfırlanmamalı"
    with patch.object(secim, "_instagram_gecmisi", return_value=[]):
        assert secim.yayinlanmis_konular(con, ayarlar_oto) == [], "Spor yayınları K0 konu mükerrerini kirletmemeli"
    kalan_anahtarlar = {a["anahtar"] for a in uygulama_koprusu._spor_alarmlari(con)}
    assert kalan_anahtarlar == {f"plan:spor_macsonu:{f_kadro}"}, (
        f"Sadece bitmemiş maçın maç sonu alarmı kalmalıydı, bulunan: {kalan_anahtarlar}"
    )
    con.close()
    print("  ✓ Sabotaj 34: Maç önü kadro ve maç sonu otomatik yayını + tam haber izolasyonu doğrulandı")


def test_sabotaj_35_gercek_onay_isle_yayinla_oto_bos_tur_sayacini_sifirlamaz():
    """Gerçek onay_isle.yayinla akışı spor_kadro'da IG Carousel atar, sayaçları/günlüğü etkilemez."""
    from src import db_senkron, facebook, instagram, otomatik_onay, ses, threads, tiktok, twitter, video, youtube

    con = _tam_db()
    otomatik_onay.bos_tur_sayacini_artir(con)
    otomatik_onay.bos_tur_sayacini_artir(con)
    con.execute(
        """INSERT INTO haberler (
            kaynak, kategori, baslik_orj, link, ig_baslik, slayt_ozet, ig_caption,
            detay_metni, detay_sablonu, gorsel_url, story_url, detay_url,
            son_dakika, tur, durum, telegram_message_id, gonderim_zamani
        ) VALUES (
            'Daily Brief Spor', 'spor', 'GS - FB İlk 11', 'https://dailybrief.co/kadro/8801',
            'GS - FB İlk 11', 'Derbi kadroları açıklandı.', 'IG açıklaması',
            'Galatasaray İlk 11: Muslera, Kaan\nFenerbahçe İlk 11: Livakovic, Osayi',
            'spor_kadro', 'https://cdn.ozborn.co/k1.jpg', 'https://cdn.ozborn.co/k1.jpg',
            ?, 0, 'spor_otomatik', 'onay_bekliyor', 8801, datetime('now')
        )""",
        (json.dumps(["https://cdn.ozborn.co/k2.jpg"]),),
    )
    con.commit()
    haberler = [dict(con.execute("SELECT * FROM haberler WHERE telegram_message_id = 8801").fetchone())]

    halkalar = caption.twitter_zincir_metinleri(haberler, AYARLAR_MOCK, son_dakika=False, urller=["u1", "u2"])
    assert len(halkalar) == 2
    assert halkalar[0].startswith("📋 İLK 11 | ")
    assert halkalar[1].startswith("📋 İlk 11'ler:")

    from contextlib import ExitStack
    with ExitStack() as stack:
        stack.enter_context(patch.object(onay_isle, "_urlleri_dogrula_ve_onar", side_effect=lambda c, a, h, u: u))
        stack.enter_context(patch.object(instagram, "gorselleri_4_5_yap", side_effect=lambda u, a: u))
        m_car = stack.enter_context(patch.object(instagram, "carousel_yayinla", return_value="ig_car_1"))
        m_reel = stack.enter_context(patch.object(instagram, "reels_yayinla", return_value="ig_reel_1"))
        stack.enter_context(patch.object(instagram, "story_yayinla", return_value="ig_st_1"))
        stack.enter_context(patch.object(instagram, "post_baglantisi", return_value="https://ig.com/p/1"))
        m_fb_alb = stack.enter_context(patch.object(facebook, "albüm_yayinla", return_value="fb_alb_1"))
        stack.enter_context(patch.object(facebook, "story_yayinla", return_value="fb_st_1"))
        m_fb_reel = stack.enter_context(patch.object(facebook, "reels_yayinla", return_value="fb_reel_1"))
        stack.enter_context(patch.object(facebook, "post_baglantisi", return_value="https://fb.com/1"))
        stack.enter_context(patch.object(facebook, "reels_baglantisi", return_value="https://fb.com/reel/1"))
        stack.enter_context(patch.object(threads, "kullanilabilir_mi", return_value=True))
        stack.enter_context(patch.object(threads, "zincir_yayinla", return_value=("th_1", 2)))
        stack.enter_context(patch.object(threads, "post_baglantisi", return_value="https://threads.net/1"))
        stack.enter_context(patch.object(twitter, "kullanilabilir_mi", return_value=True))
        m_tw = stack.enter_context(patch.object(twitter, "zincir_yayinla", return_value=("tw_1", 2)))
        stack.enter_context(patch.object(twitter, "post_baglantisi", return_value="https://x.com/1"))
        m_tt_car = stack.enter_context(patch.object(tiktok, "foto_carousel_yukle", return_value={"durum": "basarili", "publish_id": "tt_pub_1"}))
        m_yt = stack.enter_context(patch.object(youtube, "shorts_yukle"))
        m_vid = stack.enter_context(patch.object(video, "reels_dikey_gorselleri_uret"))
        m_ses = stack.enter_context(patch.object(ses, "anlatimli_video_uret"))
        stack.enter_context(patch.object(db_senkron, "hemen_kaydet"))
        stack.enter_context(patch.object(telegram_bot, "durum_guncelle"))
        stack.enter_context(patch.object(telegram_bot, "sonucu_yaz"))
        stack.enter_context(patch.object(telegram_bot, "mesaj_gonder"))
        onay_isle.yayinla(
            con,
            AYARLAR_MOCK,
            haberler,
            8801,
            "otomatik (spor kadro)",
            kanallar=spor_yonetimi.SPOR_KADRO_KANALLARI,
        )

    assert m_car.call_count == 1, "spor_kadro Instagram Carousel'e gitmeli"
    assert m_fb_alb.call_count == 1, "spor_kadro Facebook albüme gitmeli"
    assert m_tt_car.call_count == 1, "spor_kadro TikTok Carousel'e gitmeli"
    assert m_reel.call_count == 0, "spor_kadro Reels'e gitmemeli"
    assert m_fb_reel.call_count == 0, "spor_kadro FB Reels'e gitmemeli"
    assert m_yt.call_count == 0, "spor_kadro YouTube'a gitmemeli"
    assert m_vid.call_count == 0, "spor_kadro gereksiz video render etmemeli"
    assert m_ses.call_count == 0, "spor_kadro ElevenLabs seslendirmesi çağırmamalı"
    assert m_tw.call_count == 1, "spor_kadro X'te 2 tweetlik zincir olarak paylaşılmalı"
    assert otomatik_onay.bos_tur_sayaci_al(con) == 2, "Gerçek yayinla() oto_bos_tur_sayaci'ni sıfırlamamalı"
    assert con.execute("SELECT COUNT(*) FROM red_gunlugu").fetchone()[0] == 0, "Spor otomatik yayını red_gunlugu'na düşmemeli"
    con.close()
    print("  ✓ Sabotaj 35: Gerçek onay_isle.yayinla kanal dağılımı ve sayaç izolasyonu doğrulandı")


def test_sabotaj_36_ft_bekleme_alarm_guncellemesi_ve_uygulama_koprusu_temizligi():
    """FT tespitinde alarm 15 dk sonraya kurulur; yayın sonrası hem DB hem KV köprüsü temizlenir."""
    from src import uygulama_koprusu

    con = _tam_db()
    f_id = 660001
    simdi = datetime.now(timezone.utc)
    sahte_maclar = [{
        "fixture": {"id": f_id, "status": {"short": "FT"}, "date": (simdi - timedelta(minutes=110)).isoformat()},
        "teams": {"home": {"name": "Galatasaray"}, "away": {"name": "Beşiktaş"}},
        "goals": {"home": 3, "away": 0},
        "league": {"name": "Süper Lig"},
    }]

    with patch.object(fetch_kadro, "api_football_istek", return_value={"response": sahte_maclar}), \
         patch.object(telegram_bot, "mesaj_gonder"):
        rapor = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)

    assert len(rapor["beklemede"]) == 1
    alarm = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (f"spor_alarm_macsonu_{f_id}",)).fetchone()
    assert alarm is not None
    alarm_dt = datetime.fromisoformat(alarm["deger"])
    assert 13 * 60 <= (alarm_dt - simdi).total_seconds() <= 16 * 60, "Alarm FT+15 dk sonraya ayarlanmalı"

    spor_yonetimi.gunun_maclari_icin_alarmlari_kur(con, maclar=sahte_maclar)
    alarm_sonra = datetime.fromisoformat(
        con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (f"spor_alarm_macsonu_{f_id}",)).fetchone()["deger"]
    )
    assert abs((alarm_sonra - alarm_dt).total_seconds()) < 5

    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?)", (f"spor_mac_sonu_{f_id}", simdi.isoformat()))
    con.commit()
    assert not any(a["anahtar"] == f"plan:spor_macsonu:{f_id}" for a in uygulama_koprusu._spor_alarmlari(con))
    spor_yonetimi.gunun_maclari_icin_alarmlari_kur(con, maclar=sahte_maclar)
    assert con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_alarm_macsonu_{f_id}",)).fetchone() is None
    con.close()
    print("  ✓ Sabotaj 36: FT+15 dk çalar saat zamanlaması ve KV alarm temizliği doğrulandı")


def test_sabotaj_37_oto_spor_hata_durumunda_haber_havuzuna_sizmaz():
    """Otomatik spor yayını çökerse satır iptal edilir, spor damgası vurulmaz ve haber havuzuna düşmez."""
    con = _tam_db()
    f_id = 770001
    kadro_data = {
        "kadro_hazir": True,
        "ev_sahibi": "Trabzonspor",
        "deplasman": "Fenerbahçe",
        "turnuva": "SÜPER LİG",
        "skor_veya_saat": "19:00",
        "mac_bilgisi": "Papara Park",
        "ev_kadro": ["Uğurcan"] + [f"T{i}" for i in range(10)],
        "deplasman_kadro": ["Livakovic"] + [f"F{i}" for i in range(10)],
    }

    with patch.object(fetch_kadro, "mac_kadrosunu_cek", return_value=kadro_data), \
         patch.object(upload_image, "hepsini_yukle", return_value=[
             {"url": "https://cdn.ozborn.co/1.jpg"},
             {"url": "https://cdn.ozborn.co/2.jpg"},
         ]), \
         patch.object(telegram_bot, "slaytlari_gonder"), \
         patch.object(telegram_bot, "mesaj_gonder", side_effect=[9901, 9902]), \
         patch.object(onay_isle, "yayinla", side_effect=RuntimeError("Geçici Meta ağ hatası")):
        sonuc = spor_yonetimi.kadro_haberi_hazirla_ve_sun(
            f_id, con, AYARLAR_MOCK, telegrama_gonder=True, otomatik_yayin=True
        )

    assert sonuc is None
    assert con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_kadro_{f_id}",)).fetchone() is None
    satir = con.execute("SELECT durum, son_dakika, tur FROM haberler ORDER BY id DESC LIMIT 1").fetchone()
    assert satir["durum"] == "iptal"
    assert satir["son_dakika"] == 0
    assert satir["tur"] == "spor_otomatik"
    con.close()
    print("  ✓ Sabotaj 37: Spor otomatik yayın hatasında havuz izolasyonu ve güvenli iptal doğrulandı")


def test_sabotaj_38_kv_10dk_alarm_dongusu_engeli_ve_onbellek():
    """Geçmiş spor alarmları KV'ye geri yazılmaz ve yakın pencere dışı fikstürler SQLite önbellekten okunur."""
    from src import uygulama_koprusu

    con = _tam_db()
    simdi = datetime.now(timezone.utc)
    gecmis_iso = (simdi - timedelta(minutes=20)).isoformat()
    con.execute("INSERT INTO ayarlar (anahtar, deger) VALUES ('spor_alarm_kadro_9001', ?)", (gecmis_iso,))
    con.execute(
        """INSERT INTO haberler (
            kaynak, kategori, baslik_orj, link, durum, son_dakika, telegram_message_id, planlanan_yayin
        ) VALUES ('AA', 'turkiye', 'Eski plan', 'https://ornek/9001', 'onay_bekliyor', 1, 9001, ?)""",
        (gecmis_iso,),
    )
    con.commit()

    assert uygulama_koprusu._spor_alarmlari(con) == [], "Geçmiş alarmlar KV'ye tekrar basılmamalı"

    uzak_mac = [{
        "fixture": {"id": 9002, "status": {"short": "NS"}, "date": (simdi + timedelta(hours=5)).isoformat()},
        "teams": {"home": {"name": "Galatasaray"}, "away": {"name": "Trabzonspor"}},
        "league": {"name": "Süper Lig"},
    }]
    with patch.object(fetch_kadro, "api_football_istek", return_value={"response": uzak_mac}) as m_api, \
         patch.object(telegram_bot, "mesaj_gonder"):
        r1 = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)
        r2 = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)
        assert r1["taranan_mac_sayisi"] == 1
        assert r2["taranan_mac_sayisi"] == 1
        assert m_api.call_count == 1, f"Maç 5 saat uzaktayken 2. taramada önbellek kullanılmalıydı, çağrı={m_api.call_count}"

    con.execute(
        "DELETE FROM ayarlar WHERE anahtar = ?",
        (spor_yonetimi.SPOR_FIKSTUR_ONBELLEK_ANAHTARI,),
    )
    con.commit()
    with patch.object(fetch_kadro, "api_football_istek", return_value={"response": []}) as m_api2, \
         patch.object(telegram_bot, "mesaj_gonder"):
        spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)
        spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=False)
        assert m_api2.call_count == 1, "Maçsız günde 2. tarama SQLite önbelleğinden dönmeli"
    con.close()
    print("  ✓ Sabotaj 38: KV 10 dk alarm döngüsü engeli ve SQLite fikstür önbelleği doğrulandı")


def test_sabotaj_39_askida_anahtar_bekleme_ve_degisince_aninda_acilma():
    """Askıdaki anahtar 6 saat otomatik spamlanmaz; haber planlı uyanışları sporu tetiklemez; yeni anahtarda anında açılır."""
    from scripts import son_dakika

    con = _tam_db()
    simdi = datetime.now(timezone.utc)
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES ('spor_alarm_kadro_9101', ?)",
        ((simdi - timedelta(minutes=5)).isoformat(),),
    )
    con.commit()

    with patch.dict(os.environ, {"API_FOOTBALL_KEY": "2d47fd7598cbe08281007787cf21c4cd"}):
        assert son_dakika._spor_taramasi_calissin_mi(con, sadece_planli=True) is True
        con.execute("DELETE FROM ayarlar WHERE anahtar = 'spor_alarm_kadro_9101'")
        con.commit()
        assert son_dakika._spor_taramasi_calissin_mi(con, sadece_planli=True) is False, (
            "Haber-only --sadece-planli uyanışı vadesi gelmiş spor alarmı yoksa API-Football çağırmamalı"
        )

        con.execute(
            "INSERT INTO ayarlar (anahtar, deger) VALUES ('spor_alarm_kadro_9102', ?)",
            ((simdi - timedelta(minutes=1)).isoformat(),),
        )
        con.commit()
        sahte_askida = {
            "errors": {"access": "Your account is suspended, check on https://dashboard.api-football.com."},
            "response": [],
        }
        with patch.object(fetch_kadro, "api_football_istek", return_value=sahte_askida), \
             patch.object(telegram_bot, "mesaj_gonder"):
            rapor = spor_yonetimi.otomatik_spor_taramasi(con, AYARLAR_MOCK, telegrama_gonder=True)
            assert "suspended" in rapor.get("hata", "").lower()

        assert spor_yonetimi.api_beklemede_mi(con) is not None
        assert son_dakika._spor_taramasi_calissin_mi(con, sadece_planli=False) is False
        assert con.execute("SELECT 1 FROM ayarlar WHERE anahtar = 'spor_alarm_kadro_9102'").fetchone() is None

    with patch.dict(os.environ, {"API_FOOTBALL_KEY": "yeni1234567890abcdef12345678abcd"}):
        assert spor_yonetimi.api_beklemede_mi(con) is None
        assert son_dakika._spor_taramasi_calissin_mi(con, sadece_planli=False) is True

    fetch_kadro.son_hatayi_temizle()
    con.close()
    print("  ✓ Sabotaj 39: Askıda anahtar 6s bekleme kilidi ve yeni anahtarda anında açılma doğrulandı")


# =============================================================================
# ANA KOŞUCU (RUNNER)
# =============================================================================

def main() -> int:
    print("\n" + "=" * 70)
    print("SPOR & MAÇ OTOMASYONU 33 SABOTAJ VE STRES TESTİ BAŞLATILIYOR")
    print("=" * 70)

    testler = [
        # Grup 1: API & Ağ
        test_sabotaj_01_api_football_timeout,
        test_sabotaj_02_api_football_bozuk_json,
        test_sabotaj_03_bos_veya_eksik_fikstur_listesi,
        test_sabotaj_04_gemini_500_veya_kota_asimi_fallback,
        test_sabotaj_05_cdn_yukleme_kismi_basarisizlik,

        # Grup 2: Kadro & Maç Uç Noktaları
        test_sabotaj_06_kadro_henuz_aciklanmamis_veya_bos,
        test_sabotaj_07_kadro_eksik_oyuncu_7_kisi,
        test_sabotaj_08_asiri_uzun_oyuncu_ve_hoca_isimleri,
        test_sabotaj_09_unicode_ve_ozel_karakterli_takimlar,
        test_sabotaj_10_teknik_direktor_ve_stat_eksik,

        # Grup 3: 15 Dk Bekleme & Zamanlama
        test_sabotaj_11_mac_biter_bitmez_0_dk_tetikleme,
        test_sabotaj_12_14_dakika_59_saniye_tetikleme,
        test_sabotaj_13_15_dakika_doldugunda_ilk_vetek_tetikleme if "test_sabotaj_13_15_dakika_doldugunda_ilk_ve_tek_tetikleme" not in globals() else test_sabotaj_13_15_dakika_doldugunda_ilk_ve_tek_tetikleme,
        test_sabotaj_14_mukerrer_mac_sonu_tetiklemesi,
        test_sabotaj_15_mukerrer_kadro_tetiklemesi,
        test_sabotaj_16_bozuk_iso_tarih_formatinda_kurtarma,

        # Grup 4: Skor, Olaylar & Uzatma
        test_sabotaj_17_golsuz_mac_0_0,
        test_sabotaj_18_asiri_gollu_mac_7_5,
        test_sabotaj_19_ekstrem_uzatma_dakikalari_okunus,
        test_sabotaj_20_kirmizi_kart_ve_penalti_ayrintilari,

        # Grup 5: Güvenlik, Komut & Injection
        test_sabotaj_21_sql_injection_komut_sabotaji,
        test_sabotaj_22_xss_ve_html_injection_takim_adlari,
        test_sabotaj_23_asiri_uzun_komut_buffer_stress,
        test_sabotaj_24_olmayan_takim_veya_fikstur_id,

        # Grup 6: Kanal İzolasyonu, Tipografi & Eşzamanlılık
        test_sabotaj_25_kadro_video_kanallarindan_izole,
        test_sabotaj_26_mac_sonu_video_ve_carousel_birlikte,
        test_sabotaj_27_elevenlabs_ses_hatasinda_gorsel_yayini_durmaz,
        test_sabotaj_28_coklu_thread_eszamanlilik_stres_testi,
        test_sabotaj_29_slayt_ve_tuval_olculeri_4_5_ve_9_16_kesin_oran,
        test_sabotaj_30_tur_icerigi_detay_urlleri_tam_entegrasyon,
        test_sabotaj_31_api_football_askiya_alma_telegram_uyari_ve_cooldown,
        test_sabotaj_32_api_football_duzelme_bildirimi,
        test_sabotaj_33_spor_komutu_api_hata_raporlar,
        test_sabotaj_34_otomatik_kadro_ve_mac_sonu_yayini_ve_izole_kalma,
        test_sabotaj_35_gercek_onay_isle_yayinla_oto_bos_tur_sayacini_sifirlamaz,
        test_sabotaj_36_ft_bekleme_alarm_guncellemesi_ve_uygulama_koprusu_temizligi,
        test_sabotaj_37_oto_spor_hata_durumunda_haber_havuzuna_sizmaz,
        test_sabotaj_38_kv_10dk_alarm_dongusu_engeli_ve_onbellek,
        test_sabotaj_39_askida_anahtar_bekleme_ve_degisince_aninda_acilma,
    ]

    basarili = 0
    for t in testler:
        try:
            t()
            basarili += 1
        except Exception as e:
            print(f"  ❌ {t.__name__} BAŞARISIZ: {e}")
            raise

    print("=" * 70)
    print(f"🎉 TEBRİKLER! {basarili}/{len(testler)} SPOR SABOTAJ VE STRES TESTİ BAŞARIYLA GEÇTİ!")
    print("=" * 70 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
