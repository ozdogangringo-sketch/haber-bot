"""
secim.py — Turda hangi haberlerin yayınlanacağına karar verir.

ÇÖZDÜĞÜ SORUN — tavuk-yumurta:
    Seçim skoru `onem_puani`ye dayanıyor, ama o puanı Gemini üretiyor.
    Yani "hangisi önemli" sorusunu cevaplamak için önce hepsine metin
    ürettirmek gerekiyor. Havuzda 200+ haber var; hepsine metin üretmek
    hem kotayı hem 200 makale indirmeyi göze almak demek — turun süresi
    dakikalardan saate çıkar.

    Çözüm iki aşamalı:
      1. ÖN ELEME (bedava, LLM yok): tazelik + kaynak ağırlığı + kategori
         ile havuzu ~2 kat adaya indir.
      2. ASIL SEÇİM: yalnızca o adaylara metin üretilir, sonra gerçek
         skorla en iyi N tanesi alınır.

    Ön eleme neden güvenli: elediğimiz haberler ya bayat ya düşük ağırlıklı
    kaynaktan. İkisi de zaten asıl skorda dibe düşecek şeyler.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

# Aday havuzu, yayınlanacak sayının kaç katı olsun.
# 2.5 seçildi: elenen haber yerine yedek kalsın ama boşuna metin
# üretilmesin. 10 slayt için ~25 adaya metin üretiliyor.
ADAY_KATSAYISI = 2.5


def _yas_saat(haber) -> float:
    """Haberin yayınlanmasından bu yana geçen saat."""
    ham = haber["yayin_tarihi"]
    if not ham:
        return 999.0
    try:
        t = datetime.fromisoformat(ham)
    except ValueError:
        return 999.0
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600


# Başlıkta "bir şey OLDU" sinyali — ön elemede puanı yükseltir.
OLAY_SINYALLERI = [
    "tutukland", "gözaltına", "öldü", "hayatını kaybet", "yaraland",
    "keşfet", "rekor", "ilk kez", "kazandı", "şampiyon", "patlad",
    "yangın", "çöktü", "düştü", "kaza", "istifa", "görevden al", "zam",
    "operasyon", "baskın", "saldır", "yürürlüğe", "erteledi", "geriledi",
    "yükseldi",
    # ⚠️ FAYDA/FIRSAT SİNYALLERİ (20 Ağu 2026).
    #
    # Kullanıcı "Google öğrencilere Gemini üyeliği verdi" gibi haberleri
    # istedi: insanların tanıdıklarına GÖNDERDİĞİ, işe yarayan haberler.
    # Ölçüldü — o başlık bu listeden 0 puan alıyordu (rakam yok, olay
    # fiili yok), oysa "3 araç çarpıştı, 2 yaralı" 20 puan alıyordu.
    # Bu yüzden fırsat haberleri ön elemede metin bile üretilmeden
    # eleniyordu.
    "ücretsiz", "bedava", "indirim", "kampanya", "burs", "hibe",
    "destek paketi", "başvuru", "erişime açtı", "erişime açıldı",
    "hediye", "fırsat", "son gün", "uzatıldı", "yürürlükte",
]

# Başlıkta "biri bir şey DEDİ" sinyali — puanı düşürür.
ACIKLAMA_SINYALLERI = [
    "değerlendir", "kınad", "temenni", "vurgulad", "belirtti", "mesaj",
    "tebrik", "anma", "ziyaret", "katıldı",
]


def _tr_kucult(metin: str) -> str:
    """Türkçe İ/I tuzağına düşmeden metni küçük harfe indirger."""
    return (metin or "").replace("İ", "i").replace("I", "ı").lower()


# ----------------------------------------------------------------------
# FORMULA 1 VE MOTOR SPORLARI SEANS FİLTRESİ & ÖNEM SİNYALİ (7 Ara 2026)
# ----------------------------------------------------------------------
# Rutin antrenman (1./2./3. antrenman, FP1-3) ve sıralama turları (pole, Q1-3)
# ekstrem bir olay (büyük kaza, alev, hastane, diskalifiye, FIA skandalı)
# yoksa havuza ve önerilere girmez. Yarış sonuçları ve F1 skandalları ise
# başlıktaki rakam/kazananı/ceza körlüğünü aşarak güçlü biçimde öne çıkarılır.
_MOTORSPORT_SEANS_BAGLAM_DESEN = re.compile(
    r"\b(?:f1|formula\s*[123e]|grand\s*prix|gp|fia|motogp|wsbk|superbike|"
    r"indycar|nascar|wrc|padok|fp[123]|q[123]|sq[123]|pole\s*pozisyon\w*|"
    r"sprint\s*(?:sıralama|seans\w*)|serbest\s*antrenman|[123]\.\s*antrenman|"
    r"sıralama\s*(?:turu|turları|turlarında|seansı|seansında|sonuçları)|"
    r"takımlar\s*şampiyonas\w*|pilotlar\s*şampiyonas\w*|"
    r"verstappen|hamilton|leclerc|norris|piastri|russell|antonelli|"
    r"hadjar|tsunoda|stroll|albon|hulkenberg|gasly|ocon|bearman|lawson|"
    r"colapinto|bortoleto|mclaren|haas|sauber|razgatlıoğlu|"
    r"yas\s*marina|monza|suzuka|interlagos|silverstone)\b"
)
_F1_RUTIN_ANTRENMAN_DESEN = re.compile(
    r"\b(?:[123]\.\s*antrenman|serbest\s*antrenman|fp[123])\b"
)
_F1_RUTIN_SIRALAMA_DESEN = re.compile(
    r"\b(?:sprint\s+sıralama|sıralama\s+(?:turu|turları|turlarında|seansı|seansında|sonuçları)|sq[123]|q[123])\b|"
    r"\b(?:gp|f1|formula\s*[123e]|motogp|wsbk)\b[^\n:]{0,28}\bsıralama\b"
    r"(?=\s*[:\-–]|\s+(?:tur|seans|sonuç|lider|birinci))"
)
_F1_POLE_DESEN = re.compile(
    r"\bpole(?:'[üui]|(?:\s+pozisyon\w*)|\s+(?:aldı|kazandı|sahibi))?\b"
)
_F1_EKSTREM_DESEN = re.compile(
    r"\b(?:ağır\s+kaza|büyük\s+kaza|feci\s+kaza|korkutan\s+kaza|şiddetli\s+kaza|"
    r"kaza\s+yaptı|bariyer\w*\s+çarpt\w*|duvara\s+çarpt\w*|takla\s+att\w*|"
    r"parçalandı|alev\s+ald\w*|yangın|hastane\w*|yaraland\w*|hayatını\s+kaybet\w*|"
    r"sağlık\s+durumu|ambulans|helikopter|bilinci|diskalifiye|ihraç|skandal|"
    r"hiley\w*|usulsüzlük|kural\s+ihlali|inceleme\s+başlat\w*|soruşturma|"
    r"büyük\s+ceza|ağır\s+ceza|şok\s+ceza|puan\s+sil\w*|elinden\s+al\w*|"
    r"geri\s+alındı|kavga|yumruk|sabotaj|facia|fırtına|sel|"
    r"iptal\s+edildi|ertelendi)\b"
)
_F1_HARIC_SERI_DESEN = re.compile(
    r"\b(?:formula\s*[23e]|f[23]|f1\s*(?:2[0-9]|oyun\w*|academy)|"
    r"motogp|wsbk|superbike|simülasyon|espor)\b"
)
_F1_ACIK_DESEN = re.compile(
    r"\b(?:f1|formula\s*1|grand\s*prix|takımlar\s*şampiyonas\w*|"
    r"pilotlar\s*şampiyonas\w*|verstappen|leclerc|norris|piastri|"
    r"antonelli|hadjar|tsunoda|mclaren|haas|sauber|padok)\b"
)
_F1_IKINCIL_DESEN = re.compile(
    r"\b(?:fia|hamilton|russell|sainz|ferrari|red\s*bull|mercedes|"
    r"aston\s*martin|alpine|williams|gp)\b"
)
_F1_IKINCIL_BAGLAM_DESEN = re.compile(
    r"\b(?:yarış\w*|grand\s*prix|gp|fia|şampiyon\w*|podyum\w*|ceza\w*|"
    r"diskalifiye|inceleme|skandal|transfer|pilot\w*|takım\s+patron\w*|"
    r"pit\s+stop|final\s+yarış\w*)\b"
)
_F1_SKANDAL_DESEN = re.compile(
    r"\b(?:ceza\s+ald\w*|ceza\s+ver\w*|puan\s+sil\w*|diskalifiye|ihraç|"
    r"skandal|inceleme\w*|soruşturma|yasakland\w*|kovuldu|görevden\s+al\w*|"
    r"yollarını\s+ayırdı|imza\s+attı|anlaştı|transfer\s+ol\w*|"
    r"üçüncülüğü\s+kaybet\w*|birinciliği\s+kaybet\w*|zaferi\s+alındı|"
    r"ağır\s+kaza|feci\s+kaza|korkutan\s+kaza|kural\s+ihlali|usulsüz\w*)\b"
)
_F1_YARIS_SONUC_DESEN = re.compile(
    r"\b(?:kazandı|kazananı|galibi|zafer\w*|podyum\w*|şampiyon\w*|"
    r"ip[iı]\s+göğüsledi|ilk\s+sırada\s+bitirdi|final\s+yarış\w+)\b"
)
_F1_DEMEC_DESEN = re.compile(
    r"(?:^[^:]{2,32}:\s*[\"“]|"
    r"\b(?:düşünüyorum|umuyorum|hedefimiz|odaklandık|memnunum|üzgünüm|"
    r"endişeli|bekliyoruz|inanıyorum|çalışacağız|konuştu|değerlendirdi|"
    r"açıklamalarında\s+bulundu)\b)"
)


def _f1_olayi_mi(b: str) -> bool:
    """Metnin F2/MotoGP dışı gerçek bir Formula 1 bağlamında olup olmadığını döndürür."""
    if not b or _F1_HARIC_SERI_DESEN.search(b):
        return False
    if _F1_ACIK_DESEN.search(b):
        return True
    return bool(_F1_IKINCIL_DESEN.search(b) and _F1_IKINCIL_BAGLAM_DESEN.search(b))


def f1_rutin_seans_elenmeli_mi(baslik: str, alternatif_baslik: str = "") -> bool:
    """
    Rutin F1/motorsport sıralama ve antrenman turlarını eler; ancak büyük kaza,
    diskalifiye, skandal veya iptal gibi ekstrem olay varsa GEÇİRİR.
    Futbol puan sıralaması veya takım antrenmanı gibi motor sporları dışı haberlere dokunmaz.
    """
    parcalar = [_tr_kucult(m) for m in (baslik, alternatif_baslik) if m]
    if not parcalar:
        return False
    birlesik = " ".join(parcalar)
    if not _MOTORSPORT_SEANS_BAGLAM_DESEN.search(birlesik):
        return False
    if _F1_EKSTREM_DESEN.search(birlesik):
        return False
    for b in parcalar:
        if _F1_RUTIN_ANTRENMAN_DESEN.search(b) or _F1_RUTIN_SIRALAMA_DESEN.search(b):
            return True
        if _F1_POLE_DESEN.search(b) and not re.search(
            r"\bpole'den\b|pozisyonundan\b|\b(?:yarış\w*\s+(?:kazandı|galibi)|"
            r"yarışın\s+kazananı|gp\s+kazandı|podyum\w*|şampiyon\w*)\b",
            b,
        ):
            return True
    return False


def _icerik_puani(baslik: str) -> float:
    """
    Başlığa bakarak haberin "olay mı, açıklama mı" olduğunu tahmin eder.

    LLM YOK, bedava. Ön eleme aşamasında elimizde yalnızca başlık var;
    önem puanı henüz üretilmedi (tavuk-yumurta sorunu, bkz. modül
    açıklaması). Bu kaba sinyal o boşluğu dolduruyor.

    Ölçüldü (19 Ağu 2026): "Dışişleri Bakanlığından Dünya İnsani Günü
    mesajı" listeden geriledi, trafik kazaları ve operasyon haberleri
    öne çıktı.
    """
    b = _tr_kucult(baslik)
    puan = 0.0
    if re.search(r"\d", baslik or ""):
        puan += 8                                  # somut rakam taşıyor
    if any(k in b for k in OLAY_SINYALLERI):
        puan += 12
    if any(k in b for k in ACIKLAMA_SINYALLERI):
        puan -= 10

    if f1_rutin_seans_elenmeli_mi(baslik):
        puan -= 25.0
    elif _f1_olayi_mi(b):
        if _F1_SKANDAL_DESEN.search(b):
            puan += 20.0
        elif _F1_YARIS_SONUC_DESEN.search(b):
            puan += 12.0 if "kazandı" in b or "şampiyon" in b else 18.0
        elif _F1_DEMEC_DESEN.search(b):
            puan -= 10.0
    return puan


_ETKILESIM_BONUS_DESEN = re.compile(
    r"\b(kyk|burs|asgari|maaş|maas|emekli|ikramiye|zam|indirim|vergi|faiz|"
    r"enflasyon|dolar|altın|altin|akaryakıt|benzin|motorin|kira|ehliyet|"
    r"pasaport|sınav|yks|kpss|ösym|deprem|fenerbahçe|galatasaray|beşiktaş|"
    r"trabzonspor|milli takım|derbi|togg|yapay zeka|iphone|bist|hisse|"
    r"formula\s*1|f1|grand\s*prix|verstappen|hamilton|leclerc|norris|"
    r"piastri|ferrari|mclaren|red\s*bull|fia)\b",
    re.IGNORECASE,
)

_REYTING_GUCLU_DESEN = re.compile(
    r"(gözaltı|gözaltına|tutuklan|tahliye|soruşturma|iddianame|mahkeme|"
    r"dava\b|kayyum|görevden al|istifa|ifade verdi|operasyon|skandal|"
    r"otopsi|baskın|itiraf|kara para|yolsuzluk|usulsüzlük|cezaev|"
    r"bayıld|şok\b|ifşa|hapis|yargıtay|aym\b|anayasa mahkemesi|"
    r"galatasaray|fenerbahçe|beşiktaş|trabzonspor|derbi|milli takım|"
    r"arda güler|alperen|osimhen|icardi|tff\b|hakem|süper lig|"
    r"şampiyonlar ligi|eczacıbaşı|vakıfbank|filenin sultanları|"
    r"erdoğan|imamoğlu|mansur yavaş|bahçeli|kabine|beştepe|diploma|kurultay|"
    r"masterchef|survivor|ünlü|oyuncu|şarkıcı|fenomen|"
    r"tasfiye|fon\b|emekli|asgari ücret|akaryakıt|bedelli|kademeli|"
    r"kar tatili|sarı kod|turuncu kod|fırtına|kapatıl|yasaklan|iade|"
    r"ceza kesil|palamut|hgs\b|yaya|yıkım|çöktü|devril|faciası|facia|"
    r"e-5\b|d-?100\b|hatalı yık|yanlış bina|lojman|kira tarif|eksi net|"
    r"boş kağıt|dolandır|haciz)",
    re.IGNORECASE,
)

_KURU_BULTEN_DESEN = re.compile(
    r"(gayrimenkul.{0,20}satış|satışa çıkardı|ihale.{0,15}sonuç|"
    r"yönetmelik.{0,20}güncellen|kontenjan.{0,20}eşiği|engel eşiği|"
    r"tübitak.{0,20}burs|binalarda.{0,25}kontrol|tasteatlas|epic games|"
    r"dünya ekonomik forumu|poincar[ée]|füzyon reaktör|firefox.{0,15}vpn|"
    r"gök taşı|meteor yağmur|haftanın oyuncusu|yeni minivan|"
    r"satışa sunuldu|pole pozisyon|sıralama turu|antrenman turu|"
    r"anthony joshua|tyson fury|fred vasseur|olağan toplantı|haftalık bilgilendirme|"
    r"müze sergi|kültür festivali)",
    re.IGNORECASE,
)

_AKADEMIK_NIS_DESEN = re.compile(
    r"(varsayım|teorem|poincar[ée]|benchmark|klinik\s+faz|faz\s*[123]\s*(?:çalışma|deney|sonuç)|"
    r"fareler\s+üzerinde|laboratuvar\s+deney|protein\s+katlan|car-?t\b|hücre\s+tedavisi|"
    r"gen\s+düzenleme|kuantum\s+(?:algoritma|çip|hesaplama)|kişisel\s+ajan|"
    r"açık\s+kaynak\s+ağırlık|peer-?reviewed|bilimsel\s+makale|füzyon\s+reaktör|"
    r"(?:avrupa|abd|amerika|çin)'d[ae]\s+(?:erişime|kullanıma)\s+aç)",
    re.IGNORECASE,
)

_KATEGORI_BONUS = {
    "turkiye": 0.16,
    "spor": 0.13,
    "ekonomi": 0.12,
    "dunya": 0.08,
    "teknoloji": 0.08,
    "yasam": 0.07,
    "bilim": 0.06,
    "kultur": 0.03,
}


def akademik_nis_mi(haber) -> bool:
    """Soyut akademik/teknik jargon veya Türkiye'de erişilemeyen yabancı lansman sinyali."""
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    metin = f"{h.get('ig_baslik') or ''} {h.get('baslik_orj') or ''}"
    return bool(_AKADEMIK_NIS_DESEN.search(metin))


