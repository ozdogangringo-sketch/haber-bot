"""
tests/test_oto_yayin_7_24.py — 7/24 akıllı oto-yayın, vefat görsel güvenlik,
tam slayt sansürü, zenginleştirilmiş öneri kartları ve KV çalar saat testleri.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml
from PIL import Image

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

from scripts import onay_isle, son_dakika  # noqa: E402
from src import (  # noqa: E402
    db,
    filtre,
    gorsel_denetim,
    hook_motoru,
    instagram,
    otomatik_onay,
    secim,
    ses,
    slaytlar,
    telegram_bot,
    uygulama_koprusu,
)

AYARLAR = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.kur(con)
    return con


def _haber_ekle(
    con: sqlite3.Connection,
    *,
    hid: int,
    baslik: str,
    puan: int,
    paylasim: int = 6,
    kategori: str = "turkiye",
    kaynak: str = "TRT Haber",
    agirlik: int = 10,
    durum: str = "yeni",
    gorsel_kaynagi: str = "haber",
    govde: str | None = None,
) -> dict:
    simdi = datetime.now(timezone.utc).isoformat()
    makale = govde or (
        f"{baslik}. Yetkililer tarafından yapılan resmi açıklamaya göre karar yürürlüğe girdi. "
        "Düzenleme kapsamında milyonlarca vatandaşı doğrudan ilgilendiren yeni süreç başlatıldı. "
        "Bakanlık verileri doğrultusunda ayrıntıların hafta içinde netleşeceği aktarıldı."
    )
    con.execute(
        """
        INSERT INTO haberler (
            id, kaynak, kategori, agirlik, baslik_orj, link, ozet_orj,
            yayin_tarihi, cekilme_zamani, ig_baslik, slayt_ozet, detay_metni,
            ig_caption, onem_puani, paylasim_puani, durum, gorsel_kaynagi, makale_metni
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            hid, kaynak, kategori, agirlik, baslik, f"https://ornek.test/{hid}", makale[:140],
            simdi, simdi, baslik, "İkinci somut bilgi burada yer alıyor.",
            makale, makale, puan, paylasim, durum, gorsel_kaynagi, makale,
        ),
    )
    con.commit()
    return dict(con.execute("SELECT * FROM haberler WHERE id = ?", (hid,)).fetchone())


