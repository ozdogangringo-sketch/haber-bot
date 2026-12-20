"""
video.py — Slaytlardan 9:16 MP4 Reels & Video Üretim Motoru

Slayt görsellerini (1080x1350 veya 1080x1920) alır, sinematik yakınlaştırma
(Ken Burns zoom) ve yumuşak geçiş efekti (crossfade) uygulayarak
Instagram Reels, Stories ve Shorts için optimize edilmiş MP4 videosu üretir.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
import numpy as np
import io
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
import imageio

from . import upload_image

log = logging.getLogger(__name__)

KOK = Path(__file__).resolve().parent.parent
FONT_YOLU = KOK / "assets" / "fonts" / "Inter-Variable.ttf"
LOGO_YOLU = KOK / "assets" / "logo_circular.png"
CIKTI_KLASORU = KOK / "data" / "output"
HEDEF_GENISLIK = 1080
HEDEF_YUKSEKLIK = 1920


_FONT_ONBELLEK: dict[tuple[int, float], ImageFont.FreeTypeFont] = {}


def _font(punto: int, agirlik: float = 600.0) -> ImageFont.FreeTypeFont:
    anahtar = (punto, float(agirlik))
    f = _FONT_ONBELLEK.get(anahtar)
    if f is not None:
        return f
    f = ImageFont.truetype(str(FONT_YOLU), punto)
    try:
        f.set_variation_by_axes([20.0, agirlik])
    except Exception:
        pass
    _FONT_ONBELLEK[anahtar] = f
    return f


def _cercevele_9_16(img: Image.Image, baslik_rozet: str = "") -> Image.Image:
    """
    1080x1350 formatındaki slaytı, pikselleri yapay uzatmadan
    sinematik bulanıklaştırılmış (Gaussian Blur) arka plan ve yumuşak derinlik gölgesiyle
    kusursuz 1080x1920 (9:16) Reels/Story zeminine yerleştirir.
    """
    genislik, yukseklik = HEDEF_GENISLIK, HEDEF_YUKSEKLIK
    w, h = img.size
    if (w, h) == (genislik, yukseklik):
        return img.convert("RGB")

    card_y = (yukseklik - h) // 2  # 285

    # 1. Arka plan: Görüntüyü tüm 1080x1920 alana orantılı büyütüp sinematik blur ve karartma uygula
    oran = max(genislik / w, yukseklik / h)
    bg_w, bg_h = int(w * oran), int(h * oran)
    bg = img.resize((bg_w, bg_h), Image.LANCZOS)
    sol = (bg_w - genislik) // 2
    ust = (bg_h - yukseklik) // 2
    bg = bg.crop((sol, ust, sol + genislik, ust + yukseklik))
    bg = bg.filter(ImageFilter.GaussianBlur(35))

    # Koyu perde
    perde = Image.new("RGBA", (genislik, yukseklik), (4, 16, 26, 140))
    bg = Image.alpha_composite(bg.convert("RGBA"), perde)

    # 2. Ana 4:5 kartın arkasına yumuşak derinlik gölgesi
    golge = Image.new("RGBA", (genislik, yukseklik), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(golge)
    gdraw.rectangle([10, card_y - 5, genislik - 10, card_y + h + 5], fill=(0, 0, 0, 180))
    golge = golge.filter(ImageFilter.GaussianBlur(25))
    bg = Image.alpha_composite(bg, golge)

    # 3. Ana 4:5 kartı merkeze yapıştır
    bg.paste(img.convert("RGBA"), (0, card_y))

    return bg.convert("RGB")


def _url_gorseli_indir(url: str, deneme_adedi: int = 3,
                       bekleme: int = 5) -> Image.Image | None:
    """
    Video karesi için görseli indirir; GEÇİCİ hatada tekrar dener.

    ⚠️ Eskiden TEK deneme vardı (timeout=25) ve ilk zaman aşımında pes
    ediyordu. 6 Eyl 2026'da imgbb CDN'i birkaç dakika cevap vermedi:
    dört karenin dördü de tek denemede düştü, video üretilemedi ve
    Telegram'a Reels düşmedi. Yeniden deneme, projedeki diğer dış
    servis çağrılarıyla aynı desen (imgbb, Instagram, Threads).
    """
    basliklar = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    for deneme in range(1, deneme_adedi + 1):
        try:
            r = requests.get(url, headers=basliklar, timeout=25)
            if r.status_code == 200:
                return Image.open(io.BytesIO(r.content))
            log.warning("Görsel indirilemedi (HTTP %s, deneme %d/%d): %s",
                        r.status_code, deneme, deneme_adedi, url)
        except Exception as e:                        # noqa: BLE001
            log.warning("Görsel indirme hatası (deneme %d/%d): %s",
                        deneme, deneme_adedi, str(e)[:120])
        if deneme < deneme_adedi:
            time.sleep(bekleme * deneme)
    return None


def reels_dikey_gorselleri_uret(
    gorsel_kaynaklari: list[Path | str] | None = None,
    cikti_dizini: Path | str | None = None,
    haberler: list | None = None,
    ayarlar: dict | None = None,
) -> list[Path]:
    """
    Verilen tüm slayt görsellerini sırasıyla 1080x1920 (9:16) Reels video karelerine dönüştürür.
    Öncelikle yerel güncel 1080x1920 dosyaları kullanır, yoksa URL'den indirir veya üretir.
    """
    if cikti_dizini is None:
        cikti_dizini = CIKTI_KLASORU / "reels_9_16"
    else:
        cikti_dizini = Path(cikti_dizini)
    cikti_dizini.mkdir(parents=True, exist_ok=True)

    uretilen_yollar: list[Path] = []
    kaynak_listesi: list[Path | str] = []

    from src import slaytlar

    # ⚠️ SIRA ÖNEMLİ — ONAYLANAN GÖRSEL YAYINA ÇIKAN GÖRSEL OLMALI.
    #
    # 3 Eyl 2026, kullanıcı bildirdi: *"başka fotolarla yeniden üret
    # dedim ve onu paylaştığımda oluşturduğu videoları eski görüntülerle
    # oluşturdu"*.
    #
    # Eski sırada YEREL DOSYA birinciydi ve dosya yoksa slayt SIFIRDAN
    # yeniden üretiliyordu — üstelik `gorsel_deneme` okunmadan, yani
    # kullanıcının "başka fotoğraf" seçimi yok sayılarak ORİJİNAL
    # fotoğrafla. Yayın job'ı ayrı bir runner'da çalışıyor ve
    # `data/output` .gitignore'da olduğu için dosya HİÇBİR ZAMAN yoktu;
    # yani bu yol her seferinde çalışıyordu.
    #
    # `gorsel_kaynaklari` ise onay mesajında GÖSTERİLEN ve kullanıcının
    # ONAYLADIĞI imgbb URL'leri. Doğrusu onları kullanmak: yeniden
    # üretim, onaylanandan farklı bir sonuç verebilir (fotoğraf
    # katmanları deterministik değil — Pexels tekrar engeli, Commons
    # aday sırası, kardeş havuzu hepsi çalıştırma anına bağlı).
    #
    # Bu, CLAUDE.md'deki "Onaylanan metin ≠ yayınlanan metin" hatasının
    # görsel kardeşi.

    # 1. ONAYLANAN URL'ler — varsa her zaman bunlar
    if gorsel_kaynaklari:
        kaynak_listesi = list(gorsel_kaynaklari)

    # 2. Yoksa veritabanındaki yayın URL'leri
    if not kaynak_listesi and haberler:
        for h_raw in haberler:
            h_d = dict(h_raw)
            k_url = h_d.get("story_url") or h_d.get("gorsel_url")
            if k_url:
                kaynak_listesi.append(k_url)
            detay_json = h_d.get("detay_url")
            if detay_json:
                try:
                    detay_listesi = json.loads(detay_json) if isinstance(detay_json, str) else detay_json
                    if isinstance(detay_listesi, list):
                        kaynak_listesi.extend(detay_listesi)
                except Exception:
                    pass

    # 3. SON ÇARE: yerel dosya, o da yoksa sıfırdan üret.
    #    ⚠️ `gorsel_deneme` BURADA OKUNMAK ZORUNDA — kullanıcının
    #    "başka fotoğraf" seçimi o kolonda duruyor. Okunmazsa yeniden
    #    üretim orijinal fotoğrafa döner ve bildirilen hata tekrarlar.
    if not kaynak_listesi and haberler and len(haberler) == 1:
        h0 = dict(haberler[0])
        h_id = h0.get("id")
        kapak_story = CIKTI_KLASORU / f"story-{h_id}.jpg"
        detay_storyler = sorted(CIKTI_KLASORU.glob(f"story-{h_id}-detay*.jpg"),
                                key=lambda p: p.name)
        if not kapak_story.exists() or not detay_storyler:
            try:
                deneme = int(h0.get("gorsel_deneme") or 0)
                log.info("story dosyaları diskte yok, üretiliyor "
                         "(#%s, gorsel_deneme=%s)", h_id, deneme)
                slaytlar.son_dakika_uret(
                    h0, ayarlar or {},
                    atlanacak=deneme,
                    haber_gorseli_atla=deneme > 0,
                )
                detay_storyler = sorted(CIKTI_KLASORU.glob(f"story-{h_id}-detay*.jpg"),
                                        key=lambda p: p.name)
            except Exception as e:                    # noqa: BLE001
                log.warning("story üretimi hatası: %s", e)
        if kapak_story.exists():
            kaynak_listesi.append(kapak_story)
        kaynak_listesi.extend(detay_storyler)

    # 4. Toplanan tüm kaynakları sırayla 1080x1920 dikey video karelerine dönüştür
    for idx, kaynak in enumerate(kaynak_listesi, start=1):
        hedef_yol = cikti_dizini / f"slayt_9_16_{idx:02d}.jpg"

        try:
            p = Path(str(kaynak))
            if p.exists() and p.is_file():
                img = Image.open(p)
            elif str(kaynak).startswith("http://") or str(kaynak).startswith("https://"):
                # ⚠️ ÖNCE BU SÜREÇTE YÜKLEDİĞİMİZ DOSYAYA BAK (6 Eyl 2026).
                # Yayın job'ı slaytları üretip yükledikten sonra aynı
                # dosyaları barındırıcıdan geri indiriyordu; i.ibb.co
                # cevap vermeyince dört karenin dördü düştü ve Reels
                # videosu hiç üretilemedi. Dosya elimizdeyken ağa
                # çıkmanın bir faydası yok, riski var.
                yerel = upload_image.yerel_karsiligi(str(kaynak))
                if yerel is not None:
                    img = Image.open(yerel)
                else:
                    img = _url_gorseli_indir(str(kaynak))
                    if img is None:
                        continue
            else:
                log.warning("Geçersiz görsel kaynağı: %s", kaynak)
                continue

            if img.size == (HEDEF_GENISLIK, HEDEF_YUKSEKLIK):
                dikey_img = img.convert("RGB")
            else:
                dikey_img = _cercevele_9_16(img)
            dikey_img.save(hedef_yol, "JPEG", quality=95, subsampling=0, optimize=True)
            uretilen_yollar.append(hedef_yol)
        except Exception as e:
            log.warning("9:16 video karesi çerçeveleme hatası (%s): %s", kaynak, e)

    return uretilen_yollar


def _reels_kare_hazirla(img: Image.Image, genislik: int = HEDEF_GENISLIK, yukseklik: int = HEDEF_YUKSEKLIK) -> Image.Image:
    """Video üretiminde her kareyi 1080x1920 zeminine yerleştirir."""
    return _cercevele_9_16(img)


def slayt_surelerini_hesapla(
    toplam_slayt: int,
    haberler: list[dict] | None = None,
    varsayilan_kapak_suresi: float = 4.2,
) -> list[float]:
    """
    Her slayt için içerik ve kelime yoğunluğuna göre akıllı dinamik süre (saniye) listesi döner.

    * 1. Slayt (Kapak / Kanca): 4.2 saniye (Görsel ve başlığı algılamak için ideal).
    * 2. ve Sonraki Slaytlar (Detay — 5 Ara 2026 hızlı fon müzikli akış):
      - Kelime sayısına göre: 2.8s ila 3.5s arasında otomatik ölçeklenir.
      - Tek haberli sesli videolarda 1. slayt kapak + çağrısı (~12-15 sn) sonrası
        detay sayfaları fon müziğiyle toplam ~18-22 saniyelik akışta kalır.
    """
    if toplam_slayt <= 0:
        return []

    sureler = [varsayilan_kapak_suresi]
    if toplam_slayt == 1:
        return sureler

    detay_paragraflar = []
    if haberler and len(haberler) > 0:
        h0 = dict(haberler[0])
        detay_metni = h0.get("detay_metni", "") or ""
        if detay_metni:
            detay_paragraflar = [p.strip() for p in detay_metni.split("\n\n") if p.strip()]

    kalan_slayt_sayisi = toplam_slayt - 1
    for idx in range(kalan_slayt_sayisi):
        kelime_sayisi = 45  # Varsayılan detay kelime sayısı
        if detay_paragraflar:
            paragraf_dilimi = detay_paragraflar[idx::kalan_slayt_sayisi]
            if paragraf_dilimi:
                kelime_sayisi = sum(len(p.split()) for p in paragraf_dilimi)

        # Taban 2.8 sn + kelime yoğunluğuna göre en fazla +0.7 sn ek süre (Min 2.8 sn, Maks 3.5 sn)
        hesaplanan = 2.8 + min(0.7, max(0.0, (kelime_sayisi / 100.0) * 0.7))
        sureler.append(round(hesaplanan, 2))

    return sureler


def _tek_kare_hafif_hareket_uret(
    kare: Image.Image,
    cikti_yolu: Path,
    sure_sn: float,
    fps: int = 30,
    zoom_orani: float = 0.035,
) -> bool:
    """
    Tek slaytlı videoda donmuş JPEG imzasını kırmak için FFmpeg 2x supersampled
    yumuşak yakınlaşma (Ken Burns, varsayılan %3.5) + stereo AAC sessiz ses üretir.
    Başarısız olursa False döner ve üst katman klasik imageio yoluna düşer.
    """
    import subprocess
    import imageio_ffmpeg

    zoom = max(0.0, min(0.06, float(zoom_orani or 0.0)))
    if zoom <= 0.0:
        return False
    frames = max(1, int(round(max(1.0, float(sure_sn)) * fps)))
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    gecici_png = cikti_yolu.with_name(f"{cikti_yolu.stem}_src.png")
    try:
        kare.convert("RGB").save(gecici_png, format="PNG")
        vf = (
            f"scale=2160:3840:flags=lanczos,"
            f"zoompan=z='1+{zoom:.4f}*on/{frames}':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={HEDEF_GENISLIK}x{HEDEF_YUKSEKLIK}:fps={fps},"
            f"format=yuv420p"
        )
        cmd = [
            ff, "-y",
            "-loop", "1", "-i", str(gecici_png),
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-vf", vf,
            "-frames:v", str(frames),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-color_range", "tv",
            "-crf", "20", "-preset", "fast",
            "-g", "60", "-keyint_min", "30", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-movflags", "+faststart",
            str(cikti_yolu),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return cikti_yolu.exists() and cikti_yolu.stat().st_size > 10_000
    except Exception as e:
        log.warning("Hafif hareket (zoompan) üretilemedi, sabit kareye düşülüyor: %s", e)
        return False
    finally:
        gecici_png.unlink(missing_ok=True)


def slaytlardan_reels_uret(
    gorsel_yollari: list[Path | str],
    cikti_yolu: Path | str | None = None,
    fps: int = 30,
    slayt_suresi: float | None = None,
    gecis_suresi: float = 0.5,
    slayt_sureleri: list[float] | None = None,
    haberler: list[dict] | None = None,
    hafif_hareket_orani: float = 0.0,
) -> Path:
    """
    Verilen slayt görsellerinden 1080x1920 MP4 Reels videosu üretir.

    * Titremesiz, jilet gibi net ve akıcı S-curve (cosine easing) geçişler uygulanır.
    * `slayt_sureleri`: Belirtilirse her slaytın özel süresi (sn) kullanılır.
    * `slayt_suresi`: Sabit süre istenirse (None ise içerik tabanlı dinamik süre hesaplanır).
    * `haberler`: Detay metni kelime sayısına göre dinamik süre hesaplamak için opsiyonel haber listesi.
    * `gecis_suresi`: İki slayt arasındaki yumuşak kararma geçişi (saniye).
    * `fps`: Saniyedeki kare sayısı (30 fps Instagram için en ideal).
    """
    import math

    if not gorsel_yollari:
        raise ValueError("Video üretimi için en az 1 görsel gerekli")

    CIKTI_KLASORU.mkdir(parents=True, exist_ok=True)
    if cikti_yolu is None:
        cikti_yolu = CIKTI_KLASORU / f"reels_{Path(gorsel_yollari[0]).stem}.mp4"
    else:
        cikti_yolu = Path(cikti_yolu)

    # 1. Tüm görselleri 1080x1920 RGB formatına dönüştür
    kareler_ham: list[Image.Image] = []
    for yol in gorsel_yollari:
        p = Path(yol)
        if not p.exists():
            log.warning("Görsel bulunamadı, atlanıyor: %s", p)
            continue
        with Image.open(p) as img:
            kareler_ham.append(_reels_kare_hazirla(img))

    if not kareler_ham:
        raise RuntimeError("Hiçbir görsel işlenemedi")

    toplam_slayt = len(kareler_ham)

    # Dinamik veya özel süre hesabı
    if slayt_sureleri and len(slayt_sureleri) == toplam_slayt:
        sureler = list(slayt_sureleri)
    elif slayt_suresi is not None and slayt_suresi > 0:
        sureler = [slayt_suresi + 1.0] + [slayt_suresi] * (toplam_slayt - 1)
    else:
        sureler = slayt_surelerini_hesapla(toplam_slayt, haberler=haberler)

    log.info("Reels videosu üretiliyor: %s slayt -> %s (fps=%s, süreler=%s, toplam=%.1fs, hareket=%.3f)",
             toplam_slayt, cikti_yolu, fps, sureler, sum(sureler), float(hafif_hareket_orani or 0.0))

    if toplam_slayt == 1 and float(hafif_hareket_orani or 0.0) > 0.0:
        if _tek_kare_hafif_hareket_uret(
            kareler_ham[0], cikti_yolu, sureler[0], fps=fps, zoom_orani=float(hafif_hareket_orani)
        ):
            log.info("Reels videosu (hafif hareket) oluşturuldu: %s (boyut: %.2f MB)",
                     cikti_yolu, cikti_yolu.stat().st_size / (1024 * 1024))
            return cikti_yolu

    gecis_kare_sayisi = max(1, int(fps * gecis_suresi)) if toplam_slayt > 1 else 0

    # NumPy dizilerine önceden çevirerek bellek ve işlem hızını maksimize et
    np_kareler = [np.array(img, dtype=np.float32) for img in kareler_ham]

    writer = imageio.get_writer(
        str(cikti_yolu),
        fps=fps,
        codec="libx264",
        pixelformat="yuv420p",
        macro_block_size=1,
        quality=9,
        ffmpeg_params=[
            "-crf", "18",
            "-preset", "fast",
            "-g", "60",
            "-keyint_min", "30",
            "-sc_threshold", "0",
            "-movflags", "+faststart",
        ],
    )

    try:
        for idx in range(toplam_slayt):
            arr_simdiki = np_kareler[idx]
            arr_sonraki = np_kareler[(idx + 1) % toplam_slayt] if toplam_slayt > 1 else None

            bu_sure = sureler[idx] if idx < len(sureler) else 4.5
            toplam_kare_bu_slayt = max(1, int(fps * bu_sure))
            bu_slayt_sabit_kare = max(1, toplam_kare_bu_slayt - gecis_kare_sayisi) if idx < toplam_slayt - 1 else toplam_kare_bu_slayt

            # 1. Sabit Görsel Aşaması (Jilet gibi net, titreşimsiz)
            arr_uint8 = np.clip(arr_simdiki, 0, 255).astype(np.uint8)
            for _ in range(bu_slayt_sabit_kare):
                writer.append_data(arr_uint8)

            # 2. Buttery Smooth S-Curve Crossfade Aşaması (Sıçramasız, kusursuz geçiş)
            if gecis_kare_sayisi > 0 and arr_sonraki is not None and idx < toplam_slayt - 1:
                for k in range(gecis_kare_sayisi):
                    # Lineer değil, Cosine S-Curve easing (0 -> 1)
                    t = (k + 1) / float(gecis_kare_sayisi)
                    alpha = 0.5 * (1.0 - math.cos(math.pi * t))

                    # Renk kanallarında kusursuz yumuşak geçiş
                    gecis_arr = (1.0 - alpha) * arr_simdiki + alpha * arr_sonraki
                    writer.append_data(np.clip(gecis_arr, 0, 255).astype(np.uint8))

    finally:
        writer.close()

    # 3. TikTok, YouTube Shorts ve Instagram İçin Stereo AAC Ses İzi & Hızlı İndeksleme
    try:
        import imageio_ffmpeg, subprocess
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        gecici_yol = cikti_yolu.with_name(f"{cikti_yolu.stem}_raw.mp4")
        cikti_yolu.rename(gecici_yol)

        komut = [
            ffmpeg_exe, "-y",
            "-i", str(gecici_yol),
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",
            str(cikti_yolu),
        ]
        subprocess.run(komut, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        gecici_yol.unlink(missing_ok=True)
    except Exception as e:
        log.warning("Sessiz ses izi eklenirken hata: %s", e)
        if gecici_yol.exists() and not cikti_yolu.exists():
            gecici_yol.rename(cikti_yolu)

    log.info("Reels videosu başarıyla oluşturuldu: %s (boyut: %.2f MB)",
             cikti_yolu, cikti_yolu.stat().st_size / (1024 * 1024))
    return cikti_yolu
