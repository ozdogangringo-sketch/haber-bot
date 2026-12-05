"""
gorsel_denetim.py — Yayına çıkacak fotoğrafın İÇİNE bakar.

⚠️ NEDEN GEREKTİ (3 Eyl 2026)

Bu projede görselin haberi anlatıp anlatmadığını denetleyen hiçbir katman
yoktu. Var olan bütün denetimler METNE bakıyordu (`dogrula.py`: sayı, isim,
alıntı, suçlama dili). Görsel tarafında ölçülen ne varsa TEKNİKTİ: piksel
sayısı, netlik, dosya boyutu.

Sonuç ölçüldü:
  * İnternet araması "ABD İran'a saldırdı" haberine Fox News'ten Trump
    portresi getirdi — 1200x675, keskin, temiz. Teknik testin sorduğu
    her soruya "evet" dedi. Kimse "bu fotoğraf bu haberi mi anlatıyor"
    diye sormadı.
  * Metin tabanlı alaka kapısı DENENDİ VE ELENDİ: 6 haberin 6'sı da
    geçti. Sebep döngüsel — `gorsel_konu` "Donald Trump" olduğu için
    arama Trump'ı arıyor, her sonuçta "Trump" geçiyor, kapı kendi
    kendini onaylıyor.

⚠️ İKİNCİ SORUN — GÜNCELLİK. Kullanıcı bildirdi: Vlahovic bu sezon
Beşiktaş'ta ama Commons'taki tek fotoğrafı Juventus formalı. Yani DOĞRU
kişinin YANLIŞ fotoğrafı. `gorsel_baglam` alanı bu bağlamı makaleden
çıkarıyor ("Beşiktaş forması") ama Commons'ta alternatif olmadığı için
sıralama tek başına çözmüyor — ölçüldü, etkisiz kaldı.

İkisini de ancak GÖRSELİN İÇİNE bakan bir denetim çözebilir.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import time

import requests
from PIL import Image

log = logging.getLogger(__name__)

UC_NOKTA = ("https://generativelanguage.googleapis.com/v1beta/"
            "models/{model}:generateContent")

# ⚠️ GÖRSEL KÜÇÜLTÜLEREK GÖNDERİLİYOR. "Bu fotoğrafta ne var" sorusu
# için 512px fazlasıyla yeterli; tam boyut göndermek hem token hem süre
# yakıyor. Kardeş havuzu artık 5877x3306 gibi fotoğraflar getirebiliyor.
AZAMI_KENAR = 512

CEVAP_SEMASI = {
    "type": "object",
    "properties": {
        # Modeli ÖNCE tarif ettirmek, sonra karar verdirmek daha isabetli
        # sonuç veriyor: kararı gerekçesiyle bağlamak zorunda kalıyor.
        "fotografta_ne_var": {"type": "string"},
        "konuyu_gosteriyor_mu": {"type": "boolean"},
        "baglam_uyuyor_mu": {"type": "boolean"},
        "sebep": {"type": "string"},
        "odak_x_yuzde": {
            "type": "integer",
            "description": "Fotoğraftaki ana öznenin/kişinin/odak noktasının yatay konumu (0=en sol, 50=tam orta, 100=en sağ).",
        },
    },
    "required": ["fotografta_ne_var", "konuyu_gosteriyor_mu",
                 "baglam_uyuyor_mu", "sebep"],
}

ISTEM = """Sen bir haber ajansının FOTO EDİTÖRÜSÜN. Bu fotoğrafın bu haberde \
kullanılıp kullanılamayacağına karar vereceksin.

HABER BAŞLIĞI: {baslik}
FOTOĞRAFTA GÖRÜNMESİ BEKLENEN: {konu}
GEREKLİ GÜNCEL BAĞLAM: {baglam}

Sırayla cevapla:

