"""
threads.py — Aynı içeriği Threads'e de paylaşır.

⚠️ AYRI JETON GEREKİYOR — Instagram/Facebook jetonu BURADA ÇALIŞMAZ.
    Threads'in kendi API'si var (graph.threads.net) ve kendi
    yetkilendirmesi. Meta altyapısında olmasına rağmen jeton paylaşımı
    yok; `THREADS_ACCESS_TOKEN` ve `THREADS_USER_ID` ayrı duruyor.

AKIŞ — Instagram'a çok benziyor:
    Tek görsel:
        POST /{user-id}/threads   media_type=IMAGE, image_url, text
        POST /{user-id}/threads_publish   creation_id
    Çoklu görsel (carousel):
        her görsel için  media_type=IMAGE + is_carousel_item=true
        sonra            media_type=CAROUSEL + children=[...]
        sonra            threads_publish

KISITLAR (Meta'nın, bizim değil):
    * Carousel'de 2-20 görsel (Instagram'da 10'du, burada daha bol)
    * Günde 250 post — bizim 3 postumuz sınırın çok altında
    * Görsel herkese açık URL'de olmalı (imgbb zaten öyle)
    * Container işlenene kadar beklemek gerekiyor

İKİNCİL KANAL:
    Threads paylaşımı patlarsa Instagram postu YAYINDA KALIYOR.
    Hata yutuluyor, Telegram sonucuna not düşülüyor.
"""

from __future__ import annotations

import logging
import os
import time

import requests
from dotenv import load_dotenv

from . import filtre

log = logging.getLogger(__name__)
load_dotenv()

TABAN = "https://graph.threads.net/v1.0"
GECICI_HATALAR = {429, 500, 502, 503, 504}
ZAMAN_ASIMI = 60

# ⚠️ HTTP KODUNA BAKMAK YETMİYOR — Instagram'daki tuzağın aynısı.
#
# 2207052 "An unknown error occurred" HTTP 400 ile geliyor ve kalıcı bir
# hata gibi duruyor. 17 Ağu 2026'da kurulum sırasında ölçüldü: aynı
# görsel için 4 deneme üst üste bu hatayı verdi, sonra kendiliğinden
# geçti ve İKİ farklı barındırıcıdan görsel sorunsuz yüklendi.
# Görselde kusur yoktu (JPEG, 1080x1350, 170 KB) — Threads'in medya
# işleme tarafı hazır değildi.
GECICI_ALT_KODLAR = {2207003, 2207032, 2207052}

# Medya hatasında daha uzun bekleniyor: sorun bizim isteğimizde değil,
# görselin karşı tarafça indirilmesinde.
MEDYA_BEKLEME_SANIYE = 15

# ⚠️ "Media Not Found" (4279009) DİĞER PUBLISH HATALARINDAN FARKLI.
#
# Publish hataları normalde tekrarlanmıyor: HTTP 500 alan bir publish
# aslında YAYINLANMIŞ olabiliyor ve tekrar denemek mükerrer gönderi
# üretiyor (18 Ağu 2026'da hesapta aynı turun üç kopyası oluştu).
#
# Ama bu alt kod belirsiz değil: medya bulunamadıysa ortada gönderi
# YOKTUR. 21 Ağu 2026'da zincirin 2. halkası tam bu hatayla kesildi —
# container FINISHED dendikten saniyeler sonra publish onu bulamadı.
# Taze container'la baştan denemek burada mükerrer riski taşımıyor.
MEDYA_YOK_ALT_KODU = 4279009

# Container FINISHED göründükten sonra publish'ten önce kısa bekleme.
# FINISHED durumu ile medyanın publish'e hazır olması arasında küçük
# bir yarış var; 2. halka bu aralıkta düştü.
PUBLISH_ONCESI_SANIYE = 2

