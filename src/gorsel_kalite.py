"""
gorsel_kalite.py — Görsel Kalite, Netlik ve Çözünürlük Denetim Motoru.

Bu modül, Instagram Feed (1080x1350, 4:5) ve Story/Reels (1080x1920, 9:16) formatlarında
kullanılacak tüm fotoğrafların piksel yoğunluğunu, netliğini ve kalitesini denetler.

Temel Kurallar:
  1. Asla dikey kırpmada dijital büyütme (upscale) ile piksellenen fotoğraf kullanılmaz.
  2. Sahte büyütülmüş (yapay 1080p), bulanık veya düşük bitrate'li TV ekran görüntüleri
     Laplacian varyans filtresi ile elenir.
  3. Minimum dosya ve piksel yoğunluğu karşılanmayan görseller reddedilerek bir sonraki
     katmana (HD Web Basın Fotoğrafı, Wikimedia 4K, Pexels 4K veya AI) geçilir.
"""

from __future__ import annotations

import logging
from typing import Any
from PIL import Image, ImageChops, ImageFilter, ImageStat

log = logging.getLogger(__name__)

# Minimum kabul edilebilir netlik (Laplacian varyansı)
ASGARI_NETLIK_PUANI = 35.0

# 4:5 ve 9:16 için asgari hedef ölçüler
HEDEF_GENISLIK = 1080
HEDEF_YUKSEKLIK_FEED = 1350
HEDEF_YUKSEKLIK_STORY = 1920


def kirpma_olcegi_hesapla(
    genislik: int,
    yukseklik: int,
    hedef_g: int = HEDEF_GENISLIK,
    hedef_y: int = HEDEF_YUKSEKLIK_FEED,
) -> float:
    """
    Fotoğraf hedef dikey orana (örn. 4:5 veya 9:16) merkezden kırpıldığında,
    kırpılan alanın hedef tuvale göre gerçek piksel ölçeğini (yoğunluğunu) hesaplar.
    """
    if genislik <= 0 or yukseklik <= 0:
        return 0.0

    hedef_oran = hedef_g / hedef_y
    foto_oran = genislik / yukseklik

    if foto_oran > hedef_oran:
        # Fotoğraf yatay: yanlardan kırpılacak, yükseklik belirleyici
        kirpilan_genislik = yukseklik * hedef_oran
        kirpilan_yukseklik = yukseklik
    else:
        # Fotoğraf dikey: alttan/üstten kırpılacak, genişlik belirleyici
        kirpilan_genislik = genislik
        kirpilan_yukseklik = genislik / hedef_oran

    olcek = min(kirpilan_genislik / hedef_g, kirpilan_yukseklik / hedef_y)
    return round(olcek, 3)


def netlik_puani(img: Image.Image) -> float:
    """
    Pillow tabanlı Laplacian kenar varyansı ile görselin gerçek netlik ve keskinliğini ölçer.
    Yapay olarak büyütülmüş, bulanık veya aşırı sıkıştırılmış görseller düşük puan alır.
    Dar alan derinlikli (bokeh arka planlı) basın portrelerinde net özneyi korumak için
    genel varyans ile merkez/üst-merkez odak bölgelerinin keskinliğini birlikte değerlendirir.
    """
    try:
        w, h = img.size
        if max(w, h) > 1000:
            oran = 1000.0 / max(w, h)
            test_img = img.resize((int(w * oran), int(h * oran)), Image.BILINEAR)
        else:
            test_img = img

        gray = test_img.convert("L")
        edges = gray.filter(ImageFilter.FIND_EDGES)
        stat = ImageStat.Stat(edges)
        varyans = float(stat.var[0]) if stat.var else 0.0

        tw, th = edges.size
        if tw >= 90 and th >= 90:
            gw, gh = tw // 3, th // 3
            odak_puanlari = []
            for r in (0, 1):
                for c in (0, 1, 2):
                    hucre = edges.crop((c * gw, r * gh, (c + 1) * gw, (r + 1) * gh))
                    h_stat = ImageStat.Stat(hucre)
                    h_var = float(h_stat.var[0]) if h_stat.var else 0.0
                    katsayi = 0.68 if c == 1 else 0.55
                    odak_puanlari.append(h_var * katsayi)
            if odak_puanlari:
                varyans = max(varyans, max(odak_puanlari))

        return float(varyans)
    except Exception as e:
        log.debug("Netlik puanı hesaplanamadı: %s", e)
        return 100.0