1) fotografta_ne_var: Fotoğrafta gerçekten NE gördüğünü tarif et. Kişi
   varsa kim olabileceğini, ne giydiğini (forma, üniforma, takım elbise),
   mekânı ve varsa yazı/logo/amblemleri yaz. Tahmin etme, GÖRDÜĞÜNÜ yaz.

2) konuyu_gosteriyor_mu: Fotoğraf "görünmesi beklenen" şeyi gösteriyor mu?
   ⚠️ Temsili fotoğraf da GEÇERLİDİR: haber orman yangınıysa herhangi bir
   orman yangını fotoğrafı "true"dur. Aranan şey olayın BELGESİ değil,
   konuyla İLGİ. Yalnızca fotoğraf tamamen başka bir şeyi gösteriyorsa
   "false" ver.

3) baglam_uyuyor_mu: "Gerekli güncel bağlam" boşsa her zaman true ver.
   Doluysa fotoğraf o bağlama uyuyor mu?
   ⚠️ Örnek: bağlam "Beşiktaş forması" ise ve fotoğraftaki oyuncu
   Juventus forması giyiyorsa false. Bağlam "milli takım forması" ise ve
   sporcu kulüp forması giyiyorsa false. Bağlamla ÇELİŞEN bir şey
   görmüyorsan true ver — emin olamamak çelişki değildir.
   ⚠️ SPORDA BRANŞ VE KATEGORİ UYUMU ZORUNLUDUR: Haber A Milli Takım
   hakkındaysa ve fotoğrafta Ampute takımı (koltuk değnekleri, protez/ampute
   sporcular) ya da Kadın/Genç takımı görünüyorsa (veya tersi) baglam_uyuyor_mu
   ve konuyu_gosteriyor_mu KESİNLİKLE false verilmelidir.

4) sebep: Kararını tek kısa cümleyle açıkla.

5) odak_x_yuzde: Fotoğraftaki ana öznenin (haberde geçen kişi, ana nesne veya odak noktasının) yatay eksendeki konumunu 0 ile 100 arasında bir yüzde tamsayısı olarak belirt (0 = en solda, 50 = tam ortada, 100 = en sağda). Eğer birden fazla kişi/özne varsa veya genel bir manzara/bina/harita/grafik ise 50 ver.

⚠️ YAZILI BANNER / YAKIN DETAY UYARISI: Fotoğrafın üzerinde sonradan basılmış haber sitesi manşet kutusu/kırmızı banner yazısı varsa veya ürün/otomobil haberinde aracın kendisi yerine yalnızca bagaj file/düğme/aksesuar detayı görünüyorsa konuyu_gosteriyor_mu=false ver."""


CEVAP_SEMASI_EDITOR = {
    "type": "object",
    "properties": {
        "degerlendirmeler": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "kisa_tarif": {"type": "string"},
                    "yazili_banner_mi": {"type": "boolean"},
                    "detay_kirpinti_mi": {"type": "boolean"},
                    "konu_uygun_mu": {"type": "boolean"},
                    "puan": {"type": "integer"},
                },
                "required": [
                    "id",
                    "kisa_tarif",
                    "yazili_banner_mi",
                    "detay_kirpinti_mi",
                    "konu_uygun_mu",
                    "puan",
                ],
            },
        },
        "en_iyi_id": {"type": "integer"},
        "en_iyi_puan": {"type": "integer"},
        "odak_x_yuzde": {"type": "integer"},
        "sebep": {"type": "string"},
    },
    "required": [
        "degerlendirmeler",
        "en_iyi_id",
        "en_iyi_puan",
        "odak_x_yuzde",
        "sebep",
    ],
}

FOTO_EDITORU_ISTEM = """Sen Daily Brief haber ajansının Kıdemli FOTO EDİTÖRÜSÜN.
Aşağıdaki {aday_sayisi} fotoğraf adayını (0'dan {son_id}'e kadar) YAN YANA inceleyip bu haberin kapak slaytı için EN İYİ, en temiz ve haberi doğrudan anlatan TEK fotoğrafı seçeceksin.

