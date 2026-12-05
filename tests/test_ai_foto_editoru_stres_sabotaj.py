"""
tests/test_ai_foto_editoru_stres_sabotaj.py — Kapsamlı Stres & Sabotaj Test Paketi.

Hedef: AI Foto Editörü (fetch_article -> gorsel_denetim -> slaytlar -> db -> onay_isle)
hattındaki gerçek dünya bozulmalarını, tembel yüklemeleri, telif/filigran/banner tuzaklarını,
PIL renk modu hatalarını, sqlite3.Row salt-okunur tuzaklarını ve model yalanlarını yakalamak.
"""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

from src import db, fetch_article, gorsel_denetim, slaytlar
from scripts import onay_isle


def _jpeg_bytes(renk_sol=(10, 20, 30), renk_sag=(220, 200, 180), w=1200, h=675, mode="RGB") -> bytes:
    """Sol ve sağ yarısı farklı renkte, netlik varyansı yüksek gerçekçi test görseli üretir."""
    im = Image.new("RGB", (w, h), renk_sol)
    dr = ImageDraw.Draw(im)
    dr.rectangle([w // 2, 0, w, h], fill=renk_sag)
    # Laplacian netlik testinin (ASGARI_NETLIK_PUANI=35) geçmesi için belirgin kenarlar/izgara çiz
    for i in range(40, w, 90):
        dr.line([(i, 0), (i, h)], fill=(255, 255, 255), width=3)
    for j in range(40, h, 90):
        dr.line([(0, j), (w, j)], fill=(0, 0, 0), width=3)
    if mode != "RGB":
        im = im.convert(mode)
    buf = io.BytesIO()
    fmt = "PNG" if mode in ("RGBA", "P", "LA") else "JPEG"
    im.save(buf, format=fmt)
    return buf.getvalue()


class TestHtmlVeIndirmeSabotaji(unittest.TestCase):
    def test_s1_lazy_src_placeholder_ve_srcset_en_buyuk_secimi(self):
        html = """
        <html><body>
          <article>
            <figure>
              <img src="data:image/svg+xml;base64,PHN2Zz4=" data-lazy-src="/uploads/tesla-dis.jpg">
              <picture>
                <source srcset="https://cdn.ornek.com/arac-320.jpg 320w, https://cdn.ornek.com/arac-2400.jpg 2400w">
                <img src="https://cdn.ornek.com/arac-320.jpg">
              </picture>
            </figure>
            <aside class="sidebar">
              <img src="https://cdn.ornek.com/yan-haber.jpg">
            </aside>
            <div class="benzer-haberler">
              <img src="https://cdn.ornek.com/benzer.jpg">
            </div>
          </article>
        </body></html>
        """.encode("utf-8")
        cevap = MagicMock(content=html)
        with patch.object(fetch_article, "_sayfayi_getir", return_value=cevap):
            adaylar = fetch_article.haber_gorsel_adaylari_cek(
                "https://www.ornekhaber.com/teknoloji/yeni-arac", azami=8
            )

        self.assertIn("https://www.ornekhaber.com/uploads/tesla-dis.jpg", adaylar)
        self.assertIn("https://cdn.ornek.com/arac-2400.jpg", adaylar)
        self.assertNotIn("https://cdn.ornek.com/yan-haber.jpg", adaylar)
        self.assertNotIn("https://cdn.ornek.com/benzer.jpg", adaylar)
        self.assertFalse(any(a.startswith("data:") for a in adaylar))

    def test_s2_link_kartlari_ve_sidebar_resimleri_sizmaz(self):
        """Başka habere giden <a><figure><img></figure></a> kartları elenir; galeri .jpg linki korunur."""
        html = """
        <html>
          <head><meta property="og:image" content="https://cdn.site.com/asil-kapak.jpg"></head>
          <body>
            <article>
              <a href="https://cdn.site.com/galeri-buyuk.jpg">
                <figure><img src="https://cdn.site.com/galeri-buyuk.jpg"></figure>
              </a>
              <a href="/diger-haber-2">
                <figure><img src="https://cdn.site.com/alakasiz-kart.jpg"></figure>
              </a>
            </article>
          </body>
        </html>
        """.encode("utf-8")
        with patch.object(fetch_article, "_sayfayi_getir", return_value=MagicMock(content=html)):
            adaylar = fetch_article.haber_gorsel_adaylari_cek("https://site.com/haber-1", azami=8)
        self.assertEqual(adaylar[0], "https://cdn.site.com/asil-kapak.jpg")
        self.assertIn("https://cdn.site.com/galeri-buyuk.jpg", adaylar)
        self.assertNotIn("https://cdn.site.com/alakasiz-kart.jpg", adaylar)

    def test_s4_imzali_url_query_parametresi_yedekte_kalir(self):
        adaylar = fetch_article.hd_gorsel_url_coz("https://www.ntv.com.tr/gorsel.jpg?token=gizli123&w=1600")
        self.assertIn("https://www.ntv.com.tr/gorsel.jpg?token=gizli123&w=1600", adaylar)

    def test_s5_bozuk_html_200_yanitini_yutmadan_sonraki_adaya_gecer(self):
        sahte_html = MagicMock(status_code=200, content=b"<html>403 Access Denied</html>")
        gecerli_jpg = MagicMock(status_code=200, content=_jpeg_bytes())
        with patch.object(slaytlar, "_indir_tekrarli", side_effect=[sahte_html, gecerli_jpg]):
            with patch.object(fetch_article, "hd_gorsel_url_coz", return_value=["https://bozuk.jpg", "https://saglam.jpg"]):
                foto = slaytlar._gorseli_indir("https://bozuk.jpg", {"genislik": 1080, "yukseklik": 1920})
        self.assertIsNotNone(foto)
        self.assertEqual(foto.size, (1200, 675))


class TestVisionVePilModSabotaji(unittest.TestCase):
    def test_s6_rgba_cmyk_palette_png_hatasiz_kucultulur(self):
        for mode in ("RGBA", "P", "CMYK", "L"):
            raw = _jpeg_bytes(w=1000, h=600, mode=mode)
            im = Image.open(io.BytesIO(raw))
            sonuc = gorsel_denetim._kucult(im)
            # Çıktı mutlaka geçerli RGB JPEG olmalı
            acilan = Image.open(io.BytesIO(sonuc))
            self.assertEqual(acilan.mode, "RGB")

    def test_s7_dusuk_puan_ve_tutarsiz_model_ciktilari_engellenir(self):
        img0 = Image.new("RGB", (1200, 675), (30, 30, 30))
        img1 = Image.new("RGB", (1200, 675), (60, 60, 60))

        # Senaryo A: Model en_iyi_id=0 seçti ama puan=3 (çöp) verdi -> -1 olmalı
        sahte_a = {
            "degerlendirmeler": [
                {"id": 0, "kisa_tarif": "Belirsiz karanlık kare", "yazili_banner_mi": False, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 3},
                {"id": 1, "kisa_tarif": "Alakasız", "yazili_banner_mi": True, "detay_kirpinti_mi": False, "konu_uygun_mu": False, "puan": 1},
            ],
            "en_iyi_id": 0,
            "en_iyi_puan": 3,
            "odak_x_yuzde": 999,  # sınır dışı -> 100'e kırpılmalı
            "sebep": "Zayıf",
        }
        resp_a = MagicMock(status_code=200, json=lambda: {"candidates": [{"content": {"parts": [{"text": json.dumps(sahte_a)}]}}] })
        with patch.dict("os.environ", {"GEMINI_API_KEY": "k"}), patch("src.gorsel_denetim.requests.post", return_value=resp_a):
            res_a = gorsel_denetim.en_iyi_gorseli_sec(
                [{"foto": img0, "kaynak": "A"}, {"foto": img1, "kaynak": "B"}],
                baslik="Test", ayarlar={"gemini": {"model": "gemini-3.8-flash"}},
            )
        self.assertEqual(res_a["en_iyi_id"], -1)
        self.assertEqual(res_a["en_iyi_puan"], 0)
        self.assertEqual(res_a["odak_x_yuzde"], 100)

        # Senaryo B: Model -1 dedi ama degerlendirmeler içinde puan=8 temiz kare var -> kurtarmalı
        sahte_b = {
            "degerlendirmeler": [
                {"id": 0, "kisa_tarif": "Banner", "yazili_banner_mi": True, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 2},
                {"id": 1, "kisa_tarif": "Temiz kare", "yazili_banner_mi": False, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 8},
            ],
            "en_iyi_id": -1,
            "en_iyi_puan": 0,
            "odak_x_yuzde": -20,
            "sebep": "Kurtar",
        }
        resp_b = MagicMock(status_code=200, json=lambda: {"candidates": [{"content": {"parts": [{"text": json.dumps(sahte_b)}]}}] })
        with patch.dict("os.environ", {"GEMINI_API_KEY": "k"}), patch("src.gorsel_denetim.requests.post", return_value=resp_b):
            res_b = gorsel_denetim.en_iyi_gorseli_sec(
                [{"foto": img0, "kaynak": "A"}, {"foto": img1, "kaynak": "B"}],
                baslik="Test", ayarlar={"gemini": {"model": "gemini-3.8-flash"}},
            )
        self.assertEqual(res_b["en_iyi_id"], 1)
        self.assertEqual(res_b["en_iyi_puan"], 8)
        self.assertEqual(res_b["odak_x_yuzde"], 0)


class TestBoruHattiVeDbSabotaji(unittest.TestCase):
    def _bellege_db_kur(self) -> sqlite3.Connection:
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute(
            """CREATE TABLE haberler (
                id INTEGER PRIMARY KEY,
                kaynak TEXT, agirlik INTEGER, baslik_orj TEXT, ozet_orj TEXT,
                makale_metni TEXT, link TEXT, yayin_tarihi TEXT, cekilme_zamani TEXT,
                ig_baslik TEXT, gorsel_konu TEXT, gorsel_baglam TEXT, gorsel_ozne_tipi TEXT,
                kategori TEXT, odak_x_yuzde INTEGER DEFAULT 50, odak_kilitli INTEGER DEFAULT 0,
                gorsel_deneme INTEGER DEFAULT 0, son_dakika INTEGER DEFAULT 1
            )"""
        )
        con.execute(
            """INSERT INTO haberler
               (id, kaynak, baslik_orj, link, ig_baslik, gorsel_konu, gorsel_ozne_tipi, kategori, odak_x_yuzde)
               VALUES (777, 'DH', 'Arac tanitildi', 'https://dh.com/a', 'Arac', 'Arac', 'urun', 'ekonomi', 50)"""
        )
        con.commit()
        return con

    def test_s9_sqlite_row_girdisinde_ai_odagi_kaybolmaz_ve_kadro_gercekten_kayar(self):
        con = self._bellege_db_kur()
        row = con.execute("SELECT * FROM haberler WHERE id = 777").fetchone()
        self.assertIsInstance(row, sqlite3.Row)

        # Sol taraf mavi, sağ taraf kırmızı belirgin 2000x1000 görsel
        foto_raw = _jpeg_bytes(renk_sol=(0, 80, 220), renk_sag=(220, 40, 40), w=2000, h=1000)
        foto_pil = Image.open(io.BytesIO(foto_raw))

        ayarlar = {
            "gemini": {"model": "gemini-3.8-flash"},
            "gorsel": {
                "haber_gorseli_kullan": True,
                "vision_denetim": True,
                "genislik": 1080,
                "yukseklik": 1920,
            },
        }
        secim = {
            "degerlendirmeler": [
                {"id": 0, "kisa_tarif": "Mavi araç solda", "yazili_banner_mi": False, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 9}
            ],
            "en_iyi_id": 0,
            "en_iyi_puan": 9,
            "odak_x_yuzde": 15,  # En solda!
            "sebep": "Temiz",
        }

        with patch.object(fetch_article, "haber_gorsel_adaylari_cek", return_value=["https://dh.com/1.jpg"]), \
             patch.object(slaytlar, "_gorseli_indir", return_value=foto_pil), \
             patch.object(gorsel_denetim, "en_iyi_gorseli_sec", return_value=secim):
            bg, katman, _ = slaytlar.arkaplan_sec(row, ayarlar, con=con)

        self.assertEqual(katman, "haber")
        # Veritabanında sqlite3.Row olmasına rağmen 15 kalıcı yazılmış olmalı!
        yeni_odak = con.execute("SELECT odak_x_yuzde FROM haberler WHERE id = 777").fetchone()[0]
        self.assertEqual(yeni_odak, 15)
        # Görselin üst merkez pikseli mavi yarıda kalmalı (sağa 50% olsaydı sınırda olurdu, 15% sol mavidir!)
        r, g, b = bg.getpixel((540, 600))
        self.assertGreater(b, r + 50, f"Beklenen mavi sol kadraj yerine RGB={(r,g,b)} geldi")

    def test_s10_db_yeniden_yuklense_bile_manuel_odak_kilidi_ezilmez(self):
        con = self._bellege_db_kur()
        row = dict(con.execute("SELECT * FROM haberler WHERE id = 777").fetchone())
        with patch("scripts.onay_isle._gorsel_adayini_uygula", return_value=0), \
             patch("scripts.onay_isle.upload_image.hepsini_yukle", return_value=[{"url": "https://cdn/x.jpg"}]), \
             patch("src.slaytlar.son_dakika_uret", return_value=[{"yol": "/tmp/a.jpg", "katman": "haber", "atif": "DH"}]), \
             patch("scripts.onay_isle.telegram_bot.mesaj_gonder"):
            onay_isle.foto_odak_islemi(con, {"gorsel": {}}, [row], mesaj_id=10, odak_yuzde=80)

        # Yeni job gibi DB'den sıfırdan oku
        taze_row = dict(con.execute("SELECT * FROM haberler WHERE id = 777").fetchone())
        self.assertEqual(taze_row["odak_x_yuzde"], 80)
        self.assertEqual(taze_row["odak_kilitli"], 1)

        # AI Foto Editörü 10% dese bile kilitli manuel odak (80) korunmalı!
        slaytlar._odak_kaydet_otomatik(taze_row, 10, con=con)
        self.assertEqual(taze_row["odak_x_yuzde"], 80)
        self.assertEqual(con.execute("SELECT odak_x_yuzde FROM haberler WHERE id = 777").fetchone()[0], 80)

    def test_s12_db_kardes_yoksa_canli_kardes_arama_yedegi_devreye_girer(self):
        banner = Image.new("RGB", (1200, 675), (180, 0, 0))
        temiz_canli = Image.new("RGB", (1600, 900), (0, 120, 180))
        haber = {
            "id": 900,
            "link": "https://dh.com/arac",
            "kaynak": "DH",
            "ig_baslik": "Dacia Striker fiyatlari aciklandi",
            "gorsel_konu": "Dacia Striker",
            "gorsel_ozne_tipi": "urun",
            "kategori": "ekonomi",
        }
        ayarlar = {"gemini": {"model": "gemini-3.8-flash"}, "gorsel": {"haber_gorseli_kullan": True, "vision_denetim": True}}

        cevaplar = [
            {"degerlendirmeler": [{"id": 0, "kisa_tarif": "banner", "yazili_banner_mi": True, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 2}],
             "en_iyi_id": -1, "en_iyi_puan": 0, "odak_x_yuzde": 50, "sebep": "Red"},
            {"degerlendirmeler": [{"id": 0, "kisa_tarif": "temiz arac", "yazili_banner_mi": False, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 9}],
             "en_iyi_id": 0, "en_iyi_puan": 9, "odak_x_yuzde": 55, "sebep": "OK"},
        ]

        with patch.object(fetch_article, "haber_gorsel_adaylari_cek", side_effect=[["https://dh.com/b.jpg"], ["https://sd.net/t.jpg"]]), \
             patch.object(slaytlar, "_gorseli_indir", side_effect=[banner, temiz_canli]), \
             patch.object(slaytlar, "kardes_linkler", return_value=[]), \
             patch.object(slaytlar, "canli_kardes_linkler", return_value=["https://shiftdelete.net/dacia"]), \
             patch.object(slaytlar, "_kaynak_adi", return_value="ShiftDelete"), \
             patch.object(gorsel_denetim, "en_iyi_gorseli_sec", side_effect=cevaplar):
            foto, kaynak = slaytlar._en_iyi_haber_gorseli(haber, ayarlar["gorsel"], con=None, ayarlar=ayarlar)

        self.assertIs(foto, temiz_canli)
        self.assertEqual(kaynak, "ShiftDelete")


if __name__ == "__main__":
    unittest.main()
