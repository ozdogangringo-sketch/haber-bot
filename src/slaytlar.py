"""
slaytlar.py — ADIM 3'ün son parçası

Bir turluk carousel'in bütün slaytlarını üretir.

BURADAKİ ASIL İŞ: görsel katmanını seçmek. Her haberin arka planı dört
kaynaktan gelebiliyor, sırayla deneyip ilk tutanı kullanıyoruz:

    0. Haberin kendi görseli (og:image) — olayın FOTOĞRAFI
    1. Wikimedia Commons  — haberde tanınmış bir kişi varsa
    2. Pexels             — yoksa konuyu temsil eden stok fotoğraf
    3. Gradyan            — hiçbiri bulamazsa

Neden sıra bu: haberin kendi görseli olayın kendisini gösteriyor, en
güçlü olan o (⚠️ telif riski taşıyor, bkz. `arkaplan_sec`). Commons
gerçek kişinin gerçek fotoğrafını veriyor ama sadece tanınmış isimlerde
tutuyor. Pexels her konuda bir şey buluyor ama temsili — "bir otobüs",
o otobüs değil. Gradyan hiç yanıltmıyor ama hiçbir şey de anlatmıyor.

AI bu zincirde YOK. Normal turda hiç çağrılmıyor, dolayısıyla bir turun
görsel maliyeti sıfır. AI yalnızca Telegram'dan elle tetiklenince
devreye giriyor (Adım 5).
"""

from __future__ import annotations

import io
import logging
import time
from pathlib import Path

import re
import requests
from PIL import Image, ImageOps

from . import filtre, dogrula, fetch_article, fetch_photo, fetch_stock, fetch_web_image, gorsel_kalite, make_image

log = logging.getLogger(__name__)

# Arka planında GERÇEK FOTOĞRAF olan katmanlar.
FOTOGRAFLI_KATMANLAR = ("haber", "web_haber", "commons", "commons_split", "pexels", "ai")


def _kalite(g: dict, katman: str) -> int:
    """
    JPEG kalitesi katmana göre seçiliyor.

    Fotoğraflı arka planlarda 88 JPEG kalitesi yetersiz; yapay
    artefaktlar ve banding (renk basamaklanması) yaratıyor. Bu yüzden
    fotoğraflı olanlara 95 veriyoruz (ölçüldü: dosya boyutu ~240 KB -> ~360 KB,
    ama görsel farkı çok belirgin).

    Fotoğrafsız (gradyan/soyut) arka planlarda 88 yeterli.
    """
    if katman in FOTOGRAFLI_KATMANLAR:
        return g.get("jpeg_kalite_foto", 95)
    return g.get("jpeg_kalite", 88)

# Bunlardan hangilerinde "ARŞİV GÖRSELİ" ibaresi basılsın?
# `haber` katmanı HARİÇ: o görsel olayın kendi fotoğrafı, arşiv değil.
# ⚠️ `web_haber` BURADA OLMAK ZORUNDA: internetten aranan fotoğrafın
# olayın kendi belgesi olduğuna dair hiçbir güvencemiz yok. 28 Ağu -
# 3 Eyl 2026 arasında bu ibare basılmadan 10 post çıktı.
ARSIV_KATMANLARI = ("commons", "pexels", "web_haber")


def _alan(haber, ad: str) -> str:
    """
    Haber kaydından güvenli alan okuma.

    sqlite3.Row'da olmayan bir kolona erişmek IndexError/KeyError atıyor;
    sayısal değerlerde (id, onem_puani vb.) strip çökmemesi için str'ye çevrilir.

    ⚠️ KAÇIŞ DİZİLERİ BURADA DA ÇÖZÜLÜYOR. Üretim girişinde de
    çözülüyor ama bu kapı ESKİ KAYITLARI ve diğer üretim yollarını
    (`onay_isle` içindeki başlık düzeltme, aday üretimi gibi ayrı
    `json.loads` noktaları) da kapsıyor — kaynağı düzeltmek geçmiş
    kayıtları düzeltmiyor, bu projede defalarca yaşandı.
    """
    try:
        val = haber[ad]
        if val is None:
            return ""
        return filtre.kacislari_coz(str(val)).strip()
    except (IndexError, KeyError, TypeError):
        return ""


def _indir_tekrarli(u: str, deneme_adedi: int = 2, bekleme: int = 2):
    """
    Görseli indirir; GEÇİCİ ağ hatasında bir kez daha dener.

    ⚠️ NİYE (7 Eyl 2026): kullanıcı *"çok fazla stok görsel kullanıyoruz"*
    dedi. Ölçüldü — "başka fotoğraf" basılmamış 12 stok postunun **5'inde**
    haberin kendi og:image'ı bugün sorunsuz iniyor ve kalite kapısını
    geçiyor. Yani fotoğraf vardı, üretim anında geçici bir ağ hatası oldu
    ve post sessizce stoğa düştü. Bu yolda hiç yeniden deneme yoktu.
    ⚠️ Kalite elemesi tekrar denenmiyor — o kalıcı bir karar; yalnızca
    AĞ hatası tekrarlanıyor.
    """
    basliklar = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    for deneme in range(1, deneme_adedi + 1):
        try:
            cevap = requests.get(u, timeout=15, headers=basliklar)
            if cevap.status_code == 200:
                return cevap
            if cevap.status_code in (400, 401, 403, 404, 410):
                return None                    # kalıcı, tekrar anlamsız
        except Exception as e:                 # noqa: BLE001
            log.debug("görsel indirme hatası (deneme %d): %s", deneme, str(e)[:80])
        if deneme < deneme_adedi:
            time.sleep(bekleme)
    return None


def _gorseli_indir(url: str, g: dict):
    """
    Haber görselini indirir; CDN thumbnail'lerini otomatik 4K/2K ham basın görseline çözer.
    Eşiğin altındaki kalitesiz/küçük/bulanık görseller elenir ve akış sonraki katmana aktarılır.
    """
    adaylar = fetch_article.hd_gorsel_url_coz(url)
    
    en_iyi_foto = None
    en_buyuk_alan = 0
    
    for u in adaylar:
        try:
            cevap = _indir_tekrarli(u)
            if cevap is None:
                continue
            ct = (getattr(cevap, "headers", None) or {}).get("Content-Type", "")
            if isinstance(ct, str) and "text/html" in ct.lower():
                log.debug("HTML sayfası görsel yerine geldi, atlanıyor: %s", u)
                continue
            if len(cevap.content) > 25 * 1024 * 1024:
                log.info("Aşırı büyük görsel atlandı (%.1f MB): %s", len(cevap.content) / (1024 * 1024), u)
                continue
            ham_boyut_kb = len(cevap.content) / 1024
            foto = Image.open(io.BytesIO(cevap.content))
            foto = ImageOps.exif_transpose(foto)
            foto.load()

            # gorsel_kalite denetimi: piksel yoğunluğu, dikey kırpma ölçeği ve netlik
            kaliteli, sebep = gorsel_kalite.gorsel_kalite_denetle(foto, dosya_boyutu_kb=ham_boyut_kb)
            if not kaliteli:
                log.info("Haber görseli adayı elendi (%s): %s", u, sebep)
                continue

            alan = foto.width * foto.height
            if alan > en_buyuk_alan:
                en_iyi_foto = foto.convert("RGB")
                en_buyuk_alan = alan
            if foto.width >= 1920:
                break
        except Exception as e:
            log.debug("görsel adayı indirilemedi %s: %s", u, e)
            continue
            
    if en_iyi_foto:
        return en_iyi_foto
        
    log.info("haber görseli kalite kriterlerini karşılamadı (%s), 4K basın/stok katmanına geçiliyor", url)
    return None


# Son kullanılan stok fotoğraf id'leri. Modül seviyesinde tutuluyor:
# aynı çalıştırma içinde 10 slayt üretiliyor ve her biri için
# veritabanına gitmek gereksiz.
_KULLANILMIS_ONBELLEK: set | None = None
# Bu çağrıda seçilen id — çağıran taraf veritabanına yazsın diye.
_SON_STOK_ID: list = []


def _kullanilmis_stok_idler() -> set:
    """
    Son günlerde kullanılmış Pexels fotoğraf id'leri.

    ⚠️ NEDEN GEREKTİ (21 Ağu 2026): kullanıcı "görseller hep aynı
    şeyler" dedi ve ölçüm doğruladı — aynı fotoğrafçının fotoğrafı 6,
    5 ve 4 kez tekrar etmişti. Aynı arama terimi hep aynı sonucu
    veriyor, biz de hep en yüksek puanlıyı alıyorduk.

    Bu küme fotoğrafı ELEMİYOR, listenin sonuna atıyor: havuz darsa
    hiç fotoğraf bulamamaktansa tekrar iyidir.
    """
    global _KULLANILMIS_ONBELLEK
    if _KULLANILMIS_ONBELLEK is not None:
        return _KULLANILMIS_ONBELLEK
    _KULLANILMIS_ONBELLEK = set()
    try:
        from . import db
        con = db.baglan()
        try:
            _KULLANILMIS_ONBELLEK = {
                str(r[0]) for r in con.execute(
                    "SELECT gorsel_kaynak_id FROM haberler "
                    "WHERE gorsel_kaynak_id IS NOT NULL "
                    "AND cekilme_zamani > datetime('now', '-7 day')")
            }
        finally:
            con.close()
        log.info("stok tekrar engeli: %s fotoğraf daha önce kullanılmış",
                 len(_KULLANILMIS_ONBELLEK))
    except Exception as e:                            # noqa: BLE001
        # Tekrar engeli olmadan da slayt üretilebilir; tur DURMAMALI.
        log.warning("kullanılmış stok id'leri okunamadı: %s", e)
    return _KULLANILMIS_ONBELLEK


def _metni_filtrele(metin: str, ayarlar: dict | None) -> str:
    """Görsel slayt metinlerini `icerik_filtresi.yumusatilacak` ile sansürler."""
    if not metin:
        return ""
    f = (ayarlar or {}).get("icerik_filtresi", {}) or {}
    if not (f.get("aktif") and f.get("gorselde")):
        return metin
    return filtre.metni_yumusat(metin, f.get("yumusatilacak", []))


def _slayt_metni(haber, alan: str, ayarlar: dict) -> str:
    """
    Slayta basılacak metni içerik filtresinden geçirir.

    ⚠️ 21 Ağu 2026'ya kadar filtre YALNIZCA caption'da çalışıyordu;
    slayt görselindeki başlık ham hâliyle basılıyordu. Kullanıcı benzer
    hesapların görselin ÜSTÜNDE sansürlediğini gösterip aynısını istedi
    (Instagram erişimi için yaygın uygulama).

    `icerik_filtresi.gorselde: false` ile kapatılabilir.
    """
    ham = (haber[alan] if alan in haber.keys() else None) or ""
    if alan == "ig_baslik" and not ham:
        ham = haber["baslik_orj"] or ""
    return _metni_filtrele(ham, ayarlar)


