"""
tests/test_f1_oncelik.py — Formula 1 / motor sporları seçim, eleme ve puanlama testleri.

Doğrulanmak istenen editoryal kurallar (7 Ara 2026):
  1. F1 yarış sonuçları (kazanan, podyum, şampiyonluk) ve skandallar / büyük FIA
     cezaları / diskalifiyeler `_icerik_puani` ve `oneri_adaylari`nda öne çıkar.
  2. Rutin antrenman (1./2./3. antrenman, FP1-3, serbest antrenman) ve rutin
     sıralama / pole haberleri `oneri_adaylari`, `on_eleme` ve `aday.uygun_mu`
     kapılarından elenir.
  3. Sıralama veya antrenman seanslarında EKSTREM bir olay (büyük/korkutan kaza,
     alev, hastane, diskalifiye, FIA skandalı, iptal/erteleme) varsa ELENMEZ.
  4. Futbol "puan sıralaması" / "antrenman", FIFA sıralaması, "AS Monaco
     antrenmanı", "Ferrari yeni yol otomobili" gibi F1 seansı olmayan haberlere
     yanlış pozitif uygulanmaz.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from src import aday, db, generate_text, secim  # noqa: E402


def _simdi_iso(saat_once: float = 1.0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=saat_once)).isoformat()


def _haber(baslik: str, *, hid: int = 1, agirlik: int = 7, saat_once: float = 1.0,
           kategori: str = "spor", kaynak: str = "Motorsport TR",
           onem_puani: int | None = None, baslik_orj: str | None = None) -> dict:
    return {
        "id": hid,
        "kaynak": kaynak,
        "kategori": kategori,
        "agirlik": agirlik,
        "baslik_orj": baslik_orj or baslik,
        "ig_baslik": baslik,
        "link": f"https://example.com/{hid}",
        "ozet_orj": "Özet metin",
        "makale_metni": "Yeterince uzun kaynak haber gövdesi. " * 20,
        "yayin_tarihi": _simdi_iso(saat_once),
        "onem_puani": onem_puani,
        "paylasim_puani": 5,
        "durum": "yeni",
        "oneri_gonderildi": 0,
        "daha_once_yayinlandi": 0,
        "ertelenme_sayisi": 0,
        "atlanma_zamani": None,
    }


def _ayarlar() -> dict:
    return {
        "genel": {
            "yayin_yasi_siniri_saat": 48,
            "son_dakika_tazelik_saat": 5,
            "oneri_kategori_esikleri": {"spor": 5, "turkiye": 6},
            "son_dakika_kategori_esikleri": {"spor": 7, "turkiye": 8},
            "son_dakika_puan_esigi": 8,
            "gece_puan_esigi": 9,
            "son_dakika_kategori_azami": 3,
            "son_dakika_asgari_govde": 220,
            "gecmis_benzerlik_gun": 7,
        },
        "gorsel": {
            "slayt_sayisi": 10,
        },
        "secim": {
            "asgari_onem_puani": 6,
            "kategori_katsayilari": {"spor": 0.75, "turkiye": 1.0},
            "kategori_varsayilan_katsayi": 0.6,
            "kategori_sira_azalmasi": 0.88,
            "agirlik_katsayisi": 1.5,
            "kategori_slot_boleni": 40,
            "kategori_slot_tavani": 6,
            "konu_ortak_kelime_esigi": 2,
            "gecmis_ortak_kelime_esigi": 3,
            "gecmis_muafiyet_puani": 9,
        },
    }


def test_rutin_antrenman_ve_siralama_elenir():
    elenenler = [
        "2026 Abu Dabi GP 1. antrenman: Yas Marina'da zirvenin açılışını Verstappen yaptı, Leclerc ikinci sırada",
        "2026 Abu Dabi GP 2. antrenman: Cuma gününün son seansında Norris lider, Verstappen takipte",
        "2026 Abu Dabi GP 3. antrenman: Son provada Piastri en hızlı zamanı kaydetti",
        "2026 Abu Dabi GP sıralama: Sezonun son pole'ü Hadjar'ın, Antonelli ikinci sırada",
        "Formula 1 Japonya GP sıralama turları: Pole pozisyonu Verstappen'in",
        "F1 Avusturya GP sprint sıralama: Norris en hızlısı oldu",
        "Abu Dabi GP'de pole Hadjar'ın",
        "FP2'de lider Verstappen, Hamilton 5. oldu",
        "2026 ABU DABİ GP 2. ANTRENMAN: NORRİS LİDER",
    ]
    for b in elenenler:
        assert secim.f1_rutin_seans_elenmeli_mi(b) is True, f"Elenmeliydi: {b}"


def test_ekstrem_siralama_ve_antrenman_gecer():
    gecenler = [
        "2026 Abu Dabi GP sıralama turlarında büyük kaza: Verstappen bariyerlere çarptı!",
        "F1 Japonya GP 2. antrenmanda korkutan kaza: Araç alev aldı, pilot hastaneye kaldırıldı",
        "Şok karar: Pole pozisyonunu alan Norris sıralama turlarından diskalifiye edildi!",
        "FIA'dan skandal karar: Hamilton'a sıralama sonrası ağır ceza!",
        "Las Vegas GP 1. antrenmanında araç parçalandı, seans iptal edildi",
        "Brezilya GP sıralama turları şiddetli fırtına ve sel nedeniyle ertelendi",
        "2. antrenmanda kural ihlali şüphesi: Red Bull hakkında inceleme başlatıldı",
        "SIRALAMA TURLARINDAN DİSKALİFİYE EDİLDİ: VERSTAPPEN ŞOKTA",
    ]
    for b in gecenler:
        assert secim.f1_rutin_seans_elenmeli_mi(b) is False, f"Ekstrem olay geçmeliydi: {b}"


def test_yaris_sonuclari_ve_diger_haberlerde_yanlis_pozitif_yok():
    gecenler = [
        "2026 Abu Dabi GP: Final yarışının kazananı Verstappen, McLaren takımlar şampiyonasında 3. oldu",
        "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı",
        "Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!",
        "Norris inceleme altında: Takımlar şampiyonasının sonucu değişebilir",
        "Pole'den başlayan Verstappen Abu Dabi GP yarışını kazandı",
        "Norris pole pozisyonundan start alıp podyuma çıktı",
        "Süper Lig'de puan sıralaması güncellendi: Galatasaray liderliğini korudu",
        "Fenerbahçe derbi öncesi antrenmanı tamamladı: İcardi takımla çalıştı",
        "A Milli Takım FIFA dünya sıralamasında 3 basamak yükseldi",
        "AS Monaco antrenmanında gerginlik",
        "Inter Miami antrenmanı iptal edildi",
        "RB Salzburg antrenmanında sakatlık",
    ]
    for b in gecenler:
        assert secim.f1_rutin_seans_elenmeli_mi(b) is False, f"Yanlış elendi: {b}"


def test_f1_yaris_ve_skandal_icerik_puani_demecten_ve_rutinden_yuksek():
    ceza = secim._icerik_puani("Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!")
    final = secim._icerik_puani(
        "2026 Abu Dabi GP: Final yarışının kazananı Verstappen, McLaren takımlar şampiyonasında 3. oldu"
    )
    gp = secim._icerik_puani("Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı")
    demec = secim._icerik_puani('Leclerc: "Aracımızın dengesinden hâlâ memnun değiliz"')
    antrenman = secim._icerik_puani(
        "2026 Abu Dabi GP 2. antrenman: Cuma gününün son seansında Norris lider, Verstappen takipte"
    )

    assert ceza >= 20.0
    assert final >= 20.0
    assert gp >= 20.0
    assert demec < 0
    assert antrenman < -10.0
    assert ceza > demec and gp > demec


def test_oneri_adaylari_ve_aday_uygun_mu_entegre(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_YOLU", tmp_path / "test_f1.db")
    con = db.baglan()
    db.kur(con)
    try:
        ayarlar = _ayarlar()
        havuz = [
            _haber("2026 Abu Dabi GP 2. antrenman: Norris lider, Verstappen takipte", hid=1, saat_once=0.2),
            _haber("2026 Abu Dabi GP sıralama: Sezonun son pole'ü Hadjar'ın", hid=2, saat_once=0.3),
            _haber('Vasseur: "Genel olarak hızımızdan memnunum"', hid=3, saat_once=0.4),
            _haber("Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!", hid=4, saat_once=1.5),
            _haber("Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı", hid=5, saat_once=1.8),
            _haber("F1 2. antrenmanında korkutan kaza: Araç alev aldı, pilot hastaneye kaldırıldı", hid=6, saat_once=2.0),
        ]

        secilen = secim.oneri_adaylari(havuz, ayarlar, azami=10)
        basliklar = [h["baslik_orj"] for h in secilen]

        assert all("2. antrenman" not in b or "korkutan kaza" in b for b in basliklar)
        assert all("son pole" not in b for b in basliklar)
        assert "Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!" in basliklar
        assert "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı" in basliklar
        assert "F1 2. antrenmanında korkutan kaza: Araç alev aldı, pilot hastaneye kaldırıldı" in basliklar

        # Ceza ve yarış sonucu rutin demeçten önce gelmeli
        ceza_idx = basliklar.index("Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!")
        gp_idx = basliklar.index("Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı")
        demec_idx = basliklar.index('Vasseur: "Genel olarak hızımızdan memnunum"')
        assert ceza_idx < demec_idx and gp_idx < demec_idx

        # aday.uygun_mu tüm bağlamlarda rutin seansı elemeli, ekstremi geçirmeli
        monkeypatch.setattr(aday, "gece_mi", lambda: False)
        b_oneri = aday.Baglam.kur(aday.ONERI, ayarlar, con)
        b_tekil = aday.Baglam.kur(aday.TEKIL, ayarlar, con)
        b_tur = aday.Baglam.kur(aday.TUR, ayarlar, con)

        rutin = _haber(
            "Abu Dabi GP sıralama: Pole Hadjar'ın",
            hid=10, onem_puani=8, baslik_orj="2026 Abu Dabi GP sıralama: Sezonun son pole'ü Hadjar'ın",
        )
        # Gemini yüksek puan vermiş olsa ve ig_baslik yumuşatılmış olsa bile baslik_orj yakalar!
        rutin_yumusak = _haber(
            "Hadjar sezonun son gününe zirvede başlıyor",
            hid=11, onem_puani=8,
            baslik_orj="2026 Abu Dabi GP sıralama: Sezonun son pole'ü Hadjar'ın",
        )
        ekstrem = _haber(
            "Abu Dabi GP sıralama turlarında büyük kaza: Araç alev aldı, pilot hastaneye kaldırıldı",
            hid=12, onem_puani=8,
        )
        yaris = _haber(
            "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı",
            hid=13, onem_puani=7,
        )

        for bag in (b_oneri, b_tekil, b_tur):
            u1, s1 = aday.uygun_mu(rutin, bag)
            u2, s2 = aday.uygun_mu(rutin_yumusak, bag)
            assert u1 is False and "rutin F1" in s1
            assert u2 is False and "rutin F1" in s2
            assert aday.uygun_mu(ekstrem, bag)[0] is True
            assert aday.uygun_mu(yaris, bag)[0] is True

        # on_eleme (hazirla.py kapısı) da rutin seansı eler, ekstrem ve yarışı alır
        con.executemany(
            "INSERT INTO haberler (kaynak, kategori, agirlik, baslik_orj, link, ozet_orj, yayin_tarihi, durum) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("Motorsport TR", "spor", 7, "2026 Abu Dabi GP 2. antrenman: Norris lider", "https://ex.com/1", "x", _simdi_iso(0.2), "yeni"),
                ("Motorsport TR", "spor", 7, "2026 Abu Dabi GP sıralama: Sezonun son pole'ü Hadjar'ın", "https://ex.com/2", "x", _simdi_iso(0.3), "yeni"),
                ("Motorsport TR", "spor", 7, "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı", "https://ex.com/3", "x", _simdi_iso(1.0), "yeni"),
                ("Motorsport TR", "spor", 7, "Abu Dabi GP sıralama turlarında büyük kaza: araç alev aldı", "https://ex.com/4", "x", _simdi_iso(1.2), "yeni"),
            ],
        )
        con.commit()
        eleme_sonuc = secim.on_eleme(con, ayarlar, kac=10)
        eleme_basliklar = [r["baslik_orj"] for r in eleme_sonuc]
        assert "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı" in eleme_basliklar
        assert "Abu Dabi GP sıralama turlarında büyük kaza: araç alev aldı" in eleme_basliklar
        assert all("2. antrenman" not in b and "son pole" not in b for b in eleme_basliklar)
    finally:
        con.close()


def test_prompt_f1_kurallari_sozlesmesi():
    assert "FORMULA 1 (F1)" in generate_text.PROMPT
    assert "FORMULA 1 (F1)" in generate_text.TOPLU_PUAN_PROMPT
    assert "YARIŞ SONUÇLARI FİKS" in generate_text.PROMPT
    assert "YARIŞ SONUÇLARI FİKS" in generate_text.TOPLU_PUAN_PROMPT
    assert "SIRALAMA & ANTRENMAN TURLARI" in generate_text.PROMPT
    assert "SIRALAMA & ANTRENMAN TURLARI" in generate_text.TOPLU_PUAN_PROMPT
    assert "REKLAMA 1 VER" in generate_text.TOPLU_PUAN_PROMPT
