"""
tests/test_erisim_optimizasyonu.py — 15 Ara 2026 erişim & keşfet optimizasyonu testleri:
  1. Günlük oto kota (4 rutin + 1 acil 9+ payı = 5 tavan), spor/ekonomi izolasyonu
  2. Gece sükûneti (TR 00:00–08:30): rutin 7-8 durur, 9+ acil çıkar
  3. Asgari yayın aralığı (3.5 saat): rutin 7-8 bekler, 9+ aralıktan muaf; 9+ sonrası aynı turda 8 yığılmaz
  4. Rastgele plan gecikmesi (22–41 dk): robotik sabit dakika imzası kırılır
  5. Konudan/kategoriden bağımsız evrensel kalite kapısı (hiçbir kategori yasaklanmaz)
  6. 12 saatlik bayat havuz kurtarma varsayılan kapalı (oto_havuz_yedek_aktif: false)
  7. Sıkı video süresi (10-13 sn hedefi): speed=1.26, kısa CTA, 11 kelime özet, sıkı ses boşlukları
  8. IG oto-yayın kanalı REELS olarak korunur (FEED'e çevrilmez)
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

from scripts import son_dakika  # noqa: E402
from src import db, generate_text, instagram, otomatik_onay, secim, ses, slaytlar  # noqa: E402

AYARLAR = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))
TR_TZ = timezone(timedelta(hours=3))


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
    paylasim: int = 7,
    kategori: str = "turkiye",
    kaynak: str = "TRT Haber",
    agirlik: int = 10,
    durum: str = "yeni",
    son_dakika_flag: int = 0,
    tur: str | None = None,
    detay_sablonu: str = "standart",
    gonderim_utc: datetime | None = None,
    plan_utc: datetime | None = None,
) -> dict:
    simdi_str = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc).isoformat()
    makale = (
        f"{baslik}. Yetkililer tarafından açıklanan yeni karar yürürlüğe girdi. "
        "Milyonlarca kişiyi doğrudan etkileyen düzenlemenin ayrıntıları paylaşıldı."
    )
    con.execute(
        """
        INSERT INTO haberler (
            id, kaynak, kategori, agirlik, baslik_orj, link, ozet_orj,
            yayin_tarihi, cekilme_zamani, ig_baslik, slayt_ozet, detay_metni,
            ig_caption, onem_puani, paylasim_puani, durum, gorsel_kaynagi,
            makale_metni, son_dakika, tur, detay_sablonu, gonderim_zamani,
            planlanan_yayin
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            hid, kaynak, kategori, agirlik, baslik, f"https://ornek.test/{hid}", makale[:120],
            simdi_str, simdi_str, baslik, "Kısa somut ikinci bilgi burada.",
            makale, makale, puan, paylasim, durum, "haber",
            makale, son_dakika_flag, tur, detay_sablonu,
            gonderim_utc.isoformat() if gonderim_utc else None,
            plan_utc.isoformat() if plan_utc else None,
        ),
    )
    con.commit()
    return dict(con.execute("SELECT * FROM haberler WHERE id = ?", (hid,)).fetchone())