# ⚠️ GÖRSEL İSTEKLERİ ARASINDA BEKLEMEK ZORUNLU.
#
# Threads art arda gelen medya isteklerini reddediyor. ÖLÇÜLDÜ
# (18 Ağu 2026, aynı hesap, aynı görseller):
#     aralıksız       ->  1/6 başarılı (2207003 / 2207052)
#     5 sn aralıklı   ->  6/6 başarılı  (yalnızca container üretilirken)
#     zincirde 5 sn   ->  1. halkadan sonrası TAMAMEN düştü
#     12 sn aralıklı  ->  6/6 başarılı  (düz gönderi de, yanıt da)
#
# Zincir daha ağır: her halka hem container hem publish çağırıyor,
# publish de karşı tarafta medya işleme başlatıyor. Carousel'e yeten
# 5 saniye burada yetmedi.
#
# ⚠️ Bekleme süresini uzatmak TEK BAŞINA yetmiyor — 10/20/30 sn denendi,
# sonuçlar sırasıyla hata/başarı/hata çıktı. Threads'in medya tarafı
# kararsız; asıl güvence retry (GECICI_ALT_KODLAR). Aralık, retry'a
# düşme sıklığını azaltıyor.
CONTAINER_ARASI_SANIYE = 15

# Medya tarafı kararsız olduğu için 3 deneme yetmiyordu; 10 halkalı bir
# zincir 1. halkadan sonra tamamen düştü. 5 deneme × 15 sn = en kötü
# ihtimalle halka başına ~75 saniye, ama zincirin kesilmemesi daha değerli.
AZAMI_DENEME = 5


def kullanilabilir_mi() -> bool:
    """
    Threads anahtarları tanımlı mı?

    Tanımlı değilse paylaşım sessizce atlanıyor — anahtar yok diye tur
    düşmemeli. Böylece jeton alınmadan önce de kod güvenle çalışıyor.
    """
    return bool(os.getenv("THREADS_ACCESS_TOKEN", "").strip()
                and os.getenv("THREADS_USER_ID", "").strip())


def _jeton() -> str:
    j = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    if not j:
        raise RuntimeError("THREADS_ACCESS_TOKEN bulunamadı (.env)")
    return j


def _kullanici() -> str:
    k = os.getenv("THREADS_USER_ID", "").strip()
    if not k:
        raise RuntimeError("THREADS_USER_ID bulunamadı (.env)")
    return k


def _alt_kod(cevap) -> int | None:
    """Threads hata cevabından `error_subcode`'u çıkarır."""
    try:
        return cevap.json().get("error", {}).get("error_subcode")
    except Exception:
        return None


def _istek(yontem: str, yol: str, tekrar: bool = True, **parametreler) -> dict:
    """
    Threads API çağrısı.

    ⚠️ `tekrar=False` PUBLISH İÇİN ŞART. Publish idempotent DEĞİL:
    container yayınlanınca tükeniyor. Cevap gecikir de tekrar denersek
    ikinci çağrı "Medya Bulunamadı" (4279009) alıyor — 18 Ağu 2026'da
    tam olarak bu oldu ve zincir koptu. Container oluşturmak ise
    zararsız, orada tekrar açık kalıyor.
    """
    url = f"{TABAN}{yol}"
    parametreler["access_token"] = _jeton()

    son_hata = None
    for deneme in range(1, (AZAMI_DENEME if tekrar else 1) + 1):
        try:
            if yontem.upper() == "GET":
                cevap = requests.get(url, params=parametreler,
                                     timeout=ZAMAN_ASIMI)
            else:
                cevap = requests.post(url, data=parametreler,
                                      timeout=ZAMAN_ASIMI)
        except requests.RequestException as e:
            son_hata = f"{type(e).__name__}: {e}"
            time.sleep(2 * deneme)
            continue

        if cevap.status_code == 200:
            return cevap.json()

        son_hata = f"HTTP {cevap.status_code}: {cevap.text[:300]}"
        if cevap.status_code in GECICI_HATALAR:
            time.sleep(2 * deneme)
            continue

        if _alt_kod(cevap) in GECICI_ALT_KODLAR:
            # SABİT bekleme, artan değil. Bu bir hız sınırı değil,
            # karşı tarafın kararsızlığı: 10/20/30 sn denendi ve sonuç
            # sırasıyla hata/başarı/hata çıktı. Beklemeyi uzatmak değil,
            # daha çok denemek işe yarıyor.
            log.warning("Threads medya hatası, %s sn sonra tekrar (%s/%s)",
                        MEDYA_BEKLEME_SANIYE, deneme, AZAMI_DENEME)
            time.sleep(MEDYA_BEKLEME_SANIYE)
            continue
        break

    raise RuntimeError(f"Threads API hatası ({yol}): {son_hata}")