def reyting_cekimi_var_mi(haber) -> bool:
    """Türk izleyicisini 0,4 saniyede durduran sıcak gündem/yargı/derbi/ünlü/cüzdan-şoku sinyali."""
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    metin = f"{h.get('ig_baslik') or ''} {h.get('baslik_orj') or ''}"
    return bool(_REYTING_GUCLU_DESEN.search(metin)) and not kuru_bulten_mi(h)


def kuru_bulten_mi(haber) -> bool:
    """Dar kesimli kuru kurum duyurusu veya soyut yabancı dolgu haberi tespiti."""
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    metin = f"{h.get('ig_baslik') or ''} {h.get('baslik_orj') or ''}"
    return bool(_KURU_BULTEN_DESEN.search(metin))


def gizli_oncelik(haber, ayarlar: dict | None = None, mutabakat: int = 1) -> float:
    """
    Aynı tam sayı önem puanı bandındaki (örn. iki ayrı '8') haberleri ince
    hassasiyetle ayıran editoryal reyting / tıklanma skoru.

    Doğukan'ın 525 elle seçiminden çıkarılan parmak izi:
      - İnsan, çatışma, yargı/gözaltı/operasyon, Türk derbisi, ünlü/magazin
        ve anında hayat/cüzdan şoku yaratan haberler öne çıkar.
      - Kuru kurum/PDF/ihale duyuruları ve soyut yabancı bilim/AI/spor dolgusu
        (9+ büyük olay değilse) geri plana alınır.
    """
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    onem = float(h.get("onem_puani") or 0)
    paylasim = float(h.get("paylasim_puani") or 0)
    baslik = h.get("ig_baslik") or h.get("baslik_orj") or ""
    kategori = (h.get("kategori") or "").lower()

    reyting_var = reyting_cekimi_var_mi(h)
    kuru_mu = kuru_bulten_mi(h)
    nis_mu = akademik_nis_mi(h)

    puan = onem
    # Eski DB kayıtlarında paylasim=3-5 sıcak gündem haberleri olduğu için
    # reyting sinyali olan haberlere düşük paylasim cezası KESİNLİKLE kesilmez.
    puan += max(0.0, paylasim - 4.0) * 0.18
    if onem < 9 and 0 < paylasim <= 3 and not reyting_var:
        puan -= 0.18
    if reyting_var:
        puan += 0.48
    if onem < 9 and kuru_mu:
        puan -= 0.45
    if onem < 9 and nis_mu and not reyting_var:
        puan -= 0.38
    if onem < 9 and ":" in baslik and not reyting_var:
        puan -= 0.12
    puan += min(4, max(0, (mutabakat or 1) - 1)) * 0.28
    puan += _KATEGORI_BONUS.get(kategori, 0.05)
    if re.search(r"\d", baslik):
        puan += 0.15
    if _ETKILESIM_BONUS_DESEN.search(baslik):
        puan += 0.18
    ic = _icerik_puani(baslik)
    puan += max(-0.45, min(0.45, ic * 0.025))
    puan -= min(0.40, _yas_saat(h) * 0.035)
    return round(puan, 3)


