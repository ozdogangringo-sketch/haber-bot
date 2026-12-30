"""
ses.py — ElevenLabs seslendirmesi ve seslendirmeli dikey video ("🎙️ Sesli Yayınla").

postedm'den taşındı (2026-09-26, edm/postedm/src/ses.py). Kullanıcı kararları
orada dinlenerek verildi ve burada aynen geçerli:

  * Ses "Adam" (ElevenLabs kütüphanesi, tok, vakur Türkçe İstanbul spikeri — EzanPlusBot sesi).
    Tek kaynak config.yaml › seslendirme; ses kütüphaneden kalkarsa yedek sese (Sıla Özalp) düşülür.
  * Yalnızca KAPAK okunur. Tur (10 ayrı haber) için "basliklar" kipi de var:
    her haberin başlığı kendi slaytında okunur (config.yaml › seslendirme.tur_kipi).
  * Son slaytta kısa kapanış çağrısı ("…istemiyorsanız takipte kalın"); "beğenin" yok.
  * Seslendirme isteğe bağlı: düz "✅ Yayınla" eskisi gibi seslendirmesiz. "🎙️ Sesli
    Yayınla" → fon müzikli / fon müziksiz. Worker kanal listesine ses_muzikli /
    ses_muziksiz ekler; onay_isle.yayinla onu okur.
  * Metin önce src/okunus.py'den geçer ("Hz." hezt değil Hazreti, "1/5000" beş binde bir).

Okunan metin slayttakiyle AYNIDIR: içerik filtresinden geçmiş başlık ve özet
(slaytlar._slayt_metni). Filtrenin yumuşattığı bir kelime seste ham okunmamalı.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import imageio_ffmpeg
import requests
from dotenv import load_dotenv

from . import okunus

load_dotenv()
log = logging.getLogger(__name__)

KOK = Path(__file__).resolve().parent.parent
CIKTI = KOK / "data" / "output"
SES_KLASORU = KOK / "assets" / "audio"
FON_MUZIGI = SES_KLASORU / "haber_fon.mp3"
YEDEK_SES_ID = "J17lijyP1BHYcM7ld0Rg"  # Adam — config.yaml'da ses yoksa yedek

# Tüm kelimeler kelime başı sınırıyla (r"(?<![a-zçğıöşü])...") eşleştirilir;
# ayrıca "kazan-" gibi sahte alt-dize çakışmalarını önlemek için tam gövdeler yazılır.
_KRIZ_KELIMELERI = (
    r"kaza(?![nm])", "trafik kazası", "ölü", "ölüm", "yaralı", "şehit",
    "deprem", "yangın", "saldırı", "tutukl", "gözaltı", "ceza", "kriz",
    "iflas", "çöktü", "tehlike", "uyarı", "çatışma", "patlama", "savaş",
)
_SAVUNMA_BASARI_KELIMELERI = (
    "kaan", "kızılelma", "anka", "baykar", "tusaş", "aselsan", "roketsan",
    "hürjet", "gökbey", "siha", "iha", "teknofest", "togg", "uzay",
    "uydu", "keşif", "nasa", "bilim", "füze", "envanter",
)
_OTOMOTIV_TEKNO_KELIMELERI = (
    "otomobil", "araç", "elektrikli", "yapay zeka", "dacia", "tesla",
    "iphone", "samsung", "apple", "google", "çip", "robot", "yazılım", "lansman",
)
_PIYASA_KELIMELERI = (
    "borsa", "bist", "altın", "gümüş", "dolar", "euro", "kripto",
    "bitcoin", "piyasa", "hisse", "viop", "endeks",
)
_ARASTIRMA_DOSYA_KELIMELERI = (
    "dosya", "soruşturma", "dava", "kulis", "rapor", "skandal",
    "teftiş", "ihale", "enflasyon", "faiz", "merkez bankası", "vergi", "bütçe", "zam",
)


def _kalip_var_mi(metin: str, kaliplar: tuple[str, ...]) -> bool:
    """Kelime başı sınırı ile alt-dize çakışması (örn. cihaz/iha, kazandı/kaza) olmadan eşleştirir."""
    if not metin:
        return False
    m = metin.lower()
    for k in kaliplar:
        desen = k if k.startswith("\\") or "(?" in k else re.escape(k)
        if re.search(rf"(?<![a-z0-9çğıöşü]){desen}", m):
            return True
    return False

_VARSAYILAN_MUZIK_HARITASI: Dict[str, Dict[str, str]] = {
    "kriz": {"dosya": "epical_drums_05.mp3", "atif": ""},
    "son_dakika_klasik": {
        "dosya": "breaking_news_1.mp3",
        "atif": "Müzik: Breaking News 1 - Sascha Ende (CC BY 4.0)",
    },
    "basari": {"dosya": "driving_ambition.mp3", "atif": ""},
    "spor": {"dosya": "i_wont_surrender.mp3", "atif": ""},
    "teknoloji": {"dosya": "uplifting_bass.mp3", "atif": ""},
    "arastirma": {"dosya": "shark_thank.mp3", "atif": ""},
    "piyasa": {
        "dosya": "breaking_news_5.mp3",
        "atif": "Müzik: Breaking News 5 - Sascha Ende (CC BY 4.0)",
    },
    "varsayilan": {"dosya": "haber_fon.mp3", "atif": ""},
}

ANLATIM_ONCESI_SN = 0.15  # slayt açıldıktan sonra ses anında girer, boş bekleme yok
ANLATIM_SONRASI_SN = 0.3  # ses bittikten sonra kısa nefes (10-13 sn sıkı Reels/Shorts temposu)
CAGRI_ARASI_SN = 0.2      # kapanış çağrısı öncesi sıkı nefes payı
GECIS_SN = 0.5


def _ayar(ayarlar: Optional[Dict[str, Any]], yol: str, varsayilan: Any = None) -> Any:
    deger: Any = (ayarlar or {}).get("seslendirme") or {}
    for parca in yol.split("."):
        if not isinstance(deger, dict) or parca not in deger:
            return varsayilan
        deger = deger[parca]
    return deger


def ses_suresi_ogren(ses_yolu: Optional[Path | str]) -> float:
    if not ses_yolu or not Path(ses_yolu).exists():
        return 0.0
    try:
        cikti = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-i", str(ses_yolu)],
                               capture_output=True, text=True).stderr
        saat, dakika, saniye = cikti.split("Duration: ")[1].split(",")[0].split(":")
        return int(saat) * 3600 + int(dakika) * 60 + float(saniye)
    except Exception as e:
        log.warning("Ses süresi okunamadı (%s): %s", ses_yolu, e)
        return 0.0


DEFAULT_FISH_VOICE_ID = "a6d624c6b8de45d2b89eb0da9a691872"  # Mazlum Kiper sesi (tok, vakur Türkçe haber anlatıcısı)


def fish_audio_seslendir(
    metin: str,
    ayarlar: Optional[Dict[str, Any]] = None,
    cikti_yolu: Optional[Path] = None,
) -> Optional[Path]:
    """Metni Fish Audio S2.1 ile seslendirir (ElevenLabs yedeği / fallback)."""
    fish_key = os.getenv("FISH_AUDIO_API_KEY", "").strip()
    if not fish_key:
        return None

    fish_voice_id = (
        _ayar(ayarlar, "fish_voice_id")
        or os.getenv("FISH_AUDIO_VOICE_ID", "").strip()
        or DEFAULT_FISH_VOICE_ID
    )

    cikti_yolu = Path(cikti_yolu or CIKTI / f"ses_fish_{os.getpid()}_{int(time.time() * 1000)}.mp3")
    cikti_yolu.parent.mkdir(parents=True, exist_ok=True)

    hiz = float(_ayar(ayarlar, "ayarlar.speed", 1.15))
    headers = {
        "Authorization": f"Bearer {fish_key}",
        "Content-Type": "application/json",
        "model": "s2.1-pro-free",
    }
    payload = {
        "text": metin,
        "reference_id": fish_voice_id,
        "format": "mp3",
        "prosody": {"speed": hiz},
    }

    for deneme in range(1, 3):
        try:
            log.info("Fish Audio TTS çağrılıyor (deneme %d/2, ses_id: %s)...", deneme, fish_voice_id)
            r = requests.post("https://api.fish.audio/v1/tts", headers=headers, json=payload, timeout=45)
            if r.status_code == 200 and len(r.content) > 500:
                cikti_yolu.write_bytes(r.content)
                log.info("Fish Audio seslendirme başarılı: %s (boyut: %d bayt)", cikti_yolu.name, len(r.content))
                return cikti_yolu
            log.warning("Fish Audio TTS hatası (deneme %d/2) [%s]: %s", deneme, r.status_code, r.text[:120])
        except Exception as e:
            log.warning("Fish Audio TTS isteği başarısız (deneme %d/2): %s", deneme, e)
        if deneme < 2:
            time.sleep(2)

    return None


SON_KULLANILAN_MOTOR: str = "ElevenLabs"
KAPANIS_VARYANTLARI: List[Path] = [
    KOK / "assets" / "audio" / f"kapanis_v4_{i}.mp3" for i in (1, 2, 3)
]
_KAPANIS_SAYAC: int = 0


def son_kullanilan_motor() -> str:
    """Son başarılı seslendirmede kullanılan TTS motorunu döner ('ElevenLabs' veya 'Fish Audio')."""
    return SON_KULLANILAN_MOTOR


def ses_etiketi_sec(haber: Any = None) -> str:
    """
    ElevenLabs v4/v3 için haberin kategorisine ve içeriğine göre tek bütünlüklü
    cümle başı performans etiketini (Audio Tag) seçer.
    Cümle ortasında etiket değiştirilmez (ton kırılmasını önlemek için).
    """
    if not haber:
        return "[serious, news anchor]"
    h = dict(haber) if hasattr(haber, "keys") else {}
    kategori = str(h.get("kategori") or "").lower().strip()
    baslik = str(h.get("ig_baslik") or h.get("baslik_orj") or "").lower()
    ozet = str(h.get("slayt_ozet") or h.get("ozet_orj") or "").lower()
    metin = f"{baslik} {ozet}"

    # Kriz, kaza, adli veya olumsuz gelişmelerde her zaman vakur/ciddi haber spikeri tonu
    if _kalip_var_mi(metin, _KRIZ_KELIMELERI):
        return "[serious, news anchor]"

    if kategori in ("teknoloji", "bilim", "spor") or _kalip_var_mi(metin, _SAVUNMA_BASARI_KELIMELERI):
        return "[confident, engaging]"

    return "[serious, news anchor]"


def _muzik_anahtari_sec(haberler: Optional[List[Any]]) -> str:
    """Haber listesinin tur/kategori/duygu profiline göre fon müziği anahtarını seçer."""
    if not haberler:
        return "varsayilan"
    ilk = dict(haberler[0]) if hasattr(haberler[0], "keys") else {}
    if not ilk:
        return "varsayilan"

    tur = str(ilk.get("tur") or "").lower().strip()
    kategori = str(ilk.get("kategori") or "").lower().strip()
    baslik = str(ilk.get("ig_baslik") or ilk.get("baslik_orj") or "").lower()
    ozet = str(ilk.get("slayt_ozet") or ilk.get("ozet_orj") or "").lower()
    metin = f"{baslik} {ozet}"

    if tur == "ekonomi":
        return "piyasa"
    if len(haberler) > 1:
        # Çoklu gündem turlarında yalnızca spor/teknoloji turları özelleşir; genel gündem ana fonla akar
        kategoriler = {str((dict(x) if hasattr(x, "keys") else {}).get("kategori") or "").lower() for x in haberler}
        if kategoriler == {"spor"}:
            return "spor"
        if kategoriler <= {"teknoloji", "bilim"}:
            return "teknoloji"
        return "varsayilan"

    if _kalip_var_mi(metin, _KRIZ_KELIMELERI):
        return "kriz"
    if kategori == "bilim" or _kalip_var_mi(metin, _SAVUNMA_BASARI_KELIMELERI):
        return "basari"
    if kategori == "spor":
        return "spor"
    if tur in ("dosya", "kronoloji") or _kalip_var_mi(metin, ("dosya", "kronoloji")):
        return "arastirma"
    if kategori == "teknoloji" or _kalip_var_mi(metin, _OTOMOTIV_TEKNO_KELIMELERI):
        return "teknoloji"
    if _kalip_var_mi(metin, _PIYASA_KELIMELERI):
        return "piyasa"
    if kategori == "ekonomi" or _kalip_var_mi(metin, _ARASTIRMA_DOSYA_KELIMELERI):
        return "arastirma"
    if kategori in ("kultur", "yasam"):
        return "teknoloji"
    onem = int(ilk.get("onem_puani") or 0)
    if onem >= 9 or _kalip_var_mi(baslik, ("son dakika", "flaş", "az önce")):
        return "son_dakika_klasik"
    return "varsayilan"


def fon_muzigi_sec(haberler: Optional[List[Any]] = None,
                   ayarlar: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Haberin kategorisine/duygusuna uygun fon müziğini (`yol`, `ad`, `atif`, `anahtar`) döner."""
    anahtar = _muzik_anahtari_sec(haberler)
    konfig = _ayar(ayarlar, "muzik_haritasi", {}) or {}
    if not isinstance(konfig, dict):
        konfig = {}

    secim = konfig.get(anahtar) if isinstance(konfig.get(anahtar), dict) else None
    if not secim:
        secim = _VARSAYILAN_MUZIK_HARITASI.get(anahtar, _VARSAYILAN_MUZIK_HARITASI["varsayilan"])

    dosya_adi = str(secim.get("dosya") or "haber_fon.mp3").strip()
    yol = Path(dosya_adi)
    if not yol.is_absolute():
        yol = SES_KLASORU / dosya_adi

    atif = str(secim.get("atif") or "").strip()
    if not yol.exists():
        yol = FON_MUZIGI
        anahtar = "varsayilan"
        atif = ""

    return {
        "anahtar": anahtar,
        "yol": yol,
        "ad": yol.stem.replace("_", " ").title(),
        "atif": atif,
    }