class TestOtoYayin724(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._ig_patcher = patch.object(instagram, "son_yayinlanan_basliklar", return_value=[])
        self._ig_patcher.start()
        self._tr_patcher = patch.object(
            son_dakika,
            "_tr_simdi",
            return_value=datetime(2026, 12, 15, 14, 0, tzinfo=timezone(timedelta(hours=3))),
        )
        self._tr_patcher.start()

    def tearDown(self):
        self._tr_patcher.stop()
        self._ig_patcher.stop()
        self._tmp.cleanup()

    def test_kanca_bos_uydurmuyor_ve_tam_slayt_sansur(self):
        kokler = AYARLAR["icerik_filtresi"]["yumusatilacak"]
        masum = "Ölçüm sonucu kanser taraması kanunla kanıtlandı, vurgu yapıldı, bakanlık açıklaması"
        self.assertNotIn("*", filtre.metni_yumusat(masum, kokler))
        self.assertIn("*", filtre.metni_yumusat("Otopsi morg kanlı cinayet", kokler))

        self.assertIsNone(hook_motoru.hook_olustur({"ig_baslik": "Bakanlık yeni düzenlemeyi açıkladı", "kanca": ""}))
        hk = hook_motoru.hook_olustur({
            "ig_baslik": "Adli tıp soruşturması sürüyor",
            "kanca": "OTOPSİ RAPORU KANLI ÇIKTI",
        })
        self.assertIsNotNone(hk)
        birlesik = hk["t1"] + " " + hk["t2"]
        self.assertIn("OT*PSİ", birlesik)
        self.assertNotIn("KANLI", birlesik)
        self.assertIn("*", hk["t2"])

        self.assertIn("*", slaytlar._metni_filtrele("İnfaz ve ölüm soruşturması", AYARLAR))

        h_ses = {
            "id": 10,
            "ig_baslik": "Sürücülere yeni trafik düzenlemesi getirildi",
            "slayt_ozet": "Denetimlerde yeni dönem başlıyor.",
            "kanca": "EHLİYETİNE 60 GÜN EL KONDU",
            "tur": "sabah",
        }
        satirlar = ses.slayt_metinleri([h_ses], AYARLAR, 2)
        # 9 Ara 2026 kararı: kanca_okunsun varsayılan false — kapak kancası sesli okunmaz
        self.assertTrue(satirlar[0].startswith("Sürücülere yeni trafik düzenlemesi getirildi."))
        self.assertNotIn("Ehliyetine", satirlar[0])
        ayar_kanca_acik = {**AYARLAR, "seslendirme": {**AYARLAR["seslendirme"], "kanca_okunsun": True}}
        self.assertTrue(ses.slayt_metinleri([h_ses], ayar_kanca_acik, 2)[0].startswith("Ehliyetine 60 gün el kondu."))

    def test_oto_yayin_kapilari_fail_closed(self):
        con = _db()
        foto_yol = self.tmp_path / "kapak.jpg"
        Image.new("RGB", (1080, 1920), (30, 40, 50)).save(foto_yol)

        h_stok = _haber_ekle(con, hid=1, baslik="Merkez Bankası faiz kararını açıkladı", puan=9, gorsel_kaynagi="pexels")
        ok, rapor = otomatik_onay.otomatik_yayinlanabilir(con, h_stok, AYARLAR, gorsel_yolu=foto_yol)
        self.assertFalse(ok)
        self.assertTrue(any("basın fotoğrafı" in r for r in rapor))

        h_ban = _haber_ekle(con, hid=2, baslik="Operasyonda 2 ton uyuşturucu madde ele geçirildi", puan=9, gorsel_kaynagi="haber")
        ok, rapor = otomatik_onay.otomatik_yayinlanabilir(con, h_ban, AYARLAR, gorsel_yolu=foto_yol)
        self.assertFalse(ok)
        self.assertTrue(any("ban riski" in r for r in rapor))

        h_vefat = _haber_ekle(con, hid=3, baslik="Usta sanatçı 84 yaşında hayatını kaybetti", puan=9, gorsel_kaynagi="haber")
        with patch.object(otomatik_onay, "katman3_llm_capraz", return_value=(True, "tutarlı")):
            with patch.object(gorsel_denetim, "gorsel_guvenligi_denetle", return_value=(True, "normal portre")):
                ok_temiz, _ = otomatik_onay.otomatik_yayinlanabilir(con, h_vefat, AYARLAR, gorsel_yolu=foto_yol)
                self.assertTrue(ok_temiz)
            with patch.object(gorsel_denetim, "gorsel_guvenligi_denetle", return_value=(False, "grafik şiddet")):
                ok_grafik, _ = otomatik_onay.otomatik_yayinlanabilir(con, h_vefat, AYARLAR, gorsel_yolu=foto_yol)
                self.assertFalse(ok_grafik)

        h_temiz = _haber_ekle(con, hid=4, baslik="Borsa İstanbul günü rekorla tamamladı", puan=8, gorsel_kaynagi="haber")
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            ok_no_key, _ = otomatik_onay.otomatik_yayinlanabilir(con, h_temiz, AYARLAR, gorsel_yolu=foto_yol)
            self.assertFalse(ok_no_key)

    def test_oto_yayin_7_24_kurallari_ve_2_tur_tabani(self):
        con = _db()
        kapak = self.tmp_path / "kapak.jpg"
        detay = self.tmp_path / "detay.jpg"
        Image.new("RGB", (1080, 1920), (10, 20, 30)).save(kapak)
        Image.new("RGB", (1080, 1920), (10, 20, 30)).save(detay)
        slayt_sonuc = [{"id": 1, "yol": kapak, "katman": "haber", "atif": ""}, {"id": 1, "yol": detay, "katman": "detay", "atif": ""}]

        h9a = _haber_ekle(con, hid=11, baslik="TBMM yeni vergi paketini onayladı", puan=9, paylasim=9)
        h9b = _haber_ekle(con, hid=12, baslik="Merkez Bankası politika faizini 250 baz puan indirdi", puan=9, paylasim=8)
        h8 = _haber_ekle(con, hid=13, baslik="Fenerbahçe Avrupa maçı kadrosunu duyurdu", puan=8, kategori="spor")

        hemen = []
        planli = []

        def _sahte_hemen(c, a, t, s, r):
            c.execute("UPDATE haberler SET durum = 'yayinlandi', son_dakika = 1 WHERE id = ?", (t["id"],))
            c.commit()
            hemen.append(t["id"])
            return True, 9001

        def _sahte_plan(c, a, t, s, r, dakika=30, mod_etiket=""):
            c.execute("UPDATE haberler SET durum = 'onay_bekliyor', planlanan_yayin = '2026-12-01T10:00:00+00:00', telegram_message_id = ? WHERE id = ?", (9100 + t["id"], t["id"]))
            c.commit()
            planli.append((t["id"], dakika))
            return True, "17:42", 9100 + t["id"]

        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_hemen_yayinla", side_effect=_sahte_hemen), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=_sahte_plan):
            isaret, yayin = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9a, h9b, h8], {11: 3, 12: 2, 13: 1})

        self.assertTrue(yayin)
        self.assertEqual(hemen, [11])
        self.assertEqual(planli, [(12, 5)])
        self.assertEqual(isaret[11], "⚡ OTO YAYINLANDI")
        self.assertIn("OTO YAYIN", isaret[12])
        self.assertNotIn(13, isaret)

        con2 = _db()
        h8_low = _haber_ekle(con2, hid=21, baslik="Belediye yeni park projesini tanıttı", puan=8, paylasim=4, kategori="kultur")
        h8_high = _haber_ekle(con2, hid=22, baslik="2027 asgari ücret görüşme takvimi netleşti", puan=8, paylasim=9, kategori="ekonomi")
        self.assertGreater(secim.gizli_oncelik(h8_high, AYARLAR, mutabakat=3), secim.gizli_oncelik(h8_low, AYARLAR, mutabakat=1))

        planli2 = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli2.append((t["id"], dakika)) or (True, "17:42", 9200))):
            isaret2, yayin2 = son_dakika._oto_yayin_degerlendir(con2, AYARLAR, [h8_low, h8_high], {21: 1, 22: 3})

        self.assertFalse(yayin2)
        self.assertEqual(len(planli2), 1)
        self.assertEqual(planli2[0][0], 22)
        self.assertTrue(18 <= planli2[0][1] <= 46, f"jitter aralığı dışı: {planli2[0][1]}")
        self.assertEqual(len(isaret2), 1)

        con3 = _db()
        h7 = _haber_ekle(con3, hid=31, baslik="Motorin litresine gece yarısı indirim geliyor", puan=7, paylasim=8, kategori="ekonomi")
        h6 = _haber_ekle(con3, hid=32, baslik="Yerel müze sergisi ziyarete açıldı", puan=6, paylasim=8, kategori="kultur")

        # 1. ve 2. turda (bos_tur=0 ve bos_tur=1) 7 puan henüz devreye girmemeli
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])):
            isaret_bos0, _ = son_dakika._oto_yayin_degerlendir(con3, AYARLAR, [h7, h6], {31: 2, 32: 1})
            self.assertEqual(isaret_bos0, {})
            otomatik_onay.bos_tur_sayacini_artir(con3)
            isaret_bos1, _ = son_dakika._oto_yayin_degerlendir(con3, AYARLAR, [h7, h6], {31: 2, 32: 1})
            self.assertEqual(isaret_bos1, {})

        # 2 boş tur sonrası 3. turda (bos_tur=2) 7 puan devreye girmeli, 6 puan asla çıkmamalı
        otomatik_onay.bos_tur_sayacini_artir(con3)
        planli3 = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli3.append((t["id"], dakika)) or (True, "18:10", 9300))):
            isaret_7, _ = son_dakika._oto_yayin_degerlendir(con3, AYARLAR, [h7, h6], {31: 2, 32: 1})
            self.assertEqual(len(planli3), 1)
            self.assertEqual(planli3[0][0], 31)
            self.assertTrue(18 <= planli3[0][1] <= 46)
            self.assertNotIn(32, isaret_7)

        con4 = _db()
        otomatik_onay.bos_tur_sayacini_artir(con4)
        otomatik_onay.bos_tur_sayacini_artir(con4)
        h6_only = _haber_ekle(con4, hid=33, baslik="Kültür festivali programı duyuruldu", puan=6)
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])):
            isaret_6, _ = son_dakika._oto_yayin_degerlendir(con4, AYARLAR, [h6_only], {33: 1})
            self.assertEqual(isaret_6, {})

    def test_genis_expandable_oneri_listesi_ve_kv_alarmi(self):
        uzun_metin = (
            "Ekonomi yönetimi yeni yıl öncesinde kapsamlı vergi ve destek paketini açıkladı. "
            "Düzenlemeye göre ilk aşamada 4,5 milyon mükellefin elektronik sisteme geçmesi hedefleniyor. "
            "İkinci fazda ise kobi kredilerindeki teminat oranları yeniden düzenlenecek. "
            "Son bölümdeki ek maddeler yılın ikinci yarısında yürürlüğe alınacak."
        )
        spot = telegram_bot._spot_temizle(uzun_metin, azami=380)
        self.assertGreater(len(spot), 150)
        self.assertIn("4,5 milyon mükellefin", spot)

        gonderilen = {}

        def _fake_gonder(metin, butonlar=None, html=True):
            gonderilen["metin"] = metin
            gonderilen["butonlar"] = butonlar
            return 777

        adaylar = [
            {
                "id": i,
                "puan": 9 if i == 1 else 8,
                "paylasim": 8,
                "mutabakat": 3,
                "baslik": f"Başlık örneği {i} ekonomi kararı açıklandı",
                "kaynak": "TRT Haber",
                "kategori": "ekonomi",
                "link": f"https://ornek.test/{i}",
                "ozet": uzun_metin,
                "oto_etiket": "⚡ OTO YAYINLANDI" if i == 1 else "",
            }
            for i in range(1, 6)
        ]
        with patch.object(telegram_bot, "mesaj_gonder", side_effect=_fake_gonder):
            mid = telegram_bot.oneri_gonder(adaylar)

        self.assertEqual(mid, 777)
        self.assertIn("<blockquote expandable>", gonderilen["metin"])
        self.assertIn("⚡ OTO YAYINLANDI", gonderilen["metin"])
        self.assertLessEqual(len(gonderilen["metin"]), 4096)

        con = _db()
        _haber_ekle(con, hid=88, baslik="Test planlı haber", puan=8, durum="onay_bekliyor")
        hedef = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        con.execute(
            "UPDATE haberler SET telegram_message_id = 5544, planlanan_yayin = ? WHERE id = 88",
            (hedef,),
        )
        con.commit()
        alarmlar = uygulama_koprusu._spor_alarmlari(con)
        self.assertTrue(any(a["anahtar"] == "plan:5544" for a in alarmlar))

    def test_planli_oto_yayin_k0_iptal_ve_sayac_sifirlama(self):
        con = _db()
        otomatik_onay.bos_tur_sayacini_artir(con)
        otomatik_onay.bos_tur_sayacini_artir(con)
        self.assertEqual(otomatik_onay.bos_tur_sayaci_al(con), 2)

        _haber_ekle(con, hid=101, baslik="İstanbul Boğazı gemi trafiğine kapatıldı", puan=8, durum="onay_bekliyor")
        gecmis_hedef = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        con.execute(
            "UPDATE haberler SET son_dakika = 1, telegram_message_id = 4455, planlanan_yayin = ?, yayin_kanallari = ? WHERE id = 101",
            (gecmis_hedef, otomatik_onay.OTO_YAYIN_KANALLARI),
        )
        otomatik_onay.oto_plan_isaretle(con, 4455)
        self.assertTrue(otomatik_onay.oto_planli_mi(con, 4455))

        # Kendi bekleyen satırı yüzünden kendini mükerrer sanıp durdurmamalı!
        with patch.object(secim, "_instagram_gecmisi", return_value=[]), \
             patch.object(son_dakika, "_oto_yayin_jitter_bekle", return_value=0) as m_jitter, \
             patch.object(onay_isle, "yayinla") as m_yayin_ok, \
             patch.object(telegram_bot, "sonucu_yaz"):
            yayinlanan_adet = son_dakika.planli_yayinlari_isle(con, AYARLAR)
            self.assertEqual(yayinlanan_adet, 1)
            self.assertTrue(m_yayin_ok.called)
            self.assertTrue(m_jitter.called)
        self.assertFalse(otomatik_onay.oto_planli_mi(con, 4455))

        # Ayrı bir yayınlanmış mükerrer haber varsa K0 gerçekten durdurmalı
        con.execute(
            "UPDATE haberler SET durum = 'onay_bekliyor', son_dakika = 1, planlanan_yayin = ? WHERE id = 101",
            (gecmis_hedef,),
        )
        otomatik_onay.oto_plan_isaretle(con, 4455)
        _haber_ekle(con, hid=102, baslik="İstanbul Boğazı gemi trafiğine kapatıldı", puan=9, durum="yayinlandi")
        con.execute("UPDATE haberler SET gonderim_zamani = datetime('now') WHERE id = 102")
        con.commit()

        with patch.object(secim, "_instagram_gecmisi", return_value=[]), \
             patch.object(onay_isle, "yayinla") as m_yayin, \
             patch.object(telegram_bot, "sonucu_yaz") as m_sonuc:
            son_dakika.planli_yayinlari_isle(con, AYARLAR)
            self.assertFalse(m_yayin.called)
            self.assertTrue(m_sonuc.called)
        self.assertFalse(otomatik_onay.oto_planli_mi(con, 4455))

        con.execute("UPDATE haberler SET durum = 'onay_bekliyor', planlanan_yayin = ? WHERE id = 101", (gecmis_hedef,))
        otomatik_onay.oto_plan_isaretle(con, 4455)
        with patch.object(telegram_bot, "sonucu_yaz"), \
             patch.object(onay_isle, "menuyu_geri_koy"), \
             patch("src.db_senkron.hemen_kaydet"):
            onay_isle.plani_iptal_et(con, 4455, "Doğukan")
        self.assertFalse(otomatik_onay.oto_planli_mi(con, 4455))
        self.assertIsNone(con.execute("SELECT planlanan_yayin FROM haberler WHERE id = 101").fetchone()[0])

        otomatik_onay.bos_tur_sayacini_sifirla(con)
        self.assertEqual(otomatik_onay.bos_tur_sayaci_al(con), 0)

    def test_k3_429_rotasyonu_k4_tutuklama_basin_olcek_ve_havuz_yedegi(self):
        from unittest.mock import MagicMock
        from PIL import ImageDraw
        from src import generate_text, gorsel_kalite

        # 1) Görsel ölçeği: BBC 1024x576 ve BloombergHT 960x540 gerçek basın fotoları geçmeli,
        # 864x486 hâlâ elenmeli.
        def _desenli(w: int, h: int) -> Image.Image:
            im = Image.new("RGB", (w, h), (40, 80, 120))
            d = ImageDraw.Draw(im)
            for x in range(0, w, 24):
                d.line([(x, 0), (x, h)], fill=(230, 190, 60), width=4)
            return im

        ok_bbc, _ = gorsel_kalite.gorsel_kalite_denetle(_desenli(1024, 576), dosya_boyutu_kb=180)
        ok_bht, _ = gorsel_kalite.gorsel_kalite_denetle(_desenli(960, 540), dosya_boyutu_kb=180)
        ok_kucuk, _ = gorsel_kalite.gorsel_kalite_denetle(_desenli(864, 486), dosya_boyutu_kb=180)
        self.assertTrue(ok_bbc)
        self.assertTrue(ok_bht)
        self.assertFalse(ok_kucuk)

        # 2) K4: Yargı tutuklama sayıları ("2 şüpheli tutuklandı") engellenmemeli; can kaybı hâlâ ihtiyat aramalı
        h_tutuk = {"ig_baslik": "İzmir'de skandalda 2 şüpheli tutuklandı", "slayt_ozet": "Soruşturmada 2 şüpheli tutuklandı.", "ig_caption": ""}
        ok_t, _ = otomatik_onay.katman4_riskli_kategori(h_tutuk)
        self.assertTrue(ok_t)
        h_olu = {"ig_baslik": "Depremde 47 kişi öldü", "slayt_ozet": "Kentte 47 kişi hayatını kaybetti.", "ig_caption": ""}
        ok_o, _ = otomatik_onay.katman4_riskli_kategori(h_olu)
        self.assertFalse(ok_o)

        # 3) K3 429 rotasyonu: birincil anahtar günlük kota (429) verince yedek anahtara geçmeli
        con = _db()
        govde_uzun = (
            "Türkiye'nin de kurucu üye olarak yer alacağı 100 milyar avroluk savunma bankası "
            "girişimi için resmi hazırlıklar başladı. Katılımcı ülkeler ortak savunma finansmanı "
            "ve sanayi yatırımları konusunda anlaşmaya vardı. Yetkililer sürecin Avrupa ve bölgesel "
            "güvenlik mimarisi açısından kritik önem taşıdığını bildirdi."
        )
        h_k3 = _haber_ekle(con, hid=201, baslik="Savunma bankası kurucu üye adımı", puan=8, gorsel_kaynagi="haber", govde=govde_uzun)
        r_429 = MagicMock()
        r_429.status_code = 429
        r_429.text = "Quota exceeded PerDay"
        r_429.json.return_value = {"error": {"message": "Quota exceeded for GenerateRequestsPerDay"}}
        r_200 = MagicMock()
        r_200.status_code = 200
        r_200.json.return_value = {"candidates": [{"content": {"parts": [{"text": '{"tutarli": true, "gerekce": "ok"}'}]}}]}

        eski_tukenmis = set(generate_text._TUKENMIS)
        generate_text._TUKENMIS.clear()
        yedek_dosya = KOK / "data" / "yedek_anahtar_kullanimi.txt"
        onceki_yedek = yedek_dosya.read_text(encoding="utf-8") if yedek_dosya.exists() else None
        try:
            with patch.dict("os.environ", {"GEMINI_API_KEY": "ana1", "GEMINI_IMAGE_API_KEY": "yedek2"}, clear=False), \
                 patch.object(otomatik_onay.requests, "post", side_effect=[r_429, r_429, r_200]) as m_post:
                ok_k3, _ = otomatik_onay.katman3_llm_capraz(h_k3, AYARLAR)
                self.assertTrue(ok_k3)
                self.assertEqual(m_post.call_count, 3)
                self.assertEqual(m_post.call_args_list[-1].kwargs["headers"]["x-goog-api-key"], "yedek2")
        finally:
            generate_text._TUKENMIS.clear()
            generate_text._TUKENMIS.update(eski_tukenmis)
            if onceki_yedek is None:
                yedek_dosya.unlink(missing_ok=True)
            else:
                yedek_dosya.write_text(onceki_yedek, encoding="utf-8")
            con.close()

        # 4) 12 saatlik havuz yedeği (açık olduğunda) + geçici 429 karalisteye alınmamalı
        ayarlar_havuz = {**AYARLAR, "genel": {**AYARLAR["genel"], "oto_havuz_yedek_aktif": True}}
        con_p = _db()
        kapak = self.tmp_path / "kapak_p.jpg"
        Image.new("RGB", (1080, 1920), (10, 20, 30)).save(kapak)
        slayt_sonuc = [{"id": 1, "yol": kapak, "katman": "haber", "atif": ""}]

        h_yedek = _haber_ekle(con_p, hid=301, baslik="Türkiye savunma bankası kurucu üye oluyor", puan=8, durum="metin_hazir", gorsel_kaynagi="haber")
        h_6 = _haber_ekle(con_p, hid=302, baslik="Yeni müze sergisi kapılarını açtı", puan=6, durum="yeni")
        con_p.execute("UPDATE haberler SET oneri_gonderildi = 1, yayin_tarihi = datetime('now', '-2 hours') WHERE id = 301")
        con_p.commit()

        # Önce geçici 429 ile düşsün -> oto_elendi_idler'e GİRMEMELİ
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(False, ["✗ 3 çapraz denetim: çapraz denetim HTTP 429"])):
            isaret_429, _ = son_dakika._oto_yayin_degerlendir(con_p, ayarlar_havuz, [h_6], {302: 1})
        self.assertEqual(isaret_429, {})
        self.assertNotIn(301, son_dakika._oto_elendi_oku(con_p))

        # Sonraki turda 429 düzelince 12 saatlik havuzdan kurtarılıp 22–41 dk sonraya planlanmalı
        planli_h = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli_h.append((t["id"], dakika)) or (True, "00:35", 9501))):
            isaret_ok, _ = son_dakika._oto_yayin_degerlendir(con_p, ayarlar_havuz, [h_6], {302: 1})
        self.assertEqual(len(planli_h), 1)
        self.assertEqual(planli_h[0][0], 301)
        self.assertTrue(18 <= planli_h[0][1] <= 46)
        self.assertIn(301, isaret_ok)
        con_p.close()

    def test_tek_ozel_isim_yalniz_basina_mukerrer_sayilmaz(self):
        con = _db()
        _haber_ekle(
            con,
            hid=401,
            baslik="İstanbul Boğazı gemi trafiğine kapatıldı",
            puan=8,
            durum="yayinlandi",
        )
        _haber_ekle(
            con,
            hid=402,
            baslik="İran'da nükleer müzakere heyeti toplandı",
            puan=7,
            durum="yayinlandi",
        )
        con.execute("UPDATE haberler SET gonderim_zamani = datetime('now') WHERE id IN (401, 402)")
        con.commit()

        hurmuz = {
            "id": 403,
            "ig_baslik": "İran duyurdu: Hürmüz Boğazı'nda iki petrol tankeri mayına çarptı",
            "baslik_orj": "Hürmüz Boğazı'nda iki petrol tankeri mayına çarparak patladı",
        }
        with patch.object(secim, "_instagram_gecmisi", return_value=[]):
            ok_hurmuz, neden_hurmuz = otomatik_onay.katman0_mukerrer_denetimi(con, hurmuz, AYARLAR)
        self.assertTrue(ok_hurmuz, neden_hurmuz)

        # Aynı olayda 2+ anlamlı kelime çakışması varsa yakalanmalı
        gercek_mukerrer = {
            "id": 404,
            "ig_baslik": "İstanbul Boğazı gemi geçişine yeniden açıldı",
            "baslik_orj": "İstanbul Boğazı gemi geçişine yeniden açıldı",
        }
        with patch.object(secim, "_instagram_gecmisi", return_value=[]):
            ok_muk, _ = otomatik_onay.katman0_mukerrer_denetimi(con, gercek_mukerrer, AYARLAR)
        self.assertFalse(ok_muk)
        con.close()

    def test_kalici_ret_kara_listeye_eklenir_ve_7_puan_ac_kalmaz(self):
        con = _db()
        kapak = self.tmp_path / "kapak_ret.jpg"
        Image.new("RGB", (1080, 1920), (10, 20, 30)).save(kapak)
        slayt_sonuc = [{"id": 1, "yol": kapak, "katman": "haber", "atif": ""}]

        # 4 adet 8/9 puanlı haber kalıcı kapılarda eleniyor olsa bile:
        # 1) "✓ 0 mükerrer denetimi" raporu varken K2/K3 reddi kara listeye yazılmalı,
        # 2) bos_tur=1 iken 7 puanlı aday hazırlık bütçesi yüzünden aç kalmamalı.
        aday_8_9 = [
            _haber_ekle(con, hid=501, baslik="Emeklilik başvurusu son gün uyarısı", puan=9),
            _haber_ekle(con, hid=502, baslik="Akaryakıta çift zam açıklaması", puan=8),
            _haber_ekle(con, hid=503, baslik="Müteahhit firar etti kırmızı bülten", puan=8),
            _haber_ekle(con, hid=504, baslik="Usta aktör vefat etti haberi", puan=9),
        ]
        aday_7 = _haber_ekle(con, hid=505, baslik="İstanbul yüksek kesimlere kar uyarısı", puan=7)
        aday_k0 = _haber_ekle(con, hid=506, baslik="K0 mükerrerden düşen ayrı haber", puan=8)
        otomatik_onay.bos_tur_sayacini_artir(con)
        otomatik_onay.bos_tur_sayacini_artir(con)

        def _fake_kontrol(c, h, a, gorsel_yolu=None):
            hid = h["id"]
            if hid in (501, 502, 503, 504):
                return False, [
                    "✓ 0 mükerrer denetimi: mükerrer değil, taze ve özgün konu",
                    "✗ 2 kaynak güveni: tek kaynak ve başka kaynak doğrulamıyor",
                ]
            if hid == 506:
                return False, ["✗ 0 mükerrer denetimi: son 48 saatte benzer haber yayınlanmış/onayda"]
            return True, ["✓ ok"]

        planli = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", side_effect=_fake_kontrol), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append((t["id"], dakika, mod_etiket)) or (True, "21:42", 9600))):
            isaret, _ = son_dakika._oto_yayin_degerlendir(
                con,
                AYARLAR,
                aday_8_9 + [aday_k0, aday_7],
                {501: 1, 502: 1, 503: 1, 504: 1, 505: 2, 506: 1},
            )

        self.assertEqual(len(planli), 1)
        self.assertEqual(planli[0][0], 505)
        self.assertTrue(18 <= planli[0][1] <= 46)
        self.assertEqual(planli[0][2], "3 tur kuralı · 7 puan · AB:Hareket")
        self.assertIn(505, isaret)
        elendi = son_dakika._oto_elendi_oku(con)
        for hid in (501, 502, 503, 504):
            self.assertIn(hid, elendi)
        self.assertNotIn(506, elendi)
        con.close()


if __name__ == "__main__":
    unittest.main()