# ⚠️ AYNI OLAYIN BAŞKA KAYNAKLARDAKİ FOTOĞRAFLARI (3 Eyl 2026).
#
# Ölçüldü: yayınladığımız haber başına ortalama 3.9 ek kayıt aynı olayı
# işliyor ve her birinin KENDİ fotoğrafı var — hepsi gerçekten o olaydan.
# Dağılım çok anlamlı: rutin haberde 0 ek kaynak, ama BÜYÜK OLAYDA 6-12.
# Yani tam da en çok erişim alan postlarda en çok aday boşta duruyordu.
#
# Ek adayların gerçekten daha iyi olduğu ölçüldü:
#   Silivri gemi çarpışması : seçilen 1200x708, havuzda 1920x1080 vardı
#   Voleybol milli takım    : seçilen 1200x675, havuzda 6000x3375 vardı
KARDES_AZAMI = 3

# Bu genişliğin üstündeki bir og:image zaten yeterince iyi — kardeşleri
# taramaya gerek yok. Fetch başına 0.7-3.8 sn ödüyoruz, bedavaya değil.
MUKEMMEL_GENISLIK = 1600

# ⚠️ Branş, yaş, cinsiyet ve kategori ayrıştırıcıları (29 Eyl 2026).
# Bu kelimelerden biri hedef haberde varken diğerinde yoksa (veya tersi),
# o iki haber ASLA aynı olayın kardeşi sayılamaz (örn: "Ampute Milli Takımı"
# ile "A Milli Futbol Takımı", "Kadın Voleybol" ile "Erkek Voleybol", "U21" vb.).
BRANS_VE_KATEGORI_AYIRICILARI = {
    "ampute", "kadın", "kadınlar", "u21", "u19", "u18", "u17", "u16", "u15", "genç", "gençler",
    "engelli", "engelliler", "tekerlekli", "paralimpik", "işitme", "görme",
}


def _brans_ayiricilari(baslik: str) -> set[str]:
    """Başlıktaki branş/kategori/yaş/cinsiyet ayrıştırıcı kelimeleri çıkarır."""
    kelimeler = set(re.findall(r"\b\w+\b", (baslik or "").lower()))
    return kelimeler & BRANS_VE_KATEGORI_AYIRICILARI


def kardes_kayitlar(
    con, haber, azami: int = KARDES_AZAMI, ozet_dahil: bool = False
) -> list[dict]:
    """
    Aynı olayı işleyen DİĞER kayıtları sözlük listesi olarak döner.

    `ozet_dahil=False` (varsayılan, görsel kardeş havuzu için): başlıklarda en az
    3 ortak kelime ve ortak özel isim arar.
    `ozet_dahil=True` (çoklu kaynak metin teyidi ve çelişki kontrolü için):
    başlıklarda en az 2 ortak kelime + ortak özel isim varken başlık+özet toplamında
    en az 3 ortak kelime taşıyan haberleri de (örn. Ekonomim/Habertürk kardeşliği)
    ekler; farklı kaynaklara öncelik verir.
    """
    if con is None:
        return []
    try:
        from . import secim
        alanlar = haber.keys() if hasattr(haber, "keys") else haber
        baslik = (haber["baslik_orj"] if "baslik_orj" in alanlar else None) or ""
        ozet = ((haber["ozet_orj"] if "ozet_orj" in alanlar else None) or "")[:400]
        haber_id = haber["id"] if "id" in alanlar else None
        kendi_kaynak = (haber["kaynak"] if "kaynak" in alanlar else None) or ""
    except Exception:
        return []
    if not baslik or haber_id is None:
        return []

    k1_b, i1_b = secim.konu_imzasi(baslik)
    if not i1_b:
        return []
    k1_t, _ = secim.konu_imzasi(f"{baslik} {ozet}") if ozet_dahil else (k1_b, i1_b)
    ayiricilar_hedef = _brans_ayiricilari(baslik)

    # ⚠️ ÖNCE EŞLEŞTİR, SONRA SIRALA — tersi çalışmıyor (bkz. test_kardes_gorsel_havuzu).
    try:
        satirlar = con.execute(
            """SELECT id, kaynak, agirlik, baslik_orj, ozet_orj, makale_metni, link, yayin_tarihi
               FROM haberler
               WHERE id != ? AND COALESCE(link,'') != ''
                 AND cekilme_zamani > datetime('now', '-2 day')""",
            (haber_id,),
        ).fetchall()
    except Exception as e:                            # noqa: BLE001
        log.warning("kardeş haber sorgusu patladı: %s", e)
        return []

    esler = []
    for r in satirlar:
        r_baslik = r["baslik_orj"] or ""
        if _brans_ayiricilari(r_baslik) != ayiricilar_hedef:
            continue
        k2_b, i2_b = secim.konu_imzasi(r_baslik)
        ortak_b = secim.ortak_kelime(k1_b, k2_b)
        kesisim_b = secim.ortak_kelime(i1_b, i2_b) if ozet_dahil else (i1_b & i2_b)
        siki = len(ortak_b) >= 3 and bool(kesisim_b)
        eslesme = siki
        ortak_say = len(ortak_b)
        if not eslesme and ozet_dahil:
            r_ozet = (r["ozet_orj"] or "")[:400]
            k2_t, _ = secim.konu_imzasi(f"{r_baslik} {r_ozet}")
            ortak_t = secim.ortak_kelime(k1_t, k2_t)
            if len(ortak_b) >= 2 and bool(kesisim_b) and len(ortak_t) >= 3:
                eslesme = True
                ortak_say = len(ortak_t)
        if eslesme:
            farkli_kaynak = 1 if (r["kaynak"] or "") != kendi_kaynak else 0
            esler.append((
                farkli_kaynak if ozet_dahil else 1,
                r["agirlik"] or 0,
                ortak_say,
                len(kesisim_b),
                dict(r),
            ))

    esler.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
    secilen = [kayit for _, _, _, _, kayit in esler[:azami]]
    if secilen:
        log.info("aynı olayın %d ek kaynağı bulundu (#%s)", len(secilen), haber_id)
    return secilen


def kardes_linkler(con, haber, azami: int = KARDES_AZAMI) -> list[str]:
    """
    Aynı olayı işleyen DİĞER kayıtların linkleri, kaynak ağırlığına göre.

    Mükerrer denetiminde kullanılan imza karşılaştırmasının aynısı
    (`secim.konu_imzasi` + ortak özel isim şartı). Orada amaç aynı olayı
    İKİ KEZ YAYINLAMAMAK; burada amaç aynı olayın FOTOĞRAFLARINI
    toplamak. Aynı ölçüt iki işi de görüyor.

    ⚠️ Ortak özel isim ŞART — yalnızca kelime saymak yanlış pozitif
    veriyor ("Resmi Gazete'de yayımlandı" iki alakasız mevzuat haberini
    eşleştiriyordu, bkz. 1j).
    """
    return [
        k["link"]
        for k in kardes_kayitlar(con, haber, azami=azami, ozet_dahil=False)
        if k.get("link")
    ]


def canli_kardes_linkler(baslik: str, haric_link: str = "", azami: int = 5) -> list[str]:
    """
    Aynı haberin diğer Türk haber sitelerindeki sayfalarını DuckDuckGo / web üzerinden canlı arar.
    Havuzda henüz kardeş haber bulunamadığında veya alternatif istendiğinde kullanılır.
    """
    if not baslik:
        return []
    q = re.sub(r'[\'\"«»“”‘’:,!?()\[\]\-_/\\.]', ' ', baslik)
    kelimeler = [k for k in q.split() if len(k) > 2]
    if not kelimeler:
        return []
    sorgu = " ".join(kelimeler[:6])
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    bulunanlar: list[str] = []
    try:
        r = requests.post("https://html.duckduckgo.com/html/", data={"q": sorgu}, headers=headers, timeout=8)
        if r.status_code == 200:
            from bs4 import BeautifulSoup
            corba = BeautifulSoup(r.text, "html.parser")
            for a in corba.select(".result__title a"):
                href = (a.get("href") or "").strip()
                m = re.search(r"uddg=([^&]+)", href)
                if m:
                    import urllib.parse
                    href = urllib.parse.unquote(m.group(1))
                if not href.startswith("http") or href == haric_link or href in bulunanlar:
                    continue
                if any(domain in href.lower() for domain in [
                    "trthaber.com", "aa.com.tr", "hurriyet.com.tr", "sozcu.com.tr", "haberturk.com",
                    "ntv.com.tr", "milliyet.com.tr", "cumhuriyet.com.tr", "turkiyegazetesi.com.tr",
                    "ekonomim.com", "birgun.net", "ekoturk.com", "takvim.com.tr", "dunya.com",
                    "sabah.com.tr", "cnnturk.com", "t24.com.tr", "gazeteduvar.com.tr", "bbc.com/turkce",
                    "haberler.com", "ensonhaber.com", "medyafaresi.com", "yenicaggazetesi.com.tr",
                    "shiftdelete.net", "webtekno.com", "donanimhaber.com", "bloomberght.com", "cnbce.com",
                ]):
                    bulunanlar.append(href)
                    if len(bulunanlar) >= azami:
                        break
    except Exception as e:
        log.debug("canlı kardeş haber arama hatası: %s", e)
    return bulunanlar


def kardes_haber_linkleri_topla(haber, con=None, haric_orijinal: bool = True) -> list[str]:
    """
    Haber için DB ve webdeki tüm kardeş haber linklerini tek liste halinde toplar.
    `haric_orijinal=True` ise haberin kendi orijinal linki hariç tutulur (farklı kaynak istendiğinde).
    """
    haric = _alan(haber, "link") or ""
    adaylar: list[str] = []
    # 1. Yerel veritabanındaki kardeşler (aynı olayı geçen diğer RSS kayıtları)
    if con is not None:
        for l in kardes_linkler(con, haber):
            if haric_orijinal and l == haric:
                continue
            if l not in adaylar:
                adaylar.append(l)
    # 2. Canlı web aramasıyla bulunan diğer Türk haber siteleri
    baslik = _alan(haber, "baslik_orj") or _alan(haber, "ig_baslik") or ""
    for l in canli_kardes_linkler(baslik, haric_link=haric if haric_orijinal else ""):
        if haric_orijinal and l == haric:
            continue
        if l not in adaylar:
            adaylar.append(l)
    return adaylar


def _kaynak_adi(con, link: str) -> str:
    """Kardeş görselin geldiği yayın kuruluşu — atıf için."""
    if con:
        try:
            r = con.execute("SELECT kaynak FROM haberler WHERE link = ?",
                            (link,)).fetchone()
            if r:
                return make_image.kaynak_gosterim_adi(r[0], None)
        except Exception:                             # noqa: BLE001
            pass
    # Link alan adından prestijli yayın kuruluşu adını türet
    m = re.search(r"https?://(?:www\.)?([^/:]+)", link or "")
    if m:
        alan = m.group(1).lower()
        alan_haritasi = {
            "trthaber.com": "TRT Haber",
            "aa.com.tr": "Anadolu Ajansı",
            "hurriyet.com.tr": "Hürriyet",
            "sozcu.com.tr": "Sözcü",
            "haberturk.com": "Habertürk",
            "ntv.com.tr": "NTV",
            "milliyet.com.tr": "Milliyet",
            "cumhuriyet.com.tr": "Cumhuriyet",
            "turkiyegazetesi.com.tr": "Türkiye Gazetesi",
            "ekonomim.com": "Ekonomim",
            "birgun.net": "BirGün",
            "ekoturk.com": "Ekotürk",
            "takvim.com.tr": "Takvim",
            "dunya.com": "Dünya Gazetesi",
            "sabah.com.tr": "Sabah",
            "cnnturk.com": "CNN Türk",
            "t24.com.tr": "T24",
            "gazeteduvar.com.tr": "Gazete Duvar",
            "bbc.com": "BBC Türkçe",
            "medyafaresi.com": "Medya Faresi",
            "yenicaggazetesi.com.tr": "Yeniçağ",
            "haberler.com": "Haberler.com",
            "ensonhaber.com": "Ensonhaber",
        }
        for d, ad in alan_haritasi.items():
            if d in alan:
                return ad
        return alan
    return "haber kaynağı"