def gorsel_kalite_denetle(
    img: Image.Image,
    dosya_boyutu_kb: float = 0.0,
    hedef_g: int = HEDEF_GENISLIK,
    hedef_y: int = HEDEF_YUKSEKLIK_FEED,
    asgari_olcek: float = 0.39,
    asgari_netlik: float = ASGARI_NETLIK_PUANI,
) -> tuple[bool, str]:
    """
    Görselin yayın kalitesi standartlarını karşılayıp karşılamadığını denetler.
    Döner: `(uygun_mu, aciklama)`
    """
    w, h = img.size

    # 1. Asgari Mutlak Boyut Denetimi (16:9 HD 1200x675 / 1280x720 / 1920x1080 ve dikey portreleri kapsar)
    if (w < 800 or h < 450) and not (w >= 600 and h >= 600):
        return False, f"Mutlak çözünürlük çok düşük: {w}x{h} px (asgari 800x450 px gerekli)"

    # 2. Dikey Kırpma Piksel Yoğunluğu (Crop Density)
    olcek = kirpma_olcegi_hesapla(w, h, hedef_g, hedef_y)
    if olcek < asgari_olcek:
        return (
            False,
            f"Dikey kırpmada aşırı piksel kaybı ({olcek}x < {asgari_olcek}x, {w}x{h} px)",
        )

    # 3. Dosya Boyutu ve Bitrate Denetimi
    piksel_mp = (w * h) / 1_000_000.0
    if dosya_boyutu_kb > 0:
        if piksel_mp >= 1.5 and dosya_boyutu_kb < 70:
            return False, f"Aşırı JPEG sıkıştırma artefaktı ({dosya_boyutu_kb:.1f} KB / {piksel_mp:.1f} MP)"

    # 4. Laplacian Netlik ve Keskinlik Denetimi
    puan = netlik_puani(img)
    if puan < asgari_netlik:
        return False, f"Görsel bulanık veya yapay büyütülmüş (Netlik puanı: {puan:.1f} < {asgari_netlik})"

    # 5. Belge / Tablo / Taranmış İlan Formu Denetimi (Scanned Document Filter)
    try:
        stat_hsv = ImageStat.Stat(img.convert("HSV"))
        stat_l = ImageStat.Stat(img.convert("L"))
        sat_mean = stat_hsv.mean[1] if len(stat_hsv.mean) > 1 else 100.0
        lum_mean = stat_l.mean[0] if stat_l.mean else 100.0
        if sat_mean < 15.0 and lum_mean > 175.0:
            return (
                False,
                f"Görsel bir belge/tablo taraması veya düz beyaz zeminli metin belgesi (Doygunluk: {sat_mean:.1f}, Parlaklık: {lum_mean:.1f})",
            )
    except Exception as e:
        log.debug("Belge denetiminde hata: %s", e)

    return True, f"Kalite onaylandı (Ölçek: {olcek}x, Netlik: {puan:.1f}, {w}x{h} px)"


def kristal_netlestir(img: Image.Image) -> Image.Image:
    """
    Fotoğrafa ince, haloesuz ve doğal editoryal keskinlik kazandırır.
    Yüksek percent (105+) ve düşük threshold (<4) JPEG bloklarını ve cildi
    piksellendirdiği için tek geçişte nazik parametrelerle uygulanır.
    """
    return img.filter(ImageFilter.UnsharpMask(radius=0.8, percent=45, threshold=4))


def yapay_buyutme_suphesi(img: Image.Image) -> bool:
    """
    Yüksek boyutlu görünen (örn. 1920x1080) ama kaynakta küçük thumbnail'den
    büyütüldüğü için basamak/piksel blokları taşıyan görselleri tespit eder.

    Sert eleme yerine kardeş kaynak (örn. NTV/AA/Sözcü temiz HD) aramasını
    tetiklemek ve varsa temiz adayı öne geçirmek için kullanılır.
    """
    try:
        w, h = img.size
        if w < 1200 or h < 600:
            return False
        g = img.convert("L")
        merkez = g.crop((w // 4, h // 6, 3 * w // 4, 2 * h // 3))
        mw, mh = merkez.size
        if mw < 30 or mh < 30:
            return False

        e_full = ImageStat.Stat(merkez.filter(ImageFilter.FIND_EDGES)).mean[0]
        if e_full <= 0.2:
            return False
        up = merkez.resize(
            (max(1, mw // 3), max(1, mh // 3)), Image.BILINEAR
        ).resize((mw, mh), Image.BILINEAR)
        d_mean = ImageStat.Stat(ImageChops.difference(merkez, up)).mean[0]
        if d_mean <= 0.3:
            return False
        detay_orani = d_mean / e_full

        d1 = ImageChops.difference(
            merkez.crop((1, 0, mw, mh)),
            merkez.crop((0, 0, mw - 1, mh)),
        )
        ikiz = d1.point(lambda v: 255 if v <= 1 else 0)
        sicrama = d1.point(lambda v: 255 if v >= 5 else 0)
        basamak_img = ImageChops.darker(
            ikiz.crop((0, 0, mw - 2, mh)),
            sicrama.crop((1, 0, mw - 1, mh)),
        )
        basamak = (ImageStat.Stat(basamak_img).mean[0] / 255.0) if basamak_img else 0.0
        return basamak >= 0.025 or detay_orani < 0.34
    except Exception as e:
        log.debug("Yapay büyütme denetimi başarısız: %s", e)
        return False
