"""Birim ve sabotaj testleri: tek sayfa haber modu, detaylı açıklama, Telegram tek fotoğraf ve geri dönüş anahtarı."""

from __future__ import annotations

from contextlib import ExitStack
import io
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest
import yaml

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from scripts import onay_isle  # noqa: E402
from src import (  # noqa: E402
    caption,
    db,
    db_senkron,
    facebook,
    generate_text,
    instagram,
    make_image,
    ozel_haber,
    ses,
    slaytlar,
    telegram_bot,
    threads,
    tiktok,
    video,
    youtube,
)


def _gercek_ayarlar() -> dict:
    with open(KOK / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _tam_test_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    db.kur(con)
    return con


# ---------------------------------------------------------------------------
# 1. config.yaml + slaytlar.son_dakika_uret: Tek sayfa + geri dönüş anahtarı
# ---------------------------------------------------------------------------

def test_tek_sayfa_varsayilan_yalniz_kapak_uretilir_ve_geri_acilabilir(tmp_path):
    ayarlar = _gercek_ayarlar()
    assert ayarlar["genel"]["haber_tek_sayfa"] is True

    ham_bg = Image.new("RGB", (1080, 1920), color=(20, 40, 70))
    kapak_img = Image.new("RGB", (1080, 1920), color=(30, 50, 80))
    detay_img = Image.new("RGB", (1080, 1920), color=(10, 20, 30))

    haber = {
        "id": 7711,
        "kaynak": "AA",
        "kategori": "ekonomi",
        "baslik_orj": "Merkez Bankası faiz kararını açıkladı",
        "ig_baslik": "Merkez Bankası politika faizini sabit tuttu",
        "slayt_ozet": "Politika faizi yüzde elli düzeyinde korundu.",
        "detay_metni": "Birinci paragraf detay.\n\nİkinci paragraf gelişme.\n\nÜçüncü paragraf etki.",
        "ig_caption": "Detaylı bülten metni burada yer alıyor.",
        "makale_metni": "Merkez Bankası politika faizini yüzde 50'de sabit tuttu. Enflasyon beklentisi izleniyor.",
        "onem_puani": 8,
        "vurgu_sayi": "%50",
        "vurgu_etiket": "politika faizi",
        "neden_onemli": "Kredi ve mevduat faizleri mevcut bantta kalacak.",
        "sana_etkisi": "Mevduat getirisi ve kredi maliyetleri kısa vadede değişmeyecek.",
        "sirada_ne_var": "Bir sonraki PPK toplantısı gelecek ay yapılacak.",
        "etkilesim_sorusu": "Sizce yılın ikinci yarısında indirim gelir mi?",
        "detay_sablonu": "standart",
    }

    with ExitStack() as stack:
        stack.enter_context(patch.object(make_image, "CIKTI_KLASORU", tmp_path))
        stack.enter_context(
            patch.object(slaytlar, "arkaplan_sec", return_value=(ham_bg, "haber", "AA"))
        )
        m_kapak = stack.enter_context(patch.object(make_image, "story_haber", return_value=kapak_img))
        m_detay = stack.enter_context(patch.object(make_image, "story_detay", return_value=detay_img))

        sonuc_tek = slaytlar.son_dakika_uret(dict(haber), ayarlar, con=None)

    assert len(sonuc_tek) == 1
    assert sonuc_tek[0]["katman"] == "haber"
    assert sonuc_tek[0]["yol"].exists()
    assert m_kapak.call_count == 1
    assert m_detay.call_count == 0

    # Geri dönüş testi: genel.haber_tek_sayfa = false yapıldığında detay slaytları geri gelmeli
    ayarlar_cok = _gercek_ayarlar()
    ayarlar_cok["genel"]["haber_tek_sayfa"] = False

    with ExitStack() as stack:
        stack.enter_context(patch.object(make_image, "CIKTI_KLASORU", tmp_path))
        stack.enter_context(
            patch.object(slaytlar, "arkaplan_sec", return_value=(ham_bg, "haber", "AA"))
        )
        m_kapak2 = stack.enter_context(patch.object(make_image, "story_haber", return_value=kapak_img))
        m_detay2 = stack.enter_context(patch.object(make_image, "story_detay", return_value=detay_img))

        sonuc_cok = slaytlar.son_dakika_uret(dict(haber), ayarlar_cok, con=None)

    assert len(sonuc_cok) >= 2
    assert m_kapak2.call_count == 1
    assert m_detay2.call_count >= 1


# ---------------------------------------------------------------------------
# 2. Detaylı Açıklama (caption.py + generate_text.py + ozel_haber.py)
# ---------------------------------------------------------------------------

def test_son_dakika_caption_detaylari_tasir_ve_sabotaja_dayanikli():
    ayarlar = _gercek_ayarlar()
    uzun_detay = (
        "Enerji yönetimi doğal gaz tarifelerinde **yüzde 12** düzenleme kararını açıkladı.\\n\\n"
        "Sanayi tesisleri ve ticarethaneler yeni tarifeden 1 Ocak itibarıyla etkilenecek. "
        "Konut aboneleri için mevcut kademe sınırı korundu.\\n\\n"
        "Enerji Piyasası Düzenleme Kurulu bütçe dengesi açısından bu adımın zorunlu olduğunu bildirdi."
    )
    haber = {
        "id": 12,
        "kaynak": "TRT Haber",
        "kategori": "ekonomi",
        "ig_baslik": "Doğal gaz tarifelerine yüzde 12 düzenleme",
        "slayt_ozet": "Yeni tarife 1 Ocak'ta yürürlüğe girecek.",
        "ig_caption": "Enerji tarifelerinde güncelleme açıklandı.",
        "detay_metni": uzun_detay,
        "makale_metni": (
            'Kurum başkanı "Konut kullanıcılarını koruyan kademe yapısı aynen devam ediyor." dedi. '
            "Sanayi tesisleri yeni tarifeden 1 Ocak itibarıyla etkilenecek."
        ),
        "alinti": "Konut kullanıcılarını koruyan kademe yapısı aynen devam ediyor.",
        "alinti_sahibi": "Kurum Başkanı",
        "neden_onemli": "Sanayi girdi maliyetlerinde yaklaşık yüzde 3 artış öngörülüyor.",
        "sana_etkisi": "Ev faturaları mevcut kademede sabit kalacak, ticari işletme giderleri artacak.",
        "sirada_ne_var": "Yeni tarife 1 Ocak tarihinde yürürlüğe girecek.",
        "etkilesim_sorusu": "Sizce sanayi kademelerinde destek genişletilmeli mi",
        "ig_hashtag": "ekonomi, enerji, dogalgaz, epdk, tarife, gundem",
        "onem_puani": 9,
        "son_dakika": 1,
    }
    sonuclar = [{"id": 12, "katman": "haber", "atif": "Foto: TRT Haber"}]
    metin = caption.son_dakika_caption(haber, sonuclar, ayarlar)

    assert "🔴 SON DAKİKA" in metin
    assert "📌 Doğal gaz tarifelerine %12 düzenleme" in metin
    assert "**" not in metin
    assert "\\n" not in metin
    assert "%12" in metin
    assert "Konut aboneleri için mevcut kademe sınırı korundu." in metin
    assert '🗣️ "Konut kullanıcılarını koruyan kademe yapısı aynen devam ediyor." — Kurum Başkanı' in metin
    assert "💡 Ev faturaları mevcut kademede sabit kalacak" in metin
    assert "🔎 Neden Önemli: Sanayi girdi maliyetlerinde yaklaşık %3 artış öngörülüyor." in metin
    assert "🗓️ Sırada: Yeni tarife 1 Ocak tarihinde yürürlüğe girecek." in metin
    assert "💬 Sizce sanayi kademelerinde destek genişletilmeli mi?" in metin
    assert "Kaynak: TRT Haber" in metin
    assert "Foto: TRT Haber" in metin

    # Sabotaj A: Çift sarma idempotence (aynı metin ig_caption'a geri konursa başlık/altbilgi tekrarlanmaz)
    haber_ikinci = dict(haber, ig_caption=metin)
    metin2 = caption.son_dakika_caption(haber_ikinci, sonuclar, ayarlar)
    assert metin2.count("📌 ") == 1
    assert metin2.count("🗣️ ") == 1
    assert metin2.count("💡 ") == 1
    assert metin2.count("🔎 Neden Önemli:") == 1
    assert metin2.count("Kaynak:") == 1

    # Sabotaj B: Kaynakta olmayan uydurma alıntı açıklamaya GİRMEZ
    haber_uydurma = dict(haber, alinti="Bu cümle makalede hiç yok ve uyduruldu.")
    metin_uydurma = caption.son_dakika_caption(haber_uydurma, sonuclar, ayarlar)
    assert "uyduruldu" not in metin_uydurma

    # Sabotaj C: 2200 karakter sınırında kaynak, zorunlu CC BY atıf ve 5 etiket korunur
    cok_uzun = dict(
        haber,
        ig_caption="Gelişme özeti " + ("kelime " * 500),
        detay_metni="Çok uzun detay metni " + ("detay " * 500),
    )
    metin_sinir = caption.son_dakika_caption(
        cok_uzun,
        [{"id": 12, "katman": "commons", "atif": "Foto: Ali Veli / CC BY 4.0"}],
        ayarlar,
    )
    assert len(metin_sinir) <= caption.AZAMI_KARAKTER
    assert "Kaynak: TRT Haber" in metin_sinir
    assert "Foto: Ali Veli / CC BY 4.0" in metin_sinir
    assert metin_sinir.count("#") == caption.HASHTAG_ADEDI


def test_promptlar_detayli_tek_sayfa_aciklama_istiyor():
    assert "1-2 FERAH PARAGRAFLIK" in generate_text.PROMPT
    assert "kapak maddelerini tekrar etme" in generate_text.PROMPT
    assert "tek sayfa" in generate_text.PROMPT.lower()
    ozel_kod = (KOK / "src" / "ozel_haber.py").read_text(encoding="utf-8")
    assert "2-3 ferah paragraflık" in ozel_kod


def test_threads_zincir_tek_sayfa_tum_paragraflari_aktarir():
    haber = {
        "ig_baslik": "Test Manşeti",
        "slayt_ozet": "Kısa kapak özeti.",
        "detay_metni": (
            "Birinci paragraf olayın çıkış noktasını tüm ayrıntılarıyla anlatıyor.\n\n"
            "İkinci paragraf rakamları ve kurumların resmi açıklamalarını veriyor.\n\n"
            "Üçüncü paragraf ise düzenlemenin takvimini ve sonuçlarını özetliyor."
        ),
        "kaynak": "AA",
        "son_dakika": 1,
    }
    zincir = caption.twitter_zincir_metinleri(
        [haber], _gercek_ayarlar(), son_dakika=True, urller=["https://cdn/kapak.jpg"]
    )
    assert len(zincir) == 4  # 1 kapak + 3 detay halkası
    birlesik = "\n".join(zincir)
    assert "Birinci paragraf" in birlesik
    assert "İkinci paragraf" in birlesik
    assert "Üçüncü paragraf" in birlesik


# ---------------------------------------------------------------------------
# 3. Telegram Tek Görsel + 1 Sayfa Tam Yayın Akışı + Değişmeyen Ses
# ---------------------------------------------------------------------------

def test_telegram_slaytlari_gonder_tek_gorselde_sendphoto_kullanir(tmp_path):
    istekler = []

    def sahte_istek(metot, **kw):
        istekler.append((metot, kw))
        return {"message_id": 4321}

    with patch.object(telegram_bot, "_istek", side_effect=sahte_istek):
        idler = telegram_bot.slaytlari_gonder(["https://cdn.example/tek.jpg"], ["Haber"])

    assert idler == [4321]
    assert len(istekler) == 1
    assert istekler[0][0] == "sendPhoto"
    assert istekler[0][1]["photo"] == "https://cdn.example/tek.jpg"

    # Sabotaj: Telegram URL indiremezse (WEBPAGE_CURL_FAILED) tek dosyada multipart sendPhoto çalışır
    img_path = tmp_path / "tek.jpg"
    Image.new("RGB", (100, 100), (10, 20, 30)).save(img_path)
    mock_resp = MagicMock()
    mock_resp.content = b'{"ok": true, "result": {"message_id": 5555}}'
    mock_resp.json.return_value = {"ok": True, "result": {"message_id": 5555}}

    with patch.object(telegram_bot, "_istek", side_effect=RuntimeError("Bad Request: WEBPAGE_CURL_FAILED")), \
         patch.object(telegram_bot, "_jeton", return_value="tok"), \
         patch.object(telegram_bot, "_sohbet_id", return_value="123"), \
         patch.object(telegram_bot.requests, "post", return_value=mock_resp) as m_post:
        idler2 = telegram_bot.slaytlari_gonder(
            ["https://cdn.example/tek.jpg"], ["Haber"], yerel_yollar=[img_path]
        )

    assert idler2 == [5555]
    assert "sendPhoto" in m_post.call_args[0][0]
    assert "photo" in m_post.call_args[1]["files"]

    # yerel_albom_gonder 1 dosya geldiğinde sendMediaGroup değil sendPhoto kullanmalı
    with patch.object(telegram_bot, "_jeton", return_value="tok"), \
         patch.object(telegram_bot, "_sohbet_id", return_value="123"), \
         patch.object(telegram_bot.requests, "post", return_value=mock_resp) as m_post_y:
        idler_yerel = telegram_bot.yerel_albom_gonder([img_path], ["Haber"])
    assert idler_yerel == [5555]
    assert "sendPhoto" in m_post_y.call_args[0][0]


def test_onay_isle_tek_sayfa_yayin_sorunsuz_ve_coklu_tur_bozuksa_reddeder(tmp_path):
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
            'AA', 'ekonomi', 'Orj', 'https://dailybrief.co/tek-1',
            'Tek Sayfa Başlık', 'Kapak kısa özeti.', 'Kısa ozet.',
            'Birinci detay paragrafı.\\n\\nİkinci detay paragrafı.',
            'https://cdn.example/kapak.jpg', 'https://cdn.example/kapak.jpg',
            '[]', 1, 'tekil', 'onay_bekliyor', 8, 9951, datetime('now')
        )"""
    )
    con.commit()
    haberler = [dict(con.execute("SELECT * FROM haberler WHERE telegram_message_id = 9951").fetchone())]
    ayarlar = _gercek_ayarlar()

    sonucu_yaz_cagrilari = []
    ig_tekli_cagrilari = []
    fb_tekli_cagrilari = []

    with ExitStack() as stack:
        stack.enter_context(patch.object(onay_isle, "_urlleri_dogrula_ve_onar", side_effect=lambda c, a, h, u: u))
        stack.enter_context(patch.object(instagram, "gorselleri_4_5_yap", side_effect=lambda u, a: u))
        stack.enter_context(patch.object(instagram, "hesabi_dogrula", return_value={"username": "dailybrief.co"}))
        stack.enter_context(patch.object(instagram, "yayin_kotasi", return_value={"kullanilan": 1, "azami": 100}))
        stack.enter_context(
            patch.object(
                instagram,
                "tekli_post_yayinla",
                side_effect=lambda u, cap, a: ig_tekli_cagrilari.append((u, cap)) or "ig_tek_1",
            )
        )
        stack.enter_context(patch.object(instagram, "post_baglantisi", return_value="https://ig.com/p/tek"))
        stack.enter_context(patch.object(instagram, "story_yayinla", return_value="ig_st_1"))
        stack.enter_context(patch.object(facebook, "sayfa_bilgisi", return_value={"name": "DailyBrief"}))
        stack.enter_context(
            patch.object(
                facebook,
                "albüm_yayinla",
                side_effect=lambda urller, metin, a: fb_tekli_cagrilari.append((urller, metin)) or "fb_1",
            )
        )
        stack.enter_context(patch.object(facebook, "story_yayinla", return_value="fb_st_1"))
        stack.enter_context(patch.object(facebook, "reels_yayinla", return_value="fb_reel_1"))
        stack.enter_context(patch.object(threads, "kullanilabilir_mi", return_value=True))
        m_th = stack.enter_context(patch.object(threads, "zincir_yayinla", return_value=("th_1", 3)))
        stack.enter_context(patch.object(threads, "post_baglantisi", return_value="https://threads.net/1"))
        stack.enter_context(patch.object(video, "reels_dikey_gorselleri_uret", return_value=[tmp_path / "k1.jpg"]))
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
                    "publish_at_tsi": "15:00",
                },
            )
        )
        stack.enter_context(patch.object(db_senkron, "hemen_kaydet"))
        stack.enter_context(patch.object(telegram_bot, "canli_yayin_durumu_guncelle"))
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
            9951,
            "Doğukan",
            kanallar="ig,story,facebook,threads,youtube",
        )

    assert len(ig_tekli_cagrilari) == 1
    assert ig_tekli_cagrilari[0][0] == "https://cdn.example/kapak.jpg"
    assert "Birinci detay paragrafı." in ig_tekli_cagrilari[0][1]
    assert len(fb_tekli_cagrilari) == 1
    assert fb_tekli_cagrilari[0][0] == ["https://cdn.example/kapak.jpg"]
    assert m_th.call_count == 1
    assert len(m_th.call_args[0][0]) >= 2
    assert "1 slayt" in sonucu_yaz_cagrilari[-1][0][1]

    # Çoklu turda (<2 görsel) koruma devam etmeli (sabotaj)
    bozuk_tur = [
        {"id": 1, "ig_baslik": "Birinci", "durum": "onay_bekliyor", "gorsel_url": "https://cdn/1.jpg", "detay_url": None, "son_dakika": 0},
        {"id": 2, "ig_baslik": "İkinci", "durum": "onay_bekliyor", "gorsel_url": None, "detay_url": None, "son_dakika": 0},
    ]
    with patch.object(onay_isle, "_urlleri_dogrula_ve_onar", side_effect=lambda c, a, h, u: u), \
         patch.object(telegram_bot, "durum_guncelle"), \
         pytest.raises(RuntimeError, match="en az 2 görsel"):
        onay_isle.yayinla(con, ayarlar, bozuk_tur, 9952, "Doğukan", kanallar="ig")


def test_seslendirme_tek_slaytta_ayni_sekilde_calisir(tmp_path):
    ayarlar = _gercek_ayarlar()
    haber = {
        "ig_baslik": "Borsa İstanbul Rekor Kırdı",
        "slayt_ozet": "BIST 100 endeksi yüzde 2 yükseldi.",
        "kanca": "REKOR KIRILDI",
        "detay_metni": "Detay 1.\n\nDetay 2.",
        "kategori": "ekonomi",
    }
    metinler = ses.slayt_metinleri([haber], ayarlar, 1)
    assert len(metinler) == 1
    assert "Borsa İstanbul Rekor Kırdı" in metinler[0]
    assert "BIST 100 endeksi yüzde 2 yükseldi" in metinler[0]
    assert "rekor kırıldı" not in metinler[0].lower()

    yakalanan = {}
    kapak_mp3 = tmp_path / "0.mp3"
    cagri_mp3 = tmp_path / "cagri.mp3"
    kapak_mp3.write_bytes(b"mp3")
    cagri_mp3.write_bytes(b"mp3")
    kapak_jpg = tmp_path / "kapak.jpg"
    Image.new("RGB", (1080, 1920), (0, 0, 0)).save(kapak_jpg)

    with ExitStack() as stack:
        stack.enter_context(patch.object(ses, "metin_seslendir", return_value=kapak_mp3))
        stack.enter_context(patch.object(ses, "_onbellekli_seslendir", return_value=cagri_mp3))
        stack.enter_context(patch.object(ses, "ses_suresi_ogren", side_effect=lambda y: 3.0 if y == cagri_mp3 else 8.5))
        stack.enter_context(
            patch.object(
                video,
                "slaytlardan_reels_uret",
                side_effect=lambda g, **kw: yakalanan.update(sureler=kw["slayt_sureleri"]) or (tmp_path / "s.mp4"),
            )
        )
        stack.enter_context(
            patch.object(
                ses,
                "_anlatim_izi",
                side_effect=lambda p, t, c: yakalanan.update(parcalar=p, toplam=t) or c,
            )
        )
        stack.enter_context(
            patch.object(
                ses,
                "sesli_video_hazirla",
                side_effect=lambda v, k, m, a=None, **kw: tmp_path / "s_sesli.mp4",
            )
        )
        res = {}
        cikti = ses.anlatimli_video_uret([kapak_jpg], [haber], ayarlar, muzik=True, sonuc=res)

    assert cikti == tmp_path / "s_sesli.mp4"
    assert res["anlatim"] is True
    assert len(yakalanan["sureler"]) == 1
    beklenen = round(ses.ANLATIM_ONCESI_SN + 8.5 + ses.ANLATIM_SONRASI_SN, 2)
    assert yakalanan["sureler"][0] == beklenen
