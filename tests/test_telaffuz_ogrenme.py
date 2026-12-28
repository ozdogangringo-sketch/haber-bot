"""
tests/test_telaffuz_ogrenme.py — Katman 1 (Gemini telaffuz sözlüğü + DB öğrenen önbellek)
ve ses hattı uçtan uca entegrasyon testleri.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from src import db, generate_text, okunus, ses, video  # noqa: E402


AYARLAR = {
    "seslendirme": {
        "ses_id": "KAGDtM2gzDrjWlUp2KNe",
        "yedek_ses_id": "J17lijyP1BHYcM7ld0Rg",
        "model": "eleven_v4",
        "ayarlar": {"stability": 0.5, "similarity_boost": 0.75, "speed": 1.22},
        "detay_okunsun": False,
        "tur_kipi": "basliklar",
        "kapanis_cagrisi": "Gündemi kaçırmak istemiyorsanız takipte kalın.",
        "hedef_lufs": -14,
        "fon_muzik_seviyesi": 0.55,
    },
    "video": {"gecis_suresi": 0.5, "slayt_sureleri": [4.2, 3.1, 3.1]},
}


def test_cevabi_coz_telaffuz_sozlugunu_temizler_ve_filtreler():
    sahte_yanit = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": json.dumps({
                        "baslik_alternatifleri": ["B1", "B2", "B3"],
                        "ig_baslik": "Nvidia CEO'su Jensen Huang yeni Qwen ve F-16 sistemlerini tanıttı",
                        "ig_caption": "Detaylı açıklama metni burada yer alıyor.",
                        "ig_hashtag": ["#nvidia", "#teknoloji"],
                        "onem_puani": 8,
                        "slayt_ozet": "Jensen Huang sahneye çıktı.",
                        "detay_metni": "İlk paragraf.\n\nİkinci paragraf.",
                        "kanca": "TEKNOLOJİDE YENİ DÖNEM",
                        "vurgu_sayi": "",
                        "vurgu_etiket": "",
                        "alinti": "",
                        "alinti_sahibi": "",
                        "gorsel_ozne_tipi": "kisi",
                        "gorsel_baglam": "sahne konuşması",
                        "gorsel_konu": "Jensen Huang",
                        "gorsel_temsili": "chip presentation",
                        "kategori": "teknoloji",
                        "ulke_kodu": "us",
                        "ulke_adi": "ABD",
                        "neden_onemli": "",
                        "sirada_ne_var": "",
                        "sana_etkisi": "",
                        "etkilesim_sorusu": "",
                        "veri_karti_etiket": "",
                        "veri_karti_eski": "",
                        "veri_karti_yeni": "",
                        "veri_karti_yon": "",
                        "gorsel_ikili": [],
                        "telaffuz_sozlugu": [
                            {"orijinal": "Nvidia", "okunus": "Envidya"},
                            {"orijinal": "Jensen Huang", "okunus": "Censın Huang"},
                            {"orijinal": "Qwen", "okunus": "Kuven"},
                            {"orijinal": "ev", "okunus": "ef"},            # kısa Türkçe kelime -> elenmeli
                            {"orijinal": "2026", "okunus": "2026"},        # saf sayı -> elenmeli
                            {"orijinal": "Ankara", "okunus": "Ankara"},    # özdeş -> elenmeli
                            {"orijinal": "Groq", "okunus": "Groq hızlı"},  # döngüsel (orijinal dönüyor) -> elenmeli
                        ],
                    }, ensure_ascii=False)
                }]
            }
        }]
    }

    sonuc = generate_text._cevabi_coz(sahte_yanit)
    assert sonuc["telaffuz_sozlugu"] == {
        "Nvidia": "Envidya",
        "Jensen Huang": "Censın Huang",
        "Qwen": "Kuven",
    }


def test_db_metin_kaydet_ogrenen_onbellek_ve_ses_uc_uca(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_YOLU", tmp_path / "test_telaffuz.db")
    con = db.baglan()
    db.kur(con)
    try:
        db.haber_ekle(con, {
            "kaynak": "NTV",
            "kategori": "teknoloji",
            "agirlik": 9,
            "baslik_orj": "Nvidia ve Qwen ortaklığı duyuruldu",
            "link": "https://ornek.test/nvidia-qwen",
            "ozet_orj": "Özet",
            "yayin_tarihi": "2026-12-07T10:00:00+00:00",
        })
        hid = con.execute("SELECT id FROM haberler").fetchone()["id"]

        db.metin_kaydet(con, hid, {
            "ig_baslik": "Nvidia CEO'su Jensen Huang, Qwen ile iş birliğini açıkladı",
            "ig_caption": "Açıklama",
            "ig_hashtag": ["nvidia"],
            "onem_puani": 8,
            "slayt_ozet": "F-16 ve S-400 entegrasyonu da konuşuldu.",
            "detay_metni": "Detay.\n\nDevam.",
            "telaffuz_sozlugu": {
                "Nvidia": "Envidya",
                "Jensen Huang": "Censın Huang",
                "Qwen": "Kuven",
                "kural": "kürel",   # küçük harfli kısa Türkçe benzeri -> global önbelleğe GİRMEMELİ
            },
        }, makale_metni="Uzun makale metni.")
        con.commit()

        # Öğrenen önbelleğe yalnızca bağlamdan bağımsız güvenli kayıtlar yazılmış olmalı
        onbellek = db.telaffuz_onbellek_al(con)
        assert onbellek["Nvidia"] == "Envidya"
        assert onbellek["Jensen Huang"] == "Censın Huang"
        assert onbellek["Qwen"] == "Kuven"
        assert "kural" not in onbellek

        # Farklı yeni bir haberde Nvidia tek başına DB önbelleğinden de yakalanmalı!
        gonderilen_metinler = []
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"x" * 1000

        def sahte_post(url, headers=None, json=None, timeout=45):
            gonderilen_metinler.append(json["text"])
            return resp

        cikti = tmp_path / "deneme.mp3"
        with patch.dict("os.environ", {"ELEVENLABS_API_KEY": "sahte", "FISH_AUDIO_API_KEY": ""}), \
             patch("src.ses.requests.post", side_effect=sahte_post), \
             patch("src.ses._hizlandir_atempo"):
            sonuc = ses.metin_seslendir("Nvidia'nın yeni F-16 çipi Qwen ile çalışıyor.", AYARLAR, cikti)

        assert sonuc == cikti
        assert len(gonderilen_metinler) == 1
        okunan = gonderilen_metinler[0]
        assert "Envidyanın" in okunan
        assert "ef on altı" in okunan
        assert "Kuven" in okunan
        assert "F-16" not in okunan
        assert '"F"' not in okunan
    finally:
        con.close()


def test_anlatimli_video_uret_habere_ozel_sozlugu_korur(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_YOLU", tmp_path / "bos.db")
    yakalanan_metinler = []

    def sahte_tts(metin, ayarlar=None, cikti_yolu=None, **kw):
        yakalanan_metinler.append(metin)
        return tmp_path / f"ses_{len(yakalanan_metinler)}.mp3"

    haber = {
        "id": 42,
        "kategori": "dunya",
        "ig_baslik": "Macron, X üzerinde F-16 kararını duyurdu",
        "slayt_ozet": "Karar bugün açıklandı.",
        "detay_metni": "Bir.\n\nİki.",
        "telaffuz_sozlugu": json.dumps({"Macron": "Makron", "F-16": "ef on altı"}),
    }

    with patch.object(ses, "metin_seslendir", side_effect=sahte_tts), \
         patch.object(ses, "_onbellekli_seslendir", return_value=tmp_path / "cagri.mp3"), \
         patch.object(ses, "ses_suresi_ogren", return_value=3.0), \
         patch.object(video, "slayt_surelerini_hesapla", return_value=[4.2, 3.1, 3.1]), \
         patch.object(video, "slaytlardan_reels_uret", return_value=tmp_path / "reels.mp4"), \
         patch.object(ses, "_anlatim_izi", return_value=tmp_path / "anlatim.wav"), \
         patch.object(ses, "sesli_video_hazirla", return_value=tmp_path / "reels_sesli.mp4"):
        ses.anlatimli_video_uret(["a.jpg", "b.jpg", "c.jpg"], [haber], AYARLAR, muzik=True, sonuc={})

    assert len(yakalanan_metinler) == 1
    assert "Makron" in yakalanan_metinler[0]
    assert "ef on altı" in yakalanan_metinler[0]
