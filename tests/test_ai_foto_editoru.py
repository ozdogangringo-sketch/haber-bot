"""
tests/test_ai_foto_editoru.py — Çoklu Aday Görsel Çıkarma ve Gemini 3.8 Vision Foto Editörü Testleri.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

from src import fetch_article, gorsel_denetim, slaytlar


class TestCokluAdayCikarma(unittest.TestCase):
    def test_donanimhaber_tum_galeri_adaylarini_cikarir(self):
        html = """
        <html>
          <head>
            <meta property="og:image" content="https://img.dh.com/banner-kapak.jpg">
          </head>
          <body>
            <article>
              <img src="https://www.donanimhaber.com/images/galeri/9306-1.jpg">
              <img src="https://www.donanimhaber.com/images/galeri/9306-2.jpg">
              <img src="https://www.donanimhaber.com/images/galeri/9306-3.jpg">
            </article>
            <aside class="related-news">
              <img src="https://www.donanimhaber.com/images/galeri/9999-ilgili.jpg">
            </aside>
          </body>
        </html>
        """.encode("utf-8")
        sahte_cevap = MagicMock(content=html)
        with patch.object(fetch_article, "_sayfayi_getir", return_value=sahte_cevap):
            adaylar = fetch_article.haber_gorsel_adaylari_cek(
                "https://www.donanimhaber.com/dacia-striker--213754", azami=5
            )
            tek = fetch_article.og_gorseli_cek(
                "https://www.donanimhaber.com/dacia-striker--213754"
            )
        self.assertEqual(
            adaylar[:3],
            [
                "https://www.donanimhaber.com/images/galeri/9306-1.jpg",
                "https://www.donanimhaber.com/images/galeri/9306-2.jpg",
                "https://www.donanimhaber.com/images/galeri/9306-3.jpg",
            ],
        )
        # Yan/ilgili kutudaki resim listeye sızmamalı
        self.assertNotIn("https://www.donanimhaber.com/images/galeri/9999-ilgili.jpg", adaylar)
        self.assertEqual(tek, "https://www.donanimhaber.com/images/galeri/9306-1.jpg")


class TestAIFotoEditoru(unittest.TestCase):
    def test_tek_cagri_banner_ve_bagaj_kırıntısı_override(self):
        """Model çelişkiyle detay/banner seçse bile temiz tam kadraj varsa sistem düzeltir."""
        img0 = Image.new("RGB", (1200, 675), (200, 30, 30))   # banner
        img1 = Image.new("RGB", (2000, 1136), (40, 80, 120))  # tam dış araç
        img2 = Image.new("RGB", (2000, 1333), (20, 20, 20))   # bagaj içi detay

        sahte_json = {
            "degerlendirmeler": [
                {
                    "id": 0,
                    "kisa_tarif": "Kırmızı yazılı haber bannerı",
                    "yazili_banner_mi": True,
                    "detay_kirpinti_mi": False,
                    "konu_uygun_mu": True,
                    "puan": 2,
                },
                {
                    "id": 1,
                    "kisa_tarif": "Köprü üzerinde Dacia Striker dış görünümü",
                    "yazili_banner_mi": False,
                    "detay_kirpinti_mi": False,
                    "konu_uygun_mu": True,
                    "puan": 9,
                },
                {
                    "id": 2,
                    "kisa_tarif": "Bagaj içi file detayı",
                    "yazili_banner_mi": False,
                    "detay_kirpinti_mi": True,
                    "konu_uygun_mu": True,
                    "puan": 7,
                },
            ],
            # Model hatalı şekilde #2'yi (detay kırıntı) dönse bile #1'e çekilmeli
            "en_iyi_id": 2,
            "en_iyi_puan": 7,
            "odak_x_yuzde": 62,
            "sebep": "Test",
        }

        sahte_resp = MagicMock(
            status_code=200,
            json=lambda: {
                "candidates": [{"content": {"parts": [{"text": json.dumps(sahte_json)}]}}]
            },
        )
        ayarlar = {"gemini": {"model": "gemini-3.8-flash", "yedek_model": "gemini-3.6-flash"}}
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
             patch("src.gorsel_denetim.requests.post", return_value=sahte_resp) as post_mock:
            res = gorsel_denetim.en_iyi_gorseli_sec(
                [
                    {"foto": img0, "kaynak": "DH"},
                    {"foto": img1, "kaynak": "DH"},
                    {"foto": img2, "kaynak": "DH"},
                ],
                baslik="Dacia Striker Türkiye fiyatları açıklandı",
                konu="Dacia Striker",
                ozne_tipi="urun",
                kategori="ekonomi",
                ayarlar=ayarlar,
            )

        self.assertIsNotNone(res)
        self.assertEqual(res["en_iyi_id"], 1)
        self.assertEqual(res["en_iyi_puan"], 9)
        self.assertEqual(res["odak_x_yuzde"], 62)
        called_url = post_mock.call_args[0][0]
        self.assertIn("gemini-3.8-flash", called_url)

    def test_birincil_elendiğinde_kardes_habere_gecer(self):
        """Birincil haberdeki tek kare yazılı banner olarak elenirse kardeş habere düşer."""
        banner_foto = Image.new("RGB", (1200, 675), (180, 20, 20))
        temiz_kardes = Image.new("RGB", (1600, 900), (20, 100, 140))

        haber = {
            "id": 793463,
            "link": "https://www.donanimhaber.com/dacia",
            "kaynak": "Donanım Haber",
            "ig_baslik": "Dacia Striker fiyatları açıklandı",
            "gorsel_konu": "Dacia Striker",
            "gorsel_ozne_tipi": "urun",
            "gorsel_baglam": "",
            "kategori": "ekonomi",
        }
        ayarlar = {
            "gemini": {"model": "gemini-3.8-flash"},
            "gorsel": {"haber_gorseli_kullan": True, "vision_denetim": True},
        }

        editor_cevaplari = [
            # 1. çağrı (birincil): reddedildi
            {
                "degerlendirmeler": [{
                    "id": 0, "kisa_tarif": "banner", "yazili_banner_mi": True,
                    "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 2,
                }],
                "en_iyi_id": -1,
                "en_iyi_puan": 0,
                "odak_x_yuzde": 50,
                "sebep": "Banner yazılı",
            },
            # 2. çağrı (kardeş): temiz kare kazandı
            {
                "degerlendirmeler": [{
                    "id": 0, "kisa_tarif": "Temiz dış araç", "yazili_banner_mi": False,
                    "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 9,
                }],
                "en_iyi_id": 0,
                "en_iyi_puan": 9,
                "odak_x_yuzde": 42,
                "sebep": "Temiz otomobil",
            },
        ]

        def sahte_indir(url, g):
            return banner_foto if "dh" in url else temiz_kardes

        with patch.object(fetch_article, "haber_gorsel_adaylari_cek", side_effect=[
                 ["https://img.dh.com/banner.jpg"],
                 ["https://img.sd.com/dacia-bogaz.jpg"],
             ]), \
             patch.object(slaytlar, "_gorseli_indir", side_effect=sahte_indir), \
             patch.object(slaytlar, "kardes_linkler", return_value=["https://shiftdelete.net/dacia"]), \
             patch.object(slaytlar, "_kaynak_adi", return_value="ShiftDelete"), \
             patch.object(gorsel_denetim, "en_iyi_gorseli_sec", side_effect=editor_cevaplari):
            foto, kaynak = slaytlar._en_iyi_haber_gorseli(haber, ayarlar["gorsel"], con=None, ayarlar=ayarlar)

        self.assertIs(foto, temiz_kardes)
        self.assertEqual(kaynak, "ShiftDelete")
        self.assertEqual(haber["odak_x_yuzde"], 42)

    def test_manuel_odak_ezilmez(self):
        """Telegram'dan elle kadraj ayarlandıysa AI Foto Editörü odağı üzerine yazmamalı."""
        haber = {"id": 1, "odak_x_yuzde": 20, "_manuel_odak": True}
        slaytlar._odak_kaydet_otomatik(haber, 75, con=None)
        self.assertEqual(haber["odak_x_yuzde"], 20)


if __name__ == "__main__":
    unittest.main()