def hesap_bilgisi() -> dict:
    """Jetonun hangi Threads hesabına ait olduğunu döner."""
    return _istek("GET", f"/{_kullanici()}",
                  fields="id,username,threads_profile_picture_url")


def _container_bekle(container_id: str, azami: int = 12) -> None:
    """
    Container'ın işlenmesini bekler.

    Threads görseli indirip işliyor; hazır olmadan publish çağırmak
    hata veriyor. Instagram'daki aynı mantık.
    """
    for _ in range(azami):
        d = _istek("GET", f"/{container_id}", fields="status,error_message")
        durum = d.get("status")
        if durum == "FINISHED":
            return
        if durum == "ERROR":
            raise RuntimeError(f"container işlenemedi: {d.get('error_message')}")
        time.sleep(5)
    raise RuntimeError(f"container zamanında hazır olmadı: {container_id}")


def yayinla(gorsel_urlleri: list[str], metin: str) -> str:
    """
    Görselleri Threads'e paylaşır, post id'sini döner.

    Tek görselde carousel'e gerek yok; çoklu görselde Instagram'daki
    üç aşamalı akış uygulanıyor.
    """
    if not gorsel_urlleri:
        raise ValueError("paylaşılacak görsel yok")

    kullanici = _kullanici()

    # --- Tek görsel ---
    if len(gorsel_urlleri) == 1:
        temiz_metin = filtre.markdown_temizle(metin)[:500]
        d = _istek("POST", f"/{kullanici}/threads",
                   media_type="IMAGE", image_url=gorsel_urlleri[0],
                   text=temiz_metin)
        _container_bekle(d["id"])
        d = _istek("POST", f"/{kullanici}/threads_publish",
                   creation_id=d["id"])
        log.info("Threads tek görsel yayınlandı: %s", d.get("id"))
        return d["id"]

    # --- Carousel ---
    cocuklar = []
    for i, url in enumerate(gorsel_urlleri, 1):
        # Aralık ZORUNLU — açıklaması CONTAINER_ARASI_SANIYE'de.
        if i > 1:
            time.sleep(CONTAINER_ARASI_SANIYE)
        d = _istek("POST", f"/{kullanici}/threads",
                   media_type="IMAGE", image_url=url,
                   is_carousel_item="true")
        cocuklar.append(d["id"])
        log.info("Threads container %d/%d", i, len(gorsel_urlleri))

    for cocuk in cocuklar:
        _container_bekle(cocuk)

    d = _istek("POST", f"/{kullanici}/threads",
               media_type="CAROUSEL", children=",".join(cocuklar),
               text=metin[:500])
    _container_bekle(d["id"])

    d = _istek("POST", f"/{kullanici}/threads_publish", creation_id=d["id"])
    log.info("Threads carousel yayınlandı: %s", d.get("id"))
    return d["id"]


def _medya_yok_mu(hata) -> bool:
    """Publish hatası "container bulunamadı" mı? (bkz. MEDYA_YOK_ALT_KODU)"""
    metin = str(hata).lower()
    return (str(MEDYA_YOK_ALT_KODU) in metin
            or "cannot be found" in metin
            or "media not found" in metin)