def _hizlandir_atempo(ses_yolu: Path, hiz: float) -> None:
    """
    ElevenLabs v4 API'de speed parametresini yok saydığı için, üretilen MP3'ü
    FFmpeg atempo filtresiyle tonu (pitch) bozmadan hedef hıza (örn. 1.22x) getirir.
    """
    if not ses_yolu.exists() or abs(hiz - 1.0) <= 0.01:
        return
    gecici = ses_yolu.with_name(f"{ses_yolu.stem}_atempo{ses_yolu.suffix}")
    try:
        r = subprocess.run(
            [
                imageio_ffmpeg.get_ffmpeg_exe(), "-y",
                "-i", str(ses_yolu),
                "-filter:a", f"atempo={hiz:.2f}",
                "-c:a", "libmp3lame", "-q:a", "2",
                str(gecici),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode == 0 and gecici.exists() and gecici.stat().st_size > 500:
            gecici.replace(ses_yolu)
        else:
            gecici.unlink(missing_ok=True)
    except Exception as e:
        log.debug("atempo hızlandırma uygulanamadı (%s): %s", ses_yolu.name, e)
        gecici.unlink(missing_ok=True)


def _elevenlabs_aktif_mi(ayarlar: Optional[Dict[str, Any]]) -> bool:
    motor = str(_ayar(ayarlar, "motor", "") or "").strip().lower()
    if motor == "gemini":
        return False
    el_flag = _ayar(ayarlar, "elevenlabs_aktif", None)
    if el_flag is not None:
        return bool(el_flag)
    return True


_VARSAYILAN_GEMINI_SES_HARITASI: Dict[str, Dict[str, str]] = {
    "kriz": {
        "ses": "Orus",
        "stil": "urgent, serious Turkish breaking news anchor, heightened tension, crisp articulation, punchy emphasis",
    },
    "dunya": {
        "ses": "Orus",
        "stil": "serious, composed Turkish international news anchor, crisp articulation, steady broadcast cadence",
    },
    "spor": {
        "ses": "Orus",
        "stil": "energetic, confident, deep-voiced Turkish sports anchor, crisp articulation, upbeat broadcast pace",
    },
    "ekonomi": {
        "ses": "Charon",
        "stil": "measured, sharp, analytical Turkish financial news anchor, clear steady broadcast pace",
    },
    "teknoloji": {
        "ses": "Sadaltager",
        "stil": "knowledgeable, crisp, modern Turkish technology journalist, clear diction",
    },
    "bilim": {
        "ses": "Sadaltager",
        "stil": "clear, curious, authoritative Turkish science news presenter",
    },
    "yasam": {
        "ses": "Kore",
        "stil": "confident, warm, crystal-clear Turkish female TV news anchor",
    },
    "kultur": {
        "ses": "tr-tr-storyteller-1",
        "stil": "warm, polished Turkish culture storyteller from Istanbul, crisp clear broadcast pace",
    },
    "varsayilan": {
        "ses": "Orus",
        "stil": "serious, authoritative Turkish news anchor, heightened clarity, crisp articulation, punchy emphasis",
    },
}


def gemini_ses_sec(
    haber: Any = None, ayarlar: Optional[Dict[str, Any]] = None
) -> tuple[str, str]:
    """Haber kategorisi/duygusuna göre (gemini_ses_adi, speech_metadata_style) döner."""
    kategori = ""
    baslik = ""
    ozet = ""
    onem = 0
    if haber is not None:
        h = dict(haber) if hasattr(haber, "keys") else (haber if isinstance(haber, dict) else {})
        kategori = str(h.get("kategori") or "").strip().lower()
        baslik = str(h.get("ig_baslik") or h.get("baslik_orj") or "")
        ozet = str(h.get("slayt_ozet") or "")
        try:
            onem = int(h.get("onem_puani") or 0)
        except (TypeError, ValueError):
            onem = 0

    metin = f"{baslik} {ozet}"
    anahtar = "varsayilan"
    if _kalip_var_mi(metin, _KRIZ_KELIMELERI) or onem >= 9:
        anahtar = "kriz"
    elif kategori in _VARSAYILAN_GEMINI_SES_HARITASI:
        anahtar = kategori

    g_cfg = _ayar(ayarlar, "gemini_tts", {}) or {}
    harita = g_cfg.get("ses_haritasi") if isinstance(g_cfg, dict) else {}
    secim = harita.get(anahtar) if isinstance(harita, dict) else None
    if not isinstance(secim, dict):
        secim = _VARSAYILAN_GEMINI_SES_HARITASI.get(anahtar, _VARSAYILAN_GEMINI_SES_HARITASI["varsayilan"])
    vars_ses = str((g_cfg.get("varsayilan_ses") if isinstance(g_cfg, dict) else None) or "Orus")
    vars_stil = str(
        (g_cfg.get("varsayilan_stil") if isinstance(g_cfg, dict) else None)
        or _VARSAYILAN_GEMINI_SES_HARITASI["varsayilan"]["stil"]
    )
    return str(secim.get("ses") or vars_ses), str(secim.get("stil") or vars_stil)


def _wav_mp3_yap(wav_yolu: Path, mp3_yolu: Path, hiz: float = 1.0) -> bool:
    """Gemini WAV çıktısını FFmpeg ile opsiyonel atempo hızlandırarak MP3'e çevirir."""
    komut = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-i", str(wav_yolu)]
    if abs(hiz - 1.0) > 0.01:
        komut += ["-filter:a", f"atempo={hiz:.2f}"]
    komut += ["-c:a", "libmp3lame", "-b:a", "128k", str(mp3_yolu)]
    try:
        r = subprocess.run(komut, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0 and mp3_yolu.exists() and mp3_yolu.stat().st_size > 500
    except Exception as e:
        log.warning("WAV->MP3 dönüşümü başarısız: %s", e)
        return False


def gemini_tts_seslendir(
    metin: str,
    ayarlar: Optional[Dict[str, Any]] = None,
    cikti_yolu: Optional[Path] = None,
    haber: Any = None,
    baslik: Optional[str] = None,
    ozet: Optional[str] = None,
) -> Optional[Path]:
    """
    Metni Gemini 3.8 TTS (v1beta/interactions) ile seslendirir.
    `baslik` + `ozet` ayrı verilirse çok turlu `speech_metadata` ve `<short pause>`
    ile haber başlığını vurucu, özeti dengeli spiker tonunda okur.
    """
    import base64

    key = (os.getenv("GEMINI_API_KEY", "") or "").strip()
    if not key:
        log.info("GEMINI_API_KEY yok, Gemini TTS atlanıyor.")
        return None

    g_cfg = _ayar(ayarlar, "gemini_tts", {}) or {}
    if not isinstance(g_cfg, dict):
        g_cfg = {}
    ses_adi, temel_stil = gemini_ses_sec(haber, ayarlar)
    ana_model = str(g_cfg.get("model") or "gemini-3.8-flash-tts")
    yedek_model = str(g_cfg.get("yedek_model") or "gemini-3.8-flash-lite-tts")
    modeller = list(dict.fromkeys([m for m in (ana_model, yedek_model) if m]))
    hiz = float(g_cfg.get("hiz") or 1.10)

    def _hazir(s: str, es_ekle: bool = False) -> str:
        temiz_s = (s or "").strip()
        if not temiz_s:
            return ""
        # Demo #7 tarzı: başlıktaki ':' duraksamalarını doğal nefes/es olarak ver
        if es_ekle and ": " in temiz_s:
            temiz_s = temiz_s.replace(": ", "... <short pause> ", 1)
        return temiz_s

    icerik: List[Dict[str, Any]] = []
    if baslik and ozet and baslik.strip() and ozet.strip():
        icerik.append({
            "type": "text",
            "text": _hazir(baslik, es_ekle=True),
            "annotations": [{
                "type": "speech_metadata",
                "style": f"{temel_stil}, heightened tension, punchy opening news lead",
            }],
        })
        icerik.append({
            "type": "text",
            "text": f"<short pause> {_hazir(ozet)}",
            "annotations": [{
                "type": "speech_metadata",
                "style": "measured, grave, crisp Turkish evening news anchor, clear steady broadcast cadence",
            }],
        })
    else:
        icerik.append({
            "type": "text",
            "text": _hazir(metin, es_ekle=True),
            "annotations": [{"type": "speech_metadata", "style": temel_stil}],
        })

    if not any(p["text"] for p in icerik):
        return None

    hedef = Path(cikti_yolu or CIKTI / f"ses_gemini_{os.getpid()}_{int(time.time() * 1000)}.mp3")
    hedef.parent.mkdir(parents=True, exist_ok=True)
    wav_gecici = hedef.with_suffix(".wav")
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}

    for model_id in modeller:
        payload = {
            "model": model_id,
            "input": [{"type": "user_input", "content": icerik}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": ses_adi}]},
        }
        for deneme in range(1, 3):
            try:
                r = requests.post(url, headers=headers, json=payload, timeout=60)
                if r.status_code == 200:
                    b64 = None
                    for st in (r.json() or {}).get("steps", []):
                        if st.get("type") == "model_output":
                            for c in st.get("content", []):
                                if c.get("type") == "audio" and c.get("data"):
                                    b64 = c["data"]
                    if b64:
                        wav_gecici.write_bytes(base64.b64decode(b64))
                        ok = _wav_mp3_yap(wav_gecici, hedef, hiz=hiz)
                        wav_gecici.unlink(missing_ok=True)
                        if ok:
                            log.info(
                                "Gemini TTS başarılı: %s (model=%s, ses=%s, boyut=%d B)",
                                hedef.name, model_id, ses_adi, hedef.stat().st_size,
                            )
                            return hedef
                log.warning("Gemini TTS hatası (%s deneme %d/2) [%s]: %s", model_id, deneme, r.status_code, r.text[:140])
                if r.status_code in (401, 403):
                    return None
                if r.status_code == 429:
                    break  # kota: hemen yedek modele geç
            except Exception as e:
                log.warning("Gemini TTS isteği başarısız (%s deneme %d/2): %s", model_id, deneme, e)
            if deneme < 2:
                time.sleep(1.5)
    wav_gecici.unlink(missing_ok=True)
    return None


def metin_seslendir(
    metin: str,
    ayarlar: Optional[Dict[str, Any]] = None,
    cikti_yolu: Optional[Path] = None,
    ton_etiketi: Optional[str] = None,
    haber: Any = None,
    baslik: Optional[str] = None,
    ozet: Optional[str] = None,
) -> Optional[Path]:
    """
    Metni aktif motora göre seslendirir:
      - Varsayılan (`motor: "gemini"` / `elevenlabs_aktif: false`): Gemini 3.8 Flash TTS
        (→ Flash-Lite TTS → Fish Audio yedeği).
      - ElevenLabs aktifse (`elevenlabs_aktif: true`): ElevenLabs → Fish Audio.
    """
    global SON_KULLANILAN_MOTOR
    import re as _re
    ham_metin = (metin or "").strip()
    # Başta hazır [...] etiketi varsa okunuş dönüşümünden önce ayır
    bas_etiket = ton_etiketi
    m_etiket = _re.match(r"^(\[[^\]]+\])\s*(.*)$", ham_metin, flags=_re.DOTALL)
    if m_etiket:
        bas_etiket = bas_etiket or m_etiket.group(1).strip()
        ham_metin = m_etiket.group(2).strip()

    # Okunuş (kalıcı DB sözlüğü destekli), sonra tek harfin tırnağı ve özel isim kesme kaynaştırması ("Aksoy'un" -> "Aksoyun")
    from . import db
    onbellek = db.telaffuz_onbellek_al()

    def _temizle_okunus(s: str) -> str:
        t = okunus.tek_harfleri_belirginlestir(
            okunus.okunusa_cevir(s, ek_sozluk=onbellek or None)
        )
        return okunus.ses_icin_kesme_kaynat(t)

    temiz = _temizle_okunus(ham_metin)
    if not temiz:
        return None

    # --- 1) Gemini 3.8 Flash TTS (ana motor; ElevenLabs geçici pasif) ---
    if not _elevenlabs_aktif_mi(ayarlar):
        t_baslik = _temizle_okunus(baslik) if baslik else None
        t_ozet = _temizle_okunus(ozet) if ozet else None
        g_yol = gemini_tts_seslendir(
            temiz, ayarlar, cikti_yolu=cikti_yolu,
            haber=haber, baslik=t_baslik, ozet=t_ozet,
        )
        if g_yol:
            SON_KULLANILAN_MOTOR = "Gemini TTS"
            return g_yol
        fish_yol = fish_audio_seslendir(temiz, ayarlar, cikti_yolu=cikti_yolu)
        if fish_yol:
            SON_KULLANILAN_MOTOR = "Fish Audio"
            return fish_yol
        return None

    anahtar = os.getenv("ELEVENLABS_API_KEY", "").strip()

    if anahtar:
        sesler = [s for s in dict.fromkeys([_ayar(ayarlar, "ses_id"), _ayar(ayarlar, "yedek_ses_id"), YEDEK_SES_ID, "r3deco0KTo6o0Kb5inro"]) if s]
        el_cikti = Path(cikti_yolu or CIKTI / f"ses_{os.getpid()}_{int(time.time() * 1000)}.mp3")
        el_cikti.parent.mkdir(parents=True, exist_ok=True)
        basliklar = {"xi-api-key": anahtar, "Content-Type": "application/json"}
        model_id = str(_ayar(ayarlar, "model", "eleven_v4") or "eleven_v4")
        v4_etiketli_mi = model_id.startswith(("eleven_v4", "eleven_v3"))
        aktif_etiket = (bas_etiket or "[serious, news anchor]").strip()
        el_metin = f"{aktif_etiket} {temiz}" if (v4_etiketli_mi and aktif_etiket) else temiz
        hiz = float(_ayar(ayarlar, "ayarlar.speed", 1.22) or 1.22)
        govde = {"text": el_metin, "model_id": model_id,
                 "voice_settings": dict(_ayar(ayarlar, "ayarlar", {}) or {}), "language_code": "tr"}
        for ses_id in sesler:
            kota_bitti = False
            for deneme in range(1, 4):
                try:
                    r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{ses_id}",
                                      headers=basliklar, json=govde, timeout=45)
                    if r.status_code == 200 and len(r.content) > 500:
                        el_cikti.write_bytes(r.content)
                        if v4_etiketli_mi and abs(hiz - 1.0) > 0.01:
                            _hizlandir_atempo(el_cikti, hiz)
                        log.info("ElevenLabs seslendirme başarılı: %s (ses_id: %s, model: %s, boyut: %d bayt)", el_cikti.name, ses_id, model_id, el_cikti.stat().st_size)
                        SON_KULLANILAN_MOTOR = "ElevenLabs"
                        return el_cikti
                    log.warning("ElevenLabs hatası (deneme %d/3) [%s]: %s", deneme, r.status_code, r.text[:120])
                    if r.status_code in (401, 402) or (r.status_code == 400 and "invalid_api_key" in r.text):
                        log.warning("ElevenLabs kimlik/kota hatası (%s): Fish Audio fallback deneniyor.", r.status_code)
                        kota_bitti = True
                        break  # yetki/kota: başka ElevenLabs sesi denemek yerine doğrudan Fish Audio'ya geç
                    if r.status_code in (400, 404) and "voice" in r.text.lower():
                        break  # ses kütüphaneden kalkmış: yedek sese geç
                except Exception as e:
                    log.warning("ElevenLabs isteği başarısız (deneme %d/3): %s", deneme, e)
                if deneme < 3:
                    time.sleep(1.5 * deneme)
            if kota_bitti:
                break
    else:
        log.info("ELEVENLABS_API_KEY yok, doğrudan Fish Audio deneniyor.")

    # 2. Aşama: Fish Audio Fallback Motoru (etiketsiz saf Türkçe metin gönderilir)
    fish_yol = fish_audio_seslendir(temiz, ayarlar, cikti_yolu=cikti_yolu)
    if fish_yol:
        SON_KULLANILAN_MOTOR = "Fish Audio"
        return fish_yol

    return None


def _slayt_metni(haber: Any, alan: str, ayarlar: Optional[Dict[str, Any]]) -> str:
    """Slayta basılan metnin AYNISI (içerik filtresinden geçmiş)."""
    from . import slaytlar
    try:
        return (slaytlar._slayt_metni(haber, alan, ayarlar or {}) or "").strip()
    except Exception:
        return ""


_KISALTMA_ISTISNA = {
    "ABD", "AB", "BM", "NATO", "UEFA", "FIFA", "FIBA", "TCMB", "TBMM", "BIST", "BİST",
    "THY", "TFF", "MHK", "PFDK", "SPK", "BDDK", "EPDK", "RTÜK", "MEB", "ÖSYM", "YKS",
    "KPSS", "DGS", "KYK", "SGK", "TÜİK", "AFAD", "TSİ", "GSMH", "GSYH", "KDV", "ÖTV",
    "AI", "GPT", "API", "USB", "SSD", "RAM", "GPU", "CPU", "RTX", "FPS", "GTA", "PS5",
    "OPEC", "FED", "ECB", "IMF", "WHO", "UNICEF", "MIT", "NASA",
}


def _kanca_ses_okunusu(kanca: str) -> str:
    """Tamamen BÜYÜK HARF yazılmış kancayı ses motorunun tek tek hecelememesi için doğal tümce düzenine çeker."""
    s = (kanca or "").strip()
    if not s:
        return ""
    if s != s.upper():
        return s

    sessizler = set("BCÇDFGĞHJKLMNPRSŞTVYZQWX")
    kelimeler = s.split()
    duz = []
    for idx, k in enumerate(kelimeler):
        if "'" in k:
            parca, ek = k.split("'", 1)
            saf_p = "".join(c for c in parca if c.isalpha())
            if saf_p.upper() in _KISALTMA_ISTISNA or (saf_p and len(saf_p) <= 5 and all(c in sessizler for c in saf_p.upper())):
                duz.append(f"{parca}'{ek.replace('İ', 'i').replace('I', 'ı').lower()}")
            else:
                p_k = parca.replace("İ", "i").replace("I", "ı").lower()
                duz.append(f"{p_k[:1].upper()}{p_k[1:]}'{ek.replace('İ', 'i').replace('I', 'ı').lower()}")
            continue

        saf = "".join(c for c in k if c.isalpha())
        if saf.upper() in _KISALTMA_ISTISNA or (saf and len(saf) <= 5 and all(c in sessizler for c in saf.upper())):
            duz.append(k)
        else:
            k_low = k.replace("İ", "i").replace("I", "ı").lower()
            duz.append((k_low[:1].upper() + k_low[1:]) if idx == 0 and k_low else k_low)
    return " ".join(duz)


def _kanca_varsa_oku(haber: Any, ayarlar: Optional[Dict[str, Any]]) -> str:
    """Haberde gerçekten kanca varsa filtreli halini ses açılışı için döndürür."""
    try:
        ham = haber.get("kanca") if isinstance(haber, dict) else (
            haber["kanca"] if hasattr(haber, "keys") and "kanca" in haber.keys() else None
        )
    except Exception:
        ham = None
    if not str(ham or "").strip():
        return ""
    filtreli = _slayt_metni(haber, "kanca", ayarlar)
    return _kanca_ses_okunusu(filtreli)


def slayt_metinleri(haberler: List[Any], ayarlar: Optional[Dict[str, Any]], slayt_sayisi: int) -> List[Optional[str]]:
    """Her slaytta okunacak metin (None = sessiz). Başlık ve özet dışında hiçbir şey okunmaz.

    Tek haber (son dakika, tekil): kapakta (varsa kanca +) başlık + özet, detay sayfaları sesli/sessiz ayara göre.
    Tur (birden çok haber): her slayt YALNIZCA kendi haberinin başlığını okur —
    kullanıcı kararı 2026-09-26 ("elle tetiklediğimde sadece başlıkları okunsun");
    `tur_kipi: kapak` eski davranışa (yalnız ilk slayt, başlık + özet) döner.
    Ekonomi turunun ilk slaytları ısı haritası ve tablo: haber metni okunmaz.
    """
    metinler: List[Optional[str]] = [None] * max(0, slayt_sayisi)
    if not haberler or not metinler:
        return metinler
    ilk = dict(haberler[0]) if hasattr(haberler[0], "keys") else {}
    if ilk.get("tur") == "ekonomi":
        return metinler

    def cumle(*parcalar: str) -> Optional[str]:
        temiz = []
        for p in parcalar:
            p = (p or "").strip()
            if not p:
                continue
            if p[-1] not in ".?!…":
                p += "."
            if not any(p.lower().rstrip(".") in t.lower() for t in temiz):
                temiz.append(p)
        return " ".join(temiz) or None

    if len(haberler) > 1 and _ayar(ayarlar, "tur_kipi", "basliklar") == "basliklar":
        for i in range(min(len(haberler), slayt_sayisi)):
            metinler[i] = cumle(_slayt_metni(haberler[i], "ig_baslik", ayarlar))
        return metinler
    kanca_acilis = _kanca_varsa_oku(haberler[0], ayarlar) if bool(_ayar(ayarlar, "kanca_okunsun", False)) else ""
    from . import filtre
    h0 = haberler[0]
    km_ham = h0.get("kapak_maddeler") if isinstance(h0, dict) else (
        h0["kapak_maddeler"] if hasattr(h0, "keys") and "kapak_maddeler" in h0.keys() else None
    )
    km = filtre.kapak_maddeler_coz(km_ham)
    if km and km.get("sonuc"):
        from . import slaytlar
        ikinci_parca = filtre.markdown_temizle(
            slaytlar._metni_filtrele(km["sonuc"], ayarlar or {})
        )
    else:
        ikinci_parca = _slayt_metni(h0, "slayt_ozet", ayarlar)
    metinler[0] = cumle(
        kanca_acilis,
        _slayt_metni(h0, "ig_baslik", ayarlar),
        ikinci_parca,
    )

    # ⚠️ Tek haberli postta varsayılan olarak YALNIZCA kapak seslendirilir
    # (5 Ara 2026, kullanıcı kararı). detay_okunsun: true yapılırsa paragraflar
    # sayfalara SIRAYLA dağıtılır; sayfadan çok paragraf varsa son sayfa kalanları toplar.
    if _ayar(ayarlar, "detay_okunsun", False):
        detay = _slayt_metni(haberler[0], "detay_metni", ayarlar)
        paragraflar = [x.strip() for x in (detay or "").split("\n\n") if x.strip()]
        detay_slayt = max(0, slayt_sayisi - 1)
        if paragraflar and detay_slayt:
            if len(paragraflar) <= detay_slayt:
                dagitim = [[x] for x in paragraflar]
            else:
                # Son sayfaya artanları ver — hiçbir paragraf kaybolmasın
                kes = detay_slayt - 1
                dagitim = [[x] for x in paragraflar[:kes]] + [paragraflar[kes:]]
            for i, grup in enumerate(dagitim, start=1):
                if i < slayt_sayisi:
                    metinler[i] = cumle(*grup)
    return metinler


def kapanis_cagrisi(ayarlar: Optional[Dict[str, Any]]) -> Optional[str]:
    return (_ayar(ayarlar, "kapanis_cagrisi") or "").strip() or None


def _anlatim_izi(parcalar: List[tuple], toplam_sure: float, cikti: Path) -> Optional[Path]:
    """(ses, başlangıç sn) parçalarını video boyunda tek bir ize yerleştirir."""
    girdiler: List[str] = []
    zincir: List[str] = []
    for i, (yol, bas) in enumerate(parcalar):
        girdiler += ["-i", str(yol)]
        zincir.append(f"[{i}:a]adelay=delays={int(bas * 1000)}:all=1[a{i}]")
    etiket = "".join(f"[a{i}]" for i in range(len(parcalar)))
    zincir.append(f"{etiket}amix=inputs={len(parcalar)}:normalize=0,apad=whole_dur={toplam_sure:.2f}[out]")
    try:
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", *girdiler, "-filter_complex", ";".join(zincir),
                        "-map", "[out]", "-t", f"{toplam_sure:.2f}", "-ar", "44100", "-ac", "2", str(cikti)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return cikti
    except Exception as e:
        log.warning("Anlatım izi kurulamadı: %s", e)
        return None


def seslendirilmis_mi(yol: Optional[Path | str]) -> bool:
    """Sesi son hâlini almış video: youtube_icin_sesli_video_hazirla ona müzik EKLEMEZ.

    O fonksiyon adında "_yt" olmayan her videonun sesini fon müziğiyle DEĞİŞTİRİYOR;
    seslendirmeli video olduğu gibi verilse anlatım silinirdi.
    """
    return bool(yol) and Path(yol).stem.endswith("_sesli")


def sesli_video_hazirla(video_yolu: Path, konusma: Optional[Path], muzik: bool,
                        ayarlar: Optional[Dict[str, Any]] = None,
                        cikti_yolu: Optional[Path | str] = None,
                        haberler: Optional[List[Any]] = None) -> Path:
    """Anlatım (varsa) + fon müziği (istenirse) → "<ad>_sesli.mp4", ses seviyesi normalleşmiş."""
    cikti = Path(cikti_yolu) if cikti_yolu else video_yolu.with_name(f"{video_yolu.stem}_sesli.mp4")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    seviye = f"loudnorm=I={_ayar(ayarlar, 'hedef_lufs', -14)}:TP=-1.5:LRA=11"
    muzik_seviye = _ayar(ayarlar, "fon_muzik_seviyesi", 0.55)
    muzik_yolu = FON_MUZIGI
    if muzik:
        muzik_yolu = fon_muzigi_sec(haberler, ayarlar)["yol"]
    muzikli = muzik and muzik_yolu.exists()
    if konusma and muzikli:
        komut = [ffmpeg, "-y", "-i", str(video_yolu), "-i", str(konusma), "-stream_loop", "-1", "-i", str(muzik_yolu),
                 "-filter_complex", f"[1:a]{seviye}[v];[2:a]volume={muzik_seviye}[m];[v][m]amix=inputs=2:duration=first:"
                 f"dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]", "-map", "0:v", "-map", "[aout]"]
    elif konusma:
        komut = [ffmpeg, "-y", "-i", str(video_yolu), "-i", str(konusma), "-map", "0:v", "-map", "1:a", "-af", seviye]
    elif muzikli:  # seslendirme düştü ama müzik istendi: eskisi gibi fon müzikli
        komut = [ffmpeg, "-y", "-i", str(video_yolu), "-stream_loop", "-1", "-i", str(muzik_yolu),
                 "-map", "0:v", "-map", "1:a", "-filter:a", "volume=0.20"]
    else:  # müziksiz ve ses yok: sessiz video "_sesli" adıyla; yükleyici müzik eklemesin
        komut = [ffmpeg, "-y", "-i", str(video_yolu), "-c", "copy"]
    komut += ([] if komut[-1] == "copy" else ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest"])
    komut += ["-movflags", "+faststart", str(cikti)]
    subprocess.run(komut, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cikti


def _onbellekli_seslendir(metin: str, ayarlar: Optional[Dict[str, Any]]) -> Optional[Path]:
    """
    Kapanış çağrısı her videoda aynı: git'te kalıcı kayıtlı 3 varyanttan
    (assets/audio/kapanis_v4_1..3.mp3) dönüşümlü seçer; API kredisi ve süre harcamaz.
    """
    global _KAPANIS_SAYAC
    ses_id = _ayar(ayarlar, "ses_id") or "KAGDtM2gzDrjWlUp2KNe"
    if ses_id == "KAGDtM2gzDrjWlUp2KNe" and "takipte kalın" in (metin or "").lower():
        mevcut = [p for p in KAPANIS_VARYANTLARI if p.exists() and p.stat().st_size > 500]
        if mevcut:
            secilen = mevcut[_KAPANIS_SAYAC % len(mevcut)]
            _KAPANIS_SAYAC += 1
            return secilen

    anahtar = hashlib.md5(repr((ses_id, _ayar(ayarlar, "ayarlar"), metin)).encode()).hexdigest()[:16]
    yol = CIKTI / "ses_onbellek" / f"{anahtar}.mp3"
    if yol.exists() and yol.stat().st_size > 500:
        return yol
    return metin_seslendir(metin, ayarlar, cikti_yolu=yol)


def anlatimli_video_uret(dikey_gorseller: List[Path | str], haberler: List[Any],
                         ayarlar: Optional[Dict[str, Any]] = None, muzik: bool = True,
                         sonuc: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """Onaylanan 9:16 karelerden seslendirmeli video; dönüş her zaman "_sesli" adlı.

    Okunan slayt, sesi bitene kadar ekranda kalır; diğerleri video.slayt_surelerini_hesapla
    kadar. Kapanış çağrısı son sesli slaytın ardından gelir (yalnızca kapak okunduğunda
    1. slaytın hemen ardına, turda son slaytın sonuna yaslanır).
    Seslendirme düşerse video seslendirmesiz çıkar ve sonuc["anlatim"] False olur.
    """
    from . import video

    n = len(dikey_gorseller)
    if not n:
        return None
    metinler = slayt_metinleri(haberler, ayarlar, n)
    sesler: List[Optional[Path]] = []
    for i, metin in enumerate(metinler):
        try:
            if metin:
                ilgili_haber = haberler[min(i, len(haberler) - 1)] if haberler else None
                etiket = ses_etiketi_sec(ilgili_haber)
                from . import db
                onbellek = db.telaffuz_onbellek_al()
                sozluk = okunus.haber_telaffuz_sozlugu(ilgili_haber, ek_onbellek=onbellek)
                metin_hazir = okunus.sozluk_uygula(metin, sozluk) if sozluk else metin
                # Gemini 3.8 TTS çok turlu vurgu için tek haber kapağında başlık & özeti ayrı ilet
                b_parca = o_parca = None
                if i == 0 and ilgili_haber is not None and not _elevenlabs_aktif_mi(ayarlar) and (
                    len(haberler) == 1 or _ayar(ayarlar, "tur_kipi", "basliklar") != "basliklar"
                ):
                    ham_b = _slayt_metni(ilgili_haber, "ig_baslik", ayarlar)
                    ham_o = _slayt_metni(ilgili_haber, "slayt_ozet", ayarlar)
                    if ham_b and ham_o and ham_o.lower() not in ham_b.lower():
                        b_parca = okunus.sozluk_uygula(ham_b, sozluk) if sozluk else ham_b
                        o_parca = okunus.sozluk_uygula(ham_o, sozluk) if sozluk else ham_o
                if b_parca and o_parca:
                    sesler.append(metin_seslendir(
                        f"{etiket} {metin_hazir}", ayarlar,
                        haber=ilgili_haber, baslik=b_parca, ozet=o_parca,
                    ))
                else:
                    sesler.append(metin_seslendir(
                        f"{etiket} {metin_hazir}", ayarlar, haber=ilgili_haber
                    ))
            else:
                sesler.append(None)
        except Exception as e:
            log.warning("Seslendirme üretilemedi: %s", e)
            sesler.append(None)
    cagri = None
    if any(sesler) and kapanis_cagrisi(ayarlar):
        cagri = _onbellekli_seslendir(kapanis_cagrisi(ayarlar), ayarlar)
    if sonuc is not None:
        sonuc["anlatim"] = any(sesler)
        if any(sesler):
            sonuc["motor"] = son_kullanilan_motor()

    sureler = list(video.slayt_surelerini_hesapla(n, haberler=haberler))
    sure_ses = [ses_suresi_ogren(s) if s else 0.0 for s in sesler]
    for i, d in enumerate(sure_ses):
        if d:
            gecis = GECIS_SN if i < n - 1 else 0.0
            sureler[i] = round(max(sureler[i], ANLATIM_ONCESI_SN + d + ANLATIM_SONRASI_SN + gecis), 2)
    parcalar = [(s, sum(sureler[:i]) + ANLATIM_ONCESI_SN) for i, s in enumerate(sesler) if s]
    if cagri:
        d_cagri = ses_suresi_ogren(cagri)
        # Son sesli slaytın ardından yerleşir: tek haberde 1. slaytta anlatımın hemen ardına,
        # çok slaytlı sesli turda son slaytın sonuna yaslanır.
        son_sesli_idx = max(i for i, s in enumerate(sesler) if s)
        son_sesli_bas = sum(sureler[:son_sesli_idx])
        asgari = son_sesli_bas + ANLATIM_ONCESI_SN + sure_ses[son_sesli_idx] + CAGRI_ARASI_SN
        son_slayt_mi = (son_sesli_idx == n - 1)
        gecis = 0.0 if son_slayt_mi else GECIS_SN
        sureler[son_sesli_idx] = round(
            max(sureler[son_sesli_idx], asgari - son_sesli_bas + d_cagri + ANLATIM_SONRASI_SN + gecis),
            2,
        )
        cagri_bas = (
            max(asgari, sum(sureler) - d_cagri - ANLATIM_SONRASI_SN)
            if son_slayt_mi
            else asgari
        )
        parcalar.append((cagri, cagri_bas))

    hareket_orani = 0.0
    g_ayar = (ayarlar or {}).get("genel") or {}
    if n == 1 and bool(g_ayar.get("oto_reels_hareket_ab_aktif", False)):
        tum_hareket = bool(g_ayar.get("oto_reels_hareket_tum", False))
        ilk_id = (
            haberler[0].get("id")
            if haberler and isinstance(haberler[0], dict)
            else (
                haberler[0]["id"]
                if haberler and hasattr(haberler[0], "keys") and "id" in haberler[0].keys()
                else None
            )
        )
        if tum_hareket or (ilk_id is not None and str(ilk_id).isdigit() and int(ilk_id) % 2 == 1):
            hareket_orani = max(0.0, min(0.06, float(g_ayar.get("oto_reels_hareket_orani", 0.035))))

    sessiz_gecici = CIKTI / f"gecici_anlatim_{os.getpid()}_{int(time.time() * 1000)}.mp4"
    sessiz = Path(video.slaytlardan_reels_uret(dikey_gorseller, cikti_yolu=sessiz_gecici, fps=30, gecis_suresi=GECIS_SN,
                                              slayt_sureleri=sureler, haberler=haberler,
                                              hafif_hareket_orani=hareket_orani))
    anlatim = _anlatim_izi(parcalar, sum(sureler), sessiz.with_name(f"{sessiz.stem}_anlatim.wav")) if parcalar else None
    if sonuc is not None:
        sonuc["anlatim"] = bool(anlatim)
    try:
        muzik_secim = fon_muzigi_sec(haberler, ayarlar)
        cikti = sesli_video_hazirla(sessiz, anlatim, muzik, ayarlar, haberler=haberler)
        if sonuc is not None:
            sonuc["fon_muzik_ad"] = muzik_secim["ad"]
            sonuc["fon_muzik_anahtar"] = muzik_secim["anahtar"]
            sonuc["fon_muzik_atif"] = muzik_secim["atif"] if muzik else ""
            sonuc["fon_muzik_atif_muzikli"] = muzik_secim["atif"]
        # Eğer müziksiz istendiyse ama YouTube/Facebook için fon müzikli versiyon da gerekiyorsa:
        if not muzik and sonuc is not None:
            muzikli_yol = sessiz.with_name(f"{sessiz.stem}_muzikli_sesli.mp4")
            try:
                sonuc["video_muzikli"] = sesli_video_hazirla(
                    sessiz, anlatim, True, ayarlar, cikti_yolu=muzikli_yol, haberler=haberler
                )
            except Exception as e_m:
                log.warning("YouTube/FB için fon müzikli versiyon üretilemedi: %s", e_m)
        elif muzik and sonuc is not None:
            sonuc["video_muzikli"] = cikti
    except Exception as e:
        log.warning("Ses miksi başarısız, sessiz videoyla devam: %s", e)
        return sessiz
    for ara in (sessiz, anlatim):
        if ara:
            Path(ara).unlink(missing_ok=True)
    return cikti