def _kategori_katsayilari(ayarlar: dict) -> dict:
    return (ayarlar.get("secim", {}) or {}).get("kategori_katsayilari", {}) or {}


def on_skor(haber) -> float:
    """
    "Bu haber metin üretmeye değer mi?" sorusunun TEK cevabı.

        ağırlık × 10  −  yaş(saat)  +  içerik sinyali

    ⚠️ NEDEN ORTAK FONKSİYON (4 Eyl 2026): bu formül `on_eleme`de vardı
    ama günlük asıl akış olan `son_dakika.taze_adaylar` onu HİÇ
    kullanmıyordu — orada sıralama düpedüz `ORDER BY agirlik DESC,
    yayin_tarihi DESC` idi. ÖLÇÜLDÜ: tazelik penceresine giren 60
    haberin **54'ünün ağırlığı 10**, yani ağırlık neredeyse hep
    berabere bitiyor ve sıralamayı fiilen SAF TAZELİK belirliyordu.

    Sonuç somut: *"Yaz bitti, işbaşı sendromunu nasıl atlatabilirsiniz"*
    (içerik puanı 0) metin alırken *"Girne'deki gemide can kaybı 12'ye
    yükseldi"* (içerik puanı 20) **45. sırada** bekliyordu. `on_eleme`ye
    yıllar içinde eklenen bütün içerik sinyali mekanizması, günde ~20
    kez çalışan yolda hiç devrede değildi; `on_eleme` ise cron'u kapalı
    `hazirla.py`den günde ~1 kez çağrılıyor.

    ⚠️ Bu, projenin en sık tekrarlayan hatası: **kural doğru ama bir
    kod yolunda uygulanmamış** (1j · 1p · 1f · tazelik sabiti). Formül
    artık tek yerde; yeni bir akış eklerken burayı çağır.
    """
    return ((haber["agirlik"] or 1) * 10
            - _yas_saat(haber)
            + _icerik_puani(haber["baslik_orj"]))


def on_eleme(con, ayarlar: dict, kac: int | None = None) -> list:
    """
    Metin üretilecek adayları seçer. LLM ÇAĞIRMAZ, bedavadır.

    ⚠️ İKİ KATMANLI — HABERLER ÖNCE KENDİ KATEGORİSİNDE YARIŞIR.

    Eski yöntem tek havuzda düz sıralama yapıyordu ve ölçüldüğünde
    (19 Ağu 2026, 1497 haberlik havuz) 25 adayın tamamı 2 kategoriden,
    3 kaynaktan geliyordu: turkiye 17, ekonomi 8. Sebep aritmetik —
    ön skor `ağırlık × 10` ile başlıyor, TRT/AA gibi ağırlığı 10 olan
    ajanslar saatte onlarca haber basıyor ve liste onların taze
    haberleriyle doluyor. 25 saatlik bir spor transferi (ağırlık 7)
    skoru 44 alırken 2 saatlik bir TRT haberi 98 alıyordu; bu farkı
    hiçbir içerik sinyali kapatamıyordu. Ağırlık çarpanını 10'dan 3'e
    düşürmek bile işe yaramadı — asıl baskın etken haber AKIŞININ
    yoğunluğuydu, ağırlığın kendisi değil.

    Şimdi:
      KATMAN 1 — her haber yalnızca KENDİ kategorisindeki haberlerle
                 yarışır (kaynak ağırlığı + tazelik + içerik sinyali).
      KATMAN 2 — kategori içi sırası, kategorinin katsayısıyla
                 ağırlıklandırılır. Sıra cezası ÜSTEL ve kategori
                 büyüklüğünden BAĞIMSIZ.

    ⚠️ Sıra cezası neden kategori büyüklüğünden bağımsız olmalı: ilk
    denemede sıra, kategorideki haber sayısına bölünerek normalize
    edildi ve sonuç yine %100 turkiye çıktı — 592 haberlik kategoride
    25. sıra hâlâ 0.96 alıyor, 35 haberlik sporda 2. sıra 0.97'ye
    düşüyordu. Büyük kategori otomatik olarak avantajlı hale geliyordu.

    Ölçüldü: kategori çeşidi 2 -> 5, kaynak çeşidi 3 -> 9.
    """
    g = ayarlar["gorsel"]
    sinir_saat = ayarlar["genel"]["yayin_yasi_siniri_saat"]
    kac = kac or int(g["slayt_sayisi"] * ADAY_KATSAYISI)
    s = ayarlar.get("secim", {}) or {}
    katsayilar = _kategori_katsayilari(ayarlar)
    azalma = s.get("kategori_sira_azalmasi", 0.88)
    varsayilan_katsayi = s.get("kategori_varsayilan_katsayi", 0.6)

    havuz = list(con.execute(
        "SELECT * FROM haberler WHERE durum = 'yeni'"
        " AND COALESCE(daha_once_yayinlandi, 0) = 0"
    ))

    # --- KATMAN 1: kategori içi ham skor ---
    kategoriler: dict[str, list] = {}
    for haber in havuz:
        if f1_rutin_seans_elenmeli_mi(haber["baslik_orj"] or ""):
            continue
        yas = _yas_saat(haber)
        if yas > sinir_saat:
            continue
        ham = on_skor(haber)
        kategoriler.setdefault(haber["kategori"] or "diger", []).append((ham, haber))

    # --- KATMAN 2: kategori katsayısı ile ağırlıklandır ---
    puanli = []
    for kat, liste in kategoriler.items():
        liste.sort(key=lambda x: x[0], reverse=True)
        katsayi = katsayilar.get(kat, varsayilan_katsayi)
        for sira, (_ham, haber) in enumerate(liste):
            puanli.append((katsayi * (azalma ** sira), haber))

    puanli.sort(key=lambda x: x[0], reverse=True)
    secilen = [haber for _, haber in puanli[:kac]]

    log.info("ön eleme: %d havuzdan %d aday (%d kategori, %d kaynak)",
             len(havuz), len(secilen),
             len({h["kategori"] for h in secilen}),
             len({h["kaynak"] for h in secilen}))
    return secilen


# Bir kez atlanan haberin skorundan düşülen puan. 15 = bir buçuk önem
# puanı; haberi eler değil, geriye atar.
ERTELEME_CEZASI = 15


def skor(haber, ayarlar: dict) -> float:
    """
    Asıl seçim skoru. Metin üretildikten SONRA çalışır.

    Formül CLAUDE.md'de kararlaştırıldı:
        onem_puani * 10 + agirlik - yaş_saat
        - 15  eğer kategori == 'dunya' ve onem_puani < 8
    """
    onem = haber["onem_puani"] or 0
    deger = onem * 10 + (haber["agirlik"] or 1) - _yas_saat(haber)
    if haber["kategori"] == "dunya" and onem < 8:
        deger -= 15

    # ⚠️ ATLANAN HABER BİR SONRAKİ TURDA ÖNE ÇIKMASIN.
    #
    # 20 Ağu 2026: kullanıcı bir turu "bu haberleri istemiyorum" diye
    # atladı, haberler havuza döndü ve skor değişmediği için AYNI
    # haberler yeni turda yine ilk sıralardaydı. "Atla" düğmesi
    # pratikte hiçbir şey değiştirmiyordu.
    #
    # Ceza kalıcı eleme DEĞİL: haber havuzda kalıyor, sadece bir tur
    # geri düşüyor. Önem puanı yüksek bir haber iki atlamadan sonra
    # bile yarışabiliyor (10 puanlık haber 100 - 30 = 70, ortalama
    # 7 puanlık haberin 70'iyle başa baş).
    deger -= (haber["ertelenme_sayisi"] or 0) * ERTELEME_CEZASI
    return deger


# Konu karşılaştırmasında sayılmayacak kelimeler. Bunlar her başlıkta
# geçiyor ve iki haberi yapay olarak "benzer" gösteriyor.
ETKISIZ_KELIMELER = {
    "için", "ile", "olarak", "sonra", "önce", "üzere", "kadar", "daha",
    "göre", "karşı", "yeni", "büyük", "sonrası", "ilgili", "hakkında",
    "arasında", "üzerine", "birlikte", "dedi", "açıkladı", "oldu",
    "edildi", "verdi", "aldı", "yaptı", "bulundu", "geldi", "başladı",
    # ⚠️ HABER KALIPLARI — büyük harfle yazıldıkları için özel isim
    # sanılıyorlardı. Ölçüldü (18 Ağu 2026): iki tamamen farklı mevzuat
    # haberi "Resmi Gazete'de yayımlandı" üzerinden aynı olay sayıldı.
    # Bunlar olayı ayırt etmiyor, yalnızca haberin biçimini anlatıyor.
    "resmi", "gazete", "yayımlandı", "yayimlandi", "açıklama",
    "bakanlığı", "başkanlığı", "cumhurbaşkanı", "bakan", "başkan",
    # Genel duyuru ve lansman kalıpları (farklı ürünleri aynı haber sanmamak için)
    "satışa", "satışta", "satışlar", "satış", "çıktı", "işte", "belli",
    "özellikleri", "özellikler", "tarihi", "fiyatı", "duyuruldu", "rekor", "kırdı",
}