def _halka_yayinla(kullanici: str, parametreler: dict) -> str:
    """
    Tek bir gönderiyi container'dan publish'e kadar götürür, id'sini döner.

    ⚠️ TEKRAR HALKANIN TAMAMINI KAPSIYOR, tek tek isteklerini değil.
    Sebep: publish tüketilmiş bir container'a ikinci kez çağrılamıyor
    ("Medya Bulunamadı", 4279009). Bir deneme patlarsa o container'ı
    kurtarmaya çalışmak yerine BAŞTAN, taze container'la deniyoruz.

    18 Ağu 2026'da eski tasarım şöyle kırılmıştı: container üretiliyor,
    hazır olduğu doğrulanıyor, publish geçici bir medya hatası alıyor,
    istek katmanı publish'i tekrar deniyor ve container çoktan
    tüketilmiş oluyordu.
    """
    son_hata = None
    for deneme in range(1, 4):
        try:
            d = _istek("POST", f"/{kullanici}/threads", **parametreler)
            _container_bekle(d["id"])
        except Exception as e:
            # Container üretmek zararsız: başarısızsa ortada gönderi yok,
            # tekrar denemek mükerrer üretmiyor.
            son_hata = e
            log.warning("container denemesi %s/3 başarısız: %s",
                        deneme, str(e)[:150])
            if deneme < 3:
                time.sleep(MEDYA_BEKLEME_SANIYE)
            continue

        # ⚠️ PUBLISH TEKRARLANMAZ — hata fırlarsa yukarı gider.
        #
        # Publish'in başarısız GÖRÜNMESİ, yayınlanmadığı anlamına
        # gelmiyor. 18 Ağu 2026'da publish HTTP 500 döndü, gönderi
        # aslında YAYINLANDI, tekrar denemesi İKİNCİ bir gönderi
        # üretti ve hesapta aynı turun üç kopyası oluştu.
        #
        # Mükerrer gönderi, yarım zincirden çok daha kötü: yarım zincir
        # bildiriliyor ve tamamlanabiliyor, mükerrer post ise elle
        # silinmek zorunda ve takipçi ikisini de görüyor.
        time.sleep(PUBLISH_ONCESI_SANIYE)
        try:
            p = _istek("POST", f"/{kullanici}/threads_publish",
                       tekrar=False, creation_id=d["id"])
            return p["id"]
        except Exception as e:
            # ⚠️ TEK İSTİSNA: "Media Not Found". Medya yoksa gönderi de
            # yok, yani baştan denemek mükerrer üretmez. Diğer publish
            # hataları YUKARI FIRLIYOR (bkz. yukarıdaki açıklama).
            if _medya_yok_mu(e) and deneme < 3:
                son_hata = e
                log.warning("publish container'ı bulamadı (%s/3), taze "
                            "container'la tekrar: %s", deneme, str(e)[:120])
                time.sleep(MEDYA_BEKLEME_SANIYE)
                continue
            raise

    raise RuntimeError(f"halka yayınlanamadı: {son_hata}")