HABER BAŞLIĞI: {baslik}
KATEGORİ: {kategori}
ÖZNE TİPİ: {ozne_tipi}
BEKLENEN ANA ÖZNE / KONU: {konu}
GÜNCEL BAĞLAM: {baglam}

ADAYLARI DEĞERLENDİRME VE ELEME KURALLARI:
1) YAZILI BANNER / FİLİGRAN / EKRAN GÖRÜNTÜSÜ KESİN YASAK (yazili_banner_mi=true, puan=1..2):
   - Üzerine haber sitesi veya YouTube kapak metni, kırmızı/renkli manşet kutusu, dev site logosu, TV alt bandı (chyron) sonradan basılmış görselleri REDDET.
   - Getty Images / Shutterstock / iStock / Alamy çapraz filigranlarını, tweet/Instagram telefon ekran görüntülerini, video play ▶ ikonlu kareleri ve çoklu bölünmüş kolajları REDDET.
   - ⚠️ İSTİSNA: Anadolu Ajansı (AA), TRT, İHA, DHA gibi ajansların yalnızca köşedeki küçük logosu/filigranı sorun DEĞİLDİR (gerçek basın karesi olarak kabul edilir; yalnızca dev metin banner'ları yasaktır).

2) ÜRÜN / OTOMOBİL / ANA ÖZNE TAM KADRAJ KURALI (detay_kirpinti_mi):
   - Özne tipi "urun" ise veya haber bir otomobil, uçak, cihaz, tesis hakkındaysa: ürünün/aracın KENDİSİNİ dışarıdan veya stüdyodan net ve bütün gösteren kareye YÜKSEK PUAN (8-10) ver.
   - Buna karşılık yalnızca bagaj içi, file, düğme, vites, far köşesi, kabin aksesuarı veya belirsiz yakın çekim gösteren kareleri detay_kirpinti_mi=true işaretle ve puan<=4 ver.
   - Kişi haberlerinde yüzün net göründüğü temiz portreye yüksek puan ver; olay haberlerinde olayı en geniş ve anlaşılır yansıtan kareyi seç.

3) KONU, BRANŞ VE GÜNCEL BAĞLAM UYUMU (konu_uygun_mu):
   - Konuyla ilgisiz stok, belge taraması, aşırı bulanık kare, düz zemin üstünde sadece şirket logosu (gerçek fotoğraf varken) veya yanlış spor branşı/forması (ör. A Milli haberinde Ampute/Kadın takımı ya da güncel bağlamla çelişen eski kulüp forması) varsa konu_uygun_mu=false ve puan=1 ver.

4) KAZANAN SEÇİMİ (en_iyi_id):
   - Yalnızca yazili_banner_mi=false ve konu_uygun_mu=true olan adaylardan en yüksek puanlı (>=6) olanı seç. detay_kirpinti_mi=false olan uygun bir kare varsa DAİMA onu tercih et.
   - HİÇBİR aday uygun değilse (hepsi yazılı banner, alakasız, filigranlı veya puan<6 ise) en_iyi_id=-1 ve en_iyi_puan=0 ver.