# ⚠️ ÖZEL İSİM SAYILMAYACAK GENEL KALIP VE TERİMLER (29 Eyl 2026).
# Başlıklarda büyük harfle başlasa dahi (örn: "Milli Takım", "Süper Lig",
# "Futbol Federasyonu", "Ankara Valiliği") bir olayı tekil olarak
# nitelemeyen, her haberde geçebilen genel kategori, spor ve idari adlar.
# `_anahtar_kelimeler` bunları konu kelimesi olarak KORUR; ancak `isimler`
# (özel isim) kümesine girmeleri ENGELLENİR. Böylece "A Milli Takım" haberi
# "Ampute Milli Takımı" ya da "İrlanda Milli Takımı" ile "ortak özel isim"
# taşıyor diye eşleşmez.
ETKISIZ_OZEL_ISIMLER = {
    # Spor, organizasyon ve müsabaka terimleri
    "milli", "takım", "takımı", "takımımız", "takımlar",
    "futbol", "basketbol", "voleybol", "hentbol",
    "kupa", "kupası", "turnuva", "turnuvası", "şampiyona", "şampiyonası",
    "lig", "ligi", "sezon", "sezonu",
    "maç", "maçı", "maçlar", "karşılaşma", "karşılaşması", "mücadele", "mücadelesi",
    "dünya", "avrupa",
    # İdari ve kurumsal ekler
    "federasyonu", "belediyesi", "valiliği", "müdürlüğü", "kulübü", "derneği",
    "komisyonu", "heyeti", "kurulu",
    # ⚠️ GENEL COĞRAFİ VE ŞEHİR ADLARI (14 Eki 2026).
    # "İstanbul", "Ankara" gibi büyükşehir adları tekil bir olayı temsil etmez.
    # Dün İstanbul'da bir fırtına haberi çıktı diye bugün İstanbul'daki metro seferi
    # veya üniversite haberi "aynı konu yayınlandı" denilerek elenmemelidir.
    "istanbul", "ankara", "izmir", "bursa", "antalya",
    "türkiye", "turkiye", "türk", "abd", "rusya", "çin", "almanya", "fransa", "ingiltere",
}

_KISA_ETKISIZ = {
    "bir", "iki", "üç", "dört", "altı", "yedi", "yüz", "bin", "milyon",
    "ile", "veya", "ama", "ise", "her", "tüm", "çok", "son", "ilk", "bu",
    "şu", "var", "yok", "yıl", "gün", "ay", "saat", "kez", "lira", "dolar",
    "avro", "euro", "olan", "kaç", "kim", "nasıl", "neden", "hangi",
}
_KISA_BUYUK_IZINLI = {"ab", "bm", "f1", "x"}
_KISA_ONEMLI_3 = {"kar", "sel", "zam", "çin", "van", "muş", "gaz", "aşı", "kur", "bor", "şok", "maç", "gol", "dev"}
_IKILI_ENGELLI = {"son dakika", "hayatını kaybetti", "gözaltına alındı", "kişi tutuklandı", "belli oldu"}
_AYRAC_DESEN = re.compile(r"[\"'’`´/|:;,!?()\[\]{}«»“”„]+")
_TIRE_DESEN = re.compile(r"[-–—]+")


def _kucult(metin: str) -> str:
    """Türkçe büyük I/İ dönüşümünü birleşen nokta (`\\u0307`) bırakmadan küçültür."""
    return (metin or "").replace("I", "ı").replace("İ", "i").lower().replace("\u0307", "")


def _parcalara_ayir(baslik: str) -> list[str]:
    """Başlığı eklerden, tırnaklardan ve tireli birleşiklerden temiz biçimde böler."""
    metin = _AYRAC_DESEN.sub(" ", baslik or "")
    parcalar: list[str] = []
    for blok in metin.split():
        if "-" in blok or "–" in blok or "—" in blok:
            bolumler = [b for b in _TIRE_DESEN.split(blok) if b]
            # "Beşiktaş-Hapoel" -> ikisini de ayır; "TÜRK-İŞ" (kısa parça < 3) -> bitişik koru
            if len(bolumler) >= 2 and all(len("".join(c for c in b if c.isalnum())) >= 3 for b in bolumler):
                parcalar.extend(bolumler)
            elif len(bolumler) >= 2:
                parcalar.append("".join(bolumler))
            else:
                parcalar.extend(bolumler)
        else:
            parcalar.append(blok)
    return parcalar


def _token_siniflandir(ham: str, ilk_mi: bool = False) -> tuple[str | None, bool, bool]:
    """Tek sözcüğü `(kucuk, kelime_mi, ozel_mi)` olarak sınıflandırır."""
    temiz = "".join(k for k in ham if k.isalnum())
    if not temiz:
        return None, False, False
    kucuk = _kucult(temiz)
    if kucuk in ETKISIZ_KELIMELER or kucuk in _KISA_ETKISIZ:
        return kucuk, False, False

    buyuk_kisaltma = (
        temiz.isupper()
        and any(c.isalpha() for c in temiz)
        and (len(temiz) >= 3 or kucuk in _KISA_BUYUK_IZINLI)
    )
    karma_kod = len(temiz) >= 2 and any(c.isalpha() for c in temiz) and any(c.isdigit() for c in temiz)
    karma_marka = len(temiz) >= 3 and any(c.islower() for c in temiz[:1]) and any(c.isupper() for c in temiz[1:])
    iki_basamak = temiz.isdigit() and len(temiz) >= 2

    kelime_mi = (
        len(kucuk) >= 4
        or buyuk_kisaltma
        or karma_kod
        or karma_marka
        or iki_basamak
        or kucuk in _KISA_ONEMLI_3
    )
    ozel_aday = (
        not ilk_mi
        and not temiz.isdigit()
        and (temiz[:1].isupper() or buyuk_kisaltma or karma_kod or karma_marka)
        and (len(temiz) >= 4 or buyuk_kisaltma or karma_kod or karma_marka)
        and kucuk not in ETKISIZ_OZEL_ISIMLER
    )
    return kucuk, kelime_mi, ozel_aday


def _ozel_isimler(baslik: str) -> set[str]:
    """Başlıktaki özel isimler (kişi, yer, kurum) — küçük harfe indirilmiş."""
    isimler = set()
    for idx, ham in enumerate(_parcalara_ayir(baslik)):
        temiz = "".join(k for k in ham if k.isalnum())
        buyuk_veya_kod = temiz.isupper() and len(temiz) >= 3
        kucuk, _, ozel_mi = _token_siniflandir(ham, ilk_mi=(idx == 0 and not buyuk_veya_kod))
        if ozel_mi and kucuk:
            isimler.add(kucuk)
    return isimler


def konu_imzasi(baslik: str) -> tuple[set[str], set[str]]:
    """Tekrar denetimi için (anahtar kelimeler, özel isimler)."""
    kelimeler, isimler = set(), set()
    for ham in _parcalara_ayir(baslik):
        kucuk, kelime_mi, ozel_mi = _token_siniflandir(ham, ilk_mi=False)
        if not kucuk:
            continue
        if kelime_mi:
            kelimeler.add(kucuk)
        if ozel_mi:
            isimler.add(kucuk)
    return kelimeler, isimler


def _anahtar_kelimeler(baslik: str) -> set[str]:
    """Başlığın konusunu temsil eden kelimeler."""
    kelimeler, _ = konu_imzasi(baslik)
    return kelimeler


def ikili_ifadeler(baslik: str) -> set[str]:
    """Bitişik 2 kelimelik anlamlı konu kalıpları (örn. 'asgari ücret')."""
    parcalar = []
    for ham in _parcalara_ayir(baslik):
        kucuk, kelime_mi, _ = _token_siniflandir(ham, ilk_mi=False)
        if kelime_mi and kucuk and not kucuk.isdigit():
            parcalar.append(kucuk)
    ikililer = set()
    for a, b in zip(parcalar, parcalar[1:]):
        if len(a) >= 4 and len(b) >= 4:
            ikili = f"{a} {b}"
            if ikili not in _IKILI_ENGELLI:
                ikililer.add(ikili)
    return ikililer


def ozet_konu_imzasi(haber) -> tuple[set[str], set[str]] | None:
    """Başlık + RSS özeti (`ozet_orj` / `slayt_ozet`) birleşiminden varlık imzası çıkarır."""
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    baslik = (h.get("ig_baslik") or h.get("baslik_orj") or "").strip()
    ozet = (h.get("ozet_orj") or h.get("slayt_ozet") or "").strip()[:220]
    if not ozet:
        return None
    return konu_imzasi(f"{baslik} {ozet}")


def olay_tekrari_mi(
    imza1: tuple[set[str], set[str]],
    imza2: tuple[set[str], set[str]],
    ortak_esik: int = 2,
    gecmis_esik: int = 3,
    *,
    tek_ozel_ve_kelime: bool = False,
    oz1: tuple[set[str], set[str]] | None = None,
    oz2: tuple[set[str], set[str]] | None = None,
    ikili1: set[str] | None = None,
    ikili2: set[str] | None = None,
) -> bool:
    """İki başlık (ve varsa özet/ikili ifade) aynı olayı mı anlatıyor?"""
    k1, i1 = imza1
    k2, i2 = imza2
    ortak_k = ortak_kelime(k1, k2)
    ortak_i = ortak_kelime(i1, i2)

    if tek_ozel_ve_kelime and ortak_i and (len(ortak_k) >= 2 or len(ortak_i) >= 2):
        return True
    if len(ortak_k) >= max(2, ortak_esik) and ortak_i:
        return True
    if len(ortak_k) >= gecmis_esik:
        return True
    if ikili1 and ikili2 and (ikili1 & ikili2):
        return True
    if oz1 and oz2:
        ok_oz = ortak_kelime(oz1[0], oz2[0])
        oi_oz = ortak_kelime(oz1[1], oz2[1])
        if len(ok_oz) >= 5 and len(oi_oz) >= 1:
            return True
    return False


