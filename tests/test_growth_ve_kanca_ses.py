"""Birim ve sabotaj testleri: YouTube publishAt ısınma, Threads token atlama, klişe yasağı ve kanca sessizliği."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import MagicMock, patch

import pytest
import yaml

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from scripts import onay_isle  # noqa: E402
from src import db, db_senkron, facebook, generate_text, instagram, ses, telegram_bot, threads, tiktok, twitter, video, youtube  # noqa: E402


def _gercek_ayarlar() -> dict:
    with open(KOK / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _tam_test_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    db.kur(con)
    return con


# ---------------------------------------------------------------------------
# 1. Kanca (hook) metninin seslendirmeden çıkarılması (src/ses.py + config.yaml)
# ---------------------------------------------------------------------------

def test_kanca_varsayilan_configde_kapali_ve_seslendirilmez():
    ayarlar = _gercek_ayarlar()
    assert ayarlar["seslendirme"]["kanca_okunsun"] is False

    haber = {
        "ig_baslik": "Merkez Bankası Faizi Sabit Tuttu",
        "slayt_ozet": "Politika faizi yüzde ellide kaldı.",
        "kanca": "KARAR AÇIKLANDI",
        "detay_metni": "Ekonomi yönetiminin açıklamaları izleniyor.",
    }
    metinler = ses.slayt_metinleri([haber], ayarlar, 2)
    assert len(metinler) == 2
    assert metinler[1] is None
    assert "karar" not in metinler[0].lower()
    assert "açıklandı" not in metinler[0].lower()
    assert "Merkez Bankası Faizi Sabit Tuttu" in metinler[0]
    assert "Politika faizi yüzde ellide kaldı" in metinler[0]


def test_kanca_okunsun_acilirsa_geriye_uyumlu_okunur():
    ayarlar = {"seslendirme": {"kanca_okunsun": True, "tur_kipi": "basliklar"}}
    haber = {
        "ig_baslik": "F-16 Anlaşması İmzalandı",
        "slayt_ozet": "Teslimat takvimi netleşti.",
        "kanca": "İMZA ATILDI",
    }
    metinler = ses.slayt_metinleri([haber], ayarlar, 1)
    assert metinler[0] is not None
    assert metinler[0].lower().startswith("i̇mza atıldı") or metinler[0].lower().startswith("imza atıldı")
    assert "F-16" in metinler[0] or "ef on altı" in metinler[0].lower()


def test_tur_modunda_da_kanca_seslendirilmez():
    ayarlar = _gercek_ayarlar()
    haberler = [
        {"ig_baslik": "Birinci Haber Başlığı", "slayt_ozet": "Özet 1", "kanca": "KANCA BİR"},
        {"ig_baslik": "İkinci Haber Başlığı", "slayt_ozet": "Özet 2", "kanca": "KANCA İKİ"},
    ]
    metinler = ses.slayt_metinleri(haberler, ayarlar, 2)
    for m in metinler:
        if m:
            assert "kanca" not in m.lower()


# ---------------------------------------------------------------------------
# 2. YouTube Shorts HD Isınma: private + publishAt (src/youtube.py)
# ---------------------------------------------------------------------------

def _sahte_youtube_yukleme_yakala(
    tmp_path: Path,
    ayarlar: dict | None,
    haberler: list | None,
    gizlilik: str = "public",
    planli_yayin_dakika: int | None = None,
) -> tuple[dict, dict]:
    sahte_mp4 = tmp_path / "ornek_sesli_yt.mp4"
    sahte_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
    gonderilen_meta: dict = {}

    class MockInitResp:
        status_code = 200
        headers = {"Location": "https://upload.youtube.com/resumable/123"}
        text = ""

    class MockPutResp:
        status_code = 201
        text = '{"id": "yt_abc123"}'

        def json(self):
            return {"id": "yt_abc123"}

    def fake_post(url, headers=None, data=None, timeout=None):
        gonderilen_meta.update(json.loads(data))
        return MockInitResp()

    with ExitStack() as stack:
        stack.enter_context(patch.object(youtube, "gunluk_yukleme_sayisi_al", return_value=0))
        stack.enter_context(patch.object(youtube, "gunluk_yukleme_sayisi_artir"))
        stack.enter_context(patch.object(youtube, "azami_gunluk_video", return_value=10))
        stack.enter_context(patch.object(youtube, "projeleri_getir", return_value=[{"proje_no": 1}]))
        stack.enter_context(patch.object(youtube, "access_token_al", return_value="tok_1"))
        stack.enter_context(patch.object(youtube.requests, "post", side_effect=fake_post))
        stack.enter_context(patch.object(youtube.requests, "put", return_value=MockPutResp()))
        res = youtube.shorts_yukle(
            sahte_mp4,
            baslik="Test Shorts Başlığı",
            aciklama="Temiz açıklama",
            gizlilik=gizlilik,
            ayarlar=ayarlar,
            haberler=haberler,
            planli_yayin_dakika=planli_yayin_dakika,
        )
    return res, gonderilen_meta


def test_youtube_isinma_normal_haber_25dk(tmp_path):
    ayarlar = _gercek_ayarlar()
    once_utc = datetime.now(timezone.utc)
    res, meta = _sahte_youtube_yukleme_yakala(
        tmp_path, ayarlar, [{"onem_puani": 7, "son_dakika": 0}]
    )
    sonra_utc = datetime.now(timezone.utc)

    assert res["durum"] is True
    assert meta["status"]["privacyStatus"] == "private"
    assert "publishAt" in meta["status"]
    assert res["publish_at"] == meta["status"]["publishAt"]
    assert len(res["publish_at_tsi"]) == 5 and ":" in res["publish_at_tsi"]

    hedef = datetime.strptime(res["publish_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    min_beklenen = once_utc + timedelta(minutes=25, seconds=5)
    max_beklenen = sonra_utc + timedelta(minutes=25, seconds=55)
    assert min_beklenen <= hedef <= max_beklenen


def test_youtube_isinma_acil_ve_sondakika_10dk(tmp_path):
    ayarlar = _gercek_ayarlar()
    for haber in ({"onem_puani": 9, "son_dakika": 0}, {"onem_puani": 8, "son_dakika": 1}):
        once_utc = datetime.now(timezone.utc)
        res, meta = _sahte_youtube_yukleme_yakala(tmp_path, ayarlar, [haber])
        sonra_utc = datetime.now(timezone.utc)

        assert meta["status"]["privacyStatus"] == "private"
        hedef = datetime.strptime(res["publish_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        assert once_utc + timedelta(minutes=10, seconds=5) <= hedef <= sonra_utc + timedelta(minutes=10, seconds=55)


def test_youtube_isinma_kapali_veya_gizli_ise_publishat_eklenmez(tmp_path):
    ayarlar_kapali = {"sosyal": {"youtube_a_da_at": True, "youtube_isinma_aktif": False}}
    res, meta = _sahte_youtube_yukleme_yakala(tmp_path, ayarlar_kapali, [{"onem_puani": 8}])
    assert meta["status"]["privacyStatus"] == "public"
    assert "publishAt" not in meta["status"]
    assert res["publish_at"] == ""
    assert res["publish_at_tsi"] == ""

    res_u, meta_u = _sahte_youtube_yukleme_yakala(
        tmp_path, _gercek_ayarlar(), [{"onem_puani": 9}], gizlilik="unlisted"
    )
    assert meta_u["status"]["privacyStatus"] == "unlisted"
    assert "publishAt" not in meta_u["status"]


def test_youtube_sabotaj_null_onem_puani_ve_sqlite_row_cokmez(tmp_path):
    con = _tam_test_db()
    con.execute(
        "INSERT INTO haberler (kaynak, kategori, baslik_orj, link, onem_puani, son_dakika) "
        "VALUES ('AA', 'turkiye', 'Başlık', 'https://ex.com/1', NULL, NULL)"
    )
    row = con.execute("SELECT * FROM haberler").fetchone()
    res, meta = _sahte_youtube_yukleme_yakala(tmp_path, _gercek_ayarlar(), [row])
    assert res["durum"] is True
    assert meta["status"]["privacyStatus"] == "private"
    assert meta["status"]["publishAt"]


# ---------------------------------------------------------------------------
# 3. Threads süresi dolmuş token atlama + YouTube planlı bildirim (onay_isle)
# ---------------------------------------------------------------------------

def test_threads_token_suresi_doldu_mu_tespiti():
    assert threads.token_suresi_doldu_mu(
        RuntimeError("GraphMethodException: Error validating access token: Session has expired on ...")
    )
    assert threads.token_suresi_doldu_mu("Invalid OAuth access token - Cannot parse access token")
    assert not threads.token_suresi_doldu_mu(RuntimeError("HTTPSConnectionPool: Read timed out"))


def test_onay_isle_threads_expired_token_atlaniyor_ve_youtube_planli_raporlaniyor(tmp_path):
    con = _tam_test_db()
    sahte_mp4 = tmp_path / "video_sesli.mp4"
    sahte_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)
    sahte_sessiz = tmp_path / "reels_sessiz_trend.mp4"
    sahte_sessiz.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)
    con.execute(
        """INSERT INTO haberler (
            kaynak, kategori, baslik_orj, link, ig_baslik, slayt_ozet, ig_caption,
            detay_metni, gorsel_url, story_url, detay_url,
            son_dakika, tur, durum, onem_puani, telegram_message_id, gonderim_zamani
        ) VALUES (
            'AA', 'turkiye', 'Orj', 'https://dailybrief.co/1',
            'Test Başlık', 'Test kısa özet.', 'Temiz caption metni',
            'Detay gövdesi.', 'https://cdn.example/1.jpg', 'https://cdn.example/1s.jpg',
            '["https://cdn.example/2.jpg"]', 0, 'tekil', 'onay_bekliyor', 8, 9901, datetime('now')
        )"""
    )
    con.commit()
    haberler = [dict(con.execute("SELECT * FROM haberler WHERE telegram_message_id = 9901").fetchone())]
    ayarlar = {
        "gorsel": {"genislik": 1080, "yukseklik": 1920},
        "sosyal": {
            "instagram_a_at": True,
            "threadse_de_at": True,
            "youtube_a_da_at": True,
            "facebooka_da_at": False,
            "facebook_reels_at": False,
            "twittera_da_at": False,
            "story_de_at": False,
            "tiktoka_da_at": False,
            "youtube_isinma_aktif": True,
            "youtube_isinma_acil_esik": 9,
            "youtube_isinma_acil_dakika": 10,
            "youtube_isinma_normal_dakika": 25,
        },
        "seslendirme": {"kanca_okunsun": False},
    }

    bildirilen_durumlar: list[dict] = []
    sonucu_yaz_cagrilari: list[tuple] = []

    with ExitStack() as stack:
        stack.enter_context(patch.object(onay_isle, "_urlleri_dogrula_ve_onar", side_effect=lambda c, a, h, u: u))
        stack.enter_context(patch.object(instagram, "gorselleri_4_5_yap", side_effect=lambda u, a: u))
        stack.enter_context(patch.object(instagram, "carousel_yayinla", return_value="ig_post_1"))
        stack.enter_context(patch.object(instagram, "post_baglantisi", return_value="https://ig.com/p/1"))
        stack.enter_context(patch.object(threads, "kullanilabilir_mi", return_value=True))
        stack.enter_context(
            patch.object(
                threads,
                "zincir_yayinla",
                side_effect=RuntimeError("Error validating access token: Session has expired on 12 Dec"),
            )
        )
        stack.enter_context(
            patch.object(video, "reels_dikey_gorselleri_uret", return_value=[tmp_path / "v1.jpg"])
        )
        stack.enter_context(patch.object(video, "slaytlardan_reels_uret", return_value=sahte_sessiz))
        stack.enter_context(patch.object(ses, "anlatimli_video_uret", return_value=sahte_mp4))
        stack.enter_context(
            patch.object(
                youtube,
                "shorts_yukle",
                return_value={
                    "durum": True,
                    "video_id": "yt1",
                    "url": "https://youtube.com/shorts/yt1",
                    "publish_at": "2026-12-09T11:30:15Z",
                    "publish_at_tsi": "14:30",
                },
            )
        )
        stack.enter_context(patch.object(db_senkron, "hemen_kaydet"))
        stack.enter_context(
            patch.object(
                telegram_bot,
                "canli_yayin_durumu_guncelle",
                side_effect=lambda **kw: bildirilen_durumlar.append(dict(kw.get("durum_haritasi") or {})),
            )
        )
        stack.enter_context(
            patch.object(
                telegram_bot,
                "sonucu_yaz",
                side_effect=lambda *args, **kw: sonucu_yaz_cagrilari.append((args, kw)),
            )
        )
        stack.enter_context(patch.object(telegram_bot, "mesaj_gonder"))
        stack.enter_context(patch.object(telegram_bot, "video_gonder"))

        onay_isle.yayinla(
            con,
            ayarlar,
            haberler,
            9901,
            "Doğukan",
            kanallar="instagram,threads,youtube",
        )

    assert sonucu_yaz_cagrilari, "Telegram sonucu_yaz çağrılmalıydı"
    sonuc_metni = sonucu_yaz_cagrilari[-1][0][1]
    assert "⏭️ Threads atlandı (Token Yenilenmeli)" in sonuc_metni
    assert "Threads'e gitmedi" not in sonuc_metni
    assert "⏰ YouTube Shorts planlandı (14:30 TSİ • HD Isınma)" in sonuc_metni

    # Telafi butonlarında süresi dolmuş Threads için boşuna tekrar düğmesi olmamalı
    butonlar = sonucu_yaz_cagrilari[-1][1].get("ek_dugmeler") or []
    buton_metinleri = [b.get("callback_data", "") for satir in butonlar for b in satir]
    assert not any("retry_kanal:threads:" in cb for cb in buton_metinleri)

    # Canlı durum haritası sonunda ❌ Hata değil ⏭️ Atlandı göstermeli
    assert bildirilen_durumlar
    son_harita = bildirilen_durumlar[-1]
    assert son_harita.get("threads") == "⏭️ Atlandı (Token Yenilenmeli)"
    assert son_harita.get("youtube") == "⏰ Planlandı (14:30 TSİ)"

    # Gerçek ağ hatasında eski ❌ Hata + tekrar butonu korunmalı (regresyon kontrolü)
    sonucu_yaz_cagrilari.clear()
    bildirilen_durumlar.clear()
    con.execute("UPDATE haberler SET durum = 'onay_bekliyor', threads_post_id = NULL WHERE telegram_message_id = 9901")
    con.commit()
    with ExitStack() as stack:
        stack.enter_context(patch.object(onay_isle, "_urlleri_dogrula_ve_onar", side_effect=lambda c, a, h, u: u))
        stack.enter_context(patch.object(instagram, "gorselleri_4_5_yap", side_effect=lambda u, a: u))
        stack.enter_context(patch.object(instagram, "carousel_yayinla", return_value="ig_post_2"))
        stack.enter_context(patch.object(instagram, "post_baglantisi", return_value="https://ig.com/p/2"))
        stack.enter_context(patch.object(threads, "kullanilabilir_mi", return_value=True))
        stack.enter_context(patch.object(threads, "zincir_yayinla", side_effect=TimeoutError("network timeout")))
        stack.enter_context(patch.object(db_senkron, "hemen_kaydet"))
        stack.enter_context(
            patch.object(
                telegram_bot,
                "canli_yayin_durumu_guncelle",
                side_effect=lambda **kw: bildirilen_durumlar.append(dict(kw.get("durum_haritasi") or {})),
            )
        )
        stack.enter_context(
            patch.object(
                telegram_bot,
                "sonucu_yaz",
                side_effect=lambda *args, **kw: sonucu_yaz_cagrilari.append((args, kw)),
            )
        )
        onay_isle.yayinla(
            con,
            ayarlar,
            haberler,
            9901,
            "Doğukan",
            kanallar="instagram,threads",
        )

    assert "⚠️ Threads'e gitmedi: TimeoutError" in sonucu_yaz_cagrilari[-1][0][1]
    assert bildirilen_durumlar[-1].get("threads") == "❌ Hata"
    buton_cb = [b.get("callback_data", "") for satir in (sonucu_yaz_cagrilari[-1][1].get("ek_dugmeler") or []) for b in satir]
    assert any("retry_kanal:threads:" in cb for cb in buton_cb)


# ---------------------------------------------------------------------------
# 4. ig_caption klişe yasağı + kanca prompt güncellemesi (src/generate_text.py)
# ---------------------------------------------------------------------------

def test_generate_text_klise_yasagi_ve_kanca_ses_ayrimi():
    prompt = generate_text.PROMPT
    assert "biliyor musunuz?" in prompt
    assert "duymuş muydunuz?" in prompt
    assert "İşte detaylar..." in prompt
    assert "Detaylar haberimizde" in prompt
    assert "sesli videonun İLK cümlesine girecek" not in prompt
    assert "sesli okunmayacak" in prompt