class TestErisimOptimizasyonu(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.kapak = self.tmp_path / "kapak.jpg"
        Image.new("RGB", (1080, 1920), (12, 24, 36)).save(self.kapak)
        self.slayt_sonuc = [{"id": 1, "yol": self.kapak, "katman": "haber", "atif": ""}]
        self._ig_patcher = patch.object(instagram, "son_yayinlanan_basliklar", return_value=[])
        self._ig_patcher.start()

    def tearDown(self):
        self._ig_patcher.stop()
        self._tmp.cleanup()

    def test_gunluk_oto_kota_ve_acil_ek_pay(self):
        """6 rutin oto-yayın sonrası 8 puan durur; 9+ için +2 acil pay (7.-8. post) çalışır; 9. postta 9+ da durur."""
        con = _db()
        simdi_tr = datetime(2026, 12, 15, 20, 0, tzinfo=TR_TZ)
        saatler = [
            datetime(2026, 12, 15, 9, 0, tzinfo=TR_TZ),
            datetime(2026, 12, 15, 11, 0, tzinfo=TR_TZ),
            datetime(2026, 12, 15, 13, 0, tzinfo=TR_TZ),
            datetime(2026, 12, 15, 14, 45, tzinfo=TR_TZ),
            datetime(2026, 12, 15, 16, 30, tzinfo=TR_TZ),
            datetime(2026, 12, 15, 18, 0, tzinfo=TR_TZ),
        ]
        for idx, t_tr in enumerate(saatler, start=1):
            _haber_ekle(
                con, hid=idx, baslik=f"Bugünün yayınlanmış haberi {idx}", puan=8,
                durum="yayinlandi", son_dakika_flag=1, gonderim_utc=t_tr.astimezone(timezone.utc),
            )
        h8 = _haber_ekle(con, hid=101, baslik="Yedinci rutin 8 puanlık ekonomi haberi", puan=8, paylasim=9, kategori="ekonomi")
        h9 = _haber_ekle(con, hid=102, baslik="TBMM kritik paketi olağanüstü oturumda kabul etti", puan=9, paylasim=9, kategori="turkiye")

        hemen = []
        planli = []

        def _sahte_hemen(c, a, t, s, r):
            c.execute(
                "UPDATE haberler SET durum = 'yayinlandi', son_dakika = 1, gonderim_zamani = ? WHERE id = ?",
                (simdi_tr.astimezone(timezone.utc).isoformat(), t["id"]),
            )
            c.commit()
            hemen.append(t["id"])
            return True, 8001

        with patch.object(son_dakika, "_tr_simdi", return_value=simdi_tr), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_hemen_yayinla", side_effect=_sahte_hemen), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append(t["id"]) or (True, "20:30", 8002))):
            # 6 dolu iken tek başına 8 puan bloklanmalı
            isaret_8, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h8], {101: 3})
            self.assertEqual(isaret_8, {})
            self.assertEqual(planli, [])

            # 6 dolu iken 9+ acil (7. post) geçmeli, 8 hâlâ geçmemeli
            isaret_9, yayin_9 = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9, h8], {102: 3, 101: 3})
            self.assertTrue(yayin_9)
            self.assertEqual(hemen, [102])
            self.assertIn(102, isaret_9)
            self.assertNotIn(101, isaret_9)

            # 7/8 dolu: ikinci 9+ acil (8. post) de geçmeli
            h9_ek = _haber_ekle(con, hid=103, baslik="Merkez Bankası acil toplantı kararı aldı", puan=9, paylasim=9)
            isaret_8p, yayin_8p = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9_ek], {103: 4})
            self.assertTrue(yayin_8p)
            self.assertIn(103, isaret_8p)

            # Artık 8/8 tavan dolu: üçüncü 9+ bile oto çıkmamalı
            h9_son = _haber_ekle(con, hid=104, baslik="Büyük deprem uyarısı verildi", puan=9, paylasim=9)
            isaret_9p, yayin_9p = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9_son], {104: 4})
            self.assertFalse(yayin_9p)
            self.assertEqual(isaret_9p, {})

    def test_spor_ve_ekonomi_bultenleri_kotayi_ve_araligi_etkilemez(self):
        """Spor otomasyonu ve piyasa bülteni günlük haber kotasını ve 3.5 saat aralığını yememeli."""
        con = _db()
        simdi_tr = datetime(2026, 12, 15, 14, 0, tzinfo=TR_TZ)
        az_once_utc = (simdi_tr - timedelta(minutes=20)).astimezone(timezone.utc)
        for idx, (tur, sablon) in enumerate([
            ("ekonomi", "standart"),
            ("spor_otomatik", "spor_kadro"),
            ("spor_otomatik", "spor_mac_sonu"),
            ("ekonomi", "standart"),
        ], start=1):
            _haber_ekle(
                con, hid=idx, baslik=f"İzole bülten {idx}", puan=8,
                durum="yayinlandi", son_dakika_flag=1, tur=tur, detay_sablonu=sablon,
                gonderim_utc=az_once_utc,
            )
        self.assertEqual(son_dakika._bugunku_oto_kullanim(con, simdi_tr=simdi_tr), 0)
        self.assertGreater(son_dakika._son_yayindan_gecen_saat(con, simdi_utc=simdi_tr.astimezone(timezone.utc)), 100.0)

    def test_gece_sukuneti_rutini_durdurur_9_acili_gecirir(self):
        """TR 01:30–08:30 arasında rutin 8 puan durur, 9+ acil çıkar; 23:30 ve 08:30 sonrası rutin açılır."""
        con = _db()
        gece_gec_tr = datetime(2026, 12, 15, 23, 30, tzinfo=TR_TZ)
        gece_tr = datetime(2026, 12, 15, 2, 15, tzinfo=TR_TZ)
        sabah_sinir_tr = datetime(2026, 12, 15, 8, 29, tzinfo=TR_TZ)
        gunduz_tr = datetime(2026, 12, 15, 8, 30, tzinfo=TR_TZ)

        self.assertFalse(son_dakika._oto_gece_sukunet_mi(AYARLAR, simdi_tr=gece_gec_tr))
        self.assertTrue(son_dakika._oto_gece_sukunet_mi(AYARLAR, simdi_tr=gece_tr))
        self.assertTrue(son_dakika._oto_gece_sukunet_mi(AYARLAR, simdi_tr=sabah_sinir_tr))
        self.assertFalse(son_dakika._oto_gece_sukunet_mi(AYARLAR, simdi_tr=gunduz_tr))

        h8 = _haber_ekle(con, hid=201, baslik="Yeni nesil pil teknolojisinde çığır açan keşif", puan=8, paylasim=9, kategori="bilim")
        h9 = _haber_ekle(con, hid=202, baslik="Büyük deprem sonrası acil durum ilan edildi", puan=9, paylasim=9, kategori="dunya")

        planli = []
        hemen = []
        with patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_hemen_yayinla", side_effect=lambda c, a, t, s, r: (hemen.append(t["id"]) or (True, 8101))), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append((t["id"], dakika)) or (True, "09:05", 8102))):
            # Gece 02:15 -> 8 puan çıkamaz
            with patch.object(son_dakika, "_tr_simdi", return_value=gece_tr):
                isaret_gece_8, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h8], {201: 3})
                self.assertEqual(isaret_gece_8, {})
                # Gece 02:15 -> 9+ acil çıkar
                isaret_gece_9, yayin_gece_9 = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9], {202: 3})
                self.assertTrue(yayin_gece_9)
                self.assertEqual(hemen, [202])
                self.assertIn(202, isaret_gece_9)

            # Gündüz 08:30 -> aynı 8 puan çıkar
            with patch.object(son_dakika, "_tr_simdi", return_value=gunduz_tr):
                isaret_gunduz, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h8], {201: 3})
                self.assertIn(201, isaret_gunduz)
                self.assertEqual(len(planli), 1)
                self.assertTrue(18 <= planli[0][1] <= 46)

    def test_asgari_3_5_saat_aralik_ve_ayni_turda_yigilma_engeli(self):
        """Son yayından 1 saat geçtiyse rutin 8 bekler; 2 saat geçince çıkar; 9+ aralığı aşar ama yanına 8 yığmaz."""
        con = _db()
        simdi_tr = datetime(2026, 12, 15, 14, 0, tzinfo=TR_TZ)
        bir_saat_once = (simdi_tr - timedelta(hours=1)).astimezone(timezone.utc)
        _haber_ekle(
            con, hid=300, baslik="Önceki yayınlanmış tekil haber", puan=8,
            durum="yayinlandi", son_dakika_flag=1, gonderim_utc=bir_saat_once,
        )
        h8 = _haber_ekle(con, hid=301, baslik="Apple yeni yapay zeka çipini tanıttı", puan=8, paylasim=8, kategori="teknoloji")
        h9 = _haber_ekle(con, hid=302, baslik="Merkez Bankası faiz kararını açıkladı", puan=9, paylasim=9, kategori="ekonomi")

        hemen = []
        planli = []
        with patch.object(son_dakika, "_tr_simdi", return_value=simdi_tr), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_hemen_yayinla", side_effect=lambda c, a, t, s, r: (hemen.append(t["id"]) or (True, 8201))), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append((t["id"], dakika)) or (True, "14:35", 8202))):
            # 1 saat < 1.75 saat: rutin 8 bloklu
            isaret_erken, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h8], {301: 3})
            self.assertEqual(isaret_erken, {})
            # 9+ aralığı aşar ama aynı turda yanına 8 yığmaz
            isaret_acil, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h9, h8], {302: 3, 301: 3})
            self.assertEqual(hemen, [302])
            self.assertEqual(planli, [])
            self.assertNotIn(301, isaret_acil)

        # 2 saat geçtiğinde (2.0 > 1.75) rutin 8 artık geçmeli
        iki_saat_sonra = simdi_tr + timedelta(hours=1)  # 300'den 2 saat sonra
        with patch.object(son_dakika, "_tr_simdi", return_value=iki_saat_sonra), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append((t["id"], dakika)) or (True, "16:31", 8203))):
            isaret_gec, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h8], {301: 3})
            self.assertIn(301, isaret_gec)
            self.assertEqual(len(planli), 1)

    def test_konu_bagimsiz_evrensel_kalite_kapisi_ve_kara_liste_yok(self):
        """Hiçbir kategori yasaklanmaz; bilim/teknoloji/spor/dünya güçlü çekimle geçer, zayıf tek kaynak kara listeye girmeden bekler."""
        con = _db()
        simdi_tr = datetime(2026, 12, 15, 14, 0, tzinfo=TR_TZ)

        # Tüm kategorilerden 8p güçlü haberler geçmeli
        for kat in ("bilim", "teknoloji", "spor", "dunya", "ekonomi", "turkiye", "yasam", "kultur"):
            ok_mut, _ = son_dakika._oto_kalite_yeterli_mi(
                {"kategori": kat, "paylasim_puani": 4, "agirlik": 7}, puan=8, mutabakat_sayisi=2, bos_tur=0, ayarlar=AYARLAR
            )
            self.assertTrue(ok_mut, f"{kat} çoklu kaynakla geçmeli")
            ok_pay, _ = son_dakika._oto_kalite_yeterli_mi(
                {"kategori": kat, "paylasim_puani": 6, "agirlik": 7}, puan=8, mutabakat_sayisi=1, bos_tur=0, ayarlar=AYARLAR
            )
            self.assertTrue(ok_pay, f"{kat} paylasim>=6 ile geçmeli")

        # Zayıf tek kaynak kuru bülten (mutabakat=1, paylasim=4, agirlik=10) oto çıkamaz ama kara listeye de GİRMEZ
        h_zayif = _haber_ekle(
            con, hid=401, baslik="Bakanlıktan rutin haftalık bilgilendirme toplantısı",
            puan=8, paylasim=4, agirlik=10, kategori="turkiye",
        )
        with patch.object(son_dakika, "_tr_simdi", return_value=simdi_tr), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])):
            isaret_zayif, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h_zayif], {401: 1})
            self.assertEqual(isaret_zayif, {})
            self.assertNotIn(401, son_dakika._oto_elendi_oku(con))

        # İkinci kaynak gelip mutabakat=2 olunca aynı haber oto çıkabilmeli
        planli = []
        with patch.object(son_dakika, "_tr_simdi", return_value=simdi_tr), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])), \
             patch.object(son_dakika, "_oto_zamanli_planla", side_effect=lambda c, a, t, s, r, dakika=30, mod_etiket="": (planli.append(t["id"]) or (True, "14:28", 8301))):
            isaret_teyit, _ = son_dakika._oto_yayin_degerlendir(con, AYARLAR, [h_zayif], {401: 2})
            self.assertIn(401, isaret_teyit)
            self.assertEqual(planli, [401])

        # 7 puan: bos_tur=2 olsa bile tek kaynak düşük paylaşım (5) geçmemeli; paylasim>=6 veya reyting sinyali geçmeli
        ok_7_zayif, _ = son_dakika._oto_kalite_yeterli_mi(
            {"kategori": "ekonomi", "paylasim_puani": 5, "agirlik": 10, "ig_baslik": "Kurum aylık faaliyet raporunu yayımladı"},
            puan=7, mutabakat_sayisi=1, bos_tur=3, ayarlar=AYARLAR,
        )
        self.assertFalse(ok_7_zayif)
        ok_7_guclu, _ = son_dakika._oto_kalite_yeterli_mi(
            {"kategori": "bilim", "paylasim_puani": 7, "agirlik": 8, "ig_baslik": "Nuh'un Gemisi kalıntılarında yeni tarih testi"},
            puan=7, mutabakat_sayisi=1, bos_tur=2, ayarlar=AYARLAR,
        )
        self.assertTrue(ok_7_guclu)

        # Düşük paylasim (3) ama sıcak reyting/yargı/operasyon haberi (AYM/DHKP-C/Sarıgül tipi) GEÇMELİ!
        ok_8_reyting, _ = son_dakika._oto_kalite_yeterli_mi(
            {"kategori": "turkiye", "paylasim_puani": 3, "agirlik": 7, "ig_baslik": "Mustafa Sarıgül'ün koruması kara para soruşturmasında gözaltına alındı"},
            puan=8, mutabakat_sayisi=1, bos_tur=0, ayarlar=AYARLAR,
        )
        self.assertTrue(ok_8_reyting)

        # Kuru bülten / soyut yabancı dolgu (pay=8 verilmiş olsa bile) tek kaynakla oto-yayına GEÇMEMELİ!
        ok_8_kuru, _ = son_dakika._oto_kalite_yeterli_mi(
            {"kategori": "kultur", "paylasim_puani": 8, "agirlik": 7, "ig_baslik": "TasteAtlas dünyanın en iyi 100 yemeğini açıkladı"},
            puan=8, mutabakat_sayisi=1, bos_tur=0, ayarlar=AYARLAR,
        )
        self.assertFalse(ok_8_kuru)

        ok_7_yargi, _ = son_dakika._oto_kalite_yeterli_mi(
            {"kategori": "turkiye", "paylasim_puani": 3, "agirlik": 8, "ig_baslik": "AYM'de devir teslim: Yeni başkan görevi devraldı"},
            puan=7, mutabakat_sayisi=1, bos_tur=2, ayarlar=AYARLAR,
        )
        self.assertTrue(ok_7_yargi)

        # gizli_oncelik: sıcak yargı/derbi/operasyon haberi, yüksek pay=8'li kuru duyuruyu geçmeli
        taze_iso = datetime.now(timezone.utc).isoformat()
        sicak_yargi = {
            "onem_puani": 8,
            "paylasim_puani": 4,
            "kategori": "turkiye",
            "ig_baslik": "Mustafa Sarıgül'ün koruması kara para soruşturmasında gözaltına alındı",
            "yayin_tarihi": taze_iso,
        }
        kuru_duyuru = {
            "onem_puani": 8,
            "paylasim_puani": 8,
            "kategori": "ekonomi",
            "ig_baslik": "SGK 27 ilde 229 gayrimenkulü satışa çıkardı: Fiyatlar belli oldu",
            "yayin_tarihi": taze_iso,
        }
        self.assertGreater(
            secim.gizli_oncelik(sicak_yargi, AYARLAR, mutabakat=1),
            secim.gizli_oncelik(kuru_duyuru, AYARLAR, mutabakat=1),
        )

        # gizli_oncelik: güçlü bilim haberi zayıf tek kaynak türkiye haberini geçmeli
        bilim_guclu = {
            "onem_puani": 8,
            "paylasim_puani": 8,
            "kategori": "bilim",
            "ig_baslik": "NASA Mars yüzeyinde 3 yeni su rezervi keşfetti",
            "yayin_tarihi": taze_iso,
        }
        turkiye_kuru = {
            "onem_puani": 8,
            "paylasim_puani": 4,
            "kategori": "turkiye",
            "ig_baslik": "Komisyon haftalık olağan toplantısını yaptı",
            "yayin_tarihi": taze_iso,
        }
        self.assertGreater(
            secim.gizli_oncelik(bilim_guclu, AYARLAR, mutabakat=3),
            secim.gizli_oncelik(turkiye_kuru, AYARLAR, mutabakat=1),
        )

    def test_bayat_havuz_varsayilan_kapali_ve_jitter_araligi(self):
        """Havuz kurtarma 4 saatle sınırlıdır (bayat 6+ saatlik haber alınmaz); plan gecikmesi 18–46 dk arasındadır."""
        con = _db()
        simdi_tr = datetime(2026, 12, 15, 14, 0, tzinfo=TR_TZ)
        _haber_ekle(con, hid=501, baslik="6 saat önce önerilmiş bayat havuz haberi", puan=8, paylasim=8, durum="metin_hazir")
        _haber_ekle(con, hid=503, baslik="2 saat önce önerilmiş taze havuz haberi", puan=8, paylasim=8, durum="metin_hazir")
        h_6 = _haber_ekle(con, hid=502, baslik="6 puanlık sıradan kültür etkinliği", puan=6, paylasim=5, durum="yeni")
        con.execute("UPDATE haberler SET oneri_gonderildi = 1, yayin_tarihi = datetime('now', '-6 hours') WHERE id = 501")
        con.execute("UPDATE haberler SET oneri_gonderildi = 1, yayin_tarihi = datetime('now', '-2 hours') WHERE id = 503")
        con.commit()

        # Bayat 6 saatlik haber gelmemeli, taze 2 saatlik haber gelmeli
        yedekler = son_dakika._havuzdan_oto_yedekler(con, haric_idler=set(), min_puan=8, saat_penceresi=4)
        self.assertEqual([r["id"] for r in yedekler], [503])

        # Kapalı moda çekilirse hiçbiri gelmemeli
        ayarlar_kapali = {**AYARLAR, "genel": {**AYARLAR["genel"], "oto_havuz_yedek_aktif": False}}
        with patch.object(son_dakika, "_tr_simdi", return_value=simdi_tr), \
             patch.object(slaytlar, "son_dakika_uret", return_value=self.slayt_sonuc), \
             patch.object(otomatik_onay, "otomatik_yayinlanabilir", return_value=(True, ["✓ ok"])):
            isaret, _ = son_dakika._oto_yayin_degerlendir(con, ayarlar_kapali, [h_6], {502: 1})
            self.assertEqual(isaret, {})

        ornekler = {son_dakika._oto_plan_dakikasi_sec(AYARLAR) for _ in range(50)}
        self.assertTrue(all(18 <= d <= 46 for d in ornekler))
        self.assertGreater(len(ornekler), 1, "Plan gecikmesi sabit değil rastgele olmalı")

        with patch.object(son_dakika.time, "sleep") as m_sleep, \
             patch.object(son_dakika.random, "randint", return_value=125):
            sn = son_dakika._oto_yayin_jitter_bekle(AYARLAR)
        self.assertEqual(sn, 125)
        m_sleep.assert_called_once_with(125)

    def test_video_suresi_sikilastirma_ve_reels_koruma_sozlesmesi(self):
        """Sıkı tempo (10-13 sn) ayarları, kısa CTA, 11 kelime özet ve IG REELS kanalı korunur."""
        self.assertEqual(AYARLAR["genel"]["oto_gunluk_azami"], 6)
        self.assertEqual(AYARLAR["genel"]["oto_acil_ek_pay"], 2)
        self.assertEqual(AYARLAR["genel"]["oto_min_aralik_saat"], 1.75)
        self.assertEqual(AYARLAR["genel"]["oto_gece_baslangic_saat"], 1.5)
        self.assertTrue(AYARLAR["genel"]["oto_havuz_yedek_aktif"])
        self.assertEqual(AYARLAR["genel"]["oto_havuz_yedek_saat"], 4)
        self.assertEqual(AYARLAR["seslendirme"]["ayarlar"]["speed"], 1.26)
        self.assertEqual(AYARLAR["seslendirme"]["kapanis_cagrisi"], "")
        self.assertEqual(ses.ANLATIM_ONCESI_SN, 0.15)
        self.assertEqual(ses.ANLATIM_SONRASI_SN, 0.3)
        self.assertEqual(ses.CAGRI_ARASI_SN, 0.2)
        self.assertIn("en fazla 11 kelime", generate_text.PROMPT)
        self.assertIn("reels", otomatik_onay.OTO_YAYIN_KANALLARI)

    def test_k0_genel_fiil_kicker_yurtdisi_ve_caption_cesitliligi(self):
        """K0 yalancı mükerrer engeli, yurt dışı kicker istisnası, #keşfet kaldırma ve caption çeşitliliği."""
        from src import caption, hook_motoru

        # 1) K0: 'istifa, etti' iki tamamen farklı haberi aynı saymamalı; gerçek mükerreri yakalamalı
        con = _db()
        _haber_ekle(
            con, hid=601, baslik="Fred Vasseur Ferrari takım patronluğundan istifa etti",
            puan=8, durum="yayinlandi", son_dakika_flag=1,
            gonderim_utc=datetime.now(timezone.utc) - timedelta(hours=3),
        )
        h_kres = {
            "id": 602,
            "ig_baslik": "İş yerinde kreş yok diye istifa etti! Yargıtay tazminat tartışması",
            "baslik_orj": "İş yerinde kreş yok diye istifa etti! Yargıtay tazminat tartışması",
        }
        h_ferrari = {
            "id": 603,
            "ig_baslik": "Ferrari'de şok: Fred Vasseur görevinden ayrıldı",
            "baslik_orj": "Ferrari'de şok: Fred Vasseur görevinden ayrıldı",
        }
        with patch.object(secim, "_instagram_gecmisi", return_value=[]):
            ok_kres, neden_kres = otomatik_onay.katman0_mukerrer_denetimi(con, h_kres, AYARLAR)
            ok_ferrari, _ = otomatik_onay.katman0_mukerrer_denetimi(con, h_ferrari, AYARLAR)
        self.assertTrue(ok_kres, neden_kres)
        self.assertFalse(ok_ferrari)

        # 2) hook_motoru: 'yurt dışında' -> 'ÖĞRENCİLERİN DİKKATİNE' OLMAMALI; gerçek yurt -> OLMALI
        k_kanser = hook_motoru.hook_olustur({
            "kategori": "bilim",
            "kanca": "ANKARA'DA İLK UYGULAMA",
            "ig_baslik": "Türkiye'de CAR-T hücre tedavisiyle 15 kan kanseri hastası sağlığına kavuştu",
            "slayt_ozet": "Yurt dışında 850 bin avroyu bulan tedavi kamu merkezinde uygulandı.",
            "onem_puani": 8,
        })
        self.assertIsNotNone(k_kanser)
        self.assertNotIn("ÖĞRENCİ", (k_kanser.get("kicker") or "").upper())

        k_kyk = hook_motoru.hook_olustur({
            "kategori": "turkiye",
            "kanca": "E-DEVLET ÜZERİNDEN ALINACAK",
            "ig_baslik": "KYK yurt başvuruları başladı",
            "slayt_ozet": "Üniversite öğrencileri için yurt kayıtları 15 Eylül'e kadar sürecek.",
            "onem_puani": 8,
        })
        self.assertIsNotNone(k_kyk)
        self.assertIn("ÖĞRENCİ", (k_kyk.get("kicker") or "").upper())

        # 3) Hashtag: Instagram & Reels sabit #keşfet almaz, 5 konuya özel etiket seçer; YouTube Shorts kalır
        haber_t = {"ig_hashtag": "sağlık, kanser, tedavi, tıp, bilim, ankara"}
        rl_tags = caption.etiketleri_sec([haber_t], kanal="reels", ayarlar=AYARLAR)
        ig_tags = caption.etiketleri_sec([haber_t], kanal="instagram", ayarlar=AYARLAR)
        yt_tags = caption.etiketleri_sec([haber_t], kanal="youtube", ayarlar=AYARLAR)
        self.assertEqual(len(rl_tags), 5)
        self.assertNotIn("keşfet", rl_tags)
        self.assertNotIn("keşfet", ig_tags)
        self.assertEqual(yt_tags[-1], "Shorts")

        # 4) Caption çeşitliliği + çift sarma idempotence tüm 4 varyantta çalışmalı
        ciktilar = []
        for hid in (12, 13, 14, 15):
            h_var = {
                "id": hid,
                "kaynak": "TRT Haber",
                "ig_baslik": "Test manşeti burada yer alıyor",
                "ig_caption": "Bu haberin ayrıntılı gövde metni yeterince uzun ve açık şekilde burada yazılmıştır.",
                "etkilesim_sorusu": "Bu konuda siz ne düşünüyorsunuz",
                "ig_hashtag": "ekonomi, vergi, banka, faiz, meclis",
                "onem_puani": 8,
            }
            ilk = caption.son_dakika_caption(h_var, [], AYARLAR)
            ikinci = caption.son_dakika_caption(dict(h_var, ig_caption=ilk), [], AYARLAR)
            self.assertEqual(ilk.count("Test manşeti burada yer alıyor"), 1)
            self.assertEqual(ikinci.count("Test manşeti burada yer alıyor"), 1)
            self.assertNotIn("#keşfet", ilk)
            ciktilar.append(ilk.splitlines()[0])
        self.assertGreater(len(set(ciktilar)), 1, "Açılış şablonu tüm gönderilerde birebir aynı olmamalı")

    def test_faz2_ab_carousel_hareket_ve_zoompan_uretici(self):
        """23 Ara 2026 kararı: Carousel kapalı, tüm tek slaytlı Reels %3.5 zoompan alır; eski A/B bayrakları çalışmaya devam eder."""
        import subprocess
        import imageio_ffmpeg
        import numpy as np
        from src import video

        # 1) Canlı ayar: Carousel KAPALI, tüm tek slayt Reels HAREKET
        self.assertFalse(AYARLAR["genel"]["oto_ig_carousel_ab_aktif"])
        self.assertTrue(AYARLAR["genel"]["oto_reels_hareket_tum"])
        k_live, ts_live, et_live = son_dakika._oto_ig_ab_karari(400, AYARLAR, acil=False)
        self.assertTrue(k_live.startswith("reels,"))
        self.assertIsNone(ts_live)
        self.assertEqual(et_live, "Hareket")

        # Eski A/B ayrımı (bayraklar açıldığında) hâlâ çalışmalı
        ayar_ab = {
            **AYARLAR,
            "genel": {
                **AYARLAR["genel"],
                "oto_ig_carousel_ab_aktif": True,
                "oto_reels_hareket_tum": False,
            },
        }
        k_car, ts_car, et_car = son_dakika._oto_ig_ab_karari(400, ayar_ab, acil=False)
        self.assertTrue(k_car.startswith("ig,"))
        self.assertNotIn("reels", k_car.split(","))
        self.assertFalse(ts_car)
        self.assertEqual(et_car, "AB:Carousel")

        k_har, ts_har, et_har = son_dakika._oto_ig_ab_karari(401, ayar_ab, acil=False)
        self.assertTrue(k_har.startswith("reels,"))
        self.assertIsNone(ts_har)
        self.assertEqual(et_har, "AB:Hareket")

        k_sab, ts_sab, et_sab = son_dakika._oto_ig_ab_karari(402, ayar_ab, acil=False)
        self.assertTrue(k_sab.startswith("reels,"))
        self.assertIsNone(ts_sab)
        self.assertEqual(et_sab, "AB:Sabit")

        # 9+ acil haber id % 4 == 0 olsa bile Reels'te kalmalı
        k_acil, ts_acil, _ = son_dakika._oto_ig_ab_karari(400, ayar_ab, acil=True)
        self.assertTrue(k_acil.startswith("reels,"))
        self.assertIsNone(ts_acil)

        # 2) Gerçek FFmpeg zoompan uçtan uca hareket + renk + süre doğrulaması
        src_img = self.tmp_path / "ab_kare.jpg"
        im = Image.new("RGB", (1080, 1920), (15, 30, 50))
        for y in range(200, 1600, 40):
            for x in range(100, 980, 40):
                im.putpixel((x, y), (240, 190, 60))
        # Görselde net kenar/bloklar olsun ki hareket ölçümü anlamlı çıksın
        from PIL import ImageDraw
        d = ImageDraw.Draw(im)
        d.rectangle([120, 420, 960, 880], fill=(180, 70, 50), outline=(255, 255, 255), width=8)
        d.rectangle([120, 980, 960, 1280], fill=(245, 245, 245))
        im.save(src_img, quality=95)

        out_mp4 = self.tmp_path / "ab_hareket.mp4"
        res_yol = video.slaytlardan_reels_uret(
            [src_img], cikti_yolu=out_mp4, fps=30, slayt_sureleri=[3.0], hafif_hareket_orani=0.035
        )
        self.assertTrue(Path(res_yol).exists())
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        probe = subprocess.run([ff, "-i", str(res_yol)], capture_output=True, text=True).stderr
        self.assertIn("yuv420p", probe)
        self.assertIn("1080x1920", probe)
        self.assertIn("Duration: 00:00:03.00", probe)

        p0 = self.tmp_path / "f0.png"
        p1 = self.tmp_path / "f1.png"
        subprocess.run([ff, "-y", "-ss", "0.2", "-i", str(res_yol), "-frames:v", "1", str(p0)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run([ff, "-y", "-ss", "2.6", "-i", str(res_yol), "-frames:v", "1", str(p1)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        delta = float(np.abs(
            np.array(Image.open(p0).convert("RGB").resize((180, 320)), dtype=np.float32)
            - np.array(Image.open(p1).convert("RGB").resize((180, 320)), dtype=np.float32)
        ).mean())
        self.assertGreater(delta, 1.5, f"Hareket yetersiz (donmuş kare şüphesi): {delta:.3f}")

        # 3) ses.anlatimli_video_uret canlı ayarda tek slaytlı tüm ID'lere zoompan açmalı; çok slaytta kapalı
        yakalanan = []
        def _fake_reels(gorseller, **kw):
            yakalanan.append(kw.get("hafif_hareket_orani", 0.0))
            p = self.tmp_path / f"fake_{len(yakalanan)}.mp4"
            p.write_bytes(b"mp4")
            return p

        with patch("src.video.slaytlardan_reels_uret", side_effect=_fake_reels), \
             patch.object(ses, "metin_seslendir", return_value=None), \
             patch.object(ses, "sesli_video_hazirla", side_effect=lambda v, *a, **kw: v):
            ses.anlatimli_video_uret([src_img], [{"id": 401, "ig_baslik": "Test", "slayt_ozet": "Özet"}], ayarlar=AYARLAR, muzik=False)
            ses.anlatimli_video_uret([src_img], [{"id": 402, "ig_baslik": "Test", "slayt_ozet": "Özet"}], ayarlar=AYARLAR, muzik=False)
            ses.anlatimli_video_uret([src_img, src_img], [{"id": 401, "ig_baslik": "Test", "slayt_ozet": "Özet"}], ayarlar=AYARLAR, muzik=False)
        self.assertEqual(yakalanan, [0.035, 0.035, 0.0])

        # Eski A/B ayrımı (oto_reels_hareket_tum: False) sadece tek ID'ye açmalı
        yakalanan_ab = []
        def _fake_reels_ab(gorseller, **kw):
            yakalanan_ab.append(kw.get("hafif_hareket_orani", 0.0))
            p = self.tmp_path / f"fake_ab_{len(yakalanan_ab)}.mp4"
            p.write_bytes(b"mp4")
            return p

        with patch("src.video.slaytlardan_reels_uret", side_effect=_fake_reels_ab), \
             patch.object(ses, "metin_seslendir", return_value=None), \
             patch.object(ses, "sesli_video_hazirla", side_effect=lambda v, *a, **kw: v):
            ses.anlatimli_video_uret([src_img], [{"id": 401, "ig_baslik": "Test", "slayt_ozet": "Özet"}], ayarlar=ayar_ab, muzik=False)
            ses.anlatimli_video_uret([src_img], [{"id": 402, "ig_baslik": "Test", "slayt_ozet": "Özet"}], ayarlar=ayar_ab, muzik=False)
        self.assertEqual(yakalanan_ab, [0.035, 0.0])

    def test_kanca_ozet_tekrari_kicker_hap_ve_puanlama_timeout(self):
        """Kanca özet tekrarını eler, parlak zeminde kicker hapı çizer ve puanlama 35 sn timeout kullanır."""
        from unittest.mock import MagicMock
        from src import hook_motoru

        # 1) BDDK ve CAR-T tekrar eden kancalar elenmeli
        h_bddk = hook_motoru.hook_olustur({
            "kategori": "ekonomi",
            "kanca": "48 AY YAPILANDIRMA İMKANI GELDİ",
            "ig_baslik": "BDDK kredi vadelerini uzattı: 250 bin ₺'ye kadar 36 ay vade geldi",
            "slayt_ozet": "Kredi kartı ve ihtiyaç borçlarına 48 aya kadar yapılandırma sağlandı.",
            "onem_puani": 9,
        })
        self.assertIsNone(h_bddk)

        h_cart = hook_motoru.hook_olustur({
            "kategori": "bilim",
            "kanca": "YURT DIŞINDA 850 BİN AVRO",
            "ig_baslik": "Türkiye'de CAR-T hücre tedavisiyle 15 kan kanseri hastası sağlığına kavuştu",
            "slayt_ozet": "Yurt dışında 850 bin avroyu bulan tedavi kamu merkezinde uygulandı.",
            "onem_puani": 8,
        })
        self.assertIsNone(h_cart)

        # Farklı bilgi katan kanca geçmeli
        h_yeni = hook_motoru.hook_olustur({
            "kategori": "ekonomi",
            "kanca": "1 OCAKTA BAŞLIYOR",
            "ig_baslik": "Yeni destek paketi Resmi Gazete'de yayımlandı",
            "slayt_ozet": "Başvurular e-Devlet üzerinden alınacak.",
            "onem_puani": 8,
        })
        self.assertIsNotNone(h_yeni)

        # 2) Beyaz zeminde kicker arkasına koyu yarı saydam hap çizilmeli
        beyaz = Image.new("RGB", (1080, 1920), (250, 250, 250))
        cizili = hook_motoru.ciz_minimal_vurgu(
            beyaz, x=74, y=600, kicker="● SAĞLIK GÜNDEMİ", t1="YENİ TEDAVİ", t2="ONAYLANDI"
        )
        # Hapın sol üst iç bölgesinden bir piksel beyaz değil koyulaşmış olmalı
        ornek_px = cizili.getpixel((80, 608))
        self.assertLess(sum(ornek_px) / 3.0, 120, f"Kicker arka hapı yeterince koyu değil: {ornek_px}")

        # 3) basliklari_puanla 35 sn timeout kullanmalı
        r_ok = MagicMock()
        r_ok.status_code = 200
        r_ok.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"puanlar": [{"no": 1, "puan": 8, "paylasim": 7}]}'}]}}]
        }
        with patch.object(generate_text, "_anahtarlar", return_value=[("birincil", "k")]), \
             patch.object(generate_text.requests, "post", return_value=r_ok) as m_post:
            sonuc = generate_text.basliklari_puanla(
                [{"id": 1, "kaynak": "TRT", "baslik_orj": "Test", "ozet_orj": "Özet"}],
                AYARLAR,
            )
        self.assertEqual(sonuc, {1: (8, 7)})
        self.assertEqual(m_post.call_args.kwargs["timeout"], 35)

    def test_gorsel_ux_ve_dhash_iyilestirmeleri(self):
        """Tek sayfa oku kalkar, çift SON DAKİKA engellenir, kategori renkleri, yumuşak geçiş ve dHash çalışır."""
        import sqlite3
        from PIL import Image, ImageChops, ImageDraw
        from src import gorsel_arma, gorsel_kalite, hook_motoru, make_image

        # 1) Tek sayfa kapakta sağa kaydır (→) oku yok, çok sayfalıda var
        ham = Image.new("RGB", (1200, 675), (40, 75, 110))
        tek = make_image.story_haber(
            "Kısa test başlığı", "Test özeti burada", "TRT", AYARLAR,
            arkaplan=ham.copy(), kategori="ekonomi", kaydir_oku=False,
        )
        cok = make_image.story_haber(
            "Kısa test başlığı", "Test özeti burada", "TRT", AYARLAR,
            arkaplan=ham.copy(), kategori="ekonomi", kaydir_oku=True,
        )
        # Ok tam ortada (x≈540, y≈1560) — iki kare arasındaki fark yalnızca ok bölgesi olmalı
        fark_kutu = ImageChops.difference(tek, cok).convert("L").point(lambda v: 255 if v > 40 else 0).getbbox()
        self.assertIsNotNone(fark_kutu, "kaydir_oku=True iken → oku çizilmeli")
        self.assertTrue(500 <= fark_kutu[0] and fark_kutu[2] <= 580, f"Fark orta ok dışında: {fark_kutu}")

        # 2) Kırmızı SON DAKİKA rozeti varken kicker ikinci kez SON DAKİKA basmamalı
        hk = hook_motoru.hook_olustur(
            {
                "kategori": "ekonomi",
                "onem_puani": 9,
                "ig_baslik": "Emekliye zamda yeni model masada",
                "slayt_ozet": "Kaynağın %60'ı eşit dağıtılacak.",
                "kanca": "İKİ AŞAMALI ARTIŞ PLANI",
            },
            ayarlar=AYARLAR,
            son_dakika_rozeti=True,
        )
        self.assertIsNotNone(hk)
        self.assertNotIn("SON DAKİKA", hk.get("kicker", ""))
        self.assertIn("EKONOMİ", hk.get("kicker", ""))

        # 3) Sansür öncesi ham metinle kök örtüşme (#905485: SİL*HLAR / silahı / ele geçirildi)
        hk_dhkp = hook_motoru.hook_olustur(
            {
                "kategori": "turkiye",
                "onem_puani": 8,
                "ig_baslik": "İstanbul'da DHKP/C operasyonu: 2 LAV silahı ve 10 el bombası ele geçirildi",
                "slayt_ozet": "Kağıthane'de durdurulan araçta 2 LAV silahı ve 10 el bombası ele geçirildi",
                "kanca": "EYLEM ÖNCESİ SİLAHLAR ELE GEÇİRİLDİ",
            },
            ayarlar=AYARLAR,
        )
        self.assertIsNone(hk_dhkp, "Sansür yıldızı kök eşleşmesini kırıp tekrar kancayı geçirmemeli")

        # 4) config yumusatilacak içinde 'silah' tutarlılığı
        kokler = AYARLAR["icerik_filtresi"]["yumusatilacak"]
        self.assertIn("silah", kokler)
        self.assertNotIn("silahla", kokler)

        # 5) Kategori / durum bazlı yüksek kontrastlı vurgu renkleri
        self.assertEqual(gorsel_arma.vurgu_rengi_sec("turkiye", acil=True), gorsel_arma.VURGU_KIRMIZI)
        self.assertEqual(gorsel_arma.vurgu_rengi_sec("ekonomi", acil=True), gorsel_arma.VURGU_AMBER)
        self.assertEqual(gorsel_arma.vurgu_rengi_sec("teknoloji"), gorsel_arma.VURGU_TURKUAZ)
        self.assertEqual(gorsel_arma.vurgu_rengi_sec("spor"), gorsel_arma.VURGU_YESIL)
        self.assertEqual(gorsel_arma.vurgu_rengi_sec("dunya"), gorsel_arma.VURGU_MAVI)

        # 6) Yatay fotoğraf zemin rengine tam erir (hedef_alt çizgisinde keskin fark yok)
        canli = Image.new("RGB", (1200, 675), (210, 180, 140))
        zemin = (44, 32, 16)
        ark = make_image.fotograftan_arkaplan(canli, 1080, 1920, zemin_rengi=zemin)
        alt_px = ark.getpixel((540, 1340))
        self.assertTrue(all(abs(alt_px[i] - zemin[i]) <= 6 for i in range(3)), f"Alt bant zemine erimedi: {alt_px} != {zemin}")

        # 7) 7 günlük dHash algısal tekrar koruması
        foto_a = Image.new("RGB", (600, 400), (20, 40, 80))
        d_a = ImageDraw.Draw(foto_a)
        d_a.rectangle([40, 40, 260, 340], fill=(230, 190, 90))
        d_a.ellipse([320, 90, 520, 290], fill=(200, 80, 70))
        foto_a_kucuk = foto_a.resize((400, 266), Image.BILINEAR)

        foto_b = Image.new("RGB", (600, 400), (190, 200, 210))
        d_b = ImageDraw.Draw(foto_b)
        d_b.polygon([(0, 400), (300, 40), (600, 400)], fill=(25, 110, 60))

        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE ayarlar (anahtar TEXT PRIMARY KEY, deger TEXT)")
        gorsel_kalite.son_kapak_aday_hash_kaydet(con, 101, foto_a)
        gorsel_kalite.son_kapak_hash_onayla(con, 101)
        tekrar_ayni, _ = gorsel_kalite.gorsel_tekrar_mi(foto_a_kucuk, 102, con)
        tekrar_kendi, _ = gorsel_kalite.gorsel_tekrar_mi(foto_a_kucuk, 101, con)
        tekrar_farkli, _ = gorsel_kalite.gorsel_tekrar_mi(foto_b, 102, con)
        self.assertTrue(tekrar_ayni, "Yeniden boyutlandırılmış aynı kare dHash ile yakalanmalı")
        self.assertFalse(tekrar_kendi, "Aynı haber kendini tekrar saymamalı")
        self.assertFalse(tekrar_farkli, "Farklı fotoğraf tekrar sayılmamalı")
        con.close()

    def test_duz_baslik_promptu_ve_akademik_nis_filtresi(self):
        """PROMPT düz başlığı teşvik eder; akademik/yabancı niş haberler gizli_oncelik'te geri düşer."""
        # 1) PROMPT düz başlık kuralı ve iki noktasız örnekler
        self.assertIn("DÜZ BAŞLIK ÖNCELİĞİ", generate_text.PROMPT)
        self.assertIn("Merkez Bankası faizi %50'de sabit bıraktı", generate_text.PROMPT)
        self.assertIn("BİLGE", generate_text.TOPLU_PUAN_PROMPT)
        self.assertIn("Avrupa'da / ABD'de erişime", generate_text.TOPLU_PUAN_PROMPT)

        # 2) akademik_nis_mi ayrımı (yabancı/akademik jargon vs yerli/anlaşılır bilim-teknoloji)
        self.assertTrue(secim.akademik_nis_mi({"ig_baslik": "OpenAI 4 boyutlu Poincaré varsayımını çürüttü"}))
        self.assertTrue(secim.akademik_nis_mi({"ig_baslik": "OpenAI kişisel ajanı Dots'u Avrupa'da erişime açtı"}))
        self.assertTrue(secim.akademik_nis_mi({"ig_baslik": "Türkiye'de CAR-T hücre tedavisiyle 15 kan kanseri hastası iyileşti"}))
        self.assertFalse(secim.akademik_nis_mi({"ig_baslik": "Yerli yapay zeka modeli BİLGE 11 Aralık'ta açılıyor"}))
        self.assertFalse(secim.akademik_nis_mi({"ig_baslik": "NASA Mars yüzeyinde 3 yeni su rezervi keşfetti"}))

        # 3) gizli_oncelik: aynı önem/paylaşım puanında yerli düz başlık, niş/iki noktalı haberi geçer
        yerli = {
            "kategori": "teknoloji",
            "onem_puani": 7,
            "paylasim_puani": 7,
            "ig_baslik": "Yerli yapay zeka modeli BİLGE herkes için açıldı",
            "yayin_tarihi": datetime.now(timezone.utc).isoformat(),
        }
        nis = {
            "kategori": "teknoloji",
            "onem_puani": 7,
            "paylasim_puani": 7,
            "ig_baslik": "OpenAI duyurdu: Kişisel ajan Dots Avrupa'da erişime açıldı",
            "yayin_tarihi": datetime.now(timezone.utc).isoformat(),
        }
        self.assertGreater(secim.gizli_oncelik(yerli, AYARLAR), secim.gizli_oncelik(nis, AYARLAR))

        # 4) 9+ büyük haber akademik_nis_mi cezasından muaf
        buyuk_a = {**yerli, "onem_puani": 9, "ig_baslik": "Yeni önemli gelişme açıklandı"}
        buyuk_b = {**nis, "onem_puani": 9, "ig_baslik": "Yeni klinik faz çalışması açıklandı"}
        self.assertAlmostEqual(
            secim.gizli_oncelik(buyuk_a, AYARLAR),
            secim.gizli_oncelik(buyuk_b, AYARLAR),
            places=2,
        )

    def test_savunma_kicker_ve_iki_nokta_boslugu(self):
        """Bayraktar/AKINCI/füze SAVUNMA SANAYİİ kicker'ı alır; ':' sonrası eksik boşluk düzelir."""
        from src import filtre, hook_motoru

        hk = hook_motoru.hook_olustur(
            {
                "kategori": "teknoloji",
                "onem_puani": 8,
                "ig_baslik": "Bayraktar AKINCI ŞAHİN-SOM-B1 seyir füzesiyle hedefi vurdu",
                "slayt_ozet": "Test atışı Konya Karapınar sahasında tamamlandı.",
                "kanca": "MENZİL DIŞINDAN HASSAS VURUŞ",
            },
            ayarlar=AYARLAR,
        )
        self.assertIsNotNone(hk)
        self.assertEqual(hk.get("kicker"), "● SAVUNMA SANAYİİ")

        self.assertEqual(
            filtre.tipografi_temizle("Erdoğan duyurdu:'Yarısı Bizden' başladı"),
            "Erdoğan duyurdu: 'Yarısı Bizden' başladı",
        )
        self.assertEqual(filtre.tipografi_temizle("Saat 10:20 https://ornek.com mailto:a@b"), "Saat 10:20 https://ornek.com mailto:a@b")

    def test_etkilesim_sorusu_gorunur_konum_ve_prompt(self):
        """Etkileşim sorusu gövdenin önünde görünür alanda çıkar; çift sarmada tekrarlanmaz ve prompt boş bırakmaya izin verir."""
        from src import caption

        self.assertIn("2 saniyede cevaplayabileceği", generate_text.PROMPT)
        self.assertIn("360 bin ₺ ceza sizce az mı", generate_text.PROMPT)
        self.assertIn("boş string", generate_text.PROMPT.split("etkilesim_sorusu:")[1][:650])

        for hid in (12, 13, 14, 15):
            h = {
                "id": hid,
                "kaynak": "TRT Haber",
                "ig_baslik": "İzmir'de trafikte tartışanlara 360 bin ₺ ceza kesildi",
                "ig_caption": "Emniyet ekipleri iki sürücüye toplam 360 bin ₺ idari para cezası uyguladı.",
                "etkilesim_sorusu": "360 bin ₺ ceza sizce az mı, yerinde mi, yoksa fazla mı",
                "ig_hashtag": "turkiye, izmir, trafik, ceza, gundem",
                "onem_puani": 8,
            }
            soru_tam = "360 bin ₺ ceza sizce az mı, yerinde mi, yoksa fazla mı?"
            metin = caption.son_dakika_caption(h, [], AYARLAR)
            soru_konum = metin.find(soru_tam)
            govde_konum = metin.find("Emniyet ekipleri")
            self.assertGreater(soru_konum, 0)
            self.assertLess(soru_konum, govde_konum, "Soru gövdeden önce görünür alanda olmalı")
            # İdempotence
            metin2 = caption.son_dakika_caption(dict(h, ig_caption=metin), [], AYARLAR)
            self.assertEqual(metin2.count(soru_tam), 1)

    def test_merak_yikim_ve_lojman_reyting_sinyali(self):
        """Esenyurt bina yıkımı ve kamu lojman kirası gibi merak/kıyas haberleri reyting sinyali alır."""
        self.assertTrue(secim.reyting_cekimi_var_mi({"ig_baslik": "Esenyurt'ta 11 katlı bina yıkım sırasında D-100 yan yoluna çöktü"}))
        self.assertTrue(secim.reyting_cekimi_var_mi({"ig_baslik": "Memur lojmanlarında 2027 kira tarifesi açıklandı"}))
        self.assertTrue(secim.reyting_cekimi_var_mi({"ig_baslik": "YÖK verilerine göre eksi net yapan öğrenciler yerleşti"}))


if __name__ == "__main__":
    unittest.main()