def _gecmis_sorgula(
    con,
    ayarlar: dict,
    dahil_onerilen: bool = False,
    haric_haber_id: int | None = None,
    haric_mesaj_id: int | None = None,
):
    gun = (ayarlar.get("secim", {}) or {}).get("gecmis_konu_gun", 2)
    sutunlar = {col[1] for col in con.execute("PRAGMA table_info(haberler)").fetchall()}
    has_mid = "telegram_message_id" in sutunlar
    has_oneri = "oneri_gonderildi" in sutunlar

    durum_parcalari = [
        "durum = 'yayinlandi'",
        "durum IN ('onay_bekliyor', 'baslik_onayi', 'ertelendi')",
    ]
    if has_mid:
        durum_parcalari.append("telegram_message_id IS NOT NULL")
    if dahil_onerilen and has_oneri:
        durum_parcalari.append("oneri_gonderildi = 1")
    where_durum = "(" + " OR ".join(durum_parcalari) + ")"

    zaman_parcalari = []
    param_gun = []
    for kol in ("gonderim_zamani", "yayin_tarihi", "cekilme_zamani"):
        if kol in sutunlar:
            zaman_parcalari.append(f"({kol} IS NOT NULL AND {kol} > datetime('now', ?))")
            param_gun.append(f"-{gun} day")
    where_zaman = "(" + " OR ".join(zaman_parcalari) + ")" if zaman_parcalari else "1=1"

    izole_filtre = []
    param_ek = []
    if "detay_sablonu" in sutunlar:
        izole_filtre.append("COALESCE(detay_sablonu, '') NOT IN ('spor_kadro', 'spor_mac_sonu')")
    if "tur" in sutunlar:
        izole_filtre.append("COALESCE(tur, '') != 'spor_otomatik'")
    # Planlı oto yayın kendi onay_bekliyor satırıyla veya mesajıyla çarpışmasın
    if haric_haber_id is not None and "id" in sutunlar:
        izole_filtre.append("id != ?")
        param_ek.append(int(haric_haber_id))
    if haric_mesaj_id is not None and has_mid:
        izole_filtre.append("(telegram_message_id IS NULL OR telegram_message_id != ?)")
        param_ek.append(int(haric_mesaj_id))
    where_ek = (" AND " + " AND ".join(izole_filtre)) if izole_filtre else ""

    secim_kollar = ["ig_baslik", "baslik_orj"]
    if "ozet_orj" in sutunlar:
        secim_kollar.append("ozet_orj")
    return con.execute(
        f"""SELECT {', '.join(secim_kollar)} FROM haberler
           WHERE {where_durum}
             AND {where_zaman}{where_ek}""",
        tuple(param_gun + param_ek),
    ).fetchall()


def yayinlanmis_konular(
    con,
    ayarlar: dict,
    dahil_onerilen: bool = False,
    haric_haber_id: int | None = None,
    haric_mesaj_id: int | None = None,
) -> list[tuple[set[str], set[str]]]:
    """
    Son günlerde YAYINLANMIŞ, ONAYDA BEKLEYEN veya (istenirse) ÖNERİLMİŞ olaylar.
    """
    satirlar = _gecmis_sorgula(
        con,
        ayarlar,
        dahil_onerilen=dahil_onerilen,
        haric_haber_id=haric_haber_id,
        haric_mesaj_id=haric_mesaj_id,
    )
    basliklar = [b for b in ((r[0] or r[1]) for r in satirlar) if b]

    # ⚠️ VERİTABANI TEK KAYNAK DEĞİL — Instagram'a da soruyoruz.
    basliklar += _instagram_gecmisi(ayarlar)

    return [konu_imzasi(b) for b in basliklar if b]


def yayinlanmis_ozetler(con, ayarlar: dict,
                        dahil_onerilen: bool = False) -> list[tuple[set[str], set[str]]]:
    """Son N günde yayınlanan/önerilen haberlerin başlık + özet varlık imzaları."""
    satirlar = _gecmis_sorgula(con, ayarlar, dahil_onerilen=dahil_onerilen)
    imzalar = []
    for r in satirlar:
        if len(r) < 3 or not r[2]:
            continue
        baslik = r[0] or r[1] or ""
        imzalar.append(konu_imzasi(f"{baslik} {str(r[2])[:220]}"))
    return imzalar


# Aynı süreçte tekrar tekrar API'ye gitmemek için. Tur seçimi ve
# çeşitlendirme aynı çalıştırmada birden fazla kez soruyor.
_IG_GECMIS_ONBELLEK: list[str] | None = None


def _instagram_gecmisi(ayarlar: dict) -> list[str]:
    """Instagram'da gerçekten yayınlanmış manşetler (bir kez okunur)."""
    global _IG_GECMIS_ONBELLEK
    if _IG_GECMIS_ONBELLEK is not None:
        return _IG_GECMIS_ONBELLEK
    try:
        from src import instagram
        _IG_GECMIS_ONBELLEK = instagram.son_yayinlanan_basliklar(ayarlar)
        log.info("mükerrer denetimi: Instagram'dan %s manşet alındı",
                 len(_IG_GECMIS_ONBELLEK))
    except Exception as e:
        # Instagram'a ulaşılamıyorsa denetim veritabanıyla devam etsin;
        # mükerrer riski artar ama tur DURMAMALI.
        log.warning("Instagram geçmişi alınamadı: %s", e)
        _IG_GECMIS_ONBELLEK = []
    return _IG_GECMIS_ONBELLEK


# ⚠️ BESLEMENİN "ekonomi" DEMESİ YETMİYOR (18 Eyl 2026).
#
# `fetch_news` kategoriyi haberin içeriğinden değil KAYNAĞIN
# tanımından alıyor (CLAUDE.md 1i). Ölçüldü: `kategori='ekonomi'`
# etiketli 624 haberin içinde şunlar vardı —
#     "Hürmüz Boğazı'nda patlama sesleri duyuldu"      (Borsa Gündem)
#     "ABD, İsrail'e 40 bin adet bomba satışına..."    (Borsa Gündem)
#     "Canlı hayvan nakil yönetmeliğinde değişiklik"   (AA Ekonomi)
#     "39 ilin emniyet müdürü değişti"                 (Borsa Gündem)
# Bunları ekonomi bülteninde basmak bülteni anlamsızlaştırır.
#
# ⚠️ BU SÜZGEÇ TEK BAŞINA YETMEZ, ÖN ELEMEDİR. Ölçüldü: 624 haberin
# %73'ünü geçiriyor ve iki yönde de hata yapıyor —
#     GEÇİYOR ama ekonomi değil : "İsrail ordusuna ayrılan milyarlarca
#                                  şekellik kaynakta kriz" ("milyar")
#     ELENİYOR ama ekonomi      : "SK Hynix sendikası ödeme anlaşması"
# Asıl kapı metin üretiminden SONRA: Gemini `kategori` alanını haberin
# TAM METNİNE bakarak dolduruyor (20 Ağu 2026'da eklendi) ve o değer
# 'ekonomi' değilse haber bültene alınmıyor. Bu süzgeç yalnızca boşa
# metin üretilmesini azaltıyor.
EKONOMI_SINYALI = re.compile(
    r"\b(borsa|bist|hisse|endeks|faiz|enflasyon|dolar|euro|avro|alt[iı]n|"
    r"g[uü]m[uü][sş]|tcmb|merkez bankas|piyasa|yat[iı]r[iı]m|fon\b|portf[oö]y|"
    r"tahvil|kripto|bitcoin|d[oö]viz|kur\b|ihracat|ithalat|b[uü]t[cç]e|vergi|"
    r"zam\b|fiyat|[uü]cret|maa[sş]|asgari|emekli|kredi|banka|bilan[cç]o|"
    r"ciro|halka arz|spk\b|rezerv|cari a[cç][iı]k|b[uü]y[uü]me|gsyh|"
    r"i[sş]sizlik|t[uü]fe|[uü]fe\b|resesyon|ekonomi|petrol|do[gğ]al gaz|"
    r"emtia|brent|ons\b|fed\b|ecb\b|imf\b|moody|fitch)",
    re.IGNORECASE,
)


# ⚠️ BÜLTEN İÇİN "EKONOMİ OLMAK" YETMİYOR, ALAKA KADEMELİ.
#
# Ölçüldü (18 Eyl 2026): düz skor sıralaması "Ultragenyx hissesi gen
# terapisi onayıyla %10 yükseldi" (ABD'li mikro-kap biyotek) haberini
# öne çıkardı. Teknik olarak ekonomi haberi ama bülten malzemesi
# değil — üstelik Investing beslemesinin gövdesi HTTP 403 ile
# çekilemediği için metni de zayıf çıkardı.
#
# ⚠️ ÇÖZÜM DIŞLAMAK DEĞİL, KADEMELENDİRMEK (kullanıcı kararı,
# 18 Eyl 2026): "türk takipçi amerikan borsasını da takip ediyor
# olabilir, tabii ki de — ama türk borsası haberleri katsayı olarak
# biraz daha üstte". Yani ABD haberi elenmiyor, TR haberi önce
# geliyor. Üç kademe:
#
#   TR PİYASASI      +30  BIST, TL, TCMB, asgari ücret, emekli, zam
#   KÜRESEL GÖSTERGE +15  Fed, dolar, altın, brent, bitcoin, ECB
#   tekil yabancı hisse  0  (Ultragenyx, Nucor, Moonpig…)
#
# Bülten zaten dolar/altın/brent/bitcoin taşıyor, yani küresel
# gösterge haberi gerçekten alakalı. Alakasız olan tek bir yabancı
# şirketin hisse hareketi — onun da kapısı kapalı değil, sadece
# önceliği yok: havuzda başka bir şey yoksa yine seçilebiliyor.
BULTEN_ALAKA_TR = re.compile(
    r"\b(bist|borsa istanbul|t[uü]rkiye|t[uü]rk\b|tcmb|merkez bankas|"
    r"lira|₺|\btl\b|asgari [uü]cret|emekli|maa[sş]|zam\b|vergi|"
    r"b[uü]t[cç]e|ihracat|ithalat|cari a[cç][iı]k|t[uü]fe|[uü]fe\b|"
    r"i[sş]sizlik|gsyh|hazine|spk\b|bddk|kkm|mevduat|konut kredis)",
    re.IGNORECASE,
)

