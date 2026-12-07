"""
tests/test_gorsel_kalite_ve_copy.py — Seçil Erzan (#816167) görsel bozulma kök nedenleri:
  1. PIL Image.copy() sonrası `_arkaplan_islendi` ve `.info['arkaplan_islendi']`
     bayrağının korunması (2x fotograftan_arkaplan + 3x UnsharpMask engeli).
  2. Nazik tek geçişli kristal_netlestir parametreleri (edge ringing patlamaması).
  3. yapay_buyutme_suphesi ile bloklaşmış/büyütülmüş CDN görsellerinde kardeş
     temiz kaynağın tercih edilmesi.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

KOK = Path(__file__).resolve().parent.parent
if str(KOK) not in sys.path:
    sys.path.insert(0, str(KOK))

from src import gorsel_denetim, gorsel_kalite, make_image, slaytlar  # noqa: E402


def _detayli_foto(gen: int = 1920, yuk: int = 1080) -> Image.Image:
    im = Image.new("RGB", (gen, yuk), (45, 75, 110))
    ciz = ImageDraw.Draw(im)
    for x in range(100, gen - 100, 17):
        ciz.ellipse([x, 120, x + 60, 420], fill=(180, 120, 95), outline=(30, 20, 20))
    for y in range(200, yuk - 100, 23):
        ciz.line([(80, y), (gen - 80, y + 30)], fill=(220, 210, 195), width=2)
    return im


def test_fotograftan_arkaplan_copy_sonrasi_cift_islenmez():
    ham = _detayli_foto(1920, 1080)
    bg1 = make_image.fotograftan_arkaplan(ham, 1080, 1920, odak_x_yuzde=70)
    assert getattr(bg1, "_arkaplan_islendi", False) is True
    assert bg1.info.get("arkaplan_islendi") is True

    # PIL .copy() özel attribute'u silse bile .info ile korunmalı!
    kopya = bg1.copy()
    bg2 = make_image.fotograftan_arkaplan(kopya, 1080, 1920, odak_x_yuzde=70)
    assert getattr(bg2, "_arkaplan_islendi", False) is True
    assert bg2.info.get("arkaplan_islendi") is True

    # Piksel düzeyinde birebir aynı olmalı (ikinci UnsharpMask veya perde uygulanmamış olmalı)
    fark = ImageChops.difference(bg1, bg2)
    assert ImageStat.Stat(fark).sum == [0, 0, 0]


def test_story_haber_islendikten_sonra_kenar_patlamasi_olmaz():
    ham = _detayli_foto(1920, 1080)
    bg1 = make_image.fotograftan_arkaplan(ham, 1080, 1920, odak_x_yuzde=70)
    ust_1 = bg1.crop((200, 100, 900, 650))
    kopya = bg1.copy()
    bg2 = make_image.fotograftan_arkaplan(kopya, 1080, 1920, odak_x_yuzde=70)
    ust_2 = bg2.crop((200, 100, 900, 650))

    var1 = ImageStat.Stat(ust_1.convert("L").filter(ImageFilter.FIND_EDGES)).var[0]
    var2 = ImageStat.Stat(ust_2.convert("L").filter(ImageFilter.FIND_EDGES)).var[0]
    assert abs(var1 - var2) < 1e-6


def test_yapay_buyutme_suphesi_kucukten_buyutulmus_kareyi_yakalar():
    # Doğal yüksek çözünürlüklü sahne (ince doku ve gradyan) -> False
    dogal = Image.new("RGB", (1920, 1080))
    px = []
    for y in range(1080):
        for x in range(1920):
            r = (x * 7 + y * 3) % 256
            g = (x * 5 + y * 11) % 256
            b = (x * 13 + y * 2) % 256
            px.append((r, g, b))
    dogal.putdata(px)
    assert gorsel_kalite.yapay_buyutme_suphesi(dogal) is False

    # Küçük (192x108) görselin NEAREST ile 1920x1080'e dev büyütülmesi -> True
    kucuk = dogal.resize((192, 108), Image.BICUBIC)
    yapay = kucuk.resize((1920, 1080), Image.NEAREST)
    assert gorsel_kalite.yapay_buyutme_suphesi(yapay) is True


def test_en_iyi_haber_gorseli_yapay_buyutmede_temiz_kardese_cikar():
    temiz_kardes = Image.new("RGB", (2140, 1200))
    px = [((x * 7 + y * 3) % 256, (x * 5 + y * 11) % 256, (x * 13 + y * 2) % 256)
          for y in range(1200) for x in range(2140)]
    temiz_kardes.putdata(px)

    yapay_birincil = temiz_kardes.resize((192, 108), Image.BICUBIC).resize((1920, 1080), Image.NEAREST)

    haber = {
        "id": 816167,
        "kaynak": "Habertürk Gündem",
        "link": "https://ht.test/haber",
        "baslik_orj": "Seçil Erzan davasında karar",
        "ig_baslik": "Seçil Erzan'a 48 yıl hapis",
        "kategori": "turkiye",
    }
    ayarlar = {"gorsel": {"haber_gorseli_kullan": True, "vision_denetim": True}}

    def sahte_adaylar(link, kaynak_adi, g, **kw):
        if "ht.test" in link:
            return [{"foto": yapay_birincil, "kaynak": "HABERTÜRK", "url": "ht", "alan": 1920 * 1080}]
        return [{"foto": temiz_kardes, "kaynak": "NTV", "url": "ntv", "alan": 2140 * 1200}]

    vision_cagrilari = []

    def sahte_vision(havuz, **kw):
        vision_cagrilari.append([a["kaynak"] for a in havuz])
        return {
            "degerlendirmeler": [{"id": 0, "kisa_tarif": "portre", "yazili_banner_mi": False, "detay_kirpinti_mi": False, "konu_uygun_mu": True, "puan": 8}],
            "en_iyi_id": 0,
            "en_iyi_puan": 8,
            "odak_x_yuzde": 35,
            "sebep": "Temiz portre",
        }

    with patch.object(slaytlar, "_linkten_gorsel_adaylari", side_effect=sahte_adaylar), \
         patch.object(slaytlar, "kardes_linkler", return_value=["https://ntv.test/kardes"]), \
         patch.object(slaytlar, "_kaynak_adi", return_value="NTV"), \
         patch.object(gorsel_denetim, "en_iyi_gorseli_sec", side_effect=sahte_vision):
        foto, kaynak = slaytlar._en_iyi_haber_gorseli(haber, ayarlar["gorsel"], con=None, ayarlar=ayarlar)

    assert kaynak == "NTV"
    assert foto.size == (2140, 1200)
    assert vision_cagrilari == [["HABERTÜRK"], ["NTV"]]