5) odak_x_yuzde:
   - Kazanan fotoğraftaki ana öznenin/aracın/kişinin yatay merkezini 0..100 tamsayı ver (0=en sol, 50=tam orta, 100=en sağ). Genel manzara/kalabalık/en_iyi_id=-1 ise 50 ver."""


def _anahtarlar() -> list[str]:
    """Denenecek Gemini anahtarları. `generate_text` ile aynı sıra."""
    anahtarlar = []
    for ad in ("GEMINI_API_KEY", "GEMINI_IMAGE_API_KEY"):
        deger = (os.getenv(ad) or "").strip()
        if deger and deger not in anahtarlar:
            anahtarlar.append(deger)
    return anahtarlar


def _kucult(foto: Image.Image) -> bytes:
    """Fotoğrafı her PIL modundan (RGBA/P/CMYK/LA) güvenle RGB JPEG baytına çevirir."""
    if foto.mode in ("RGBA", "LA") or (foto.mode == "P" and "transparency" in foto.info):
        rgba = foto.convert("RGBA")
        zemin = Image.new("RGB", rgba.size, (22, 18, 46))
        zemin.paste(rgba, mask=rgba.split()[3])
        kopya = zemin
    else:
        kopya = foto.convert("RGB")
    if max(kopya.size) > AZAMI_KENAR:
        oran = AZAMI_KENAR / max(kopya.size)
        kopya = kopya.resize(
            (max(1, int(kopya.width * oran)), max(1, int(kopya.height * oran))),
            Image.LANCZOS,
        )
    tampon = io.BytesIO()
    kopya.save(tampon, "JPEG", quality=80)
    return tampon.getvalue()


def _gemini_json_cagir(
    parts: list[dict],
    sema: dict,
    modeller: list[str],
    anahtarlar: list[str],
    zaman_asimi: int = 90,
    temperature: float = 0.1,
    etiket: str = "görsel denetimi",
) -> tuple[dict | None, str]:
    """Ortak Gemini Vision JSON çağrı yardımcısı; model ve anahtar yedeklemesini uygular."""
    govde = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": sema,
            "temperature": temperature,
        },
    }
    son_hata = "yanıt alınamadı"
    for model in modeller:
        for anahtar in anahtarlar:
            try:
                cevap = requests.post(
                    UC_NOKTA.format(model=model),
                    headers={"x-goog-api-key": anahtar},
                    json=govde, timeout=zaman_asimi,
                )
            except requests.RequestException as e:
                log.warning("%s ağ hatası (%s): %s", etiket, model, e)
                son_hata = f"ağ hatası ({type(e).__name__})"
                continue
            if cevap.status_code == 200:
                try:
                    ham = cevap.json()["candidates"][0]["content"]["parts"][0]["text"]
                    return json.loads(ham), ""
                except Exception as e:                # noqa: BLE001
                    log.warning("%s cevabı çözülemedi: %s", etiket, e)
                    return None, f"cevap çözülemedi: {e}"
            son_hata = f"HTTP {cevap.status_code}"
            if cevap.status_code == 429:
                log.info("%s kota doldu (%s), sonraki anahtar/model deneniyor", etiket, model)
                continue
            if cevap.status_code in (500, 502, 503, 504):
                log.warning("%s geçici sunucu hatası (HTTP %s), tekrar deneniyor", etiket, cevap.status_code)
                time.sleep(1)
                continue
            log.warning("%s HTTP %s: %s", etiket, cevap.status_code, cevap.text[:160])
            return None, son_hata
    return None, son_hata


def gorseli_denetle(foto: Image.Image, baslik: str, konu: str = "",
                    baglam: str = "", ayarlar: dict | None = None) -> dict | None:
    """
    Fotoğrafın habere uygunluğunu Gemini Vision'a sorar.

    Döner: şema sözlüğü, ya da denetim YAPILAMADIYSA None.

    ⚠️ None ile `konuyu_gosteriyor_mu=False` AYNI ŞEY DEĞİL. None
    "soramadık" demek (kota, ağ, anahtar yok) ve çağıran taraf o durumda
    fotoğrafı KULLANMALI — denetim yapılamadı diye postu görselsiz
    bırakmak, denetimden geçmemiş bir fotoğraf basmaktan kötü.
    """
    anahtarlar = _anahtarlar()
    if not anahtarlar:
        log.warning("Gemini anahtarı yok, görsel denetimi atlanıyor")
        return None

    g = (ayarlar or {}).get("gemini", {}) or {}
    modeller = [m for m in dict.fromkeys([g.get("model", "gemini-3.8-flash"), g.get("yedek_model")]) if m]
    zaman_asimi = min(25, int(g.get("zaman_asimi", 90) or 25))

    try:
        veri = base64.b64encode(_kucult(foto)).decode("ascii")
    except Exception as e:                            # noqa: BLE001
        log.warning("görsel denetim için küçültülemedi: %s", e)
        return None

    parts = [
        {"inline_data": {"mime_type": "image/jpeg", "data": veri}},
        {"text": ISTEM.format(baslik=baslik or "(yok)",
                              konu=konu or "(belirtilmemiş)",
                              baglam=baglam or "")},
    ]
    sonuc, _ = _gemini_json_cagir(
        parts, CEVAP_SEMASI, modeller, anahtarlar,
        zaman_asimi=zaman_asimi, temperature=0.1, etiket="görsel denetimi",
    )
    return sonuc


def en_iyi_gorseli_sec(
    adaylar: list[dict],
    baslik: str,
    konu: str = "",
    baglam: str = "",
    ozne_tipi: str = "",
    kategori: str = "",
    ayarlar: dict | None = None,
) -> dict | None:
    """
    Birden fazla aday fotoğrafı TEK Gemini 3.8 Flash Vision çağrısında kıyaslayıp
    yazılı banner / alakasız yakın çekim / bağlam uyumsuzluklarını eler ve en iyi
    kapak karesini (`en_iyi_id`, `en_iyi_puan`, `odak_x_yuzde`, `degerlendirmeler`) döner.

    API hatası / anahtar yokluğunda `None` döner (fail-open kararı çağırana bırakılır).
    """
    if not adaylar:
        return None
    anahtarlar = _anahtarlar()
    if not anahtarlar:
        log.warning("Gemini anahtarı yok, Foto Editörü atlanıyor")
        return None

    g = (ayarlar or {}).get("gemini", {}) or {}
    modeller = [m for m in dict.fromkeys([g.get("model", "gemini-3.8-flash"), g.get("yedek_model")]) if m]
    zaman_asimi = min(25, int(g.get("zaman_asimi", 90) or 25))

    parts: list[dict] = []
    gecerli_idler: list[int] = []
    for idx, aday in enumerate(adaylar):
        foto = aday.get("foto")
        if foto is None:
            continue
        try:
            veri = base64.b64encode(_kucult(foto)).decode("ascii")
        except Exception as e:                        # noqa: BLE001
            log.debug("Foto Editörü aday #%d küçültülemedi: %s", idx, e)
            continue
        kaynak = aday.get("kaynak") or "bilinmiyor"
        cozunurluk = f"{foto.width}x{foto.height}"
        parts.append({"text": f"[ADAY {idx} — Kaynak: {kaynak}, Boyut: {cozunurluk}]"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": veri}})
        gecerli_idler.append(idx)

    if not gecerli_idler:
        return None

    parts.append({
        "text": FOTO_EDITORU_ISTEM.format(
            aday_sayisi=len(gecerli_idler),
            son_id=max(gecerli_idler),
            baslik=baslik or "(yok)",
            kategori=kategori or "(genel)",
            ozne_tipi=ozne_tipi or "(belirtilmemiş)",
            konu=konu or "(belirtilmemiş)",
            baglam=baglam or "",
        )
    })

    sonuc, _ = _gemini_json_cagir(
        parts, CEVAP_SEMASI_EDITOR, modeller, anahtarlar,
        zaman_asimi=zaman_asimi, temperature=0.1, etiket="AI Foto Editörü",
    )
    if not isinstance(sonuc, dict):
        return None

    # Çelişkiye ve düşük puana karşı deterministik son doğrulama
    degerlendirmeler: dict[int, dict] = {}
    for d in (sonuc.get("degerlendirmeler") or []):
        if not isinstance(d, dict) or not isinstance(d.get("id"), int):
            continue
        d_id = d["id"]
        if d_id in degerlendirmeler:
            # Aynı id tekrar geldiyse daha katı eleme bayraklarını koru
            eski = degerlendirmeler[d_id]
            if eski.get("yazili_banner_mi") or not eski.get("konu_uygun_mu", True):
                continue
        degerlendirmeler[d_id] = d

    secilen_id = sonuc.get("en_iyi_id")
    if isinstance(secilen_id, int) and secilen_id in degerlendirmeler:
        d_sec = degerlendirmeler[secilen_id]
        sec_puan = int(d_sec.get("puan") or sonuc.get("en_iyi_puan") or 0)
        daha_temiz_var = any(
            d_id in gecerli_idler
            and not d.get("yazili_banner_mi")
            and not d.get("detay_kirpinti_mi")
            and d.get("konu_uygun_mu", True)
            and int(d.get("puan") or 0) >= 6
            for d_id, d in degerlendirmeler.items()
        )
        if (
            d_sec.get("yazili_banner_mi")
            or not d_sec.get("konu_uygun_mu", True)
            or sec_puan < 6
            or (d_sec.get("detay_kirpinti_mi") and daha_temiz_var)
        ):
            secilen_id = -1
    elif isinstance(secilen_id, int) and secilen_id in gecerli_idler:
        if int(sonuc.get("en_iyi_puan") or 0) < 6:
            secilen_id = -1

    if secilen_id not in gecerli_idler:
        # Model çelişki yüzünden elediyse ya da geçersiz ID döndüyse kalan temiz en yüksek puanlıyı bul
        temiz_adaylar = [
            d for d_id, d in degerlendirmeler.items()
            if d_id in gecerli_idler
            and not d.get("yazili_banner_mi")
            and d.get("konu_uygun_mu", True)
            and int(d.get("puan") or 0) >= 6
        ]
        if temiz_adaylar:
            temiz_adaylar.sort(
                key=lambda d: (0 if not d.get("detay_kirpinti_mi") else 1, -int(d.get("puan") or 0))
            )
            sonuc["en_iyi_id"] = temiz_adaylar[0]["id"]
            sonuc["en_iyi_puan"] = int(temiz_adaylar[0].get("puan") or 0)
        else:
            sonuc["en_iyi_id"] = -1
            sonuc["en_iyi_puan"] = 0
    else:
        sonuc["en_iyi_id"] = secilen_id
        if secilen_id in degerlendirmeler:
            sonuc["en_iyi_puan"] = int(degerlendirmeler[secilen_id].get("puan") or sonuc.get("en_iyi_puan") or 0)

    odak = sonuc.get("odak_x_yuzde")
    sonuc["odak_x_yuzde"] = max(0, min(100, int(odak))) if isinstance(odak, (int, float)) else 50
    return sonuc


CEVAP_SEMASI_GUVENLIK = {
    "type": "object",
    "properties": {
        "fotografta_ne_var": {"type": "string"},
        "grafik_siddet_var_mi": {"type": "boolean"},
        "guvenli_mi": {"type": "boolean"},
        "sebep": {"type": "string"},
    },
    "required": ["fotografta_ne_var", "grafik_siddet_var_mi", "guvenli_mi", "sebep"],
}

ISTEM_GUVENLIK = """Sen Instagram/Facebook topluluk ve hassas içerik güvenlik denetçisisin.
Bu görsel bir otomatik haber paylaşımında (özellikle vefat/kaza/olay haberi) kullanılacak.
Not: Görselde üst/alt haber başlık yazıları olabilir; yalnızca ARKA PLAN FOTOĞRAFININ KENDİSİNİ değerlendir.