BULTEN_ALAKA_KURESEL = re.compile(
    r"\b(fed\b|ecb\b|imf\b|moody|fitch|dolar|euro|avro|alt[iı]n|"
    r"g[uü]m[uü][sş]|brent|petrol|do[gğ]al gaz|emtia|bitcoin|kripto|"
    r"resesyon|enflasyon|faiz|k[uü]resel|d[uü]nya ekonomi|"
    r"wall street|nasdaq|s&p ?500|dow jones)",
    re.IGNORECASE,
)

# Ölçüldü: ham skor farkları 10-25 bandında. TR bonusu belirleyici
# ama mutlak değil — çok daha taze ve güçlü bir küresel haber yine
# öne geçebilir. İkisini de 0 yaparsan sıralama saf `on_skor` olur.
BULTEN_ALAKA_TR_PUANI = 30.0
BULTEN_ALAKA_KURESEL_PUANI = 15.0


def bulten_alaka_puani(baslik: str) -> float:
    """Bülten alakası: TR piyasası > küresel gösterge > tekil yabancı hisse."""
    b = baslik or ""
    if BULTEN_ALAKA_TR.search(b):
        return BULTEN_ALAKA_TR_PUANI
    if BULTEN_ALAKA_KURESEL.search(b):
        return BULTEN_ALAKA_KURESEL_PUANI
    return 0.0


def bulten_adaylari(con, ayarlar: dict, adet: int = 3,
                    tazelik_saat: int = 12) -> list:
    """
    Piyasa bülteninin haber slaytları için ekonomi haberi seçer.

    ⚠️ METNİ ZATEN HAZIR OLANLAR ÖNCE. Gemini kotası günde 40 ücretsiz
    istek ve mevcut kullanım ~33; bülten günde 2 kez çalışıyor. Metni
    hazır bir haberi tekrar üretmek bedava kotayı boşuna yakar.

    ⚠️ MÜKERRER ENGELİ: son günlerde yayınlanmış konular eleniyor
    (`yayinlanmis_konular`) ve liste içinde aynı olay bir kez alınıyor.
    Bülten carousel'inde aynı haberin iki kaynaktan hâli olmasın.

    Döner: en fazla `adet` haber, `on_skor`a göre sıralı.
    """
    sinir = (datetime.now(timezone.utc)
             - timedelta(hours=tazelik_saat)).isoformat()
    havuz = list(con.execute(
        """SELECT * FROM haberler
           WHERE kategori = 'ekonomi'
             AND durum IN ('yeni', 'metin_hazir')
             AND yayin_tarihi >= ?
             AND (sadece_tur IS NULL OR sadece_tur = 0)""",
        (sinir,),
    ))
    if not havuz:
        log.info("bülten: taze ekonomi haberi yok")
        return []

    havuz = [h for h in havuz
             if EKONOMI_SINYALI.search(h["baslik_orj"] or "")]

    # Metni hazır olanlar önce, sonra alaka + skor.
    # ⚠️ `bool(ig_baslik)` BİRİNCİL ANAHTAR: metni hazır haberi tekrar
    # üretmek bedava Gemini kotasını boşuna yakar (günde 40 istek,
    # mevcut kullanım ~33, bülten günde 2 kez çalışıyor).
    def _sira(h):
        return (bool(h["ig_baslik"]),
                on_skor(h) + bulten_alaka_puani(h["baslik_orj"]))

    havuz.sort(key=_sira, reverse=True)

    gecmis = yayinlanmis_konular(con, ayarlar)
    s = ayarlar.get("secim", {}) or {}
    ortak_esik = s.get("konu_ortak_kelime_esigi", 2)
    gecmis_esik = s.get("gecmis_ortak_kelime_esigi", ortak_esik + 1)

    secilen, imzalar = [], []
    for h in havuz:
        if len(secilen) >= adet:
            break
        kelimeler, isimler = konu_imzasi(h["baslik_orj"] or "")
        if any(len(ortak_kelime(kelimeler, pk)) >= ortak_esik
               and ortak_kelime(isimler, pi) for pk, pi in imzalar):
            continue
        if any(len(ortak_kelime(kelimeler, ok)) >= gecmis_esik
               and ortak_kelime(isimler, oi) for ok, oi in gecmis):
            continue
        secilen.append(h)
        imzalar.append((kelimeler, isimler))

    log.info("bülten: %d ekonomi haberinden %d aday (%d tanesinin metni hazır)",
             len(havuz), len(secilen),
             sum(1 for h in secilen if h["ig_baslik"]))
    return secilen


def kaynak_mutabakati(havuz: list, ortak_esik: int = 2) -> dict:
    """
    Her haber için: AYNI OLAYI kaç FARKLI KAYNAK işledi?

    ⚠️ NEDEN VAR (18 Eyl 2026, kullanıcı sorusundan doğdu). Kullanıcı
    "Tera Holding ve Katılımevim haberleri neden hiç önerilmedi" diye
    sordu. Ölçüldü — ikisi de günün en çok konuşulan ekonomi
    olaylarıydı ve HİÇBİRİ 24 adaya giremedi:

        Katılımevim   6 FARKLI KAYNAK, 7 haber (5'i 100 dakika içinde)
        Tera Holding  5 FARKLI KAYNAK, 10 haber, 16 saate yayılan olay

    Kategori içi sıraları: 6., 14., 23., 33., 45., 66., 84. — yani
    pencere 600-1000 haberken 24 slota hiçbiri yaklaşamadı.

    ⚠️ SİNYAL ZATEN ORADAYDI, TERS YÖNDE KULLANILIYORDU. Beş ayrı
    yayın kuruluşunun 100 dakika içinde aynı olayı vermesi, o olayın
    önemli olduğunun en güçlü BEDAVA kanıtıdır. Sistem ise bunu
    "mükerrer" sayıp bastırıyordu. CLAUDE.md'de ölçüm de vardı —
    *"rutin haberde 0 ek kaynak, ama BÜYÜK OLAYDA 6-12"* — ama o
    ölçüm yalnızca FOTOĞRAF seçimi için kullanılıyordu
    (`slaytlar.kardes_linkler`), haber seçimine hiç girmiyordu.

    ⚠️ ANAHTAR KELİME DEĞİL, YAPISAL SİNYAL. Hangi konuda olduğunu
    bilmeye gerek yok: deprem de, şirket iflası da, transfer de aynı
    şekilde yakalanıyor. Bu, `_icerik_puani`nin kelime listesine
    bağımlı olmayan ilk seçim sinyali.

    ⚠️ AYNI KAYNAĞIN 5 HABERİ 5 KAYNAK SAYILMAZ. Borsa Gündem tek
    başına Tera'yı 5 kez yazdı; bu bir mutabakat değil, o kaynağın
    yayın temposu. Sayılan şey FARKLI kaynak adedi.

    Döner: {haber_id: farkli_kaynak_sayisi}
    """
    if not havuz:
        return {}

    imzalar = []
    for h in havuz:
        kelimeler, isimler = konu_imzasi(h["baslik_orj"] or "")
        imzalar.append((h, kelimeler, isimler))

    # ⚠️ TERS DİZİN — O(n²) KARŞILAŞTIRMADAN KAÇINMAK İÇİN.
    # Pencere 600-1000 haber; hepsini birbiriyle kıyaslamak milyonlarca
    # işlem demek ve bu fonksiyon saat başı çalışıyor. İki haber ancak
    # ORTAK ÖZEL İSİM taşıyorsa aynı olay olabilir (kural `uygun_mu` ile
    # aynı), o yüzden yalnızca özel isim paylaşanlar kıyaslanıyor.
    dizin: dict[str, list[int]] = {}
    for i, (_, _, isimler) in enumerate(imzalar):
        for ad in isimler:
            dizin.setdefault(ad, []).append(i)

    sonuc = {}
    for i, (h, kelimeler, isimler) in enumerate(imzalar):
        adaylar = set()
        for ad in isimler:
            adaylar.update(dizin.get(ad, ()))
        adaylar.discard(i)

        kaynaklar = {h["kaynak"]}
        for j in adaylar:
            d, d_kelime, d_isim = imzalar[j]
            if (len(ortak_kelime(kelimeler, d_kelime)) >= ortak_esik
                    and ortak_kelime(isimler, d_isim)):
                kaynaklar.add(d["kaynak"])
        sonuc[h["id"]] = len(kaynaklar)

    return sonuc


