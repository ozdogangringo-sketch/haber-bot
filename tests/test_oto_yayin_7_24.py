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

    def tearDown(self):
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
        self.assertTrue(satirlar[0].startswith("Ehliyetine 60 gün el kondu."))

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

    def test_oto_yayin_7_24_kurallari_ve_3_tur_tabani(self):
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
        self.assertEqual(planli2, [(22, 30)])
        self.assertEqual(len(isaret2), 1)

        con3 = _db()
        h7 = _haber_ekle(con3, hid=31, baslik="Motorin litresine gece yarısı indirim geliyor", puan=7, paylasim=8, kategori="ekonomi")
        h6 = _haber_ekle(con3, hid=32, baslik="Yerel müze sergisi ziyarete açıldı", puan=6, paylasim=8, kategori="kultur")

        otomatik_onay.bos_tur_sayacini_artir(con3)
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])):
            isaret_bos, _ = son_dakika._oto_yayin_degerlendir(con3, AYARLAR, [h7, h6], {31: 2, 32: 1})
            self.assertEqual(isaret_bos, {})

        otomatik_onay.bos_tur_sayacini_artir(con3)
        planli3 = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli3.append((t["id"], dakika)) or (True, "18:10", 9300))):
            isaret_7, _ = son_dakika._oto_yayin_degerlendir(con3, AYARLAR, [h7, h6], {31: 2, 32: 1})
            self.assertEqual(planli3, [(31, 30)])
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

        _haber_ekle(con, hid=102, baslik="İstanbul Boğazı gemi trafiğine kapatıldı", puan=9, durum="yayinlandi")
        con.execute("UPDATE haberler SET gonderim_zamani = datetime('now') WHERE id = 102")
        con.commit()

        with patch.object(onay_isle, "yayinla") as m_yayin, \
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


if __name__ == "__main__":
    unittest.main()