def zincir_yayinla(halkalar: list[dict]) -> str:
    """
    Haberleri ZİNCİR olarak paylaşır. Ana gönderinin id'sini döner.

    `halkalar`: [{"metin": str, "gorsel_url": str | None}, ...]
    İlk halka ana gönderi, kalanlar sırayla ONA DEĞİL, BİR ÖNCEKİNE
    yanıt olarak bağlanıyor.

    NEDEN ZİNCİR, NEDEN CAROUSEL DEĞİL:
        Threads metin platformu ve adı da bundan geliyor — uzun anlatım
        tek gönderiye sıkıştırılmaz, kendi gönderine yanıt yazarak
        zincir kurulur. 10 slaytlık carousel Instagram dili; Threads'te
        yabancı duruyor ve 500 karakterlik sınır yüzünden metin de
        kırpılıyordu.

    NEDEN HER HALKA BİR ÖNCEKİNE:
        Hepsini ana gönderiye bağlarsak Threads onları sıradan yanıtlar
        gibi diziyor ve SIRA GARANTİ DEĞİL — 7. haber 3.'den önce
        görünebilir. Ardışık bağlamak okuma sırasını koruyor.

    DÖNÜŞ: `(ana_gonderi_id, yayinlanan_halka_sayisi)`

    ⚠️ SAYIYI MUTLAKA KONTROL ET. İlk sürüm kesintide yalnızca `ana_id`
    dönüyordu ve çağıran taraf bunu başarı sanıp "zincir yayınlandı"
    yazıyordu. 18 Ağu 2026'da tam olarak bu oldu: 10 halkalı zincirin
    yalnızca ANA gönderisi yayınlandı, kalan 9'u medya hatasına takıldı,
    ekranda "✓ yayınlandı" göründü. Yarım işi başarı diye raporlamak,
    hatayı hiç görmemekten kötü.

    HATA POLİTİKASI:
        Ana gönderi patlarsa istisna fırlıyor (zincir hiç kurulmuyor).
        Ara halka patlarsa zincir O NOKTADA KESİLİYOR, o ana kadarki
        gönderiler yayında kalıyor ve sayı gerçeği söylüyor.
    """
    if not halkalar:
        raise ValueError("paylaşılacak halka yok")

    kullanici = _kullanici()
    onceki_id = None
    ana_id = None

    for sira, halka in enumerate(halkalar, 1):
        # Aralık ZORUNLU — açıklaması CONTAINER_ARASI_SANIYE'de.
        if sira > 1:
            time.sleep(CONTAINER_ARASI_SANIYE)

        temiz_halka_metni = filtre.markdown_temizle(halka["metin"])[:500]
        parametreler = {"text": temiz_halka_metni}
        if halka.get("gorsel_url"):
            parametreler["media_type"] = "IMAGE"
            parametreler["image_url"] = halka["gorsel_url"]
        else:
            parametreler["media_type"] = "TEXT"
        if onceki_id:
            parametreler["reply_to_id"] = onceki_id

        try:
            yeni_id = _halka_yayinla(kullanici, parametreler)
        except Exception as e:
            if ana_id is None:
                raise
            log.warning("Threads zinciri %d. halkada kesildi: %s", sira, e)
            return ana_id, sira - 1

        onceki_id = yeni_id
        if ana_id is None:
            ana_id = onceki_id
        log.info("Threads zincir %d/%d yayınlandı", sira, len(halkalar))

    return ana_id, len(halkalar)


def zincir_halkalari(ana_id: str) -> list[dict]:
    """
    Zincirdeki yanıtları YAYIN SIRASINA göre döner (ana gönderi hariç).

    ⚠️ SIRALAMA GARANTİ DEĞİL. `/conversation` yanıtları kendi düzeninde
    veriyor; zinciri tamamlarken son halkaya bağlanmak gerektiği için
    `timestamp`e göre sıralıyoruz. Yanlış halkaya bağlamak zincirin
    ortasından dallanmasına yol açar.
    """
    d = _istek("GET", f"/{ana_id}/conversation", tekrar=False,
               fields="id,timestamp")
    yanitlar = d.get("data", [])
    return sorted(yanitlar, key=lambda x: x.get("timestamp", ""))


def zinciri_tamamla(ana_id: str, halkalar: list[dict]) -> tuple[int, int]:
    """
    Yarım kalmış bir zincire eksik halkaları ekler.

    `(yayinlanan, hedef)` döner. Zaten tamsa hiçbir şey yapmıyor.

    NEDEN GEREKİYOR: Threads'in medya tarafı kararsız ve zincir ortada
    kesilebiliyor. Kesilen zinciri elden tamamlamanın yolu yoktu;
    18 Ağu 2026'da 10 halkalı bir zincirin 1 halkası yayınlandı ve
    kalanı terminalden yeniden denemek gerekti.
    """
    mevcut = zincir_halkalari(ana_id)
    yayinlanmis = len(mevcut) + 1          # ana gönderi de sayılıyor
    if yayinlanmis >= len(halkalar):
        return yayinlanmis, len(halkalar)

    kullanici = _kullanici()
    onceki_id = mevcut[-1]["id"] if mevcut else ana_id

    for sira in range(yayinlanmis, len(halkalar)):
        halka = halkalar[sira]
        time.sleep(CONTAINER_ARASI_SANIYE)

        temiz_halka_metni = filtre.markdown_temizle(halka["metin"])[:500]
        parametreler = {"text": temiz_halka_metni, "reply_to_id": onceki_id}
        if halka.get("gorsel_url"):
            parametreler["media_type"] = "IMAGE"
            parametreler["image_url"] = halka["gorsel_url"]
        else:
            parametreler["media_type"] = "TEXT"

        try:
            onceki_id = _halka_yayinla(kullanici, parametreler)
        except Exception as e:
            log.warning("tamamlama %d. halkada kesildi: %s", sira + 1, e)
            return sira, len(halkalar)
        log.info("Threads zinciri tamamlandı %d/%d", sira + 1, len(halkalar))

    return len(halkalar), len(halkalar)