def oneri_adaylari(havuz: list, ayarlar: dict, azami: int,
                   gecmis_konular: list | None = None) -> list:
    """
    Gemini'ye TOPLU PUANLAMAYA gidecek adayları seçer. LLM ÇAĞIRMAZ.

    ⚠️ BU, SİSTEMİN EN DAR BOĞAZI. Öneri akışı 8 saatlik pencerede
    ~600 haber görüyor ve yalnızca `azami` (24) tanesini puanlatıyor,
    yani pencerenin %4'ü. Buraya girmeyen haber hiçbir zaman
    değerlendirilmiyor. Bu yüzden üç kural BİRLİKTE uygulanıyor.

    ── 1) KATEGORİ İÇİ SIRALAMA ────────────────────────────────────
        içerik sinyali − yaş(saat) + ağırlık × `agirlik_katsayisi`

    ⚠️ AĞIRLIK TERİMİ 18 EYL 2026'DA GERİ KONDU — ama BİLEREK ZAYIF.
    Öncesinde formül `_icerik_puani − _yas_saat` idi ve `agirlik`
    HİÇ GEÇMİYORDU: ölçüldü, ağırlığı 6 olan Sözcü Gündem, ağırlığı 10
    olan TRT Haber'in önünde 2. sıraya çıkıyordu. `config.yaml`deki 31
    satırlık `agirlik` alanı — kaynak güvenilirliğini kodlayan tek
    mekanizma — seçimde hiçbir işe yaramıyordu.

    ⚠️ AMA ÇIPLAK `agirlik × 10` KOYMAK YANLIŞ CEVAP (kullanıcı uyarısı,
    18 Eyl 2026): "ağırlığı sadece kaynağa verince daha taraflı ya da
    benzer haberler çıkabiliyor". Ölçüm bunu doğruladı — 19 Ağu'da
    aynısı yaşanmıştı: 25 adayın tamamı 2 kategoriden, 3 kaynaktan
    gelmişti. Katsayı bu yüzden 1.5: içerik sinyali aralığı −10…+20
    (span 30), ağırlık aralığı 4…10 → 6…15 (span 9). Yani ağırlık
    sıralamayı BELİRLEMİYOR, yalnızca EŞİTLİĞİ BOZUYOR.

        Sözcü(6)  + olay haberi(+20) − 1 sa  = 28   ← kazanır
        TRT(10)   + açıklama(−10)    − 0.5   = 4.5
        TRT(10)   + olay haberi(+20) − 1 sa  = 37   ← eşit içerikte kazanır

    ── 2) MÜKERRER ELEME — SEÇİMDEN ÖNCE ───────────────────────────
    ⚠️ `aday.uygun_mu` mükerreri zaten eliyor AMA 24 SEÇİLDİKTEN SONRA,
    yani slot çoktan yanmış oluyor. ÖLÇÜLDÜ (18 Eyl 2026): 24 adayın
    3'ü mükerrerdi — "Messi 48. şampiyonluk" (Habertürk Spor + AA Spor)
    ve "Gazze can kaybı" (NTV Dünya + AA Dünya) ikişer slot yiyordu.
    Ağırlık terimini eklemek bunu ARTIRIRDI, çünkü TRT ve AA ikisi de
    yüksek ağırlıklı ve aynı olayları veriyorlar. İki değişiklik bu
    yüzden ayrılamaz.

    ── 3) KATEGORİ SLOT TAVANI ─────────────────────────────────────
    ⚠️ Kategori katmanlı seçim çeşitliliği çözdü (2 kategori → 8) ama
    kaliteyi gözetmiyordu: her kategorinin 1. sırası TAM katsayı
    alıyor, kategori kaç haberlik olursa olsun. ÖLÇÜLDÜ: 5 haberlik
    `kultur` 2 slot alırken 228 haberlik `turkiye` 5 slot alıyordu —
    yani turkiye'nin 6. en iyi haberi hiç puanlanmıyordu. CLAUDE.md bu
    tuzağı "7 haberlik kultur kategorisinde banka sponsorluğundaki
    fotoğraf sergisi ham skoru 32 puan yüksek habere galip geliyor"
    diye zaten kaydetmiş ama düzeltmemişti.

    Tavan: `1 + havuz/bolen`, `tavani` ile sınırlı. Her kategori EN AZ
    1 slot alıyor — çeşitlilik güvencesi korunuyor.
    """
    if not havuz:
        return []

    s = ayarlar.get("secim", {}) or {}
    katsayilar = s.get("kategori_katsayilari", {}) or {}
    varsayilan = s.get("kategori_varsayilan_katsayi", 0.6)
    azalma = s.get("kategori_sira_azalmasi", 0.88)
    agirlik_kat = s.get("agirlik_katsayisi", 1.5)
    slot_bolen = s.get("kategori_slot_boleni", 40)
    slot_tavani = s.get("kategori_slot_tavani", 6)
    mutabakat_puani = s.get("mutabakat_kaynak_puani", 8.0)
    mutabakat_tavani = s.get("mutabakat_azami_puan", 30.0)

    # ⚠️ KAYNAK MUTABAKATI — bkz. `kaynak_mutabakati`. Beş ayrı yayın
    # kuruluşunun aynı olayı vermesi, o olayın önemli olduğunun en
    # güçlü bedava kanıtı. Bu sinyal olmadan "Katılımevim" (6 kaynak)
    # ve "Tera Holding" (5 kaynak) günün en konuşulan ekonomi
    # olaylarıyken 24 adaya HİÇ giremiyordu.
    havuz = [
        h for h in havuz
        if not f1_rutin_seans_elenmeli_mi(h["baslik_orj"] or "")
    ]
    if not havuz:
        return []

    ortak_esik_m = s.get("konu_ortak_kelime_esigi", 2)
    mutabakat = kaynak_mutabakati(havuz, ortak_esik_m)

    kategoriler: dict[str, list] = {}
    for h in havuz:
        kategoriler.setdefault(h["kategori"] or "diger", []).append(h)

    oncelikli, tasan = [], []
    for kat, liste in kategoriler.items():
        liste.sort(
            key=lambda h: (_icerik_puani(h["baslik_orj"])
                           - _yas_saat(h)
                           + (h["agirlik"] or 0) * agirlik_kat
                           + min(mutabakat_tavani,
                                 mutabakat_puani
                                 * (mutabakat.get(h["id"], 1) - 1))),
            reverse=True,
        )
        # Havuz büyüklüğüne göre slot tavanı (kural 3)
        tavan = max(1, min(slot_tavani, round(1 + len(liste) / slot_bolen)))
        katsayi = katsayilar.get(kat, varsayilan)
        for sira, h in enumerate(liste):
            puan = katsayi * (azalma ** sira)
            (oncelikli if sira < tavan else tasan).append((puan, h))

    oncelikli.sort(key=lambda x: x[0], reverse=True)
    tasan.sort(key=lambda x: x[0], reverse=True)

    # ⚠️ TAVAN BÜTÇEYİ BOŞA HARCAMAMALI. Tavanların toplamı `azami`nin
    # altında kalabiliyor (ölçüldü: 8 kategori, tavan toplamı 22 ve
    # mükerrer elemesinden sonra 17 aday — 24 slotun 7'si boş kalıyordu).
    # Tavan bir KOTA değil ÖNCELİK: önce her kategori payını alıyor,
    # artan slotlar sıradaki en iyi haberlerle dolduruluyor.
    # ⚠️ Doldurma sırası da kategori katsayılı puanla — yoksa artan
    # slotlar en kalabalık kategoriye gider ve tavan anlamsızlaşır.
    ortak_esik = s.get("konu_ortak_kelime_esigi", 2)
    gecmis_esik = s.get("gecmis_ortak_kelime_esigi", ortak_esik + 1)
    muafiyet = s.get("gecmis_muafiyet_puani", 9)
    gecmis_liste = list(gecmis_konular or [])
    secilen, imzalar, ozetler = [], [], []
    for _, h in oncelikli + tasan:
        if len(secilen) >= azami:
            break
        imza = konu_imzasi(h["baslik_orj"] or "")
        oz_imza = ozet_konu_imzasi(h)
        if any(olay_tekrari_mi(imza, pk, ortak_esik, gecmis_esik=999, oz1=oz_imza, oz2=po)
               for pk, po in zip(imzalar, ozetler)):
            log.debug("öneri havuzunda mükerrer, atlanıyor: %s",
                      (h["baslik_orj"] or "")[:60])
            continue
        puan_h = (h["onem_puani"] if "onem_puani" in h.keys() else None) or 0
        if gecmis_liste and puan_h < muafiyet and any(
            olay_tekrari_mi(imza, ok, 2, gecmis_esik, tek_ozel_ve_kelime=True)
            for ok in gecmis_liste
        ):
            log.debug("öneri havuzunda daha önce sunulan olay, atlanıyor: %s",
                      (h["baslik_orj"] or "")[:60])
            continue
        secilen.append(h)
        imzalar.append(imza)
        ozetler.append(oz_imza)

    log.info("öneri havuzu: %d haberden %d aday (%d kategori, %d kaynak)",
             len(havuz), len(secilen),
             len({h["kategori"] for h in secilen}),
             len({h["kaynak"] for h in secilen}))
    return secilen