def _gorsel_imzasi(foto: Image.Image) -> bytes:
    """Tekrarlanan CDN/boyut varyantlarını yakalamak için 16x16 gri imzası çıkarır."""
    return foto.convert("L").resize((16, 16)).tobytes()


def _linkten_gorsel_adaylari(
    link: str, kaynak_adi: str, g: dict,
    gorulen_imzalar: set[bytes] | None = None,
    azami_indir: int = 5,
) -> list[dict]:
    """Bir haber linkinden kalite testini geçmiş, benzersiz görsel adayları indirir."""
    if not link:
        return []
    if hasattr(fetch_article, "haber_gorsel_adaylari_cek"):
        urller = fetch_article.haber_gorsel_adaylari_cek(link, azami=azami_indir + 2)
    else:
        urller = []
    if not urller:
        tek = fetch_article.og_gorseli_cek(link)
        if tek:
            urller = [tek]

    havuz: list[dict] = []
    imzalar = gorulen_imzalar if gorulen_imzalar is not None else set()
    for u in urller:
        if len(havuz) >= azami_indir:
            break
        try:
            foto = _gorseli_indir(u, g)
        except Exception as e:                        # noqa: BLE001
            log.debug("görsel adayı indirilemedi (%s): %s", u, e)
            continue
        if foto is None:
            continue
        try:
            imza = _gorsel_imzasi(foto)
            if imza in imzalar:
                continue
            imzalar.add(imza)
        except Exception:                             # noqa: BLE001
            pass
        havuz.append({
            "foto": foto,
            "kaynak": kaynak_adi,
            "url": u,
            "alan": foto.width * foto.height,
        })
    return havuz


def _haber_gorseli_alternatifi(haber, g, con, sira: int, ayarlar: dict | None = None):
    """
    "Başka fotoğraf" için SIRADAKİ haber görseli.
    Önce ana haberin yedek galeri/makale karelerini, ardından kardeş kaynakların
    çoklu görsellerini tarayıp Vision onayından geçen `sira`'ıncı alternatifi döner.
    """
    orijinal_link = _alan(haber, "link")
    kardesler = kardes_haber_linkleri_topla(haber, con=con, haric_orijinal=True)
    aday_kaynaklar: list[tuple[str, str, int]] = []
    if orijinal_link:
        # 0. eleman zaten ana haberin seçili karesi olabilir; orijinalden 1. indeksten sonrası taranır
        aday_kaynaklar.append((orijinal_link, make_image.kaynak_gosterim_adi(_alan(haber, "kaynak"), ayarlar), 1))
    for l in kardesler:
        aday_kaynaklar.append((l, _kaynak_adi(con, l), 0))

    if not aday_kaynaklar:
        log.info("kardeş haber alternatifi bulunamadı (#%s)", _alan(haber, "id"))
        return None, None

    hedef_sira = max(1, sira)
    gorulen_imzalar: set[bytes] = set()
    uygun_sayaci = 0

    for link, kaynak, bas_idx in aday_kaynaklar:
        try:
            urller = (
                fetch_article.haber_gorsel_adaylari_cek(link, azami=5)
                if hasattr(fetch_article, "haber_gorsel_adaylari_cek")
                else ([fetch_article.og_gorseli_cek(link)] if fetch_article.og_gorseli_cek(link) else [])
            )
            for idx, url in enumerate(urller):
                if idx < bas_idx:
                    continue
                foto = _gorseli_indir(url, g)
                if foto is None:
                    continue
                try:
                    imza = _gorsel_imzasi(foto)
                    if imza in gorulen_imzalar:
                        continue
                    gorulen_imzalar.add(imza)
                except Exception:
                    pass
                if ayarlar is not None:
                    uygun, sebep = _vision_onayi(foto, haber, ayarlar, kaynak="kardes")
                    if not uygun:
                        log.info("alternatif kardeş görseli Vision onayından geçemedi (%s)", sebep)
                        continue
                uygun_sayaci += 1
                if uygun_sayaci == hedef_sira:
                    log.info("haber görseli alternatifi #%d: %dx%d (%s - %s)",
                             sira, foto.width, foto.height, kaynak, link)
                    return foto, kaynak
        except Exception as e:                        # noqa: BLE001
            log.debug("alternatif haber görseli alınamadı (%s): %s", link, e)
            continue

    log.info("kardeş haber alternatifleri tükendi (sıra=%s, bulunan=%s) (#%s)",
             sira, uygun_sayaci, _alan(haber, "id"))
    return None, None


def _odak_kaydet_otomatik(haber, odak_x: int | None, con=None) -> None:
    """Kullanıcı elle odak belirlemediyse AI Foto Editörü'nün tespit ettiği odağı uygular."""
    if odak_x is None:
        return
    if (isinstance(haber, dict) and haber.get("_manuel_odak")) or str(_alan(haber, "odak_kilitli")) == "1":
        return
    try:
        temiz = max(0, min(100, int(odak_x)))
    except (TypeError, ValueError):
        return
    if isinstance(haber, dict):
        haber["odak_x_yuzde"] = temiz
    _odak_db_kaydet(con, haber, odak_x=temiz)


def _en_iyi_haber_gorseli(haber, g: dict, con=None, ayarlar: dict | None = None):
    """
    Haberin kendi galerisi/makalesi + gerekirse kardeş haberlerden gelen çoklu
    görsel adaylarını Gemini 3.8 Flash Vision Foto Editörü ile tek çağrıda
    değerlendirir; yazılı banner ve mikro detayları eleyip en güçlü kapağı seçer.

    Döner: (foto, atif_kaynak) ya da (None, None).
    """
    if not (g.get("haber_gorseli_kullan") and haber["link"]):
        return None, None

    vision_acik = bool((ayarlar or {}).get("gorsel", {}).get("vision_denetim"))
    baslik = _alan(haber, "ig_baslik") or _alan(haber, "baslik_orj")
    konu = _alan(haber, "gorsel_konu")
    baglam = _alan(haber, "gorsel_baglam")
    ozne_tipi = _alan(haber, "gorsel_ozne_tipi")
    kategori = _alan(haber, "kategori")

    gorulen_imzalar: set[bytes] = set()
    birincil_kaynak = _alan(haber, "kaynak") or ""

    try:
        birincil_havuz = _linkten_gorsel_adaylari(
            haber["link"], birincil_kaynak, g,
            gorulen_imzalar=gorulen_imzalar, azami_indir=5,
        )
    except Exception as e:                            # noqa: BLE001
        log.warning("haber görseli adayları alınamadı: %s", e)
        birincil_havuz = []

    from . import gorsel_denetim

    def _tercih_skoru(aday_sozluk: dict) -> tuple[int, int]:
        temiz = 0 if gorsel_kalite.yapay_buyutme_suphesi(aday_sozluk["foto"]) else 1
        return (temiz, aday_sozluk["alan"])

    if not vision_acik:
        # Vision kapalıyken klasik yüksek çözünürlük fallback'i + kardeş taraması
        en_iyi = max(birincil_havuz, key=_tercih_skoru, default=None)
        if en_iyi and en_iyi["foto"].width >= MUKEMMEL_GENISLIK and not gorsel_kalite.yapay_buyutme_suphesi(en_iyi["foto"]):
            return en_iyi["foto"], en_iyi["kaynak"]
        for link in kardes_linkler(con, haber):
            kardes_havuz = _linkten_gorsel_adaylari(
                link, _kaynak_adi(con, link), g,
                gorulen_imzalar=gorulen_imzalar, azami_indir=2,
            )
            for a in kardes_havuz:
                if en_iyi is None or _tercih_skoru(a) > _tercih_skoru(en_iyi):
                    en_iyi = a
            if en_iyi and en_iyi["foto"].width >= MUKEMMEL_GENISLIK and not gorsel_kalite.yapay_buyutme_suphesi(en_iyi["foto"]):
                break
        return (en_iyi["foto"], en_iyi["kaynak"]) if en_iyi else (None, None)

    # 1. Aşama: Haberin kendi adayları arasında Tek Çağrılı Gemini 3.8 Flash Foto Editörü
    hayatta_kalan_birincil: list[dict] = []
    birincil_secim = None
    birincil_yedek = None
    birincil_yapay_buyutmeli = False
    if birincil_havuz:
        editor_karari = gorsel_denetim.en_iyi_gorseli_sec(
            birincil_havuz, baslik=baslik, konu=konu, baglam=baglam,
            ozne_tipi=ozne_tipi, kategori=kategori, ayarlar=ayarlar,
        )
        if editor_karari is None:
            # Vision API erişilemedi: güvenlik gereği fail-open — en temiz birincil kareyi kullan
            en_iyi = max(birincil_havuz, key=_tercih_skoru)
            log.info("AI Foto Editörü yanıt vermedi (fail-open): %dx%d", en_iyi["foto"].width, en_iyi["foto"].height)
            return en_iyi["foto"], en_iyi["kaynak"]

        birincil_secim = editor_karari
        secilen_id = editor_karari.get("en_iyi_id", -1)
        secilen_puan = int(editor_karari.get("en_iyi_puan") or 0)
        if isinstance(secilen_id, int) and 0 <= secilen_id < len(birincil_havuz):
            secilen = birincil_havuz[secilen_id]
            yapay_suphe = gorsel_kalite.yapay_buyutme_suphesi(secilen["foto"])
            if secilen_puan >= 7 and secilen["foto"].width >= 1200 and not yapay_suphe:
                log.info(
                    "AI Foto Editörü seçti: birincil aday #%d (puan=%d/10, %dx%d, odak=%s%%) — %s",
                    secilen_id, secilen_puan, secilen["foto"].width, secilen["foto"].height,
                    editor_karari.get("odak_x_yuzde", 50), (editor_karari.get("sebep") or "")[:80],
                )
                _odak_kaydet_otomatik(haber, editor_karari.get("odak_x_yuzde"), con=con)
                return secilen["foto"], secilen["kaynak"]
            if yapay_suphe:
                birincil_yapay_buyutmeli = True
                log.info(
                    "Birincil adayda yapay büyütme/bloklaşma şüphesi (%dx%d) — daha temiz kardeş kaynak aranıyor",
                    secilen["foto"].width, secilen["foto"].height,
                )
            if secilen_puan >= 6:
                birincil_yedek = (secilen, secilen_puan, editor_karari.get("odak_x_yuzde"))

        # Birincil kare zayıf (<7), düşük çözünürlüklü (<1200) veya elendi (-1):
        # banner olmayan ve konuya uygun birincil adayları tut, kardeş havuzuyla yarıştır
        degs = {
            d.get("id"): d
            for d in (editor_karari.get("degerlendirmeler") or [])
            if isinstance(d, dict) and isinstance(d.get("id"), int)
        }
        for idx, aday in enumerate(birincil_havuz):
            d = degs.get(idx)
            if d and not d.get("yazili_banner_mi") and d.get("konu_uygun_mu", True) and int(d.get("puan") or 0) >= 5:
                hayatta_kalan_birincil.append(aday)
        log.info(
            "Birincil havuz yeterli görülmedi (en_iyi_id=%s, puan=%s) -> kardeş kaynaklar taranıyor",
            secilen_id, secilen_puan,
        )

    # 2. Aşama: Kardeş haberlerden (önce DB, hiç bulunamazsa canlı web) taze adaylar topla
    birlesik_havuz: list[dict] = list(hayatta_kalan_birincil)
    kardes_aday_sayisi = 0
    kardesler = list(kardes_linkler(con, haber))
    for link in kardesler:
        if len(birlesik_havuz) >= 6:
            break
        try:
            k_kaynak = _kaynak_adi(con, link)
            k_adaylar = _linkten_gorsel_adaylari(
                link, k_kaynak, g,
                gorulen_imzalar=gorulen_imzalar, azami_indir=2,
            )
            eklenecek = k_adaylar[: max(1, 6 - len(birlesik_havuz))]
            birlesik_havuz.extend(eklenecek)
            kardes_aday_sayisi += len(eklenecek)
        except Exception as e:                        # noqa: BLE001
            log.debug("kardeş görseli alınamadı: %s", e)

    # Birincil başarısız/eksik veya yapay büyütülmüşse ve DB kardeşlerinden aday çıkmadıysa canlı Türk basını araması yap
    if kardes_aday_sayisi == 0 and (
        birincil_secim is None
        or birincil_secim.get("en_iyi_id", -1) == -1
        or birincil_yapay_buyutmeli
    ):
        haric = _alan(haber, "link")
        for link in canli_kardes_linkler(baslik, haric_link=haric, azami=3):
            if link in kardesler or len(birlesik_havuz) >= 6:
                continue
            try:
                k_kaynak = _kaynak_adi(con, link)
                k_adaylar = _linkten_gorsel_adaylari(
                    link, k_kaynak, g,
                    gorulen_imzalar=gorulen_imzalar, azami_indir=2,
                )
                eklenecek = k_adaylar[: max(1, 6 - len(birlesik_havuz))]
                birlesik_havuz.extend(eklenecek)
                kardes_aday_sayisi += len(eklenecek)
            except Exception as e:                    # noqa: BLE001
                log.debug("canlı kardeş görseli alınamadı: %s", e)

    # Kardeşlerden yeni görsel gelmediyse 2. Gemini çağrısı yapma; 1. aşamadaki geçerli yedeği dön
    if kardes_aday_sayisi == 0:
        if birincil_yedek is not None:
            yedek_aday, yedek_puan, yedek_odak = birincil_yedek
            log.info(
                "Kardeş aday yok; birincil geçerli kare kullanılıyor (puan=%d/10, %dx%d)",
                yedek_puan, yedek_aday["foto"].width, yedek_aday["foto"].height,
            )
            _odak_kaydet_otomatik(haber, yedek_odak, con=con)
            return yedek_aday["foto"], yedek_aday["kaynak"]
        if birincil_secim is not None:
            log.info("AI Foto Editörü birincil adayları eledi ve kardeş görsel bulunamadı")
        return None, None

    # Kardeş/birleşik havuzda yapay büyütmesiz temiz adaylar varsa, yapay büyütülmüşleri yarıştan çıkar
    temiz_havuz = [
        a for a in birlesik_havuz if not gorsel_kalite.yapay_buyutme_suphesi(a["foto"])
    ]
    secim_havuzu = temiz_havuz[:6] if temiz_havuz else birlesik_havuz[:6]

    secim_b = gorsel_denetim.en_iyi_gorseli_sec(
        secim_havuzu, baslik=baslik, konu=konu, baglam=baglam,
        ozne_tipi=ozne_tipi, kategori=kategori, ayarlar=ayarlar,
    )
    if secim_b is None:
        en_iyi = max(secim_havuzu, key=_tercih_skoru)
        return en_iyi["foto"], en_iyi["kaynak"]

    secilen_id = secim_b.get("en_iyi_id", -1)
    secilen_puan = int(secim_b.get("en_iyi_puan") or 0)
    if isinstance(secilen_id, int) and 0 <= secilen_id < len(secim_havuzu) and secilen_puan >= 5:
        kazanan = secim_havuzu[secilen_id]
        log.info(
            "AI Foto Editörü (kardeş/birleşik) seçti: aday #%d (puan=%d/10, %dx%d, kaynak=%s, odak=%s%%)",
            secilen_id, secilen_puan, kazanan["foto"].width, kazanan["foto"].height,
            kazanan["kaynak"], secim_b.get("odak_x_yuzde", 50),
        )
        _odak_kaydet_otomatik(haber, secim_b.get("odak_x_yuzde"), con=con)
        return kazanan["foto"], kazanan["kaynak"]

    if birincil_yedek is not None:
        yedek_aday, yedek_puan, yedek_odak = birincil_yedek
        log.info("Kardeş adaylar elendi; birincil geçerli kareye dönülüyor (puan=%d/10)", yedek_puan)
        _odak_kaydet_otomatik(haber, yedek_odak, con=con)
        return yedek_aday["foto"], yedek_aday["kaynak"]

    log.info("AI Foto Editörü tüm haber/kardeş adaylarını eledi -> sonraki katmana geçiliyor")
    return None, None