def zinciri_sil(ana_id: str) -> tuple[int, int]:
    """
    Bir zinciri tamamen siler. `(silinen, toplam)` döner.

    Önce yanıtlar, EN SONDA ana gönderi siliniyor. Sıra önemli: ana
    gönderi önce silinirse yanıtlar öksüz kalıyor ve `/conversation`
    ile bulunamıyorlar.

    Threads silmeyi destekliyor (günde 100 silme kotası). Instagram'da
    bunun karşılığı YOK — orada yayınlanmış post API'den silinemiyor.
    """
    try:
        d = _istek("GET", f"/{ana_id}/conversation", tekrar=False, fields="id")
        yanitlar = [x["id"] for x in d.get("data", [])]
    except Exception as e:
        log.warning("zincir okunamadı, yalnızca ana gönderi silinecek: %s", e)
        yanitlar = []

    hedefler = yanitlar + [ana_id]
    silinen = 0
    for hedef in hedefler:
        try:
            requests.delete(f"{TABAN}/{hedef}",
                            params={"access_token": _jeton()},
                            timeout=ZAMAN_ASIMI)
            silinen += 1
        except Exception as e:
            log.warning("silinemedi (%s): %s", hedef, e)
    return silinen, len(hedefler)


def jetonu_yenile() -> tuple[str, int]:
    """
    Jetonu 60 gün daha uzatır. `(yeni_jeton, kalan_gun)` döner.

    ⚠️ THREADS'TE SÜRESİZ JETON YOK. Instagram'da `/me/accounts` ile
    alınan sayfa jetonu süresiz (`expires_at = 0`) ve o yüzden orada
    yenileme yalnızca "öldü mü?" kontrolü. Threads'te öyle bir seçenek
    yok: jeton kullanıcıya ait ve 60 günde ölüyor. Yenilenmezse Threads
    paylaşımı sessizce durur — `kullanilabilir_mi()` True dönmeye devam
    eder, hata ancak yayın anında çıkar.

    ⚠️ JETON EN AZ 24 SAATLİK OLMALI. Yeni üretilmiş bir jetonu
    yenilemeye çalışmak hata veriyor. Haftalık cron'da bu hiç sorun
    değil, ama jeton alındığı gün elle çalıştırırsan patlar.

    Yenileme uç noktası sürüm ekisiz: `graph.threads.net/refresh_access_token`.
    """
    cevap = requests.get(
        "https://graph.threads.net/refresh_access_token",
        params={"grant_type": "th_refresh_token", "access_token": _jeton()},
        timeout=ZAMAN_ASIMI,
    )
    if cevap.status_code != 200:
        raise RuntimeError(
            f"Threads jetonu yenilenemedi (HTTP {cevap.status_code}): "
            f"{cevap.text[:300]}"
        )
    d = cevap.json()
    yeni = d.get("access_token", "")
    if not yeni:
        raise RuntimeError(f"cevapta access_token yok: {str(d)[:200]}")
    return yeni, int(d.get("expires_in", 0)) // 86400


def token_suresi_doldu_mu(hata: BaseException | str) -> bool:
    """Threads OAuth jetonunun süresinin dolup dolmadığını veya geçersiz kaldığını döner."""
    mesaj = str(hata or "").lower()
    return (
        "session has expired" in mesaj
        or "error validating access token" in mesaj
        or "invalid oauth access token" in mesaj
    )


def post_baglantisi(post_id: str) -> str:
    """Threads post bağlantısı — Telegram sonucunda göstermek için."""
    try:
        d = _istek("GET", f"/{post_id}", fields="permalink")
        return d.get("permalink", "")
    except Exception:
        return ""