def cesitlendir(adaylar: list, adet: int, ayarlar: dict,
                gecmis_konular: list | None = None) -> list:
    """
    Skora göre sıralı adaylardan turu kurar; AYNI OLAYI bir kez alır.

    ⚠️ KATEGORİ VE KAYNAK KOTASI YOK (18 Ağu 2026'da kaldırıldı).
    Önce "kategori başına 3, kaynak başına 4" kuralı vardı. Amaç
    tekdüzeliği kırmaktı ama yan etkisi şuydu: gündem gerçekten tek
    konuya kilitlendiğinde (büyük bir deprem, seçim gecesi) kota o
    haberleri dışarıda bırakıp yerlerine daha önemsizlerini alıyordu.
    Gündemi biz değil olaylar belirlemeli.

    KALAN TEK KURAL — AYNI OLAY TEKRARI: başlıkları birbirine çok
    benzeyen haberlerden yalnızca en yüksek puanlısı alınıyor. Bu bir
    "çeşitlilik" tercihi değil, MÜKERRER İÇERİK engeli: aynı olayı iki
    kaynaktan üst üste koymak takipçiye yeni bir şey söylemiyor.
    """
    s = ayarlar.get("secim", {}) or {}
    ortak_esik = s.get("konu_ortak_kelime_esigi", 2)

    # ⚠️ GEÇMİŞ İÇİN EŞİK DAHA YÜKSEK.
    # Tur içinde iki haber benzer başlıklıysa aynı olaydır. Ama günler
    # arasında gerçek bir gelişme olabilir: "İsrail Gazze" her gün
    # haber üretiyor ve dünkü habere benziyor diye bugünkü gelişmeyi
    # atmak yanlış olur. Bu yüzden geçmişte daha çok kelime tutuşması
    # aranıyor — engellenen şey tekrar, devam eden olay değil.
    gecmis_esik = s.get("gecmis_ortak_kelime_esigi", ortak_esik + 1)

    # ⚠️ BÜYÜK OLAY GÜNÜN ÖZETİNDE DE YER ALIR.
    # Gündüz son dakika olarak paylaşılan bir haber, gerçekten büyük
    # bir olaysa akşam özetinde tekrar görünmeli — özet o günü anlatıyor
    # ve günün en önemli olayını atlarsa özet olmaktan çıkar. Tekrar
    # engeli sıradan haberler için var: aynı istifayı üç kez göstermek
    # takipçiye yeni bir şey söylemiyor, ama bir depremi hem anında hem
    # akşam özetinde vermek doğru davranış.
    muafiyet = s.get("gecmis_muafiyet_puani", 9)

    secilen = []
    konular = []                      # tur içi — eşik: ortak_esik
    onceki_konular = list(gecmis_konular or [])   # yayınlanmış — eşik: gecmis_esik
    for haber in adaylar:
        if len(secilen) >= adet:
            break
        kelimeler = _anahtar_kelimeler(haber["ig_baslik"] or haber["baslik_orj"])
        if any(len(kelimeler & onceki) >= ortak_esik for onceki in konular):
            continue
        # Bu olayı son günlerde zaten yayınladık mı?
        # İki şart BİRLİKTE aranıyor: yeterince ortak kelime VE en az
        # bir ortak özel isim. Tek başına kelime sayısı "Resmi Gazete'de
        # yayımlandı" gibi kalıplarda yanlış eşleşme veriyordu.
        # ⚠️ `konu_imzasi` — geçmiş denetiminde kullanılan imzayla AYNI
        # olmalı. `yayinlanmis_konular` konu_imzasi ile kuruluyor;
        # burada farklı bir fonksiyon kullanmak iki tarafı kıyaslanamaz
        # hale getirir ve tekrar sessizce yakalanamaz.
        _, isimler = konu_imzasi(haber["ig_baslik"] or haber["baslik_orj"])
        yeterince_buyuk = (haber["onem_puani"] or 0) >= muafiyet
        if not yeterince_buyuk and any(
                len(kelimeler & ok) >= gecmis_esik and (isimler & oi)
                for ok, oi in onceki_konular):
            log.info("konu son %s günde zaten yayınlandı, atlanıyor: %s",
                     (s.get("gecmis_konu_gun", 2)),
                     (haber["ig_baslik"] or haber["baslik_orj"])[:60])
            continue
        secilen.append(haber)
        konular.append(kelimeler)

    return secilen


def tur_icin_sec(con, ayarlar: dict) -> list:
    """
    Yayınlanacak haberleri seçer.

    Metni hazır olan havuzdan skora göre sıralayıp en iyi N tanesini
    döner. Onaylanmayıp havuza dönen haberler burada yeniden yarışıyor —
    "onay verilmezse haber elenmez" kararı böyle işliyor.
    """
    g = ayarlar["gorsel"]
    sinir_saat = ayarlar["genel"]["yayin_yasi_siniri_saat"]

    # ⚠️ ASGARİ ÖNEM PUANI — TUR ARTIK SABİT 10 SLAYT DEĞİL.
    #
    # Önce havuzdan en iyi 10 alınıyordu; havuz doluysa 10'uncu haber
    # bazen "belediye şu toplantıyı yaptı" seviyesine düşüyordu. Artık
    # eşiği geçen kaç haber varsa o kadar slayt üretiliyor: az gün 6-7,
    # yoğun gün 10. Zayıf haberle slayt doldurmak turun tamamını
    # sıradanlaştırıyor.
    asgari = (ayarlar.get("secim", {}) or {}).get("asgari_onem_puani", 0)

    adaylar = list(con.execute(
        "SELECT * FROM haberler WHERE durum = 'metin_hazir' "
        "AND ig_baslik IS NOT NULL"
        " AND COALESCE(daha_once_yayinlandi, 0) = 0"
    ))

    # Skor sıralaması ÖNCE: aday kapısı verilen sırayı koruyor, yani
    # en iyi haberler önce denenmiş oluyor.
    adaylar.sort(key=lambda h: skor(h, ayarlar), reverse=True)

    # ⚠️ ELEME KURALLARI `src/aday.py`'DE — burada tekrar YOK.
    #
    # Tazelik (bayatlama sınırı), asgari önem puanı, aynı olayın
    # tekrarı ve son günlerde yayınlanmış konu denetimi tek kapıdan
    # geçiyor. Bu kurallar önce üç ayrı yere kopyalanmıştı ve biri
    # hep unutuluyordu (1j, 1p).
    # ⚠️ GEÇ İMPORT — KARŞILIKLI BAĞIMLILIK VAR.
    # `aday.py` bu modülün `konu_imzasi` ve `yayinlanmis_konular`
    # fonksiyonlarını kullanıyor; modül başında import edersek
    # döngüsel import oluşur ve ikisi de yüklenemez.
    from . import aday

    baglam = aday.Baglam.kur(aday.TUR, ayarlar, con)
    secilen = aday.sec(adaylar, baglam, adet=g["slayt_sayisi"])

    # ⚠️ DAHA ÖNCE YAYINLANMIŞ HABER TURDA EN SONA.
    #
    # 9+ puanlı haberler geçmiş denetiminden muaf (bkz. aday.uygun_mu):
    # büyük bir olay günün özetinde de yer almalı. Ama takipçi o postu
    # gün içinde zaten gördü; başa koymak turun ilk izlenimini tekrarla
    # harcıyor. Kullanıcı kararı (20 Ağu 2026): "kalsın havuzda ama
    # gündüz yayınlandıysa en son sırada olsun".
    esik = (ayarlar.get("secim", {}) or {}).get("gecmis_ortak_kelime", 3)
    for h in secilen:
        kel, ozel = konu_imzasi(h["ig_baslik"] or h["baslik_orj"])
        gorulmus = any(
            len(ortak_kelime(kel, gk)) >= esik and ortak_kelime(ozel, go)
            for gk, go in baglam.gecmis_konular)
        con.execute("UPDATE haberler SET daha_once_yayinlandi = ? WHERE id = ?",
                    (1 if gorulmus else 0, h["id"]))
    con.commit()

    # Listeyi yeniden oku: sıralama artık işareti de hesaba katıyor.
    # (Satırlar salt-okunur olduğu için yerinde güncellenemiyor.)
    idler = [h["id"] for h in secilen]
    if idler:
        isaret = ",".join("?" * len(idler))
        taze = {r["id"]: r for r in con.execute(
            f"SELECT * FROM haberler WHERE id IN ({isaret})", tuple(idler))}
        secilen = [taze.get(h["id"], h) for h in secilen]
        secilen.sort(key=lambda h: ((h["daha_once_yayinlandi"] or 0),
                                    -skor(h, ayarlar)))

    gorulen = sum(1 for h in secilen if h["daha_once_yayinlandi"])
    log.info("tur seçimi: %d adaydan %d haber (%d tanesi daha önce "
             "yayınlanmış, sona alındı)", len(adaylar), len(secilen), gorulen)
    return secilen


# Türkçe ek toleransı için: iki kelime aynı kökten mi geliyor?
# Ortak önek, kısa olanın bu oranı kadarsa aynı sayılıyor.
KOK_ORANI = 0.8
KOK_ASGARI_HARF = 4


def _ayni_kok(a: str, b: str) -> bool:
    """
    "ceza" ile "cezası" aynı kelime mi? Türkçe için evet.

    ⚠️ NEDEN GEREKTİ (20 Ağu 2026): aynı PFDK kararının iki haberi tek
    tura girdi ve tur içi mükerrer denetimi yakalayamadı —
      "PFDK Fenerbahçe ve Galatasaray dahil çok sayıda kulübe para CEZASI"
      "PFDK Mahmut Uslu'ya 2 milyon 500 bin lira ve KULÜPLERE CEZA"
    Ortak kelime yalnızca "pfdk" sayıldı (eşik 2), çünkü "ceza"≠"cezası"
    ve "kulübe"≠"kulüplere". Türkçe sondan eklemeli bir dil; düz küme
    kesişimi bu yüzden zayıf kalıyor.

    Tam kök bulma (stemming) yapmıyoruz — bir kütüphane bağımlılığı
    daha demek ve bu iş için gereğinden ağır. Ortak önek oranı yeterli.
    """
    if a == b:
        return True
    kisa, uzun = (a, b) if len(a) <= len(b) else (b, a)
    if len(kisa) == 3:
        return a == b
    if len(kisa) < KOK_ASGARI_HARF:
        return False
    ortak = 0
    for x, y in zip(kisa, uzun):
        if x != y:
            break
        ortak += 1
    return ortak >= max(KOK_ASGARI_HARF, len(kisa) * KOK_ORANI) or (
        len(kisa) >= 7 and ortak >= 6
    )


def ortak_kelime(kume1: set, kume2: set) -> set:
    """
    İki başlığın ortak kelimeleri — Türkçe eklerini tolere ederek.

    Kesişim yerine bunu kullan: `kume1 & kume2` "ceza"/"cezası"
    çiftini kaçırıyor.
    """
    ortak = set()
    for a in kume1:
        for b in kume2:
            if _ayni_kok(a, b):
                ortak.add(a)
                break
    return ortak