HABER BAŞLIĞI: {baslik}

Şu durumlarda grafik_siddet_var_mi=true ve guvenli_mi=false ver:
- Kan, kan izi, açık yara, ceset, örtülü naaş, ağır yaralı/şokta mağdur
- Ateşlenen/doğrultulmuş silah, çatışma, infaz veya polis olay yeri şeridi
- Parçalanmış/kanlı kaza enkazı yakın planı veya travmatik tabut/cenaze sahnesi
- Instagram'ın "Hassas İçerik" (Sensitive Content) ekranına düşürebilecek herhangi bir grafik görüntü

Şu durumlarda grafik_siddet_var_mi=false ve guvenli_mi=true ver:
- Vefat eden kişinin normal portresi, arşiv fotoğrafı, sahne/konuşma karesi
- Genel uzak plan bina, hastane dış görünümü, stadyum, yangın/orman/kurtarma helikopteri (yaralı/ceset/kan yoksa)

Yanıtı JSON döndür."""


def gorsel_guvenligi_denetle(foto: Image.Image, baslik: str,
                             ayarlar: dict | None = None) -> tuple[bool, str]:
    """
    Vefat/kaza/şiddet haberlerinde fotoğrafın Instagram Hassas İçerik riski
    taşıyıp taşımadığını denetler. Oto-yayın için FAIL-CLOSED çalışır:
    API hatası, kota dolması veya belirsizlikte False döner.
    """
    anahtar = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not anahtar:
        return False, "GEMINI_API_KEY yok, görsel güvenlik doğrulanamadı"

    g = (ayarlar or {}).get("gemini", {}) or {}
    modeller = [m for m in dict.fromkeys([g.get("model", "gemini-3.8-flash"), g.get("yedek_model")]) if m]
    zaman_asimi = min(25, int(g.get("zaman_asimi", 90) or 25))

    try:
        veri = base64.b64encode(_kucult(foto)).decode("ascii")
    except Exception as e:                            # noqa: BLE001
        return False, f"görsel küçültülemedi: {e}"

    govde = {
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": veri}},
            {"text": ISTEM_GUVENLIK.format(baslik=baslik or "(yok)")},
        ]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": CEVAP_SEMASI_GUVENLIK,
            "temperature": 0.0,
        },
    }

    son_hata = "yanıt alınamadı"
    for model in modeller:
        try:
            cevap = requests.post(
                UC_NOKTA.format(model=model),
                headers={"x-goog-api-key": anahtar},
                json=govde, timeout=zaman_asimi,
            )
        except requests.RequestException as e:
            son_hata = f"ağ hatası ({type(e).__name__})"
            continue
        if cevap.status_code == 200:
            try:
                ham = cevap.json()["candidates"][0]["content"]["parts"][0]["text"]
                sonuc = json.loads(ham)
                if sonuc.get("grafik_siddet_var_mi") or not sonuc.get("guvenli_mi"):
                    return False, f"grafik/hassas görsel riski: {(sonuc.get('sebep') or '')[:120]}"
                return True, f"görsel güvenli: {(sonuc.get('fotografta_ne_var') or '')[:80]}"
            except Exception as e:                    # noqa: BLE001
                return False, f"görsel güvenlik cevabı okunamadı: {e}"
        son_hata = f"HTTP {cevap.status_code}"
        if cevap.status_code in (500, 502, 503, 504):
            time.sleep(1)
    return False, f"görsel güvenlik denetimi yapılamadı ({son_hata})"


def odak_noktasi_tespit_et(foto: Image.Image, baslik: str = "", konu: str = "",
                           ayarlar: dict | None = None) -> int:
    """
    Haber fotoğrafındaki ana öznenin yatay odak noktasını (%) Gemini Vision ile tespit eder.
    Hata/kota durumunda veya tespit edilemezse 50 (orta) döner.
    """
    try:
        sonuc = gorseli_denetle(foto, baslik=baslik, konu=konu, ayarlar=ayarlar)
        if sonuc and "odak_x_yuzde" in sonuc:
            val = sonuc["odak_x_yuzde"]
            if isinstance(val, (int, float)):
                return max(0, min(100, int(val)))
    except Exception as e:                            # noqa: BLE001
        log.debug("odak noktası tespit edilemedi: %s", e)
    return 50
