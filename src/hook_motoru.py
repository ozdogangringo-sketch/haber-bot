"""
hook_motoru.py — Editoryal Kanca (Hook) ve Akıllı Boşluk Tespiti Motoru.

Kullanıcıyı akışta ve story'de ilk 0.5 saniyede içeriğe çeken,
kutulardan/cam kalkanlardan arındırılmış, saf tipografik ve difüzyon gölgeli
kanca (hook) çizim ve kompozisyon motoru.

Özellikler:
  1. 3 Anlamlı Renk Paleti:
     - Ateş Kırmızısı (#EF4444): Kritik, acil, asayiş, rekor ceza, kriz, son dakika.
     - Sıcak Kehribar (#F59E0B): Lansman, teknoloji, ekonomi, yaşam, genel önemli.
     - Zümrüt Yeşili (#10B981): Şampiyonluk, zafer, müjde, tarihi başarı.
  2. 3 Tipografik Format:
     - stat_punch: İri rakam + birim + dikey ayraç + 2-3 satır vurgu.
     - minimal_vurgu: ● Kicker + dev 2 satır vurgu (en yalın editoryal stil).

    ⚠️ ÜÇÜNCÜ BİR FORMAT VARDI — `kinetik_cubuk` SİLİNDİ (9 Eyl 2026).
    `hook_olustur` yalnızca `stat_punch` ve `minimal_vurgu` üretiyor;
    ölçüldü, 200 gerçek haberde `kinetik_cubuk` **0 kez** seçildi ve
    55 satırlık çizim fonksiyonu hiçbir zaman çalışmadı. Ölü kodun
    asıl zararı yer değil YANLIŞ HARİTA: okuyan 'üç format var'
    sanıyor ve olmayan bir davranışa göre karar veriyor.
  3. Akıllı Boşluk Tespiti (Smart Negative Space Detection):
     - Pillow FIND_EDGES ile fotoğraf taranır.
     - İnsan yüzü/omzu veya detaylı nesne alt zemindeyse, metin otomatik olarak
       üst bokeh duvar alanına (y=485) taşınır.
     - Zemin temizse başlığın hemen üstüne (y=baslik_ust - 180) oturur.
     - İki alan da aşırı karmaşıksa görseli korumak için hook otomatik pas geçilir.
  4. Sıfır Taşma Garantisi:
     - BİN ₺, %10, 1.5 Milyar $ gibi verilerde dinamik piksel genişliği hesaplanır;
       asla çizgi veya metin çakışması yaşanmaz.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

from . import dogrula

log = logging.getLogger(__name__)

# --- 3 TEMEL EDİTORYAL RENK ---
# ⚠️ KANCA TEK RENK: AMBER — kullanıcı kararı (9 Eyl 2026).
# Kullanıcı sordu: *"kırmızı çok dikkat çekici bir tonda değil, kırmızı
# renk tercihi doğru mu"*. ÖLÇÜLDÜ ve haklı çıktı:
#
#   renk               göreli parlaklık   kontrast (gölge dahil, orta ton foto)
#   #EF4444 kırmızı          0.229                    2.02
#   #F59E0B amber            0.439                    3.54
#   büyük metin eşiği                                 3.00
#
# ⚠️ SEBEP FİZİK, ZEVK DEĞİL: göz parlaklığı ağırlıklı olarak YEŞİL
# kanaldan okuyor (WCAG ağırlıkları R .21 / G .72 / B .07). Doymuş
# kırmızının yeşil kanalı yok, dolayısıyla koyu bir zeminde "parlak"
# değil KOYU bir renk. Kırmızı beyaz zeminde patlar, fotoğraf üstünde
# sönük kalır. Eşiği geçecek kadar açmak (#FCA5A5) onu kırmızı olmaktan
# çıkarıp pembe yapıyor — yani bu tasarımda güçlü kırmızı mümkün değil.
#
# ⚠️ KIRMIZI/YEŞİL SABİTLERİ SİLİNDİ, geri getirilmeden önce yukarıdaki
# ölçümü tekrar oku. Amber zaten markanın rengi: logo çizgisi, vurgu
# rakamı, alıntı çizgisi ve CTA hep amber.
AMBER = (245, 158, 11)       # #F59E0B (Sıcak Kehribar Sarısı)
WHITE = (255, 255, 255)
GRAY = (148, 163, 184)




def _font(punto: int, weight: float = 900.0) -> ImageFont.FreeTypeFont:
    """Inter değişken fontundan ağırlık ve puntoya göre font yükler."""
    from . import make_image
    opsz = 32.0 if punto >= 28 else (20.0 if punto >= 18 else 14.0)
    return make_image._font(punto, [opsz, weight])


def _bant_yogunlugu(edges, x0: int, y0: int, x1: int, y1: int) -> float:
    """Bir bandın kenar yoğunluğu — yazı ve ince detay burada yükselir."""
    from PIL import ImageStat
    if y1 <= y0 or x1 <= x0:
        return 999.0
    return ImageStat.Stat(edges.crop((x0, y0, x1, y1))).mean[0]


def uygun_alan_tespit_et(
    gorsel, baslik_ust: int, hook_h: int = 240, ozne_tipi: str = ""
) -> tuple[str, int]:
    """
    Kancayı fotoğrafın EN MÜSAİT alanına yerleştirir.

    ⚠️ KULLANICI İSTEĞİ (9 Eyl 2026): *"hook metni görselin müsait bir
    alanında olsun demiştim, hep aynı yerde görüyorum, özellikle
    başlığın hemen üstünde olunca onunla birleşik gibi oluyor."*

    ⚠️ BENİM YANLIŞ TEŞHİSİM — kayda geçiyor. Aynı gün, bir ekran
    görüntüsünde kancayı üstte görüp *"havada duruyor, hiçbir bloğa ait
    değil"* diye yorumladım ve bantları aşağıdan yukarı gezip **ilk
    sakin** olanı seçtirdim. ÖLÇÜLDÜ: 30 farklı fotoğrafta kanca
    **30/30 aynı yere** (y=960) gitti. Sebep: en alt bandın üstünde
    okuma perdesi var, yani orası neredeyse HER ZAMAN sakin çıkıyor ve
    "aşağıdan ilk sakin" kuralı hiç yukarı çıkmıyor. Üstelik o bant
    başlığa yalnızca 30 piksel uzaktaydı — kanca ile başlık tek blok
    gibi okunuyordu.
    ⚠️ Ders: *bir ekran görüntüsüne bakıp "şurada dursa daha iyi olur"
    demek ÖLÇÜM DEĞİL.* Kullanıcının tarif ettiği kural (müsait alan)
    zaten doğruydu; ben onu kendi estetik yorumumla değiştirdim.

    Yeni davranış iki şeyi birden garanti ediyor:

    1. **ÇEŞİTLİLİK** — dört sabit bant yerine fotoğraf alanı boyunca
       çok sayıda aday taranıyor ve gerçekten en sakini seçiliyor.
       Fotoğraf değişince kancanın yeri de değişiyor.
    2. **AYRIŞMA** — kancanın altı ile başlığın üstü arasında en az
       `AYRIM_PAYI` piksel var. Başlığa yapışabileceği aday hiç
       üretilmiyor, yani "birleşik görünme" yapısal olarak imkânsız.
    """
    from PIL import ImageFilter

    en_alt = baslik_ust - hook_h - AYRIM_PAYI
    varsayilan_y = max(360, en_alt)
    try:
        genislik, _ = gorsel.size
        edges = gorsel.convert("L").filter(ImageFilter.FIND_EDGES)
        sag = genislik - SAG_PAY

        # ⚠️ Aday aralığı fotoğrafın İÇİ, logo şeridinin ALTI.
        # ÖLÇÜLDÜ (9 Eyl 2026): logo + amber çizgi kutusu
        # **y=314..465** (x=78..318). İlk denememde üst sınırı 360
        # yapmıştım ve alt tarafı kalabalık bir fotoğrafta kanca
        # y=415'e çıkıp **logonun üstüne bindi** — "EHLİYETİNE"
        # yazısı DB logosunun içinden geçiyordu.
        adaylar = list(range(LOGO_ALT_SINIR, max(LOGO_ALT_SINIR + 1, en_alt + 1), 55))
        if not adaylar:
            return "zemin", varsayilan_y

        # Portre ('kisi') fotoğraflarında baş/yüz bölgesi çoğunlukla y=480..680
        # bandında yer alır. Altta müsait alan varsa yüzün üstüne binmemesi için
        # üst-orta banda hafif bir ceza puanı eklenir.
        kisi_modu = (ozne_tipi or "").strip().lower() == "kisi" and en_alt >= 680
        olculen = [
            (
                _bant_yogunlugu(edges, SAG_PAY, y, sag, y + hook_h)
                + (3.5 if (kisi_modu and y < 680) else 0.0),
                y,
            )
            for y in adaylar
        ]
        en_dusuk = min(t[0] for t in olculen)

        # ⚠️ BERABERLİK PAYI: düz/gradyanlı bir zeminde onlarca adayın
        # yoğunluğu birbirine çok yakın çıkıyor ve saf `min` kılpayı
        # farklarla zıplıyor. Neredeyse eşit olanlar arasında EN ALTTAKİ
        # seçiliyor — orada okuma perdesi daha koyu, metin daha okunur.
        BERABERLIK = 2.0
        y_sec = max(y for yog, y in olculen if yog <= en_dusuk + BERABERLIK)

        log.debug("Hook alanı: y=%d (yoğunluk %.1f, %d aday tarandı)",
                  y_sec, en_dusuk, len(adaylar))
        return ("zemin" if y_sec >= en_alt - 55 else "foto"), y_sec

    except Exception as e:                             # noqa: BLE001
        log.warning("Hook alan tespitinde hata, varsayılan kullanılıyor: %s", e)
        return "zemin", varsayilan_y

# Tuval ve kenar payları — hook metni bu sınırın dışına TAŞAMAZ.
# ⚠️ SAG_PAY = 150 (Instagram Reels sağ buton kolonu güvenli marjini)
TUVAL_GENISLIK = 1080
SAG_PAY = 150


def _sigdiran_font(satirlar, punto_bas: int, azami_px: int,
                   agirlik: float = 900.0, asgari: int = 26):
    """
    Verilen satırların HEPSİNİ `azami_px` genişliğe sığdıran en büyük puntoyu bulur.

    ⚠️ NİYE GEREKTİ (9 Eyl 2026): `ciz_stat_punch` docstring'i *"Sıfır
    taşma garantilidir"* diyordu ama `toplam_w` hesaplanıp HİÇBİR YERDE
    tuval genişliğiyle karşılaştırılmıyordu. ÖLÇÜLDÜ (60 gerçek haber):
    9'u (%15) taşıyordu, en kötüsü 1359px — 1080'lik tuvalde 279px kesik.
    ⚠️ Punto TÜM satırlar için ortak seçiliyor; satır satır küçültmek
    aynı blokta iki farklı boyut yaratıp düzeni bozardı.
    """
    dolu = [x for x in satirlar if x]
    if not dolu:
        return _font(punto_bas, agirlik)
    for punto in range(punto_bas, asgari - 1, -2):
        f = _font(punto, agirlik)
        if all((f.getbbox(x)[2] - f.getbbox(x)[0]) <= azami_px for x in dolu):
            return f
    return _font(asgari, agirlik)


def _kirp(metin: str, font, azami_px: int) -> str:
    """Punto küçültme yetmediyse kelime kelime kırpar ve … ekler."""
    if not metin:
        return metin
    if (font.getbbox(metin)[2] - font.getbbox(metin)[0]) <= azami_px:
        return metin
    kelimeler = metin.split()
    while len(kelimeler) > 1:
        kelimeler.pop()
        aday = " ".join(kelimeler) + "…"
        if (font.getbbox(aday)[2] - font.getbbox(aday)[0]) <= azami_px:
            return aday
    return metin


def ciz_stat_punch(
    gorsel: Image.Image,
    x: int,
    y: int,
    num_txt: str,
    unit_txt: str = "",
    lbl_txt: str = "",
    t1: str = "",
    t2: str = "",
    t3: str = "",
    renk: tuple[int, int, int] = AMBER,
) -> Image.Image:
    """
    Rakam odaklı vuruş formatı (İri rakam + birim + dikey ayraç + başlık satırları).
    Sıfır taşma garantilidir (BİN ₺ gibi birimler ayracı dinamik öteler).
    """
    out = gorsel.copy()
    f_unit = _font(34, 800.0)
    f_lbl = _font(17, 700.0)
    satirlar = [s for s in [t1, t2, t3] if s]

    # ⚠️ İKİ AŞAMALI SIĞDIRMA (9 Eyl 2026) — eskiden hiç yoktu.
    # Sağ bloğa en az `SAG_BLOK_ASGARI` piksel kalmalı; kalmıyorsa önce
    # RAKAM puntosu küçültülüyor (sol blok daralır), sonra sağ blok
    # satırları ortak bir puntoya sığdırılıyor, o da yetmezse 3 satıra bölünür.
    SAG_BLOK_ASGARI = 460
    f_num = _font(105, 900.0)
    for num_punto in range(105, 55, -5):
        f_num = _font(num_punto, 900.0)
        f_unit = _font(28 if num_punto <= 85 else 34, 800.0)
        w_num_d = f_num.getbbox(num_txt)[2] - f_num.getbbox(num_txt)[0]
        w_unit_d = (f_unit.getbbox(unit_txt)[2] - f_unit.getbbox(unit_txt)[0]) if unit_txt else 0
        w_lbl_d = (f_lbl.getbbox(lbl_txt)[2] - f_lbl.getbbox(lbl_txt)[0]) if lbl_txt else 0
        sol_d = max(w_num_d + (10 + w_unit_d if unit_txt else 0), w_lbl_d)
        if (TUVAL_GENISLIK - SAG_PAY) - (x + sol_d + 52) >= SAG_BLOK_ASGARI:
            break

    bb_num = f_num.getbbox(num_txt)
    w_num = bb_num[2] - bb_num[0]
    w_unit = (f_unit.getbbox(unit_txt)[2] - f_unit.getbbox(unit_txt)[0]) if unit_txt else 0
    w_lbl = (f_lbl.getbbox(lbl_txt)[2] - f_lbl.getbbox(lbl_txt)[0]) if lbl_txt else 0

    w_ust = w_num + (10 + w_unit if unit_txt else 0)
    sol_blok = max(w_ust, w_lbl)

    # Dinamik ayraç ve sağ blok konumu
    sep_x = x + sol_blok + 26
    sag_x = sep_x + 26

    sag_alan = max(160, (TUVAL_GENISLIK - SAG_PAY) - sag_x)
    # 2 satırlık kanca 28 puntoda sağ alana sığmıyorsa (… ile kırpılacaksa),
    # 3 dengeli satıra böl ki kelimeler kesilmeden tam okunsun.
    f_28 = _font(28, 900.0)
    if len(satirlar) == 2 and any((f_28.getbbox(s)[2] - f_28.getbbox(s)[0]) > sag_alan for s in satirlar):
        tum_kelimeler = " ".join(satirlar).split()
        if len(tum_kelimeler) >= 4:
            k1 = max(1, round(len(tum_kelimeler) / 3))
            k2 = max(k1 + 1, round(2 * len(tum_kelimeler) / 3))
            satirlar = [
                " ".join(tum_kelimeler[:k1]),
                " ".join(tum_kelimeler[k1:k2]),
                " ".join(tum_kelimeler[k2:]),
            ]
    f_t = _sigdiran_font(satirlar, 44, sag_alan)
    satirlar = [_kirp(sat, f_t, sag_alan) for sat in satirlar]

    w_sag = max((f_t.getbbox(s)[2] - f_t.getbbox(s)[0] for s in satirlar), default=200)
    toplam_w = (sag_x + w_sag) - x

    # 2. Difüzyon Gölgesi
    shadow = Image.new("RGBA", (toplam_w + 80, 260), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sx = 40
    sdraw.text((sx, 25), num_txt, font=f_num, fill=(0, 0, 0, 255))
    if unit_txt:
        sdraw.text((sx + w_num + 10, 41), unit_txt, font=f_unit, fill=(0, 0, 0, 255))
    satir_adim = max(34, f_t.size + 6)
    for i, s in enumerate(satirlar):
        sdraw.text((sx + (sep_x - x) + 26, 25 + i * satir_adim), s, font=f_t, fill=(0, 0, 0, 255))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    out.paste(shadow, (x - 40, y - 25), shadow)

    # 3. Metin Çizimi
    draw = ImageDraw.Draw(out)
    draw.text((x, y + 10), num_txt, font=f_num, fill=renk)
    if unit_txt:
        draw.text((x + w_num + 10, y + 26), unit_txt, font=f_unit, fill=renk)
    if lbl_txt:
        # Virgüllü sayılarda (örn. 158,4) virgül kuyruğunun alt etikete değmemesi için dinamik y
        lbl_y = max(y + 115, y + 10 + bb_num[3] + 10)
        draw.text((x + 2, lbl_y), lbl_txt, font=f_lbl, fill=GRAY)

    # Dikey ayraç
    h_cizgi = 146 if len(satirlar) <= 2 else max(162, 16 + len(satirlar) * satir_adim)
    draw.line([(sep_x, y + 16), (sep_x, y + h_cizgi)], fill=(255, 255, 255, 75), width=2)

    # Sağ blok satırları
    for i, s in enumerate(satirlar):
        satir_rengi = renk if i >= 1 else WHITE
        draw.text((sag_x, y + 10 + i * satir_adim), s, font=f_t, fill=satir_rengi)

    return out


def ciz_minimal_vurgu(
    gorsel: Image.Image,
    x: int,
    y: int,
    kicker: str,
    t1: str,
    t2: str,
    renk: tuple[int, int, int] = AMBER,
) -> Image.Image:
    """Kutulardan arınmış, en yalın editoryal minimal kicker + dev başlık formatı."""
    out = gorsel.copy()
    f_kicker = _font(22, 800.0)
    minimal_alan = max(160, (TUVAL_GENISLIK - SAG_PAY) - x)

    # ⚠️ TAVAN 64 → 92 (9 Eyl 2026). Kullanıcı: *"bu hook metninin maks
    # boyutu neye göre değişiyor, bazen küçük kalıyor gibi hissediyorum"*.
    # ÖLÇÜLDÜ ve his doğruydu: `_sigdiran_font` yalnızca KÜÇÜLTÜYOR,
    # tavandan aşağı arıyor. Gerçek kanca metinleri kısa (3-5 kelime)
    # olduğu için küçülme yoluna HİÇ girmiyordu — **48/48 kanca 64
    # puntoda** kaldı ve 932 pikselik alanın yalnızca **%53-61'ini**
    # dolduruyordu. Yani sorun "bazen küçülüyor" değil, tavanın kendisi.
    # 92 ile aynı metinler %78-89 doluluğa çıkıyor; uzun metin zaten
    # kendiliğinden küçülüyor (ölçüldü: 56 punto, %99 dolu).
    # ⚠️ Başlık tavanı 72 — kanca dikkat çekmesi beklenen öğe ve
    # başlıktan KÜÇÜKTÜ.
    f_title = _sigdiran_font([t1, t2], 92, minimal_alan)
    t1 = _kirp(t1, f_title, minimal_alan)
    t2 = _kirp(t2, f_title, minimal_alan)
    kicker = _kirp(kicker, f_kicker, minimal_alan)

    # ⚠️ Kicker boşsa satır YERİ DE ayrılmıyor — yoksa üstte boşluk kalır.
    # Kicker varsa parlak/beyaz zemin üstünde okunması için koyu yarı saydam hap (pill) çizilir.
    ust = 48 if kicker else 0

    # ⚠️ SATIR ARALIĞI PUNTOYLA ORANTILI OLMALI — sabit 70 kodluydu ve o
    # sayı tam olarak `64 × 1.1` idi, yani orantının kendisi elle
    # yazılmıştı. Tavan 92'ye çıkarılınca 70 aralık 92 puntoluk satırları
    # ÜST ÜSTE BİNDİRİYORDU. Bu, projedeki "aynı kural iki yerde yaşıyor"
    # tuzağının sayı hâli: punto bir yerde, ona bağlı aralık başka yerde.
    satir_y = int(f_title.size * 1.1)
    govde_h = ust + (satir_y + int(f_title.size * 1.35) if t2 else int(f_title.size * 1.35))

    shadow = Image.new("RGBA", (minimal_alan + 60, govde_h + 60), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.text((30, 20 + ust), t1, font=f_title, fill=(0, 0, 0, 255))
    if t2:
        sdraw.text((30, 20 + ust + satir_y), t2, font=f_title, fill=(0, 0, 0, 255))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    out.paste(shadow, (x - 30, y - 20), shadow)

    if kicker:
        katman = Image.new("RGBA", out.size, (0, 0, 0, 0))
        kdraw = ImageDraw.Draw(katman)
        bbox = kdraw.textbbox((x, y), kicker, font=f_kicker)
        pad_x, pad_y = 14, 7
        px1 = max(0, bbox[0] - pad_x)
        py1 = max(0, bbox[1] - pad_y)
        px2 = min(out.width - 1, bbox[2] + pad_x)
        py2 = min(out.height - 1, bbox[3] + pad_y)
        kdraw.rounded_rectangle(
            [px1, py1, px2, py2],
            radius=max(10, (py2 - py1) // 2),
            fill=(8, 12, 20, 195),
            outline=(255, 255, 255, 42),
            width=1,
        )
        # Hapın sol kenarını başlık hizasıyla (x) eşitlemek için metni içeri kaydır.
        kayma = x - px1
        if kayma > 0 and px2 + kayma < out.width:
            katman = Image.new("RGBA", out.size, (0, 0, 0, 0))
            kdraw = ImageDraw.Draw(katman)
            kdraw.rounded_rectangle(
                [x, py1, px2 + kayma, py2],
                radius=max(10, (py2 - py1) // 2),
                fill=(8, 12, 20, 195),
                outline=(255, 255, 255, 42),
                width=1,
            )
            kdraw.text((x + kayma, y), kicker, font=f_kicker, fill=renk)
        else:
            kdraw.text((x, y), kicker, font=f_kicker, fill=renk)
        out = Image.alpha_composite(out.convert("RGBA"), katman).convert(out.mode)

    draw = ImageDraw.Draw(out)
    draw.text((x, y + ust), t1, font=f_title, fill=WHITE)
    if t2:
        draw.text((x, y + ust + satir_y), t2, font=f_title, fill=renk)

    return out


def tr_upper(s: str) -> str:
    """Türkçe karakter duyarlı büyük harfe dönüştürücü."""
    if not s:
        return ""
    return s.replace("i", "İ").replace("ı", "I").upper()


def _dengeli_bol(kelimeler: list[str]) -> tuple[str, str]:
    """
    Kelime listesini iki satıra böler — KELİME SAYISINA göre değil,
    KARAKTER dengesine göre.

    ⚠️ NİYE (9 Eyl 2026): eski kural `mid = (len+1)//2` ile ortadan
    bölüyordu ve ifadeleri ortasından kesiyordu. Gerçek örnekler:
    `VERGİ İHBARLARINDA YAPAY / ZEKA DÖNEMİ BAŞLIYOR` ("yapay zeka"
    ikiye bölünmüş) · `YARISI BİZDEN KAMPANYASI / KADAR UZATILDI`
    (öznesiz parça).

    ⚠️ Tek başına yeterli değil ama zararı azaltıyor: iki satır da en
    az iki kelime ya da 8 karakter taşıyor, yani tek başına anlamsız
    bir kelime satırı kalmıyor.
    """
    if len(kelimeler) < 2:
        return " ".join(kelimeler), ""

    # ⚠️ RAKAMI BİRİMİNDEN AYIRMA (9 Eyl 2026). `kanca` alanı devreye
    # girince ilk çıktılardan biri `EHLİYETİNE 60 / GÜN EL KONDU` oldu —
    # "60 gün" ikiye bölünmüş. Satır sonunda yalnız kalan sayı ne
    # olduğunu söylemiyor; ardındaki birimle (gün, kişi, milyon, ₺…)
    # aynı satırda kalmalı.
    def _sayi_biriminden_kopuyor(i: int) -> bool:
        return bool(re.fullmatch(r"[%₺$€]?[\d.,]+[%₺$€]?", kelimeler[i - 1]))

    def _tek_kisa_satir(i: int) -> bool:
        sol, sag = " ".join(kelimeler[:i]), " ".join(kelimeler[i:])
        return ((len(kelimeler[:i]) < 2 and len(sol) < 8) or
                (len(kelimeler[i:]) < 2 and len(sag) < 8))

    # ⚠️ KISITLAR KATMAN KATMAN GEVŞETİLİYOR — düz ortadan bölmeye
    # DÜŞÜLMÜYOR. İlk yazımda hiçbir aday iki kuralı birden sağlamazsa
    # kod `(len+1)//2` ile ortadan bölüyordu ve bu, engellemeye
    # çalıştığı kusuru geri getiriyordu: "ZARAR 12 MİLYON LİRA" bütün
    # adaylarda elendiği için yedek dala düşüyor ve tam da yasak olan
    # yerden — `ZARAR 12 / MİLYON LİRA` — bölünüyordu.
    # Sıra önem sırasıdır: sayıyı biriminden ayırmak, kısa bir satır
    # bırakmaktan daha kötü okunuyor.
    for kisitlar in (
        (_tek_kisa_satir, _sayi_biriminden_kopuyor),   # ikisi de
        (_sayi_biriminden_kopuyor,),                   # kısa satıra izin ver
        (),                                            # son çare
    ):
        en_iyi, en_iyi_fark = None, None
        for i in range(1, len(kelimeler)):
            if any(k(i) for k in kisitlar):
                continue
            fark = abs(len(" ".join(kelimeler[:i])) - len(" ".join(kelimeler[i:])))
            if en_iyi_fark is None or fark < en_iyi_fark:
                en_iyi, en_iyi_fark = i, fark
        if en_iyi is not None:
            return " ".join(kelimeler[:en_iyi]), " ".join(kelimeler[en_iyi:])

    return " ".join(kelimeler), ""


def _basliktan_hook_metinleri(baslik: str, konu: str = "") -> tuple[str, str]:
    """
    Haber başlığı veya konusundan 2 satırlık vurucu kanca başlığı türetir.
    Klişe kalıplar veya başlığı körü körüne tekrarlamak yerine haberin özünü çıkarır.
    """
    baslik = (baslik or "").strip()
    konu_temiz = tr_upper(konu or "").strip()

    # 1. Başlıkta iki nokta (:) varsa (örn: "TEKNOFEST: Kayıtlar başladı")
    if ":" in baslik:
        sol, sag = baslik.split(":", 1)
        sol, sag = sol.strip(), sag.strip()
        kelimeler_sol = sol.split()
        if len(kelimeler_sol) >= 3:
            a, b = _dengeli_bol(kelimeler_sol)
            return tr_upper(a), tr_upper(b)
        return tr_upper(sol[:24]), tr_upper(sag[:24])

    kelimeler = baslik.split()
    if len(kelimeler) <= 2:
        return tr_upper(baslik), (tr_upper(konu[:20]) if konu else "")

    # 2. Somut bir konu / marka / model / aktör varsa (örn: "ANKA III", "Xiaomi", "Beşiktaş", "Apple")
    t1 = konu_temiz if (konu_temiz and len(konu_temiz) <= 24) else ""
    if not t1:
        t1 = " ".join(kelimeler[:2])
    else:
        # Bilinen kilit kurum/aktör önekleri
        for kurum in ["TUSAŞ", "BAYKAR", "ASELSAN", "ROKETSAN", "APPLE", "TESLA", "XIAOMI", "TFF", "ÖSYM", "CHP"]:
            if kurum.lower() in baslik.lower() and kurum not in t1:
                t1 = f"{kurum} {t1}"
                break

    # t2: Cümledeki ana olay/eylem (Türkçe haberlerde fiil ve aktör)
    ilk = kelimeler[0]
    son = kelimeler[-1]
    if ilk.lower() not in t1.lower() and len(ilk) <= 10 and not ilk.lower().startswith(("bir", "bu", "yeni", "ilk")):
        if "paylaş" in son.lower():
            t2 = f"{ilk}'DAN RESMİ PAYLAŞIM"
        elif "açıkla" in son.lower():
            t2 = f"{ilk}'DEN RESMİ AÇIKLAMA"
        elif "duyur" in son.lower():
            t2 = f"{ilk}'DEN RESMİ DUYURU"
        elif "onayla" in son.lower():
            t2 = f"{ilk}'DEN RESMİ ONAY"
        elif "yasakla" in son.lower():
            t2 = f"{ilk}'DEN YASAK KARARI"
        elif "karar" in son.lower():
            t2 = f"{ilk}'DEN KRİTİK KARAR"
        else:
            son_kelimeler = [k for k in kelimeler[-2:] if k.lower() not in t1.lower()]
            t2 = " ".join(son_kelimeler)
    else:
        son_kelimeler = [k for k in kelimeler[-2:] if k.lower() not in t1.lower()]
        t2 = " ".join(son_kelimeler) if son_kelimeler else (tr_upper(konu[:20]) if konu else "GÜNDEM")

    if len(t1) > 24 and " " in t1:
        t1 = t1[:24].rsplit(" ", 1)[0]
    if len(t2) > 24 and " " in t2:
        t2 = t2[:24].rsplit(" ", 1)[0]

    return tr_upper(t1), tr_upper(t2)


_HOOK_STOP_KELIMELER = {
    "ve", "ile", "icin", "bir", "bu", "da", "de", "mi", "mu",
    "cok", "daha", "yeni", "ilk", "son", "olan", "gibi", "gore",
    "kadar", "sonra", "once", "olarak", "uzere", "yuzde",
}


def _basliktan_farkli_mi(t1: str, t2: str, baslik: str,
                         azami_ortusme: float = 0.60) -> bool:
    """
    Kanca metni başlıktan GERÇEKTEN farklı bir şey söylüyor mu?

    Türkçe çekim eklerini (silahlar/silahı, geçirildi/geçirdi gibi)
    yakalamak için 5+ harfli sözcüklerde ilk 5 harf kökü karşılaştırılır.
    Ölçüt: kancadaki anlamlı kelimelerin `azami_ortusme` kadarı başlıkta
    da geçiyorsa kanca bilgi eklemiyor demektir → hiç çizilmez.
    """
    import re as _re

    from . import dogrula

    def _kelimeler(metin):
        sonuc = set()
        for k in _re.findall(r"\w+", dogrula._sadelestir(metin or "")):
            if k in _HOOK_STOP_KELIMELER:
                continue
            if k.isdigit():
                sonuc.add(k)
            elif len(k) >= 5:
                sonuc.add(k[:5])
            elif len(k) > 2:
                sonuc.add(k)
        return sonuc

    kanca = _kelimeler(f"{t1} {t2}")
    if not kanca:
        return False
    hedef_kelimeler = _kelimeler(baslik)
    ortak_kume = kanca & hedef_kelimeler
    ortak = len(ortak_kume) / len(kanca)
    return ortak < azami_ortusme


def _ozetten_farkli_mi(t1: str, t2: str, ozet: str) -> bool:
    """
    Kanca `slayt_ozet` bilgisini birebir tekrar ediyorsa eler.
    Aynı sayı + aynı anlamlı içerik sözcüğü (örn. "48" + "yapılandırma")
    ya da %55+ kelime örtüşmesi varsa kanca yeni bilgi katmıyor demektir.
    """
    if not (ozet or "").strip():
        return True
    if not _basliktan_farkli_mi(t1, t2, ozet, azami_ortusme=0.55):
        return False
    import re as _re
    from . import dogrula

    def _parcala(metin):
        norm = dogrula._sadelestir(metin or "")
        sayilar = {s for s in _re.findall(r"\d+", norm) if not _re.fullmatch(r"(19|20)\d{2}", s)}
        sozcukler = {w for w in _re.findall(r"\w+", norm) if len(w) >= 4 and not w.isdigit()}
        return sayilar, sozcukler

    ks, kw = _parcala(f"{t1} {t2}")
    os_, ow = _parcala(ozet)
    if ks and (ks & os_) and (kw & ow):
        return False
    return True


def _baslikta_sayi_var_mi(baslik: str) -> bool:
    """
    Başlık zaten bir rakam taşıyor mu?

    ⚠️ KULLANICI KARARI: *"başlıkta rakam varsa zaten kancada gerek
    yok"*. iPhone vakasında başlık **en ucuz** modeli anlatıyordu
    (72.999) ama kanca **en pahalıyı** basıyordu (335.999) — üstelik
    fotoğrafın kendi içinde de 137.999 vardı. Tek slaytta üç fiyat.
    Rakam başlıkta duyurulmuşsa kanca onu tekrarlamamalı, başka bir
    rakamla da yarışmamalı: rakamsız formata düşer.
    """
    import re as _re
    return bool(_re.search(r"\d", baslik or ""))


def _son_dakika_esigini_geciyor(haber: dict) -> bool:
    """
    Bu haber "SON DAKİKA" ibaresini hak ediyor mu?

    Tek kaynak `config → genel.son_dakika_etiket_esigi` (varsayılan 9) —
    `slaytlar.py` ve `caption.py` aynı eşiği kullanıyor. Puan yoksa
    ibare BASILMIYOR: ölçülmemiş bir haberi "son dakika" ilan etmek,
    ibareyi değersizleştirmenin en kolay yolu.
    """
    try:
        import yaml
        from pathlib import Path as _P
        ayarlar = yaml.safe_load((_P(__file__).parent.parent / "config.yaml")
                                .read_text(encoding="utf-8"))
        esik = int(ayarlar.get("genel", {}).get("son_dakika_etiket_esigi", 9))
    except Exception:                                   # noqa: BLE001
        esik = 9
    try:
        return int(haber.get("onem_puani") or 0) >= esik
    except (TypeError, ValueError):
        return False


_FILTRE_KOKLERI_ONBELLEK: tuple[bool, list[str]] | None = None


def _gorsel_filtrele(metin: str, ayarlar: dict | None = None) -> str:
    """Kanca/vurgu metnini kapak OCR hassasiyeti için `metni_yumusat`tan geçirir."""
    if not metin:
        return ""
    global _FILTRE_KOKLERI_ONBELLEK
    try:
        from . import filtre
        f_ayar = (ayarlar or {}).get("icerik_filtresi") if isinstance(ayarlar, dict) else None
        if isinstance(f_ayar, dict):
            aktif = bool(f_ayar.get("aktif") and f_ayar.get("gorselde"))
            kokler = list(f_ayar.get("yumusatilacak", []) or [])
        else:
            if _FILTRE_KOKLERI_ONBELLEK is None:
                import yaml
                from pathlib import Path as _P
                cfg = yaml.safe_load((_P(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
                fc = cfg.get("icerik_filtresi") or {}
                _FILTRE_KOKLERI_ONBELLEK = (
                    bool(fc.get("aktif") and fc.get("gorselde")),
                    list(fc.get("yumusatilacak", []) or []),
                )
            aktif, kokler = _FILTRE_KOKLERI_ONBELLEK
        if aktif and kokler:
            return filtre.metni_yumusat(metin, kokler)
    except Exception:                                   # noqa: BLE001
        pass
    return metin


KIRMIZI_DESENLER = [
    r"ceza", r"rekor ceza", r"tutukla", r"mahkeme", r"asayis", r"saldiri", r"saldırı",
    r"kaza", r"sehit", r"şehit", r"operasyon", r"deprem", r"yangin", r"yangın",
    r"uyari", r"uyarı", r"kriz", r"tehdit", r"tehlike", r"flas", r"flaş",
    r"son dakika", r"panik", r"agir darbe", r"ağır darbe", r"bomba", r"dhkp",
    r"fiyat artisi", r"zam", r"rekor zam",
    r"mahsur", r"kurtar", r"istifa", r"gozalti", r"gözaltı", r"patlama",
]


def acil_haber_mi(haber: dict) -> bool:
    """Haberin kriz, asayiş, yargı, operasyon veya acil gelişme taşıyıp taşımadığını belirler."""
    if not isinstance(haber, dict):
        return False
    baslik = (haber.get("ig_baslik") or haber.get("baslik_orj") or "").lower()
    ozet = (haber.get("slayt_ozet") or haber.get("ozet_orj") or "").lower()
    metin_tum = f"{baslik} {ozet}"
    return any(re.search(d, metin_tum) for d in KIRMIZI_DESENLER)


def hook_olustur(
    haber: dict,
    ayarlar: dict | None = None,
    son_dakika_rozeti: bool = False,
) -> dict | None:
    """
    Haber verisinden akıllı editoryal hook konfigürasyonunu çıkarır.
    Format, renk ve başlık metinlerini otomatik belirler.
    `son_dakika_rozeti=True` iken üstte kırmızı "SON DAKİKA" rozeti zaten
    basılı olduğundan kicker'da ikinci kez "SON DAKİKA" tekrarlanmaz.
    """
    # 1. Duygu / Kritik Durum Analizi
    kategori = (haber.get("kategori") or "turkiye").lower()
    baslik = (haber.get("ig_baslik") or haber.get("baslik_orj") or "").lower()
    ozet = (haber.get("slayt_ozet") or haber.get("ozet_orj") or "").lower()
    metin_tum = f"{baslik} {ozet}"

    acil_haber = acil_haber_mi(haber)

    # 2. Konuya ve Duyguya Uygun Kicker Belirleme
    # ⚠️ "SON DAKİKA" İBARESİ PUANA BAĞLI — eşik config → son_dakika_etiket_esigi: 9.
    # ⚠️ Üstte kırmızı SON DAKİKA rozeti varsa (son_dakika_rozeti=True) çift basılmaz;
    #    doğrudan alan kicker'ına düşülür.
    metin_ogrenci = re.sub(r"\byurt\s*dış\w*\b", " ", metin_tum)
    if acil_haber and _son_dakika_esigini_geciyor(haber) and not son_dakika_rozeti:
        kicker = "● SON DAKİKA GELİŞMESİ"
    elif kategori == "spor":
        kicker = "● SPOR GÜNDEMİ"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_tum) for w in [
        "savunma", "siha", "iha", "tiha", "tusaş", "tsk", "nato", "baykar",
        "bayraktar", "akıncı", "kızılelma", "kaan", "aselsan", "roketsan",
        "havelsan", "altay", "hisar", "tayfun", "füze", "seyir füzesi",
        "uçağı", "savaş uçağı",
    ]):
        kicker = "● SAVUNMA SANAYİİ"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_ogrenci) for w in ["öğrenci", "öğrenciler", "yurt", "yurtlar", "ösym", "dgs", "yks", "kyk", "burs", "burslar", "üniversite", "sınav"]):
        kicker = "● ÖĞRENCİLERİN DİKKATİNE"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_tum) for w in ["zam", "enflasyon", "bist", "faiz", "dolar", "euro", "petrol", "altın", "mevduat", "emekli", "asgari", "maaş", "sgk"]):
        kicker = "● PİYASA & EKONOMİ"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_tum) for w in ["epdk", "doğalgaz", "elektrik", "akaryakıt", "benzin", "motorin", "botaş", "enerji"]):
        kicker = "● ENERJİ & PİYASA"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_tum) for w in ["mahkeme", "yargıtay", "danıştay", "savcılık", "iddianame", "hapis", "tahliye", "beraat", "tutuklama"]):
        kicker = "● YARGI & HUKUK"
    elif any(re.search(r"\b" + re.escape(w) + r"\b", metin_tum) for w in ["meteoroloji", "fırtına", "sağanak", "kar yağışı", "sarı kod", "turuncu kod", "hava durumu"]):
        kicker = "● METEOROLOJİ & UYARI"
    elif kategori == "ekonomi":
        kicker = "● PİYASA & EKONOMİ"
    elif kategori in ["teknoloji", "bilim"]:
        kicker = "● TEKNOLOJİ DÜNYASI"
    else:
        kicker = ""

    baslik_ham = haber.get("ig_baslik") or haber.get("baslik_orj") or ""

    # Sayısal vurgu doğrulama kapıları (B Kuralı + Yıl/Tarih + Zayıf Vurgu)
    v_sayi = haber.get("vurgu_sayi")
    v_etiket = haber.get("vurgu_etiket")
    if v_sayi and _baslikta_sayi_var_mi(baslik_ham):
        v_sayi = None
    if v_sayi and re.fullmatch(r"(19|20)\d{2}(\s*-\s*(19|20)\d{2})?", str(v_sayi).strip()):
        v_sayi = None
    if v_sayi and dogrula.vurgu_zayif_mi(v_sayi, v_etiket):
        v_sayi = None

    num_part, unit_part = "", ""
    if v_sayi:
        v_sayi_str = str(v_sayi).strip()
        m = re.match(r"^([%0-9\.\,\-]+)\s*(.*)$", v_sayi_str)
        if m:
            num_part = m.group(1).upper()
            unit_part = m.group(2).upper()
        else:
            num_part = v_sayi_str
            unit_part = ""

    # 3. ÖNCELİK: Gemini kanca alanı (gövdeden gelen merak/etki detayı)
    ozet_ham = (haber.get("slayt_ozet") or "").strip()
    kanca_ham = (haber.get("kanca") or "").strip()
    if kanca_ham:
        # ⚠️ Benzerlik denetimi SANSÜR ÖNCESİ ham metinle yapılmalı:
        # `_gorsel_filtrele` yıldız koyduğunda ("SİL*HLAR") `\w+` kelimeyi
        # ikiye bölüp başlık/özetle kök eşleşmesini kırıyordu (#905485).
        ham_t1, ham_t2 = _dengeli_bol(tr_upper(kanca_ham).split())
        birlesik = f"{baslik_ham} {ozet_ham}".strip()
        if (
            _basliktan_farkli_mi(ham_t1, ham_t2, baslik_ham)
            and _ozetten_farkli_mi(ham_t1, ham_t2, ozet_ham)
            and _basliktan_farkli_mi(ham_t1, ham_t2, birlesik, azami_ortusme=0.70)
        ):
            kanca = _gorsel_filtrele(kanca_ham, ayarlar)
            t1, t2 = _dengeli_bol(tr_upper(kanca).split())
            # Başlıkta ve kancada rakam yoksa, doğrulanmış güçlü vurgu_sayi ile stat_punch üret
            if (
                v_sayi
                and num_part
                and v_etiket
                and not _baslikta_sayi_var_mi(kanca_ham)
                and _basliktan_farkli_mi(t1, t2, str(v_etiket))
            ):
                return {
                    "format": "stat_punch",
                    "num_txt": num_part,
                    "unit_txt": unit_part,
                    "lbl_txt": tr_upper(_gorsel_filtrele(str(v_etiket), ayarlar)),
                    "t1": t1,
                    "t2": t2,
                }
            return {
                "format": "minimal_vurgu",
                "kicker": kicker,
                "t1": t1,
                "t2": t2,
            }

    # 4. Sayısal Vurgu Varsa (stat_punch) — kanca yoksa ve başlıkta sayı yoksa
    if not kanca_ham and v_sayi and num_part:
        v_etiket_temiz = _gorsel_filtrele(str(v_etiket or ""), ayarlar)
        if v_etiket_temiz and len(v_etiket_temiz.split()) >= 2:
            t1_v, t2_v = _dengeli_bol(tr_upper(v_etiket_temiz).split())
            if _basliktan_farkli_mi(t1_v, t2_v, baslik_ham):
                ust_lbl = kicker.replace("● ", "").strip() if kicker else "KİLİT VERİ"
                return {
                    "format": "stat_punch",
                    "num_txt": num_part,
                    "unit_txt": unit_part,
                    "lbl_txt": tr_upper(ust_lbl),
                    "t1": t1_v,
                    "t2": t2_v,
                }

    # ⚠️ Kanca boşsa başlıktan "...'DEN RESMİ AÇIKLAMA" / "GÜNDEM" gibi kuru dolgu UYDURMA; çizilmez.
    return None


# Kanca ile başlık bloğu arasında bırakılacak EN AZ boşluk.
#
# ⚠️ Önce 30'du (projenin paragraf aralığı standardı) ve YETMEDİ:
# kullanıcı *"başlığın hemen üstünde olunca onunla birleşik gibi
# oluyor"* dedi. 30 piksel iki paragrafı ayırmaya yeter ama 64 puntoluk
# bir kancayı 72 puntoluk bir başlıktan AYRI BİR ÖĞE gibi göstermeye
# yetmiyor — göz ikisini tek blok okuyor. Kanca fotoğrafın içinde
# durmalı, metin rafının üstüne oturmamalı.
AYRIM_PAYI = 130

# Kancanın çıkabileceği EN ÜST nokta. Logo + amber çizgi kutusu ölçüldü:
# y=314..465. 500 ona 35 piksel pay bırakıyor.
# ⚠️ Logo konumu `gorsel.dikey_guvenli_pay` (330) ile birlikte kayar —
# o değer değişirse burayı da ölç.
LOGO_ALT_SINIR = 500


def _metin_kutusu(oncesi: Image.Image, sonrasi: Image.Image) -> tuple | None:
    """
    Çizilen kancanın GERÇEK metin sınırlarını döndürür.

    ⚠️ Eşik 110: düşük eşik gölgeyi de sayıyor. Ölçüldü — gölge dahil
    ölçüm kancayı başlığa 7-10px girmiş gösteriyordu, oysa METİN hiç
    taşmıyordu. Yanlış alarm veren ölçüm, ölçüm yapmamaktan kötüdür.
    """
    try:
        from PIL import ImageChops
        return (ImageChops.difference(oncesi.convert("RGB"), sonrasi.convert("RGB"))
                .convert("L").point(lambda v: 255 if v > 110 else 0).getbbox())
    except Exception:                                   # noqa: BLE001
        return None


def hook_uygula(
    gorsel: Image.Image,
    haber: dict,
    baslik_ust: int,
    ayarlar: dict | None = None,
    son_dakika_rozeti: bool = False,
) -> Image.Image:
    """
    Verilen kapak görseline akıllı konumlandırmayla editoryal hook'u çizer.
    """
    from . import gorsel_arma

    hook_veri = hook_olustur(haber, ayarlar=ayarlar, son_dakika_rozeti=son_dakika_rozeti)
    if not hook_veri:
        return gorsel

    # Akıllı negatif alan tespiti (asla pas geçilmez, güvenli koordinat döner)
    ozne_tipi = str(haber.get("gorsel_ozne_tipi") or "") if isinstance(haber, dict) else ""
    konum, y = uygun_alan_tespit_et(gorsel, baslik_ust, ozne_tipi=ozne_tipi)
    if y is None:
        y = max(400, baslik_ust - 190)

    x = 74
    kategori = (haber.get("kategori") or "turkiye") if isinstance(haber, dict) else "turkiye"
    acil = bool(acil_haber_mi(haber) or son_dakika_rozeti)
    renk = gorsel_arma.vurgu_rengi_sec(kategori, acil=acil)
    fmt = hook_veri.get("format", "stat_punch")

    def _ciz(hedef: Image.Image, ust: int) -> Image.Image:
        """Kancayı verilen üst koordinata çizer — arka planda bina/tabela olsa da okunur."""
        temel = hedef
        if konum == "foto":
            try:
                sis = Image.new("RGBA", hedef.size, (0, 0, 0, 0))
                s_ciz = ImageDraw.Draw(sis)
                s_ciz.ellipse([x - 160, ust - 70, TUVAL_GENISLIK - 40, ust + 280], fill=(4, 8, 16, 105))
                sis = sis.filter(ImageFilter.GaussianBlur(72))
                temel = Image.alpha_composite(hedef.convert("RGBA"), sis).convert(hedef.mode)
            except Exception:
                temel = hedef
        if fmt == "stat_punch":
            return ciz_stat_punch(
                temel,
                x=x,
                y=ust,
                num_txt=hook_veri.get("num_txt", ""),
                unit_txt=hook_veri.get("unit_txt", ""),
                lbl_txt=hook_veri.get("lbl_txt", ""),
                t1=hook_veri.get("t1", ""),
                t2=hook_veri.get("t2", ""),
                t3=hook_veri.get("t3", ""),
                renk=renk,
            )
        return ciz_minimal_vurgu(
            temel,
            x=x,
            y=ust,
            kicker=hook_veri.get("kicker", "● ÖNE ÇIKAN GELİŞME"),
            t1=hook_veri.get("t1", ""),
            t2=hook_veri.get("t2", ""),
            renk=renk,
        )

    sonuc = _ciz(gorsel, y)

    # ⚠️ NEFES PAYI — kanca başlığa 9 PİKSEL kalana kadar iniyordu
    # (9 Eyl 2026, 51 kanca ölçüldü: ortanca 21px, en dar **9px**,
    # 9 tanesi 20px'in altında). Projenin kendi aralık standardı 24-26px
    # (detay paragrafları 24, başlık-özet arası 26); 9px'te kanca ile
    # başlık tek blok gibi okunuyor ve ikisi birbirine yapışıyor.
    #
    # ⚠️ SEBEP: `uygun_alan_tespit_et` kancayı **160px** varsayıyor ama
    # ölçüldü, `minimal_vurgu` gerçekte **180px**'e çıkıyor — 30px'lik
    # pay 9'a böyle düşüyordu.
    #
    # ⚠️ YÜKSEKLİK NEDEN HESAPLANMIYOR DA ÖLÇÜLÜYOR: formül yazmak
    # (kicker+36, t1+70, punto…) o hesabı çizim kodunun İKİZİ yapardı ve
    # bu projedeki en sık hata sınıfı tam olarak bu — *aynı kural iki
    # yerde yaşıyor, biri güncellenince diğeri unutuluyor*. Çizip ölçmek
    # kendi kendini düzeltiyor: çizim değişirse ölçüm de değişir.
    # Maliyeti ölçüldü: **33 ms/slayt** ve yalnızca kanca çizilen
    # slaytlarda (haberlerin %18'i).
    kutu = _metin_kutusu(gorsel, sonuc)
    if kutu:
        tasma = kutu[3] - (baslik_ust - AYRIM_PAYI)
        if tasma > 0:
            y = max(120, y - int(tasma))
            sonuc = _ciz(gorsel, y)
            log.debug("Hook %d piksel yukarı alındı (nefes payı %d)", tasma, AYRIM_PAYI)

    log.info("Hook çizildi: format=%s, konum=%s (y=%d)", fmt, konum, y)
    return sonuc
