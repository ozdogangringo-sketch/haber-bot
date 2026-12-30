"""Tek sayfa habere özgü kapak_maddeler ve adaptif B/A yerleşim testleri."""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

import yaml
from PIL import Image, ImageChops, ImageDraw

from src import caption, db, filtre, generate_text, make_image, ses

AYARLAR = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))


def _ornek_km() -> dict:
    return {
        "giris": "Metrekare başına belirlenen tutarlar:",
        "maddeler": [
            "Kaloriferli konutlar: **26,81 ₺**",
            "Kalorifersiz konutlar: **20,44 ₺**",
            "Kerpiç ve ahşap konutlar: **13,08 ₺**",
        ],
        "sonuc": "100 m² kaloriferli bir lojmanın aylık kirası **2.681 ₺** olacak.",
    }


class TestKapakMaddeler(unittest.TestCase):
    def test_kapak_maddeler_coz_dogrulama(self):
        km = filtre.kapak_maddeler_coz(
            json.dumps(
                {
                    "giris": "  Yeni tarife:\\n",
                    "maddeler": [
                        "– Kaloriferli: 26,81 TL",
                        "• Kalorifersiz: 20,44 TL",
                        "- Kerpiç: 13,08 TL",
                        "Dördüncü: 9,00 TL",
                        "Beşinci kesilmeli",
                    ],
                    "sonuc": "100 m² aylık **2.681 TL**.",
                },
                ensure_ascii=False,
            )
        )
        self.assertIsNotNone(km)
        self.assertEqual(km["giris"], "Yeni tarife:")
        self.assertEqual(len(km["maddeler"]), 4)
        self.assertEqual(km["maddeler"][0], "Kaloriferli: 26,81 ₺")
        self.assertEqual(km["sonuc"], "100 m² aylık **2.681 ₺**.")

        # 2 maddeden az veya bozuk JSON -> None
        self.assertIsNone(filtre.kapak_maddeler_coz({"giris": "", "maddeler": ["Tek madde"], "sonuc": ""}))
        self.assertIsNone(filtre.kapak_maddeler_coz("{bozuk-json"))
        self.assertIsNone(filtre.kapak_maddeler_coz(None))

    def test_db_ve_cevabi_coz_kapak_maddeler(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.kur(con)
        db.haber_ekle(
            con,
            {
                "kaynak": "AA Ekonomi",
                "kategori": "ekonomi",
                "agirlik": 9,
                "baslik_orj": "Memur lojmanlarında 2027 kira tarifesi açıklandı",
                "link": "https://ornek/lojman",
                "ozet_orj": "Özet",
                "yayin_tarihi": "2026-12-30T00:00:00+00:00",
            },
        )
        hid = con.execute("SELECT id FROM haberler").fetchone()["id"]
        uretilen = {
            "ig_baslik": "Kamu lojmanlarının 2027 kira tarifesi belirlendi",
            "ig_caption": "Resmi Gazete tebliği ile yeni ücretler 15 Ocak 2027'de yürürlüğe girecek.",
            "ig_hashtag": ["lojman", "kira", "ekonomi", "memur"],
            "onem_puani": 8,
            "slayt_ozet": "100 m² kaloriferli lojman 2.681 ₺.",
            "kapak_maddeler": _ornek_km(),
        }
        db.metin_kaydet(con, hid, uretilen)
        kayit = con.execute("SELECT kapak_maddeler FROM haberler WHERE id = ?", (hid,)).fetchone()
        cozulen = filtre.kapak_maddeler_coz(kayit["kapak_maddeler"])
        self.assertEqual(len(cozulen["maddeler"]), 3)
        con.close()

        # _cevabi_coz entegrasyonu (kapak_maddeler varken ve yokken)
        cevap_json = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(uretilen, ensure_ascii=False),
                            }
                        ]
                    }
                }
            ]
        }
        coz = generate_text._cevabi_coz(cevap_json)
        self.assertEqual(len(coz["kapak_maddeler"]["maddeler"]), 3)

        uretilen_bos = {**uretilen}
        uretilen_bos.pop("kapak_maddeler")
        cevap_bos = {"candidates": [{"content": {"parts": [{"text": json.dumps(uretilen_bos)}]}}]}
        self.assertIsNone(generate_text._cevabi_coz(cevap_bos)["kapak_maddeler"])

    def test_adaptif_foto_ebadi_b_ve_a_karari(self):
        zemin = (44, 32, 16)
        # 1) Normal HD (1200x628, 1.91:1) -> derin B uygun
        hd = Image.new("RGB", (1200, 628), (180, 160, 130))
        bg_hd = make_image.fotograftan_arkaplan(hd, 1080, 1920, zemin_rengi=zemin, derin_kapak=True)
        self.assertTrue(bg_hd.info["derin_b_uygun"])
        self.assertEqual(bg_hd.info["foto_alt_px"], 1540)

        # .copy() sonrası da metadata korunmalı
        bg_hd_kopya = make_image.fotograftan_arkaplan(bg_hd.copy(), 1080, 1920, zemin_rengi=zemin, derin_kapak=True)
        self.assertTrue(bg_hd_kopya.info["derin_b_uygun"])
        self.assertEqual(bg_hd_kopya.info["foto_alt_px"], 1540)

        # 2) Çok yatay panoramik (1600x600, 2.67:1) -> otomatik A fallback
        pano = Image.new("RGB", (1600, 600), (120, 140, 170))
        bg_pano = make_image.fotograftan_arkaplan(pano, 1080, 1920, zemin_rengi=zemin, derin_kapak=True)
        self.assertFalse(bg_pano.info["derin_b_uygun"])
        self.assertLessEqual(bg_pano.info["foto_alt_px"], 1340)

        # 3) Kısa/düşük çözünürlüklü (800x450, h < 600) -> otomatik A fallback
        kisa = Image.new("RGB", (800, 450), (120, 140, 170))
        bg_kisa = make_image.fotograftan_arkaplan(kisa, 1080, 1920, zemin_rengi=zemin, derin_kapak=True)
        self.assertFalse(bg_kisa.info["derin_b_uygun"])

        # 4) Dikey portre (900x1400) -> derin B uygun
        dikey = Image.new("RGB", (900, 1400), (90, 110, 130))
        bg_dikey = make_image.fotograftan_arkaplan(dikey, 1080, 1920, zemin_rengi=zemin, derin_kapak=True)
        self.assertTrue(bg_dikey.info["derin_b_uygun"])
        self.assertEqual(bg_dikey.info["foto_alt_px"], 1920)

    def test_story_haber_kanca_ve_artik_cizgi_gizleme(self):
        ham = Image.new("RGB", (1200, 675), (225, 232, 240))
        haber = {
            "id": 945216,
            "kategori": "ekonomi",
            "onem_puani": 8,
            "ig_baslik": "Kamu lojmanlarının 2027 kira tarifesi belirlendi",
            "slayt_ozet": "100 m² kaloriferli lojman 2.681 ₺.",
            "kanca": "2027 YENİ KİRA TARİFESİ",
            "kapak_maddeler": _ornek_km(),
        }
        gorsel = make_image.story_haber(
            haber["ig_baslik"],
            haber["slayt_ozet"],
            "RESMİ GAZETE",
            AYARLAR,
            arkaplan=ham,
            kategori="ekonomi",
            haber=haber,
            kaydir_oku=False,
        )
        self.assertEqual(gorsel.size, (1080, 1920))

        # DB logosu yanındaki küçük yatay çizgi bölgesi (x: 242..317, y: 380..388) çizilmemeli
        haber_yok = {**haber, "kapak_maddeler": None}
        gorsel_klasik = make_image.story_haber(
            haber["ig_baslik"],
            haber["slayt_ozet"],
            "RESMİ GAZETE",
            AYARLAR,
            arkaplan=ham.copy(),
            kategori="ekonomi",
            haber=haber_yok,
            kaydir_oku=False,
        )
        kutu = (244, 380, 315, 388)
        fark = ImageChops.difference(gorsel.crop(kutu), gorsel_klasik.crop(kutu)).convert("L")
        self.assertGreater(max(fark.get_flattened_data()), 40, "km varken logo yanındaki artık çizgi kalkmalı")

        # Çok yatay panoramik fotoda da A fallback çökmeden çizilmeli
        pano = Image.new("RGB", (2000, 700), (60, 90, 120))
        ImageDraw.Draw(pano).rectangle([200, 100, 1800, 600], fill=(220, 200, 170))
        g_pano = make_image.story_haber(
            haber["ig_baslik"],
            haber["slayt_ozet"],
            "RESMİ GAZETE",
            AYARLAR,
            arkaplan=pano,
            kategori="ekonomi",
            haber=haber,
            kaydir_oku=False,
        )
        self.assertEqual(g_pano.size, (1080, 1920))

    def test_caption_tekrarsiz_arka_plan_ve_ses_sadece_sonuc(self):
        h = {
            "id": 945216,
            "kaynak": "AA Ekonomi",
            "kategori": "ekonomi",
            "onem_puani": 8,
            "ig_baslik": "Kamu lojmanlarının 2027 yılı aylık kira tarifesi belirlendi",
            "ig_caption": (
                "Kaloriferli konutlar 26,81 TL, kalorifersiz konutlar 20,44 TL, "
                "kerpiç ve ahşap konutlar 13,08 TL olarak belirlendi.\n\n"
                "Tebliğ 15 Ocak 2027 tarihinde yürürlüğe girecek ve yakıt bedeli "
                "hizmet tahsisli konutlarda kurum bütçesinden karşılanmaya devam edecek."
            ),
            "detay_metni": "A" * 500,  # Kısa özgün caption'ı ezmemeli!
            "sana_etkisi": "100 m² kaloriferli bir lojmanın aylık kirası 2.681 ₺ olacak.",
            "etkilesim_sorusu": "100 m² lojman için 2.681 ₺ adil mi?",
            "slayt_ozet": "Yedek özet cümlesi.",
            "ig_hashtag": "lojman kira memur ekonomi",
            "kapak_maddeler": _ornek_km(),
        }
        metin = caption.son_dakika_caption(h, ayarlar=AYARLAR)
        self.assertIn("2.681 ₺ adil mi?", metin)
        self.assertIn("15 Ocak 2027", metin)
        self.assertNotIn("26,81", metin, "Kapak maddelerini tekrarlayan ilk paragraf düşmeli")
        self.assertNotIn("AAAA", metin, "km varken özgün kısa ig_caption dev detay_metniyle ezilmemeli")
        self.assertNotIn("💡", metin, "km sonucunu tekrarlayan sana_etkisi düşmeli")

        # Seslendirme: maddeler okunmaz, başlık + sonuç okunur
        okunan = ses.slayt_metinleri([h], AYARLAR, 1)[0]
        self.assertIn("Kamu lojmanlarının 2027 yılı aylık kira tarifesi belirlendi", okunan)
        self.assertIn("2.681 ₺", okunan)
        self.assertNotIn("26,81", okunan)
        self.assertNotIn("Kerpiç", okunan)

        # Sonuç boşsa slayt_ozet yedeğine düşer
        h_yedek = {**h, "kapak_maddeler": {**_ornek_km(), "sonuc": ""}}
        okunan_yedek = ses.slayt_metinleri([h_yedek], AYARLAR, 1)[0]
        self.assertIn("Yedek özet cümlesi", okunan_yedek)