# ⚠️ VISION DENETİMİ HANGİ KATMANLARDA ÇALIŞIR (3 Eyl 2026)
#
# Yalnızca BELİRLİ BİR KİŞİ/KURUM İDDİASI TAŞIYAN katmanlar denetleniyor.
#   commons / commons_split : "bu fotoğraf X kişisidir" diyor
#   web_haber               : internetten aranmış, hiçbir güvencesi yok
#
# `haber` (og:image) MUAF: yayıncı o fotoğrafı o haber için koymuş,
# konuya bağlılığı yapı gereği garanti. `pexels` de MUAF: temsili
# olduğunu zaten söylüyor (ARŞİV GÖRSELİ ibaresi basılıyor) ve belirli
# bir kişi iddiası taşımıyor — denetlemek 5 sn'yi boşa harcamak olur.
VISION_DENETLENEN = ("commons", "commons_split", "web_haber")

# Reddedilen adaydan sonra kaç alternatif denensin.
#
# ⚠️ 3 DEĞİL 2 — yani yalnızca BİR yeniden deneme. Ölçüldü: Commons'ta
# aynı kişinin adayları çoğu zaman AYNI ÇEKİMDEN geliyor (Melissa
# Vargas'ın dört fotoğrafı da aynı Fenerbahçe maçından), yani bağlam
# uymuyorsa sıradaki de uymuyor. Her deneme ~2 sn Commons + ~5 sn
# Vision; üçüncü deneme nadiren kazandırıp her seferinde 7 sn yiyor.
VISION_AZAMI_DENEME = 2


def _vision_onayi(foto, haber, ayarlar: dict, kaynak: str = "") -> tuple[bool, str]:
    """
    Fotoğrafın içine bakıp habere uygun olup olmadığını sorar.

    Döner: (kullanılabilir_mi, sebep).

    ⚠️ Güvenlik: Haberin kendi og:image'ı denetlenemezse (sonuc is None) kabul edilir.
    ANCAK internet/web aramasından gelen dış kaynak adayları denetlenemezse KESİNLİKLE
    onaylanmaz (fail-closed) — API 503 verdiğinde alakasız görsellerin sızması bu şekilde önlenir.
    """
    g = ayarlar.get("gorsel", {}) or {}
    if not g.get("vision_denetim"):
        return True, ""
    try:
        from . import gorsel_denetim
        sonuc = gorsel_denetim.gorseli_denetle(
            foto,
            _alan(haber, "ig_baslik") or _alan(haber, "baslik_orj"),
            konu=_alan(haber, "gorsel_konu"),
            baglam=_alan(haber, "gorsel_baglam"),
            ayarlar=ayarlar,
        )
        if sonuc and "odak_x_yuzde" in sonuc:
            odak_val = sonuc.get("odak_x_yuzde")
            if isinstance(odak_val, (int, float)):
                odak_int = max(0, min(100, int(odak_val)))
                if isinstance(haber, dict):
                    haber["odak_x_yuzde"] = odak_int
    except Exception as e:                            # noqa: BLE001
        log.warning("görsel denetimi patladı: %s", e)
        if kaynak in ("web_haber", "duckduckgo", "web", "internet"):
            return False, f"güvenlik denetimi yapılamadı ({e})"
        return True, ""

    if sonuc is None:
        if kaynak in ("web_haber", "duckduckgo", "web", "internet"):
            return False, "güvenlik denetimi yanıt vermedi (API yoğunluğu), web görseli reddedildi"
        return True, ""                               # haberin kendi og:image'ı için soramadık -> kabul

    if not sonuc.get("konuyu_gosteriyor_mu", True):
        return False, "konuyu göstermiyor: " + (sonuc.get("sebep") or "")[:90]

    if not sonuc.get("baglam_uyuyor_mu", True):
        # Kardeş haberlerde spor dışındaki haberlerde (siyaset/ekonomi) unvan/görev nüansları yüzünden
        # gerçek basın fotoğrafı elenmesin; spor branşında forma kontrolü geçerli kalsın.
        kategori = (_alan(haber, "kategori") or "").lower()
        if kaynak in ("kardes", "kardes_haber", "haber") and kategori != "spor":
            log.info("kardeş haber: bağlam uyarısı es geçildi (konu doğrulanmış): %s", sonuc.get("sebep"))
        else:
            return False, "güncel bağlama uymuyor: " + (sonuc.get("sebep") or "")[:90]

    return True, ""


def _odak_x_al(haber) -> int:
    """Haber kaydından yatay odak noktasını (%) okur; yoksa 50 (orta)."""
    try:
        val = _alan(haber, "odak_x_yuzde")
        if val is not None and str(val).strip() != "":
            return max(0, min(100, int(val)))
    except Exception:
        pass
    return 50


def _odak_db_kaydet(con, haber, odak_x: int | None = None) -> None:
    """Tespit edilen veya ayarlanan odak_x_yuzde değerini veritabanına kaydeder."""
    haber_id = _alan(haber, "id")
    if odak_x is None and isinstance(haber, dict):
        odak_x = haber.get("odak_x_yuzde")
    if con and haber_id and odak_x is not None:
        try:
            con.execute("UPDATE haberler SET odak_x_yuzde = ? WHERE id = ?",
                        (int(odak_x), haber_id))
            con.commit()
        except Exception as e:                        # noqa: BLE001
            log.debug("odak_x_yuzde DB kaydı atlandı: %s", e)


def arkaplan_sec(haber, ayarlar: dict, zorla_ai: bool = False,
                 atlanacak: int = 0,
                 haber_gorseli_atla: bool = False,
                 con=None,
                 gorsel_modu: str = "hepsi",
                 derin_kapak: bool = False) -> tuple[Image.Image, str, str]:
    """
    Habere arka plan bulur. (görüntü, katman_adı, atıf_metni) döner.
    `gorsel_modu`: 'hepsi', 'gercek' (basın/kardeş/web), 'stok' (pexels)

    Katmanlar tek tek denenip ilk tutan alınıyor. Bir katman patlarsa
    (ağ hatası, kota, bozuk dosya) sonrakine geçiliyor — görsel
    bulunamadı diye postun kaçmaması gerekiyor.

    ⚠️ `zorla_ai` ve `atlanacak` — TELEGRAM DÜĞMELERİ İÇİN (20 Ağu 2026).

    Bu iki parametre eklenene kadar "🎨 AI ile üret" ve "🔀 Başka
    fotoğraf" düğmeleri HİÇBİR İŞE YARAMIYORDU. `onay_isle` bir
    `gorsel.haberde_ai` bayrağı set ediyordu ama bu fonksiyon o bayrağı
    hiç okumuyordu; her iki düğme de aşağıdaki sabit zinciri baştan
    çalıştırıyordu. Zincirin her adımı deterministik (`adaylar[0]`,
    rastgelelik yok), dolayısıyla sonuç her seferinde tıpatıp aynıydı.

    `zorla_ai=True`  → zinciri atla, doğrudan Gemini'den görsel üret
    `atlanacak=N`    → Commons/Pexels'te N'inci adayı al (0 = en iyisi)
    `haber_gorseli_atla=True` → og:image katmanını atla, "başka fotoğraf"
                                 düğmesinde haber görseli yerine farklı
                                 kaynak denemek için
    """
    if not isinstance(haber, dict) and hasattr(haber, "keys"):
        haber = {k: haber[k] for k in haber.keys()}
    g = ayarlar["gorsel"]
    genislik, yukseklik = g["genislik"], g["yukseklik"]
    odak_x = _odak_x_al(haber)
    zemin = make_image.serit_rengi(_alan(haber, "kategori") or "turkiye", g)

    # --- AI: kullanıcı açıkça istediyse zinciri atla ---
    if zorla_ai:
        try:
            gorsel = make_image.arkaplan_uret_ai(
                haber["kategori"] or "turkiye", ayarlar)
            if gorsel is not None and gorsel.size != (genislik, yukseklik):
                gorsel = gorsel.resize((genislik, yukseklik), Image.LANCZOS)
            if gorsel is not None:
                log.info("arka plan: AI ile üretildi (#%s)", haber["id"])
                return gorsel, "ai", ""
            log.warning("AI görsel üretemedi, normal zincire düşülüyor")
        except Exception as e:                        # noqa: BLE001
            log.warning("AI görsel hatası (%s), normal zincire düşülüyor", e)

    # --- STOK MODU: kullanıcı özellikle Pexels stok görseli istediyse ---
    if gorsel_modu == "stok":
        _SON_STOK_ID.clear()
        terim = _alan(haber, "gorsel_temsili")
        if terim:
            try:
                sonuc = fetch_stock.konu_icin_fotograf(
                    terim, atlanacak=atlanacak,
                    kullanilmis=_kullanilmis_stok_idler()
                )
                if sonuc:
                    foto, kayit = sonuc
                    _SON_STOK_ID.append(kayit.get("id"))
                    if con is not None:
                        gorsel_kalite.son_kapak_aday_hash_kaydet(con, _alan(haber, "id"), foto)
                    return (
                        make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                        "pexels",
                        fetch_stock.atif_metni(kayit),
                    )
            except Exception as e:                        # noqa: BLE001
                log.warning("Pexels stok katmanı patladı (%s): %s", terim, e)

    # --- 0.8) GERÇEK FOTOĞRAF MODU: Diğer haber sitelerinin basın görselleri ---
    #
    # ⚠️ NEDEN BAŞA ALINDI (8 Eyl 2026):
    # Eskiden bu katman Commons'tan SONRA geliyordu (1.5. sıra).
    # Kullanıcı "Gerçek Fotoğraf Ara" dediğinde arşiv fotoğrafı,
    # portre veya genel stok görseli geliyordu; çünkü og:image ve
    # Commons önce seçiliyordu.
    #
    # "Gerçek fotoğraf" = o haber için diğer haber sitelerinin AYNI
    # OLAYI gösteren gerçek basın karesi. Bu ancak web editoryal
    # aramasıyla bulunabilir. Bu mod aktifse ondan başlamak doğru.
    #
    # ⚠️ iPhone 18 → iPhone 15 sorunu: `gorsel_konu` çok genel olduğunda
    # ("iPhone") yanlış model görseli geliyor. `haber_icin_fotograf`
    # artık başlığı da kullanıyor — spesifik sonuçlar için başlık
    # öncelikli sorgu ile araştırıyor.
    if gorsel_modu == "gercek":
        # 1. Öncelik: Aynı olayı geçen kardeş haber kaynakları (Havuz DB + Canlı Web Arama)
        kardesler = kardes_haber_linkleri_topla(haber, con=con, haric_orijinal=True)
        if kardesler and atlanacak < len(kardesler):
            secilen_link = kardesler[atlanacak]
            try:
                url = fetch_article.og_gorseli_cek(secilen_link)
                if url:
                    foto = _gorseli_indir(url, g)
                    if foto is not None:
                        uygun, sebep = _vision_onayi(foto, haber, ayarlar, kaynak="kardes")
                        if uygun:
                            odak_x = _odak_x_al(haber)
                            _odak_db_kaydet(con, haber)
                            kaynak_ad = _kaynak_adi(con, secilen_link)
                            log.info("arka plan: gerçek mod — kardeş haber görseli (%s, %dx%d - %s, odak=%s)",
                                     kaynak_ad, foto.width, foto.height, secilen_link, odak_x)
                            return (
                                make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                                "haber",
                                f"Foto: {kaynak_ad}",
                            )
                        else:
                            log.info("kardeş görseli Vision onayından geçemedi (%s), sıradaki kaynağa geçiliyor", sebep)
            except Exception as e:                    # noqa: BLE001
                log.warning("gerçek mod kardeş haber görseli hatası: %s", e)

        # 2. Öncelik: Kardeş haberlerden bulunamazsa veya kardeşler tükendiyse filtrelenmiş web editoryal araması
        # Kardeş adayı başarısız olup buraya düştüyse (atlanacak < len(kardesler)),
        # web_offset=0'a çakılıp aynı görseli tekrarlamaması için doğrudan atlanacak kullanılır.
        if kardesler and atlanacak >= len(kardesler):
            web_offset = atlanacak - len(kardesler)
        else:
            web_offset = atlanacak
        try:
            web_sonuc = fetch_web_image.haber_icin_fotograf(
                haber, atlanacak=web_offset)
            if web_sonuc:
                foto, web_kayit = web_sonuc
                atif = fetch_web_image.atif_metni(web_kayit)
                uygun, sebep = _vision_onayi(foto, haber, ayarlar, kaynak="web_haber")
                if not uygun:
                    log.info("gerçek mod: web görseli Vision denetiminden geçemedi (%s), "
                             "kardeş/Commons'a devam ediliyor", sebep)
                elif atif:
                    odak_x = _odak_x_al(haber)
                    _odak_db_kaydet(con, haber)
                    log.info("arka plan: gerçek mod — web editoryal (%s, odak=%s)", atif, odak_x)
                    return (
                        make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                        "web_haber",
                        atif,
                    )
                else:
                    log.info("gerçek mod: web görseli atıfsız, geçildi")
        except Exception as e:                        # noqa: BLE001
            log.warning("gerçek mod web görsel araması hatası: %s", e)

    # --- 0.5) Haberin kendi görseli (og:image) ---
    #
    # ⚠️ "BAŞKA FOTOĞRAF" ARTIK ÖNCE KARDEŞLERİ GEZİYOR. Eskiden
    # `atlanacak > 0` bu katmanı komple atlıyordu ve kullanıcı ikinci
    # basışta doğrudan Commons/Pexels'e düşüyordu — ölçüldü (4 Eyl):
    # doğru ama düşük çözünürlüklü fotoğraf → 2008 tarihli tifo →
    # başka kulübün fotoğrafı. Kullanıcı "bu yanlış" demiyor, "bu
    # kalitesiz" diyor; en iyi kaynağı terk etmek yanlış cevap.
    if not haber_gorseli_atla and atlanacak == 0:
        ozel_dosya = Path("data") / f"haber_{_alan(haber, 'id')}.jpg"
        if ozel_dosya.exists():
            try:
                foto = Image.open(ozel_dosya).convert("RGB")
                log.info("arka plan: yerel özel basın görseli kullanıldı (#%s)", _alan(haber, "id"))
                return (
                    make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                    "haber",
                    f"Foto: {make_image.kaynak_gosterim_adi(haber['kaynak'], ayarlar)}",
                )
            except Exception as e:  # noqa: BLE001
                log.warning("yerel özel görsel okunamadı: %s", e)

        foto, foto_kaynak = _en_iyi_haber_gorseli(haber, g, con, ayarlar=ayarlar)
        if foto is not None:
            # 7 günlük algısal tekrar koruması: son günlerde aynı kare basıldıysa
            # önce alternatif haber karesi dene; bulunamazsa mevcut kareyi koru.
            if con is not None and gorsel_modu == "hepsi":
                tekrar, tekrar_sebep = gorsel_kalite.gorsel_tekrar_mi(
                    foto, _alan(haber, "id"), con
                )
                if tekrar:
                    log.info("og:image tekrar görsel tespit edildi (%s), alternatif aranıyor (#%s)",
                             tekrar_sebep, _alan(haber, "id"))
                    alt_foto, alt_kaynak = _haber_gorseli_alternatifi(
                        haber, g, con, 1, ayarlar=ayarlar
                    )
                    if alt_foto is not None:
                        alt_tekrar, _ = gorsel_kalite.gorsel_tekrar_mi(
                            alt_foto, _alan(haber, "id"), con
                        )
                        if not alt_tekrar:
                            foto, foto_kaynak = alt_foto, alt_kaynak
                            log.info("tekrar görsel alternatifle değiştirildi: %s (#%s)",
                                     alt_kaynak, _alan(haber, "id"))
            # _en_iyi_haber_gorseli odak_x_yuzde'yi otomatik olarak doldurduysa kullan;
            # yoksa ve kullanıcı elle ayarlamadıysa yatay karede odak tespit et.
            odak_mevcut = _alan(haber, "odak_x_yuzde")
            manuel_mi = isinstance(haber, dict) and haber.get("_manuel_odak")
            if not manuel_mi and odak_mevcut in (None, "", 50, "50") and (foto.width / foto.height) > 0.8 and (
                not (ayarlar or {}).get("gorsel", {}).get("vision_denetim")
            ):
                try:
                    from . import gorsel_denetim
                    oto_odak = gorsel_denetim.odak_noktasi_tespit_et(
                        foto,
                        baslik=_alan(haber, "ig_baslik") or _alan(haber, "baslik_orj"),
                        konu=_alan(haber, "gorsel_konu"),
                        ayarlar=ayarlar,
                    )
                    _odak_kaydet_otomatik(haber, oto_odak, con=con)
                except Exception as e_oto:
                    log.debug("og:image otomatik odak tespiti atlandi: %s", e_oto)
            odak_x = _odak_x_al(haber)
            if con is not None:
                gorsel_kalite.son_kapak_aday_hash_kaydet(con, _alan(haber, "id"), foto)
            return (
                make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                "haber",
                f"Foto: {foto_kaynak}",
            )
    elif atlanacak > 0 and con is not None:
        foto, foto_kaynak = _haber_gorseli_alternatifi(haber, g, con, atlanacak, ayarlar=ayarlar)
        if foto is not None:
            odak_x = _odak_x_al(haber)
            _odak_db_kaydet(con, haber)
            gorsel_kalite.son_kapak_aday_hash_kaydet(con, _alan(haber, "id"), foto)
            return (
                make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                "haber",
                f"Foto: {foto_kaynak}",
            )

    # --- YÖNLENDİRME: brief hangi kaynağı işaret ediyor? (3 Eyl 2026) ---
    #
    # ⚠️ NEDEN GEREKTİ: ölçüldü, bugünkü prompt `gorsel_konu`yu DOĞRU
    # üretiyor (6 haberin 6'sı), ama 6 briefin 5'i yine genel Pexels
    # stoğunda bitiyordu. Sebep brief değil, brief'in KULLANILMAMASIydı:
    # her haber aynı sabit zincire sokuluyor, "bu tarifi hangi kaynak
    # karşılayabilir" diye hiç sorulmuyordu.
    #
    # `olay` tipinde (yangın, sel, kaza, zam, sınav, mevzuat) ortada
    # aranacak bir kişi ya da kurum YOKTUR. Commons'a sormak iki
    # zarar veriyor: ~5-10 saniye boşa gidiyor VE gevşek eşleşme yanlış
    # fotoğraf getirebiliyor ("İSKİ" -> Macar sanatçı portresi vakası).
    # Doğrusu doğrudan temsili fotoğrafa gitmek.
    #
    # ⚠️ og:image bundan MUAF — yangının haberinde yayıncının koyduğu
    # fotoğraf gerçekten o yangının fotoğrafı. Yönlendirme yalnızca
    # Commons katmanını atlıyor.
    #
    # Tip bilinmiyorsa (eski kayıtlar, model şemayı ihlal etti) eski
    # davranış sürüyor: her katman sırayla denenir. Sessizce yanlış
    # kaynağa gitmektense fazladan denemek yeğdir.
    ozne_tipi = _alan(haber, "gorsel_ozne_tipi")
    commons_atla = (ozne_tipi == "olay") or (gorsel_modu == "gercek")
    if commons_atla:
        log.info("brief 'olay' veya mod 'gercek' -> Commons atlanıyor (#%s)",
                 _alan(haber, "id"))

    # --- 1) Commons: İkili Aktör (Split-Screen) veya Tek Kişi ---
    ikili = _alan(haber, "gorsel_ikili")
    if ikili and atlanacak == 0 and not commons_atla:
        try:
            import json
            if isinstance(ikili, str):
                ikili = json.loads(ikili)
            if isinstance(ikili, list) and len(ikili) >= 2:
                sonuc_ikili = fetch_photo.iki_portre_ara(ikili[0], ikili[1])
                if sonuc_ikili:
                    img1, img2, atif_ikili = sonuc_ikili
                    return (
                        make_image.split_portre_arkaplan(img1, img2, genislik, yukseklik),
                        "commons_split",
                        atif_ikili,
                    )
        except Exception as e:
            log.warning("ikili portre katmanı patladı: %s", e)

    konu = _alan(haber, "gorsel_konu")
    if konu and not commons_atla:
        try:
            # ⚠️ Reddedilen aday varsa SIRADAKİNİ dene, doğrudan alt
            # katmana düşme: Commons'ta aynı kişinin başka bağlamda
            # fotoğrafı olabiliyor (Hakan Fidan'da 2024 yerine 2026
            # karesi bulunmuştu).
            for ek in range(VISION_AZAMI_DENEME):
                sonuc = fetch_photo.konu_icin_fotograf(
                    konu, atlanacak=atlanacak + ek,
                    baglam=_alan(haber, "gorsel_baglam"))
                if not sonuc:
                    if ek == 0:
                        log.info("Commons'ta bulunamadı: %s", konu)
                    break
                foto, kayit = sonuc
                uygun, sebep = _vision_onayi(foto, haber, ayarlar)
                if uygun:
                    if con is not None:
                        gorsel_kalite.son_kapak_aday_hash_kaydet(con, _alan(haber, "id"), foto)
                    return (
                        make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                        "commons",
                        fetch_photo.atif_metni(kayit),
                    )
                log.info("Commons adayı #%d Vision denetiminden geçemedi (%s)",
                         atlanacak + ek, sebep)
        except Exception as e:
            log.warning("Commons katmanı patladı (%s): %s", konu, e)

    # --- 1.5) Gerçek Fotoğraf Modunda Web Editoryal Arama ---
    # --- 1.5 katmanı 0.8'e taşındı (8 Eyl 2026) ---
    # gorsel_modu=='gercek' web editoryal araması artık zincirin BAŞINDA
    # yapılıyor; bu konumdaki eski blok kaldırıldı.

    # --- 2) Pexels: temsili fotoğraf ---
    # ⚠️ GERÇEK FOTOĞRAF MODUNDA STOK ATLANIR: kullanıcı özellikle gerçek
    # basın karesi istediğinde Pexels stok fotoğrafı getirilmemeli.
    if gorsel_modu != "gercek":
        _SON_STOK_ID.clear()
        terim = _alan(haber, "gorsel_temsili")
        if terim:
            try:
                sonuc = fetch_stock.konu_icin_fotograf(
                    terim, atlanacak=atlanacak,
                    kullanilmis=_kullanilmis_stok_idler()
                )
                if sonuc:
                    foto, kayit = sonuc
                    _SON_STOK_ID.append(kayit.get("id"))
                    if con is not None:
                        gorsel_kalite.son_kapak_aday_hash_kaydet(con, _alan(haber, "id"), foto)
                    return (
                        make_image.fotograftan_arkaplan(foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                        "pexels",
                        fetch_stock.atif_metni(kayit),
                    )
                log.info("Pexels'te bulunamadı: %s", terim)
            except Exception as e:
                log.warning("Pexels katmanı patladı (%s): %s", terim, e)

    # --- 2.5) SON ÇARE: internette görsel arama ---
    #
    # ⚠️ VARSAYILAN OLARAK KAPALI (`gorsel.web_gorsel_ara`). Gerekçe ve
    # ölçümler config.yaml'de. Kısaca: bu katmanın döndürdüğü fotoğrafın
    # haberi anlattığına dair hiçbir güvencemiz yok ve metin tabanlı
    # alaka kapısı bu kusuru ÇÖZMÜYOR (ölçüldü: 6/6 yanlış aday geçti).
    #
    # ⚠️ ESKİDEN ZİNCİRİN BİRİNCİ SIRASINDAYDI — yani haberin kendi
    # og:image'inin bile önünde. 3 Eyl 2026'da sona alındı: og:image
    # konuya garantili bağlı, bu değil.
    #
    # Açılırsa iki şey ZORUNLU: atıf (kaynak alan adı) ve slaytta
    # "ARŞİV GÖRSELİ" ibaresi (bkz. ARSIV_KATMANLARI).
    if g.get("web_gorsel_ara") and not haber_gorseli_atla:
        try:
            web_sonuc = fetch_web_image.haber_icin_fotograf(
                haber, atlanacak=atlanacak)
            if web_sonuc:
                foto, web_kayit = web_sonuc
                atif = fetch_web_image.atif_metni(web_kayit)
                # Atıf üretilemiyorsa BASMIYORUZ. Kaynağı bilinmeyen bir
                # fotoğrafı yayınlamak, hiç fotoğraf koymamaktan kötü.
                uygun, sebep = _vision_onayi(foto, haber, ayarlar, kaynak="web_haber")
                if not uygun:
                    log.info("internet görseli Vision denetiminden geçemedi (%s)",
                             sebep)
                elif atif:
                    log.info("arka plan: internet aramasi (son çare) — %s", atif)
                    return (
                        make_image.fotograftan_arkaplan(
                            foto, genislik, yukseklik, odak_x_yuzde=odak_x, zemin_rengi=zemin, derin_kapak=derin_kapak),
                        "web_haber",
                        atif,
                    )
                log.warning("web görseli atıfsız geldi, basılmıyor")
        except Exception as e:                        # noqa: BLE001
            log.warning("internet görsel araması patladı: %s", e)

    # --- 2.6) Gemini AI: hiçbir gerçek fotoğraf bulunamadıysa üret ---
    try:
        gorsel_ai = make_image.arkaplan_uret_ai(_alan(haber, "kategori") or "turkiye", ayarlar)
        if gorsel_ai is not None:
            if gorsel_ai.size != (genislik, yukseklik):
                gorsel_ai = gorsel_ai.resize((genislik, yukseklik), Image.LANCZOS)
            log.info("arka plan: Gemini AI ile üretildi (#%s)", _alan(haber, "id"))
            return gorsel_ai, "ai", ""
    except Exception as e:
        log.warning("AI arka plan üretimi hatası: %s", e)

    # --- 3) Gradyan: her zaman çalışır ---
    return (
        make_image.arkaplan_uret_yedek(haber["kategori"], genislik, yukseklik, g),
        "gradyan",
        "",
    )


def _secimi_uygula(haber, atlanacak, haber_gorseli_atla):
    """
    Kullanıcının "başka fotoğraf" seçimini kayıttan okur.

    ⚠️ NEDEN GEREKTİ (3 Eyl 2026): seçim `gorsel_deneme` kolonunda
    saklanıyor ama slaytı yeniden üreten **20'den fazla çağrı yeri**
    vardı ve çoğu bu kolonu okumuyordu. Sonuç: kullanıcı "başka
    fotoğraf" diyor, sonra yayın anında (URL onarımı, video karesi
    üretimi vb.) slayt yeniden üretiliyor ve ORİJİNAL fotoğraf geri
    geliyor. Kullanıcı bildirdi: *"başka fotolarla yeniden üret dedim
    ve onu paylaştığımda oluşturduğu videoları eski görüntülerle
    oluşturdu"*.

    Tek tek çağrı yerlerini yamalamak yerine seçim BURADA, tek kapıda
    uygulanıyor — `aday.uygun_mu` ile aynı gerekçe: bu projedeki
    kusurların çoğu "kural doğru ama bir yerde uygulanmamış" hatası.

    `atlanacak=None` (varsayılan) = kayıttan oku.
    `atlanacak=<sayı>`            = çağıran açıkça belirtti, o kazanır.
    """
    if atlanacak is None:
        atlanacak = 0
        try:
            atlanacak = int(_alan(haber, "gorsel_deneme") or 0)
        except (TypeError, ValueError):
            atlanacak = 0
        if atlanacak:
            log.info("kayıtlı fotoğraf seçimi uygulanıyor (gorsel_deneme=%s)",
                     atlanacak)
    # Kullanıcı "başka fotoğraf" dediyse haberin kendi görseli de atlanır
    # (yoksa düğme aynı og:image'i geri getirir).
    return atlanacak, (haber_gorseli_atla or atlanacak > 0)


def slayt_uret(haber, ayarlar: dict,
               zorla_ai: bool = False,
               atlanacak: int | None = None,
               haber_gorseli_atla: bool = False,
               sira: int = 1,
               son_slayt: bool = False,
               con=None) -> tuple[Path, str, str]:
    """
    Tek bir haberin slaytını üretip diske yazar.
    """
    if not isinstance(haber, dict) and hasattr(haber, "keys"):
        haber = {k: haber[k] for k in haber.keys()}
    g = ayarlar["gorsel"]
    make_image.CIKTI_KLASORU.mkdir(parents=True, exist_ok=True)

    atlanacak, haber_gorseli_atla = _secimi_uygula(
        haber, atlanacak, haber_gorseli_atla)
    arkaplan, katman, atif = arkaplan_sec(
        haber, ayarlar, zorla_ai=zorla_ai, atlanacak=atlanacak,
        haber_gorseli_atla=haber_gorseli_atla, con=con)

    # Veri Kartı / Mini İnfografik Rozeti
    veri_karti = None
    v_etiket = _alan(haber, "veri_karti_etiket")
    v_yeni = _alan(haber, "veri_karti_yeni")
    if v_etiket and v_yeni:
        km = _alan(haber, "makale_metni") or _alan(haber, "ozet_orj")
        baslik = _alan(haber, "ig_baslik") or _alan(haber, "baslik_orj") or ""
        ozet = _alan(haber, "slayt_ozet") or ""
        if dogrula.veri_karti_dogrula(_alan(haber, "veri_karti_eski"), v_yeni, km):
            v_eski = _alan(haber, "veri_karti_eski") or ""
            v_yon = _alan(haber, "veri_karti_yon") or "artis"
            # ⚠️ ÖNCESİ YOKSA YÖN OLMAZ (5 Eyl 2026). "artis"/"azalis"
            # üçgen (▲/▼) bastırıyor ve bu bir DEĞİŞİM iddiasıdır; ama
            # `eski` boşken kıyaslanacak bir şey yok. Ölçüldü: *"ChatGPT
            # çöktü — Etkilenen Bileşen: → 19 (artış)"*. 19 bileşen
            # neye göre artmış? Hiçbir şeye. Model yönü varsayılan
            # olarak dolduruyor, kod düzeltiyor.
            if not v_eski and v_yon in ("artis", "azalis"):
                log.info("veri kartında öncesi yok, yön '%s' -> 'notr' (#%s)",
                         v_yon, _alan(haber, "id"))
                v_yon = "notr"
            gecici_kart = {
                "etiket": v_etiket,
                "yeni": v_yeni,
                "eski": v_eski,
                "yon": v_yon,
            }
            if not dogrula.veri_karti_baslikta_var_mi(gecici_kart, baslik, ozet):
                veri_karti = gecici_kart
            else:
                log.info("Veri kartı başlıkta/özette zaten var, atlandı #%s", _alan(haber, "id"))

    gorsel = make_image.yaziyi_bas(
        arkaplan,
        _slayt_metni(haber, "ig_baslik", ayarlar),
        make_image.kaynak_gosterim_adi(haber["kaynak"], ayarlar),
        ayarlar,
        ozet=_slayt_metni(haber, "slayt_ozet", ayarlar) or None,
        arsiv_ibaresi=katman in ARSIV_KATMANLARI,
        ulke_kodu=_alan(haber, "ulke_kodu") or None,
        ulke_adi=_alan(haber, "ulke_adi") or None,
        kategori=haber["kategori"] or "",
        son_slayt=son_slayt,
        veri_karti=veri_karti,
    )

    yol = make_image.CIKTI_KLASORU / f"slayt-{haber['id']}.jpg"
    exif_meta = make_image.sirali_exif(sira=sira)
    # Instagram PNG kabul etmiyor — JPEG şart (subsampling=0 ile kristal netlik)
    gorsel.save(yol, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True, exif=exif_meta)

    # 9:16 Dikey Story / Reels slaytı (Telegram albümlerinde ve Story'de kullanılır)
    story_yol = make_image.CIKTI_KLASORU / f"story-{haber['id']}.jpg"
    try:
        story_gorsel = make_image.story_haber(
            _slayt_metni(haber, "ig_baslik", ayarlar),
            _slayt_metni(haber, "slayt_ozet", ayarlar),
            make_image.kaynak_gosterim_adi(haber["kaynak"], ayarlar),
            ayarlar,
            arkaplan=(arkaplan.copy() if katman in FOTOGRAFLI_KATMANLAR else None),
            kategori=haber["kategori"] or "turkiye",
            ulke_kodu=_alan(haber, "ulke_kodu") or None,
            ulke_adi=_alan(haber, "ulke_adi") or None,
            son_slayt=son_slayt,
            haber=dict(haber),
        )
        story_gorsel.save(story_yol, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True, exif=exif_meta)
    except Exception as e:
        log.warning("Haber story slaytı üretilemedi #%s: %s", haber["id"], e)
        story_yol = None

    log.info("slayt üretildi [%s] #%s → %s (story: %s)", katman, haber["id"], yol.name, bool(story_yol))
    return yol, katman, atif


def tur_uret(haberler: list, ayarlar: dict, con=None) -> list[dict]:
    """
    Bir turun bütün slaytlarını üretir.

    Bir haberin slaytı patlarsa o haber atlanıyor, tur devam ediyor —
    9 haberlik bir carousel tek bir bozuk fotoğraf yüzünden iptal olmasın.
    `con` verilirse seçilen katman `gorsel_kaynagi` kolonuna yazılıyor;
    hangi katmanın ne sıklıkta tuttuğunu sonradan ölçebilmek için.
    """
    g = ayarlar["gorsel"]
    sonuclar = []
    toplam_slayt = min(len(haberler), g["slayt_sayisi"])

    for idx, haber in enumerate(haberler[: g["slayt_sayisi"]], start=1):
        try:
            is_son = (idx == toplam_slayt)
            yol, katman, atif = slayt_uret(
                haber, ayarlar, sira=idx, son_slayt=is_son, con=con)
        except Exception as e:
            log.error("slayt üretilemedi #%s: %s", haber["id"], e)
            continue

        story_yol = make_image.CIKTI_KLASORU / f"story-{haber['id']}.jpg"

        if con is not None:
            # Atıf da yazılıyor: caption yayın anında yeniden kuruluyor ve
            # hazırlık ile onay arasında saatler geçebiliyor. Bellekte
            # tutulsa Commons'ın CC BY atfı yayında kaybolurdu.
            # Stok fotoğraf id'si: aynı fotoğrafın bir daha
            # seçilmemesi için saklanıyor. Pexels dışı katmanlarda
            # boş kalıyor, COALESCE eski değeri korumasın diye
            # doğrudan yazılıyor.
            stok_id = _SON_STOK_ID.pop() if _SON_STOK_ID else None
            con.execute(
                "UPDATE haberler SET gorsel_kaynak_id = ?, "
                "gorsel_yolu = ?, gorsel_kaynagi = ?, "
                "gorsel_atif = ? WHERE id = ?",
                (stok_id, str(yol), katman, atif, haber["id"]),
            )
            con.commit()

        sonuclar.append(
            {
                "id": haber["id"],
                "yol": yol,
                "story_yol": story_yol if story_yol.exists() else yol,
                "katman": katman,
                "atif": atif,
            }
        )

    return sonuclar


_AYLAR = ("ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz",
          "ağustos", "eylül", "ekim", "kasım", "aralık")


def _yil_ya_da_tarih_mi(deger: str) -> bool:
    """
    Vurgu rakamı çıplak bir YIL ya da TARİH mi?

    ⚠️ Ölçü/miktar taşıyan değerler ("2023 kişi", "%45") vurgu olabilir;
    çıplak yıl ("2023") ve tarih ("5 Eylül") olamaz — büyük puntoda
    basılınca okuyucuya bir büyüklük duygusu vermiyorlar.
    """
    s = (deger or "").strip()
    if not s:
        return False
    if re.fullmatch(r"(19|20)\d{2}\.?", s):          # 2023, 1999.
        return True
    kucuk = s.casefold()
    if any(ay in kucuk for ay in _AYLAR):             # "5 Eylül"
        return True
    return False


def son_dakika_uret(haber, ayarlar: dict, con=None,
                    zorla_ai: bool = False,
                    atlanacak: int | None = None,
                    haber_gorseli_atla: bool = False,
                    gorsel_modu: str = "hepsi",
                    tek_sayfa_zorla: bool | None = None) -> list[dict]:
    """
    Son dakika postunun iki slaytını üretir.

    Slayt 1: normal haber slaytı (fotoğraf + başlık + özet) — dikkat çeker
    Slayt 2: detay slaytı (sade zemin + uzun açıklama) — bilgi verir

    Instagram carousel en az 2 görsel istediği için 2 zaten alt sınır.
    İşbölümü bilinçli: birincisi akışta durdurur, ikincisi haberi anlatır.
    """
    if not isinstance(haber, dict) and hasattr(haber, "keys"):
        haber = {k: haber[k] for k in haber.keys()}
    g = ayarlar["gorsel"]
    make_image.CIKTI_KLASORU.mkdir(parents=True, exist_ok=True)

    # --- Slayt 1: normal haber slaytı ---
    # Arka planı BURADA seçiyoruz çünkü story'de de aynı HAM fotoğraf
    # lazım. `slayt_uret` yalnızca yazılmış slaytı döndürüyor; story'yi
    # ondan üretmeye kalkmak yazının üstüne yazı basmak oluyor —
    # 17 Ağu 2026'da yayınlanan story'de tam olarak bu oldu.
    atlanacak, haber_gorseli_atla = _secimi_uygula(
        haber, atlanacak, haber_gorseli_atla)
    story_bg_ayarlar = {
        **ayarlar,
        "gorsel": {
            **g,
            "genislik": make_image.STORY_GENISLIK,
            "yukseklik": make_image.STORY_YUKSEKLIK,
        },
    }
    tek_sayfa_on = (
        bool((ayarlar.get("genel") or {}).get("haber_tek_sayfa", True))
        if tek_sayfa_zorla is None
        else bool(tek_sayfa_zorla)
    )
    derin_kapak = bool(tek_sayfa_on and filtre.kapak_maddeler_coz(_alan(haber, "kapak_maddeler")))
    ham_arkaplan, katman, atif = arkaplan_sec(
        haber, story_bg_ayarlar, zorla_ai=zorla_ai, atlanacak=atlanacak,
        haber_gorseli_atla=haber_gorseli_atla, con=con,
        gorsel_modu=gorsel_modu, derin_kapak=derin_kapak)

    veri_karti = None
    v_etiket = _alan(haber, "veri_karti_etiket")
    v_yeni = _alan(haber, "veri_karti_yeni")
    if v_etiket and v_yeni:
        km = _alan(haber, "makale_metni") or _alan(haber, "ozet_orj")
        baslik = _alan(haber, "ig_baslik") or _alan(haber, "baslik_orj") or ""
        ozet = _alan(haber, "slayt_ozet") or ""
        if dogrula.veri_karti_dogrula(_alan(haber, "veri_karti_eski"), v_yeni, km):
            v_eski = _alan(haber, "veri_karti_eski") or ""
            v_yon = _alan(haber, "veri_karti_yon") or "artis"
            # ⚠️ ÖNCESİ YOKSA YÖN OLMAZ (5 Eyl 2026). "artis"/"azalis"
            # üçgen (▲/▼) bastırıyor ve bu bir DEĞİŞİM iddiasıdır; ama
            # `eski` boşken kıyaslanacak bir şey yok. Ölçüldü: *"ChatGPT
            # çöktü — Etkilenen Bileşen: → 19 (artış)"*. 19 bileşen
            # neye göre artmış? Hiçbir şeye. Model yönü varsayılan
            # olarak dolduruyor, kod düzeltiyor.
            if not v_eski and v_yon in ("artis", "azalis"):
                log.info("veri kartında öncesi yok, yön '%s' -> 'notr' (#%s)",
                         v_yon, _alan(haber, "id"))
                v_yon = "notr"
            gecici_kart = {
                "etiket": v_etiket,
                "yeni": v_yeni,
                "eski": v_eski,
                "yon": v_yon,
            }
            if not dogrula.veri_karti_baslikta_var_mi(gecici_kart, baslik, ozet):
                veri_karti = gecici_kart
            else:
                log.info("Veri kartı başlıkta/özette zaten var, atlandı #%s", _alan(haber, "id"))

    # --- %100 SAF NATIVE 9:16 (1080x1920) ÜRETİM ---
    tek_sayfa = (
        bool((ayarlar.get("genel") or {}).get("haber_tek_sayfa", True))
        if tek_sayfa_zorla is None
        else bool(tek_sayfa_zorla)
    )
    etiket_esigi = ayarlar["genel"].get("son_dakika_etiket_esigi", 9)
    son_dakika_mi = (haber["onem_puani"] or 0) >= etiket_esigi

    # Slayt 1: 1080x1920 Native Kapak Slaytı (Spor Kadro için Armalı Maç Günü Kapağı)
    gorsel_kapak = None
    if _alan(haber, "detay_sablonu") == "spor_kadro":
        try:
            from src import sablonlar
            toplam_slayt_sayisi = 1 if tek_sayfa else (1 + (1 if bool(_alan(haber, "detay_sablonu")) else 0) + 1)
            gorsel_kapak = sablonlar.ozel_kapak_slayti_uret(
                dict(haber),
                ayarlar,
                kaynak=make_image.kaynak_gosterim_adi(haber["kaynak"], ayarlar),
                arkaplan=(ham_arkaplan.copy() if katman in FOTOGRAFLI_KATMANLAR else None),
                arsiv_ibaresi=(katman in ARSIV_KATMANLARI),
                sayfa=1,
                toplam_sayfa=toplam_slayt_sayisi,
            )
        except Exception as e:
            log.warning("Özel spor kapak şablonu üretilemedi #%s: %s", haber.get("id"), e)

    if gorsel_kapak is None:
        gorsel_kapak = make_image.story_haber(
            _slayt_metni(haber, "ig_baslik", ayarlar),
            _slayt_metni(haber, "slayt_ozet", ayarlar),
            make_image.kaynak_gosterim_adi(haber["kaynak"], ayarlar),
            ayarlar,
            arkaplan=(ham_arkaplan.copy() if katman in FOTOGRAFLI_KATMANLAR else None),
            kategori=haber["kategori"] or "turkiye",
            son_dakika=son_dakika_mi,
            ulke_kodu=_alan(haber, "ulke_kodu") or None,
            ulke_adi=_alan(haber, "ulke_adi") or None,
            veri_karti=veri_karti,
            arsiv_ibaresi=(katman in ARSIV_KATMANLARI),
            haber=dict(haber),
            kaydir_oku=(not tek_sayfa),
        )
    yol_kapak = make_image.CIKTI_KLASORU / f"story-{haber['id']}.jpg"
    gorsel_kapak.save(yol_kapak, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True)

    # Slayt 2 & 3 (Çok Sayfalı Detay Yapısı — config.yaml -> genel.haber_tek_sayfa: false ile geri açılabilir)
    story_detay_yollari = []
    if not tek_sayfa:
        # ig_caption ve detay metinleri (görsel OCR güvenliği için tüm detay alanları sansürlenir)
        detay = _metni_filtrele(
            (_alan(haber, "detay_metni")
             or _alan(haber, "ig_caption")
             or _alan(haber, "slayt_ozet")
             or _alan(haber, "ozet_orj")),
            ayarlar,
        )

        vurgu = None
        ham_vurgu = _alan(haber, "vurgu_sayi")
        if ham_vurgu:
            baslik_metni = haber["ig_baslik"] or haber["baslik_orj"] or ""
            if dogrula._sayilar(ham_vurgu) & dogrula._sayilar(baslik_metni):
                log.info("vurgu rakamı başlıkta zaten var, atlandı #%s", haber["id"])
            elif _yil_ya_da_tarih_mi(ham_vurgu):
                log.info("vurgu rakamı yıl/tarih (%s), atlandı #%s",
                         ham_vurgu, haber["id"])
            else:
                _zayif = dogrula.vurgu_zayif_mi(
                    ham_vurgu, _alan(haber, "vurgu_etiket"))
                if _zayif:
                    log.info("vurgu zayıf (%s): %r / %r, atlandı #%s",
                             _zayif, ham_vurgu, _alan(haber, "vurgu_etiket"),
                             haber["id"])
                else:
                    vurgu = (ham_vurgu, _metni_filtrele(_alan(haber, "vurgu_etiket"), ayarlar))

        alinti = None
        ham_alinti = _alan(haber, "alinti")
        if ham_alinti:
            kaynak = _alan(haber, "makale_metni") or _alan(haber, "ozet_orj")
            if dogrula.alintiyi_denetle(ham_alinti, kaynak):
                alinti = (_metni_filtrele(ham_alinti, ayarlar), _alan(haber, "alinti_sahibi"))
            else:
                log.warning("alıntı kaynakta doğrulanamadı, atlandı #%s", haber["id"])

        trend_karti = None
        try:
            from src import sparkline
            trend_karti = sparkline.haber_icin_trend_karti(haber)
        except Exception as e:
            log.warning("trend kartı üretilemedi: %s", e)

        sayfalar = make_image.detay_sayfalara_bol(
            detay, ayarlar,
            vurgu=vurgu,
            alinti=alinti,
            neden_onemli=_metni_filtrele(dogrula.ovguyu_ele(_alan(haber, "neden_onemli")), ayarlar),
            sirada_ne_var=_metni_filtrele(_alan(haber, "sirada_ne_var"), ayarlar),
            trend_karti=trend_karti,
            sana_etkisi=_metni_filtrele(dogrula.ovguyu_ele(_alan(haber, "sana_etkisi")), ayarlar),
            etkilesim_sorusu=_metni_filtrele(dogrula.ovguyu_ele(_alan(haber, "etkilesim_sorusu")), ayarlar),
        )

        kaynak_adi = make_image.kaynak_gosterim_adi(haber["kaynak"], ayarlar)
        detay_arkaplan = (ham_arkaplan.copy() if katman in FOTOGRAFLI_KATMANLAR else None)
        arsiv_mi = (katman in ARSIV_KATMANLARI)

        # A) Habere Özel İnfografik Şablon (spor_kadro, hava_durumu, karsilastirma, rehber_adim, sirali_liste)
        ozel_slayt = None
        metin_sayfalari = sayfalar[:1] if _alan(haber, "detay_sablonu") == "spor_kadro" else sayfalar[:2]
        toplam_genel_sayfa = 1 + 1 + len(metin_sayfalari)

        try:
            from src import sablonlar
            if _alan(haber, "detay_sablonu") and _alan(haber, "detay_sablonu") != "standart":
                ozel_slayt = sablonlar.ozel_detay_slayti_uret(
                    dict(haber),
                    ayarlar,
                    kaynak=kaynak_adi,
                    arkaplan=detay_arkaplan.copy() if detay_arkaplan is not None else None,
                    sayfa=2,
                    toplam_sayfa=toplam_genel_sayfa,
                    arsiv_ibaresi=arsiv_mi,
                )
        except Exception as e:
            log.warning("Özel detay şablonu üretilemedi #%s: %s", haber["id"], e)

        if ozel_slayt is not None:
            sablon_yol = make_image.CIKTI_KLASORU / f"story-{haber['id']}-detay-sablon.jpg"
            ozel_slayt.save(sablon_yol, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True)
            story_detay_yollari.append(sablon_yol)
            # Özel infografik slaytı 2. slayt olduğunda metin slaytları 3. slayttan başlar
            for i, satirlar in enumerate(metin_sayfalari, start=3):
                story_d = make_image.story_detay(
                    _slayt_metni(haber, "ig_baslik", ayarlar),
                    detay,
                    kaynak_adi,
                    ayarlar,
                    arkaplan=(detay_arkaplan.copy() if detay_arkaplan is not None else None),
                    kategori=haber["kategori"] or "turkiye",
                    son_dakika=False,
                    ulke_kodu=_alan(haber, "ulke_kodu") or None,
                    ulke_adi=_alan(haber, "ulke_adi") or None,
                    satirlar=satirlar,
                    sayfa=i,
                    toplam_sayfa=toplam_genel_sayfa,
                    arsiv_ibaresi=arsiv_mi,
                )
                s_detay_yol = make_image.CIKTI_KLASORU / f"story-{haber['id']}-detay-{i}.jpg"
                story_d.save(s_detay_yol, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True)
                story_detay_yollari.append(s_detay_yol)
        else:
            for i, satirlar in enumerate(sayfalar, start=1):
                story_d = make_image.story_detay(
                    _slayt_metni(haber, "ig_baslik", ayarlar),
                    detay,
                    kaynak_adi,
                    ayarlar,
                    arkaplan=(detay_arkaplan.copy() if detay_arkaplan is not None else None),
                    kategori=haber["kategori"] or "turkiye",
                    son_dakika=son_dakika_mi and i == 1,
                    ulke_kodu=_alan(haber, "ulke_kodu") or None,
                    ulke_adi=_alan(haber, "ulke_adi") or None,
                    satirlar=satirlar,
                    sayfa=i,
                    toplam_sayfa=len(sayfalar),
                    arsiv_ibaresi=arsiv_mi,
                )
                ek = "" if len(sayfalar) == 1 else f"-{i}"
                s_detay_yol = make_image.CIKTI_KLASORU / f"story-{haber['id']}-detay{ek}.jpg"
                story_d.save(s_detay_yol, "JPEG", quality=_kalite(g, katman), subsampling=0, optimize=True)
                story_detay_yollari.append(s_detay_yol)

    log.info("son dakika %%100 native 9:16 slaytları üretildi #%s [%s + %d detay]",
             haber["id"], katman, len(story_detay_yollari))

    if con is not None:
        con.execute(
            "UPDATE haberler SET gorsel_yolu = ?, gorsel_kaynagi = ?, "
            "gorsel_atif = ? WHERE id = ?",
            (str(yol_kapak), katman, atif, haber["id"]),
        )
        con.commit()

    sonuc = [{"id": haber["id"], "yol": yol_kapak, "katman": katman, "atif": atif}]
    sonuc += [{"id": haber["id"], "yol": y, "katman": "detay", "atif": ""}
              for y in story_detay_yollari]
    return sonuc


def atif_bloku(sonuclar: list[dict]) -> str:
    """
    Caption'ın sonuna eklenecek fotoğraf atıflarını hazırlar.

    Aynı atıf birden fazla slaytta çıkabiliyor; tekrarı ayıklıyoruz.
    Hiç fotoğraf kullanılmadıysa (hepsi gradyan) boş dönüyor ki
    caption'da sebepsiz bir başlık durmasın.
    """
    goruldu, satirlar = set(), []
    for s in sonuclar:
        atif = (s.get("atif") or "").strip()
        if atif and atif not in goruldu:
            goruldu.add(atif)
            satirlar.append(atif)

    if not satirlar:
        return ""
    return "\n\nGörseller:\n" + "\n".join(satirlar)
