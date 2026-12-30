"""
caption.py — Carousel'in tek açıklama metnini kurar.

NEDEN AYRI MODÜL:
    `ig_caption` her haber için ayrı üretiliyor ama post TEK. 10 haberlik
    bir carousel'in altına 10 ayrı caption koyamayız; hepsini tek metinde
    birleştirmek gerekiyor ve bunun kendi kuralları var.

INSTAGRAM SINIRLARI (ölçüldü, uyulması zorunlu):
    * Caption en fazla 2200 karakter. Aşarsa API hata döndürüyor.
    * En fazla 30 hashtag. Her haberin 5-8 hashtag'i var, 10 haberde
      50-80 eder — birleştirip seçmek şart.
    * İlk ~125 karakterden sonrası "... daha fazla" arkasına gizleniyor.
      O yüzden tarih ve ilk manşet en başta duruyor.

ATIF POLİTİKASI:
    Commons görselleri çoğu zaman CC BY / CC BY-SA lisanslı; atıf vermek
    hukuken ZORUNLU, kısaltılamaz. Pexels lisansı atıf gerektirmiyor, o
    yüzden Pexels satırlarını tek satırda topluyoruz — 9 ayrı "Temsili
    foto: X (Pexels)" satırı 700 karakter yiyordu ve karşılığında hiçbir
    hukuki gereklilik karşılamıyordu.
"""

from __future__ import annotations

import re
from datetime import date

from . import dogrula, filtre
from .make_image import kaynak_gosterim_adi, tarih_metni

AZAMI_KARAKTER = 2200
AZAMI_HASHTAG = 30

# Her postta duran, hesabın kimliğini taşıyan etiketler.
SABIT_HASHTAGLER = ["gündem", "haber", "türkiye", "sondakika", "gününhaberleri"]


def _hashtaglari_birlestir(haberler: list, azami: int = AZAMI_HASHTAG) -> list[str]:
    """
    10 haberin hashtag'lerini tek listede toplar.

    Sıra önemli: önce sabit etiketler, sonra haberler önem sırasında.
    Böylece sınıra dayanınca kırpılan hep en az önemli haberin etiketi
    oluyor. Tekrarlar ayıklanıyor — aynı etiket iki kez yazılırsa
    Instagram ikincisini saymıyor ama yer işgal ediyor.
    """
    goruldu, sonuc = set(), []

    for etiket in SABIT_HASHTAGLER:
        if etiket.casefold() not in goruldu:
            goruldu.add(etiket.casefold())
            sonuc.append(etiket)

    for haber in haberler:
        ham = haber["ig_hashtag"] or ""
        for etiket in re.split(r"[,\s]+", ham):
            etiket = etiket.strip().lstrip("#")
            # Instagram etiketlerde boşluk kabul etmiyor; Gemini ara sıra
            # "trafik cezası" gibi iki kelimelik etiket üretiyor.
            etiket = re.sub(r"[^0-9A-Za-zÇĞİÖŞÜçğıöşü]", "", etiket)
            if not etiket or etiket.casefold() in goruldu:
                continue
            goruldu.add(etiket.casefold())
            sonuc.append(etiket)
            if len(sonuc) >= azami:
                return sonuc

    return sonuc


# ⚠️ VİDEO PLATFORMLARI YALNIZCA İLK 5 ETİKETİ SAYIYOR (4 Eyl 2026).
# Kullanıcı Reels'te fark etti: sonraki etiketler düz metin olarak
# basılıyor. Carousel için doğru olan sıralama (önce SABIT_HASHTAGLER,
# kırpma sondan) videoda TAM TERSİ sonuç veriyordu — ölçüldü, dört
# gerçek yayında da ilk 5 aynıydı ve haberin kendi etiketleri
# ('derbi', 'gemikazasi', 'organnakli') hiç sayılmadı. Üstelik ABD'deki
# bir tıp haberine '#türkiye' basılıyordu: etkisiz değil, YANLIŞ.
HASHTAG_ADEDI = 5


def _etiket_anahtari(etiket: str) -> str:
    """
    Etiket karşılaştırması için Türkçe karakterleri sadeleştirir.

    ⚠️ `casefold()` TEK BAŞINA YETMİYOR — ölçüldü: haberin etiketi
    'kesfet', etkileşim etiketi 'keşfet' olduğunda ikisi farklı sayılıp
    yan yana basılıyordu (`#kesfet #keşfet`). Gemini aynı kelimeyi bazen
    şapkalı bazen şapkasız üretiyor; okuyucu için ikisi aynı etiket.
    ⚠️ Bu YALNIZCA karşılaştırma anahtarı — basılan etiket orijinal
    yazımını koruyor.
    """
    cevrim = str.maketrans("çğıöşüâîû", "cgiosuaiu")
    return etiket.casefold().translate(cevrim)

# Etkileşim etiketi platforma göre değişir — tek bir etiket üç platformda
# aynı işi görmüyor. '#Shorts' YouTube'da gerçek bir format/dağıtım
# sinyali, Instagram'da hiçbir anlamı yok. Varsayılanlar config.yaml →
# sosyal.etkilesim_etiketleri ile ezilebilir.
# ⚠️ HİÇBİRİ ÖLÇÜLMEDİ — bunlar inanç, veri değil. Bu yüzden koda
# gömülmedi: ayarı değiştirmek tek satır.
ETKILESIM_ETIKETLERI = {"youtube": "Shorts", "reels": "", "instagram": "", "tiktok": "keşfet"}


def etiketleri_sec(
    haberler: list,
    kanal: str = "reels",
    ayarlar: dict | None = None,
) -> list[str]:
    """
    Video platformları için TAM `HASHTAG_ADEDI` etiket seçer.

    Kural (kullanıcı isteği, 4 Eyl 2026): 4 tanesi habere özel,
    1 tanesi etkileşim etiketi.

    ⚠️ SABİT ETİKETLER ATLANIYOR. `_hashtaglari_birlestir` onları başa
    koyuyor ve videoda sayılan tek yer orası — jenerik etiketler haberin
    kendi etiketlerini kapının önünde bırakıyordu.

    ⚠️ Havuz darsa (haberin 4'ten az etiketi varsa) eksik kalan yer
    SABİT_HASHTAGLER'dan dolduruluyor: 5 jenerik etiket, 2 etiketten
    iyidir. Boş bırakmak yerine tamamlamak bilinçli tercih.
    """
    s = (ayarlar or {}).get("sosyal", {}) or {}
    ozel = (s.get("etkilesim_etiketleri") or {})
    if kanal in ozel and ozel[kanal] is not None:
        etkilesim = str(ozel[kanal]).strip().lstrip("#")
    else:
        etkilesim = str(ETKILESIM_ETIKETLERI.get(kanal, "")).strip().lstrip("#")

    sabit = {_etiket_anahtari(e) for e in SABIT_HASHTAGLER}
    hepsi = _hashtaglari_birlestir(haberler)

    f = (ayarlar or {}).get("icerik_filtresi", {}) or {}
    if f.get("acik"):
        hepsi = filtre.hashtaglari_ele(hepsi, f.get("yasakli_hashtagler", []))

    # Habere özel olanlar: sabit listede OLMAYANLAR.
    habere_ozel = [e for e in hepsi if _etiket_anahtari(e) not in sabit]

    # ⚠️ ÇOK HABERLİ TURDA SIRAYLA AL. `_hashtaglari_birlestir` etiketleri
    # HABER HABER sıralıyor (önce 1. haberin hepsi, sonra 2.'nin…), yani
    # düz `[:4]` dilimi dördünü de İLK haberden alıyordu: 10 haberlik bir
    # tur yalnızca "#skoda #skodapeaq #elektrikliarac #otomobil" ile
    # etiketleniyor, kalan 9 haber hiç temsil edilmiyordu.
    # Sırayla alınca her haberden birer etiket geliyor.
    # Tek haberde davranış DEĞİŞMİYOR — tek liste var, sıra korunuyor.
    if len(haberler) > 1:
        gruplar = []
        for haber in haberler:
            ham = (haber["ig_hashtag"] if not isinstance(haber, dict)
                   else haber.get("ig_hashtag")) or ""
            grup = []
            for etiket in re.split(r"[,\s]+", ham):
                etiket = re.sub(r"[^0-9A-Za-zÇĞİÖŞÜçğıöşü]", "",
                                etiket.strip().lstrip("#"))
                if etiket and etiket in habere_ozel and etiket not in grup:
                    grup.append(etiket)
            if grup:
                gruplar.append(grup)
        sirali, goruldu = [], set()
        for sira in range(max((len(g) for g in gruplar), default=0)):
            for grup in gruplar:
                if sira < len(grup) and grup[sira] not in goruldu:
                    goruldu.add(grup[sira])
                    sirali.append(grup[sira])
        if sirali:
            habere_ozel = sirali

    ozel_limit = HASHTAG_ADEDI - 1 if etkilesim else HASHTAG_ADEDI
    secilen = habere_ozel[:ozel_limit]

    # Yetmezse sabit etiketlerle tamamla (etkileşim etiketini tekrarlama).
    if len(secilen) < ozel_limit:
        goruldu = {_etiket_anahtari(e) for e in secilen}
        if etkilesim:
            goruldu.add(_etiket_anahtari(etkilesim))
        for e in SABIT_HASHTAGLER:
            if len(secilen) >= ozel_limit:
                break
            if _etiket_anahtari(e) not in goruldu:
                goruldu.add(_etiket_anahtari(e))
                secilen.append(e)

    # Etkileşim etiketi tanımlıysa ekle; zaten seçilmişse tekrarlama ve yerine bir haber etiketi daha al.
    if etkilesim:
        if _etiket_anahtari(etkilesim) not in {_etiket_anahtari(e) for e in secilen}:
            secilen.append(etkilesim)
        else:
            for e in habere_ozel[ozel_limit:]:
                if _etiket_anahtari(e) not in {_etiket_anahtari(x) for x in secilen}:
                    secilen.append(e)
                    break

    return secilen[:HASHTAG_ADEDI]


def aciklamayi_kur(
    metin: str,
    haberler: list,
    kanal: str = "reels",
    ayarlar: dict | None = None,
    ek_atif: str = "",
) -> str:
    """
    Carousel caption'ını video açıklamasına çevirir.

    ⚠️ ONAYLANAN METİN KORUNUYOR — yalnızca hashtag kuyruğu değişiyor.
    Gövde (manşetler, kaynaklar, atıf) Telegram'da onaylanan metnin
    aynısı kalır; atıf satırları hukuken zorunlu (CC BY) ve
    kırpılamaz.
    """
    etiketler = etiketleri_sec(haberler, kanal=kanal, ayarlar=ayarlar)

    # Mevcut hashtag kuyruğunu (yalnızca etiketlerden oluşan satırları) at.
    satirlar = (metin or "").splitlines()
    while satirlar:
        s = satirlar[-1].strip()
        if not s:
            satirlar.pop()
            continue
        if s.startswith("#") and all(p.startswith("#") for p in s.split()):
            satirlar.pop()
            continue
        break

    govde = "\n".join(satirlar).rstrip()
    if ek_atif and ek_atif.strip() and ek_atif.strip() not in govde:
        govde = f"{govde}\n\n{ek_atif.strip()}" if govde else ek_atif.strip()
    kuyruk = " ".join(f"#{e}" for e in etiketler)
    return f"{govde}\n\n{kuyruk}" if govde else kuyruk


def atif_bloku(sonuclar: list[dict]) -> str:
    """
    Fotoğraf atıflarını hazırlar.

    Commons atıfları tek tek yazılıyor (CC BY şartı). Pexels'ler tek
    satırda toplanıyor: lisansı atıf istemiyor, ayrı ayrı yazmak sadece
    karakter yiyor.
    """
    commons, pexels_var = [], False

    for s in sonuclar:
        atif = (s.get("atif") or "").strip()
        if not atif:
            continue
        if s.get("katman") == "pexels":
            pexels_var = True
        elif atif not in commons:
            commons.append(atif)

    satirlar = list(commons)
    if pexels_var:
        satirlar.append("Temsili görseller: Pexels")

    return "\n".join(satirlar)


def _caption_govde_temizle(ham_govde: str, baslik: str = "") -> str:
    """Önceden biçimlendirilmiş caption yeniden okunursa başlık/altbilgi satırlarını ayıklar."""
    govde = filtre.markdown_temizle(filtre.kacislari_coz((ham_govde or "").strip())).strip()
    baslik_norm = (baslik or "").strip().lower()
    if govde and any(isaret in govde for isaret in ("📌", "💡", "🔎", "🗓️", "Kaynak:")):
        temiz_parcalar = []
        for idx, p in enumerate(govde.split("\n\n")):
            p_strip = p.strip()
            if not p_strip:
                continue
            if p_strip.startswith(("🔴", "📌", "▪ ", "• ", "🗣️", "🔎", "💡", "🗓️", "⏭️", "💬")):
                continue
            if idx == 0 and baslik_norm and p_strip.lower() == baslik_norm:
                continue
            if p_strip.startswith(("Kaynak:", "Foto:", "Temsili görseller:")):
                continue
            if all(t.startswith("#") for t in p_strip.split()):
                continue
            temiz_parcalar.append(p_strip)
        if temiz_parcalar:
            govde = "\n\n".join(temiz_parcalar)
    return govde


def _son_dakika_sinirla(
    ust_parcalar: list[str],
    govde: str,
    ek_parcalar: list[str],
    kuyruk_parcalar: list[str],
    azami: int = AZAMI_KARAKTER,
) -> str:
    """Kaynak/atıf/hashtag kuyruğunu korumak için ek blokları ve gerekirse gövdeyi sınıra uydurur."""
    def _birlestir(g: str, ekler: list[str]) -> str:
        parcalar = [*ust_parcalar]
        if g:
            parcalar.append(g)
        parcalar.extend(ekler)
        parcalar.extend(kuyruk_parcalar)
        return filtre.markdown_temizle("\n\n".join(p for p in parcalar if p).strip())

    mevcut_ekler = list(ek_parcalar)
    metin = _birlestir(govde, mevcut_ekler)
    while len(metin) > azami and mevcut_ekler:
        mevcut_ekler.pop()
        metin = _birlestir(govde, mevcut_ekler)

    if len(metin) > azami and govde:
        sabit = _birlestir("", mevcut_ekler)
        pay = max(0, azami - len(sabit) - 4)
        if pay > 40:
            kirpilmis = govde[:pay].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
            metin = _birlestir(kirpilmis, mevcut_ekler)
        else:
            metin = _birlestir("", mevcut_ekler)
    return metin[:azami].strip()


_TEKRAR_DURAK = {
    "için", "göre", "olarak", "daha", "sonra", "önce", "kadar", "olan", "oldu",
    "olacak", "buna", "yeni", "ilgili", "ile", "bir", "bu", "ve", "veya",
}


def _kok_kumesi(metin: str) -> set[str]:
    temiz = filtre.markdown_temizle(metin or "").replace("İ", "i").replace("I", "ı").lower()
    kelimeler = re.findall(r"[0-9a-zçğıöşü]+", temiz)
    kokler: set[str] = set()
    for k in kelimeler:
        if k in _TEKRAR_DURAK or (len(k) < 3 and not k.isdigit()):
            continue
        kokler.add(k if k.isdigit() else k[:5])
    return kokler


def _kapakla_tekrar_mi(metin: str, kapak_kokleri: set[str], esik: float = 0.72) -> bool:
    if not metin or not kapak_kokleri:
        return False
    p_kokler = _kok_kumesi(metin)
    if len(p_kokler) < 4:
        return False
    ortusme = len(p_kokler & kapak_kokleri) / len(p_kokler)
    return ortusme >= esik


def son_dakika_caption(
    haber, sonuclar: list[dict] | None = None,
    ayarlar: dict | None = None,
) -> str:
    """
    Son dakika ve tekil post açıklaması — Taranabilir Mini Bülten Formatı.
    Tek sayfa modunda kapakta `kapak_maddeler` varsa açıklama tekrara düşmeden
    görselde olmayan ek arka planı taşır; yoksa eski tüm-detay akışı korunur.
    """
    h_dict = dict(haber)
    sonuclar = sonuclar or []
    f = (ayarlar or {}).get("icerik_filtresi", {})
    tek_sayfa = bool(((ayarlar or {}).get("genel") or {}).get("haber_tek_sayfa", True))
    baslik = (h_dict.get("ig_baslik") or h_dict.get("baslik_orj") or "").strip()
    km = filtre.kapak_maddeler_coz(h_dict.get("kapak_maddeler")) if tek_sayfa else None
    kapak_metni = ""
    if km:
        kapak_metni = " ".join([baslik, km["giris"], *km["maddeler"], km["sonuc"]])
    kapak_kokleri = _kok_kumesi(kapak_metni) if kapak_metni else set()
    sonuc_kokleri = _kok_kumesi(km["sonuc"]) if (km and km["sonuc"]) else set()

    govde = _caption_govde_temizle(h_dict.get("ig_caption") or "", baslik=baslik)
    detay_temiz = filtre.markdown_temizle(filtre.kacislari_coz((h_dict.get("detay_metni") or "").strip())).strip()
    if not govde or len(govde) < (40 if km else 60):
        if detay_temiz:
            govde = detay_temiz
        elif h_dict.get("slayt_ozet") and not km:
            govde = (h_dict["slayt_ozet"] or "").strip()
        elif h_dict.get("ozet_orj") and not km:
            govde = (h_dict["ozet_orj"] or "").strip()
    elif tek_sayfa and not km and detay_temiz and len(detay_temiz) > max(len(govde) + 80, int(len(govde) * 1.25)):
        # Eski kısa `ig_caption` + kapsamlı `detay_metni` olan kayıtlarda detay metni açıklamaya taşınır.
        govde = detay_temiz

    if km and govde:
        paragraflar = [p.strip() for p in re.split(r"\n{2,}", govde) if p.strip()]
        ozgun = [p for p in paragraflar if not _kapakla_tekrar_mi(p, kapak_kokleri)]
        if ozgun:
            govde = "\n\n".join(ozgun)

    # Doğrulanmış alıntı varsa ve gövdede zaten yer almıyorsa açıklamaya eklenir.
    alinti_satiri = ""
    ham_alinti = (h_dict.get("alinti") or "").strip()
    if tek_sayfa and ham_alinti:
        kaynak_metin = (h_dict.get("makale_metni") or h_dict.get("ozet_orj") or "").strip()
        if kaynak_metin and dogrula.alintiyi_denetle(ham_alinti, kaynak_metin):
            temiz_alinti = filtre.markdown_temizle(ham_alinti).strip(' "\'“”')
            if temiz_alinti and temiz_alinti[:30].lower() not in govde.lower():
                sahibi = (h_dict.get("alinti_sahibi") or "").strip()
                alinti_satiri = f'"{temiz_alinti}"' + (f" — {sahibi}" if sahibi else "")

    se_temiz = dogrula.ovguyu_ele((h_dict.get("sana_etkisi") or "").strip())
    no_temiz = dogrula.ovguyu_ele((h_dict.get("neden_onemli") or "").strip())
    snv_temiz = filtre.markdown_temizle(filtre.kacislari_coz((h_dict.get("sirada_ne_var") or "").strip())).strip()
    etkilesim = (h_dict.get("etkilesim_sorusu") or "").strip()

    if f.get("aktif") and f.get("captionda", True):
        kelimeler = f.get("yumusatilacak", [])
        baslik = filtre.metni_yumusat(baslik, kelimeler)
        govde = filtre.metni_yumusat(govde, kelimeler)
        alinti_satiri = filtre.metni_yumusat(alinti_satiri, kelimeler)
        se_temiz = filtre.metni_yumusat(se_temiz, kelimeler)
        no_temiz = filtre.metni_yumusat(no_temiz, kelimeler)
        snv_temiz = filtre.metni_yumusat(snv_temiz, kelimeler)
        etkilesim = filtre.metni_yumusat(etkilesim, kelimeler)

    etiketler = etiketleri_sec([h_dict], kanal="instagram", ayarlar=ayarlar)

    # "SON DAKİKA" ibaresi yalnızca gerçekten olağanüstü olaylarda (9+ puan)
    etiket_esigi = ((ayarlar or {}).get("genel", {})
                    .get("son_dakika_etiket_esigi", 9))
    son_dakika_mi = (h_dict.get("onem_puani") or 0) >= etiket_esigi

    # Şablon/otomasyon izini azaltmak için haber ID'sine göre doğal açılış ve soru öneki varyasyonu.
    _hid = h_dict.get("id")
    varyant = int(_hid) % 4 if str(_hid or "").isdigit() else 0
    baslik_onekleri = ("📌 ", "", "▪ ", "")
    baslik_onek = baslik_onekleri[varyant]

    ust_parcalar = []
    if son_dakika_mi:
        ust_parcalar.append("🔴 SON DAKİKA")
    ust_parcalar.append(f"{baslik_onek}{baslik}")

    # Kısa/ikili etkileşim sorusunu "Daha fazlası" altında kaybolmaması için
    # doğrudan başlığın altına (ilk ~125 karakterlik görünür alana) taşı.
    if etkilesim:
        soru = etkilesim.strip()
        if soru:
            soru = soru[0].upper() + soru[1:]
            if not soru.endswith(("?", "!", ".")):
                soru += "?"
            soru_onek = "• " if varyant == 2 else "💬 "
            ust_parcalar.append(f"{soru_onek}{soru}")

    ek_parcalar = []
    if alinti_satiri:
        ek_parcalar.append(f"🗣️ {alinti_satiri}")
    if tek_sayfa:
        if se_temiz and not _kapakla_tekrar_mi(se_temiz, sonuc_kokleri, esik=0.70):
            ek_parcalar.append(f"💡 {se_temiz}")
            if (
                no_temiz
                and no_temiz.lower() != se_temiz.lower()
                and no_temiz.lower() not in govde.lower()
                and not _kapakla_tekrar_mi(no_temiz, sonuc_kokleri, esik=0.70)
            ):
                ek_parcalar.append(f"🔎 Neden Önemli: {no_temiz}")
        elif (
            no_temiz
            and no_temiz.lower() not in govde.lower()
            and not _kapakla_tekrar_mi(no_temiz, sonuc_kokleri, esik=0.70)
        ):
            ek_parcalar.append(f"💡 {no_temiz}")
        if snv_temiz and snv_temiz.lower() not in govde.lower():
            ek_parcalar.append(f"🗓️ Sırada: {snv_temiz}")
    else:
        tek_etki = se_temiz or no_temiz
        if tek_etki:
            ek_parcalar.append(f"💡 {tek_etki}")

    kuyruk_parcalar = []
    kaynak_adi = kaynak_gosterim_adi(h_dict.get("kaynak", ""), ayarlar or {})
    if kaynak_adi:
        kuyruk_parcalar.append(f"Kaynak: {kaynak_adi}")

    atif = atif_bloku(sonuclar)
    if atif:
        kuyruk_parcalar.append(atif)
    if etiketler:
        kuyruk_parcalar.append(" ".join(f"#{e}" for e in etiketler))

    return _son_dakika_sinirla(ust_parcalar, govde, ek_parcalar, kuyruk_parcalar)


# Threads'in gönderi sınırı. Instagram'ın 2200'ü buraya SIĞMIYOR.
THREADS_AZAMI = 500


def kisa_metin_kur(
    haberler: list,
    sinir: int,
    gun: date | None = None,
    ayarlar: dict | None = None,
    baslik: str = "Günün gündemi",
    tarihli: bool = True,
) -> str:
    """
    Dar karakter sınırı olan kanallar için gündemi yeniden kurar.

    ⚠️ KIRPMA DEĞİL, YENİDEN KURMA. Threads'e önce tam caption gönderilip
    `metin[:500]` ile kesiliyordu — 2200 karakterlik bir metni 500'de
    kesmek onu bir haberin ORTASINDA bitiriyor, üstelik caption'ın sonunda
    kaynak ve atıf satırları var, onlar da hiç görünmüyordu.

    Burada sığan kadar manşet alınıyor, sığmayanlar "+N haber daha" diye
    özetleniyor. Öncelik sırası: tarih ve ilk manşetler korunur, hashtag
    en önce feda edilir.

    (Threads için `sinir=THREADS_AZAMI`. X kapatıldı ama `twitter.py` de
     aynı işi 280 ile yapıyor — mantık tek yerde dursun diye burada.)
    """
    # ⚠️ CANLI SON DAKİKADA TARİH YAZILMIYOR (`tarihli=False`).
    # Threads gönderinin kendi zaman damgasını zaten gösteriyor ("2sa"),
    # üstüne tarih koymak hem tekrar hem de "son dakika" hissini
    # zayıflatıyor. Akşam turunda tarih KALIYOR: orada vaat günlük bir
    # derleme. Arşiv paylaşımında da kalıyor — eski haberi tarihsiz
    # paylaşmak okuyucuya güncel sanıp yanlış bilgi vermek olur.
    bas = (f"{tarih_metni(gun)}  ·  {baslik}\n\n" if tarihli
           else f"{baslik}\n\n")

    ham_etiketler = _hashtaglari_birlestir(haberler, azami=3)
    f = (ayarlar or {}).get("icerik_filtresi", {})
    if f.get("aktif") and f.get("captionda", True):
        ham_etiketler = filtre.hashtaglari_ele(
            ham_etiketler, f.get("yasakli_hashtagler", [])
        )
    kuyruk = ("\n\n" + " ".join(f"#{e}" for e in ham_etiketler)
              if ham_etiketler else "")

    basliklar = [(h["ig_baslik"] or h["baslik_orj"]).strip() for h in haberler]
    if f.get("aktif") and f.get("captionda", True):
        kelimeler = f.get("yumusatilacak", [])
        basliklar = [filtre.metni_yumusat(b, kelimeler) for b in basliklar]

    # Tek haberlik turda (son dakika) numara yazmak tuhaf duruyor:
    # "1." diye başlayan bir liste ama ikinci maddesi yok.
    numarali = len(basliklar) > 1

    satirlar: list[str] = []
    for i, metin in enumerate(basliklar, 1):
        aday = satirlar + [f"{i}. {metin}" if numarali else metin]
        if len(bas + "\n".join(aday) + kuyruk) > sinir:
            break
        satirlar = aday

    if not satirlar:
        # Tek manşet bile sığmadı: hashtag'i at, manşeti kısalt.
        tek = basliklar[0] if basliklar else ""
        yer = max(0, sinir - len(bas) - 1)
        return (bas + tek[:yer] + "…")[:sinir]

    kalan = len(basliklar) - len(satirlar)
    if kalan > 0:
        ek = f"\n+{kalan} haber daha"
        if len(bas + "\n".join(satirlar) + ek + kuyruk) <= sinir:
            satirlar.append(ek.strip())

    sonuc = bas + "\n".join(satirlar) + kuyruk
    return filtre.markdown_temizle(sonuc)


def threads_halkalari(
    haberler: list,
    urller: list[str],
    son_dakika: bool = False,
    gun: date | None = None,
    ayarlar: dict | None = None,
    tarihli: bool = True,
) -> list[dict]:
    """
    Turu Threads zincirine çevirir: her görsel bir halka.
    Twitter (X) Flood yapısıyla %100 aynı zengin, numaralı ve kaynaklı metin şablonunu kullanır.
    """
    if not haberler:
        return []

    # Threads görselleri 4:5 (1080x1350) formatında yayınlanır
    if urller and ayarlar:
        try:
            from . import instagram
            urller = instagram.gorselleri_4_5_yap(urller, ayarlar)
        except Exception:
            pass

    metinler = twitter_zincir_metinleri(
        haberler, ayarlar=ayarlar, son_dakika=son_dakika, urller=urller
    )

    halkalar = []
    for i, metin in enumerate(metinler):
        url = urller[i] if i < len(urller) else None
        halkalar.append({"metin": metin, "gorsel_url": url})

    return halkalar


def caption_kur(
    haberler: list,
    sonuclar: list[dict] | None = None,
    gun: date | None = None,
    hesap: str = "",
    ayarlar: dict | None = None,
) -> str:
    """
    Carousel'in tam açıklama metnini üretir.

    `haberler` slayt sırasıyla gelmeli — listedeki numaralar slaytlarla
    birebir eşleşiyor, takipçi "3. slayttaki haber" diye bakabilsin.

    2200 karakteri aşarsa sondan kırpıyoruz: önce hashtag'ler, sonra
    atıf bloğu, en son haber listesi. Manşetler en değerli kısım olduğu
    için en son onlara dokunuyoruz.
    """
    sonuclar = sonuclar or []

    bas = f"{tarih_metni(gun)}  ·  Günün gündemi"

    maddeler = [
        f"{sira}. {(haber['ig_baslik'] or haber['baslik_orj']).strip()}"
        for sira, haber in enumerate(haberler, start=1)
    ]

    kaynaklar = []
    for haber in haberler:
        # Besleme adı değil yayın kuruluşu: "AA Ekonomi" -> "AA".
        # Slayttaki alt bilgiyle tutarlı olmalı.
        ad = kaynak_gosterim_adi(haber["kaynak"], ayarlar)
        if ad not in kaynaklar:
            kaynaklar.append(ad)
    kaynak_satiri = "Kaynaklar: " + ", ".join(kaynaklar)

    # ⚠️ 10 HABERLİK TURDA DA AYNI SINIR. Platform ilk 5 etiketi
    # sayıyor; 30 etiket basmak carousel'de de kalanları düz metne
    # çeviriyor. Turda etiketler haberler arasında paylaşılıyor —
    # `etiketleri_sec` sırayı koruduğu için ilk (en önemli) haberlerin
    # etiketleri öne geçiyor.
    ham_etiketler = etiketleri_sec(haberler, kanal="instagram", ayarlar=ayarlar)

    # İçerik filtresi: kısıtlı etiketleri at, riskli kelimeleri yumuşat.
    # Atıf bloğuna DOKUNULMUYOR — orada fotoğrafçı adı ve lisans var,
    # yıldızlanırsa atıf geçersiz hâle gelir.
    f = (ayarlar or {}).get("icerik_filtresi", {})
    if f.get("aktif") and f.get("captionda", True):
        ham_etiketler = filtre.hashtaglari_ele(
            ham_etiketler, f.get("yasakli_hashtagler", [])
        )
        kelimeler = f.get("yumusatilacak", [])
        maddeler = [filtre.metni_yumusat(m, kelimeler) for m in maddeler]

    etiketler = " ".join(f"#{e}" for e in ham_etiketler)
    atif = atif_bloku(sonuclar)

    def birlestir(maddeler, etiketler, atif) -> str:
        parcalar = [bas, "\n".join(maddeler), kaynak_satiri]
        if atif:
            parcalar.append(atif)
        if etiketler:
            parcalar.append(etiketler)
        return "\n\n".join(p for p in parcalar if p).strip()

    metin = birlestir(maddeler, etiketler, atif)

    # Sınırı aşarsak en az değerli parçadan başlayarak kısıyoruz
    if len(metin) > AZAMI_KARAKTER:
        metin = birlestir(maddeler, "", atif)
    if len(metin) > AZAMI_KARAKTER:
        metin = birlestir(maddeler, "", "")
    while len(metin) > AZAMI_KARAKTER and len(maddeler) > 1:
        maddeler.pop()
        metin = birlestir(maddeler, "", "")

    return filtre.markdown_temizle(metin)


EKONOMI_HASHTAGLER = [
    "ekonomi", "borsa", "bist100", "altın", "dolar",
    "finans", "piyasalar", "gündem", "haber", "türkiye"
]


def ekonomi_caption(
    piyasa_verileri: dict,
    haberler: list,
    sonuclar: list[dict] | None = None,
    ayarlar: dict | None = None,
    gun: date | None = None,
) -> str:
    """
    Ekonomi ve Piyasa Açılış Turunun Instagram caption metnini üretir.
    """
    gun = gun or date.today()
    bas = f"📊 GÜNE BAŞLARKEN PİYASALAR · {tarih_metni(gun)}"

    piyasa_satirlari = []
    if "bist100" in piyasa_verileri:
        b = piyasa_verileri["bist100"]
        f_str = f"{b['fiyat']:,.0f}".replace(",", ".")
        piyasa_satirlari.append(f"• BIST 100: {f_str} (%{b['degisim']:+.2f})")
    if "dolar" in piyasa_verileri:
        d = piyasa_verileri["dolar"]
        piyasa_satirlari.append(f"• Dolar/TL: {d['fiyat']:.2f} ₺ (%{d['degisim']:+.2f})")
    if "euro" in piyasa_verileri:
        e = piyasa_verileri["euro"]
        piyasa_satirlari.append(f"• Euro/TL: {e['fiyat']:.2f} ₺ (%{e['degisim']:+.2f})")
    if "gram_altin" in piyasa_verileri:
        g = piyasa_verileri["gram_altin"]
        f_str = f"{g['fiyat']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        piyasa_satirlari.append(f"• Gram Altın: {f_str} ₺ (%{g['degisim']:+.2f})")
    if "btc" in piyasa_verileri:
        btc = piyasa_verileri["btc"]
        f_str = f"{btc['fiyat']:,.0f}".replace(",", ".")
        piyasa_satirlari.append(f"• Bitcoin: ${f_str} (%{btc['degisim']:+.2f})")
    if "brent" in piyasa_verileri:
        br = piyasa_verileri["brent"]
        piyasa_satirlari.append(f"• Brent Petrol: ${br['fiyat']:.2f} (%{br['degisim']:+.2f})")

    piyasa_bloku = "\n".join(piyasa_satirlari)

    haber_maddeleri = []
    if haberler:
        haber_maddeleri.append("📌 Öne Çıkan Ekonomi Başlıkları:")
        for sira, haber in enumerate(haberler, start=1):
            baslik = (haber["ig_baslik"] or haber["baslik_orj"]).strip()
            haber_maddeleri.append(f"{sira + 1}. {baslik}")

    etiket_listesi = list(EKONOMI_HASHTAGLER)
    for h in haberler:
        ham = h["ig_hashtag"] or "" if "ig_hashtag" in h.keys() else ""
        for et in re.split(r"[,\s]+", ham):
            et = et.strip().lstrip("#")
            if et and et.casefold() not in [x.casefold() for x in etiket_listesi]:
                etiket_listesi.append(et)

    etiketler = " ".join(f"#{e}" for e in etiket_listesi[:AZAMI_HASHTAG])
    atif = atif_bloku(sonuclar or [])

    parcalar = [bas, piyasa_bloku]
    if haber_maddeleri:
        parcalar.append("\n".join(haber_maddeleri))
    if atif:
        parcalar.append(atif)
    if etiketler:
        parcalar.append(etiketler)

    metin = "\n\n".join(p for p in parcalar if p).strip()
    return filtre.markdown_temizle(metin)


def piyasa_bulteni_caption(piyasa_verileri: dict | None, ayarlar: dict | None = None, mod: str = "acilis") -> str:
    """
    Sabah (açılış) ve akşam (kapanış) canlı 2 slaytlık piyasa bülteni için Instagram & Threads caption'ı üretir.
    """
    tarih = tarih_metni()
    if mod == "acilis":
        bas = f"🔔 {tarih} — GÜNE BAŞLARKEN PİYASALAR & BORSA AÇILIŞI"
        alt_mesaj = "📊 Borsa İstanbul seans açılışı, döviz kurları, altın ve küresel piyasalarda günün ilk rakamları."
    else:
        bas = f"🔔 {tarih} — PİYASALARDA GÜN SONU & BORSA KAPANIŞI"
        alt_mesaj = "📊 Borsa İstanbul seans kapanışı, günün kazandıranları, döviz, altın ve küresel piyasalarda gün sonu karnesi."

    piyasa_satirlari = ["📈 Anlık Piyasa Göstergeleri:"]
    if piyasa_verileri:
        if "bist100" in piyasa_verileri:
            b = piyasa_verileri["bist100"]
            piyasa_satirlari.append(f"• BIST 100: {b['fiyat']:,.2f} (%{b['degisim']:+.2f})")
        if "dolar" in piyasa_verileri:
            d = piyasa_verileri["dolar"]
            piyasa_satirlari.append(f"• Dolar/TL: {d['fiyat']:.4f} (%{d['degisim']:+.2f})")
        if "euro" in piyasa_verileri:
            e = piyasa_verileri["euro"]
            piyasa_satirlari.append(f"• Euro/TL: {e['fiyat']:.4f} (%{e['degisim']:+.2f})")
        if "gram_altin" in piyasa_verileri:
            g = piyasa_verileri["gram_altin"]
            piyasa_satirlari.append(f"• Gram Altın: {g['fiyat']:,.2f} ₺ (%{g['degisim']:+.2f})")
        if "bitcoin" in piyasa_verileri:
            btc = piyasa_verileri["bitcoin"]
            piyasa_satirlari.append(f"• Bitcoin: ${btc['fiyat']:,.0f} (%{btc['degisim']:+.2f})")
        if "brent" in piyasa_verileri:
            br = piyasa_verileri["brent"]
            piyasa_satirlari.append(f"• Brent Petrol: ${br['fiyat']:.2f} (%{br['degisim']:+.2f})")

    piyasa_bloku = "\n".join(piyasa_satirlari)
    detay_bloku = "📌 Detaylı BİST 30 hisseleri, kripto karnesi ve günün öne çıkan ekonomi başlıkları için kaydırın. 👉"
    etiketler = " ".join(f"#{e}" for e in EKONOMI_HASHTAGLER[:AZAMI_HASHTAG])

    sonuc = f"{bas}\n\n{alt_mesaj}\n\n{piyasa_bloku}\n\n{detay_bloku}\n\n{etiketler}".strip()
    return filtre.markdown_temizle(sonuc)


def piyasa_twitter_metni(piyasa_verileri: dict | None, ayarlar: dict | None = None, mod: str = "acilis") -> str:
    """
    X (Twitter) için 280 karakterlik açılış/kapanış piyasa bülteni metni üretir.
    """
    tarih = tarih_metni()
    baslik = "🔔 Borsa Açılış Raporu" if mod == "acilis" else "🔔 Borsa Kapanış Raporu"
    
    satirlar = [f"{baslik} ({tarih})"]
    if piyasa_verileri:
        if "bist100" in piyasa_verileri:
            b = piyasa_verileri["bist100"]
            satirlar.append(f"📈 BIST 100: {b['fiyat']:,.0f} (%{b['degisim']:+.2f})")
        if "dolar" in piyasa_verileri:
            d = piyasa_verileri["dolar"]
            satirlar.append(f"💵 Dolar: {d['fiyat']:.2f} ₺")
        if "gram_altin" in piyasa_verileri:
            g = piyasa_verileri["gram_altin"]
            satirlar.append(f"🟡 Gram Altın: {g['fiyat']:,.0f} ₺")
        if "bitcoin" in piyasa_verileri:
            btc = piyasa_verileri["bitcoin"]
            satirlar.append(f"₿ BTC: ${btc['fiyat']:,.0f}")

    satirlar.append("#BIST100 #Borsa #Dolar #Altın #DailyBrief")
    metin = "\n".join(satirlar)
    if len(metin) > 280:
        metin = metin[:277] + "…"
    return filtre.markdown_temizle(metin)


def twitter_metni_kur(haber: dict, ayarlar: dict | None = None) -> str:
    """
    X (Twitter) için 280 karakter sınırına tam uyumlu tekil post metni üretir.
    URL link vergisine takılmamak için kaynak metin olarak belirtilir.
    """
    h_dict = dict(haber)
    baslik = (h_dict.get("ig_baslik") or h_dict.get("baslik_orj") or "").strip()
    ozet = (h_dict.get("slayt_ozet") or h_dict.get("ig_caption") or "").strip()
    kaynak = kaynak_gosterim_adi(h_dict.get("kaynak", ""), ayarlar or {})

    simge = "🚨 SON DAKİKA" if h_dict.get("son_dakika") else "📰"
    vurgu_sayi = h_dict.get("vurgu_sayi")
    vurgu_etiket = h_dict.get("vurgu_etiket")

    metin_parcalari = [f"{simge} {baslik}"]

    if ozet and len(ozet) > 10:
        # Özetin ilk 1-2 cümlesi
        ilk_cumle = ozet.split(". ")[0] + "."
        if len(ilk_cumle) > 140:
            ilk_cumle = ilk_cumle[:135] + "…"
        metin_parcalari.append(ilk_cumle)

    if kaynak:
        metin_parcalari.append(f"Kaynak: {kaynak}")

    # Temel etiketler
    kat = h_dict.get("kategori") or "gundem"
    etiket = f"#{kat} #DailyBrief"
    metin_parcalari.append(etiket)

    sonuc = "\n\n".join(metin_parcalari).strip()
    if len(sonuc) > 280:
        sonuc = sonuc[:277] + "…"
    return filtre.markdown_temizle(sonuc)


def twitter_zincir_metinleri(
    haberler: list[dict],
    ayarlar: dict | None = None,
    son_dakika: bool = False,
    urller: list[str] | None = None,
) -> list[str]:
    """
    X (Twitter) için haber turunu veya son dakika detaylarını birbirine bağlı Flood (Thread) metinlerine böler.
    Her halkanın metni ile urller[i] görseli 1-e-1 birebir örtüşür; görsel kayması yaşanmaz.
    """
    if not haberler:
        return []

    halkalar = []
    ilk_h = dict(haberler[0])
    tur_turu = ilk_h.get("tur", "")

    # 1. Durum: Tekil haber çoklu slayt Flood'u (Son Dakika, Spor Kadro/Sonuç veya 2+ slaytlı tekil haber)
    sablon = (ilk_h.get("detay_sablonu") or "").strip()
    spor_oto_mu = sablon in ("spor_kadro", "spor_mac_sonu")
    if son_dakika or bool(ilk_h.get("son_dakika")) or spor_oto_mu or (len(haberler) == 1 and ((urller and len(urller) > 1) or ilk_h.get("detay_metni"))):
        baslik = (ilk_h.get("ig_baslik") or ilk_h.get("baslik_orj") or "").strip()
        ozet = (ilk_h.get("slayt_ozet") or "").strip()
        kaynak = kaynak_gosterim_adi(ilk_h.get("kaynak", ""), ayarlar or {})
        if sablon == "spor_kadro":
            on_ek = "📋 İLK 11 | "
        elif sablon == "spor_mac_sonu":
            on_ek = "⚽ MAÇ SONUCU | "
        elif son_dakika or bool(ilk_h.get("son_dakika")):
            on_ek = "🚨 SON DAKİKA | "
        else:
            on_ek = "📰 "

        # 1. Tweet: Manşet & Ana Özet (1. Slayt Görseli ile eşleşir)
        tweet1 = f"{on_ek}{baslik}\n\n📌 {ozet}" if ozet else f"{on_ek}{baslik}"
        if kaynak:
            tweet1 += f"\n\nKaynak: {kaynak}"
        tweet1 += "\n\n🧵 Ayrıntılar zincirimizde 👇"
        if len(tweet1) > 280:
            tweet1 = tweet1[:277] + "…"
        halkalar.append(tweet1)

        # 2..N Tweet: Geniş ayrıntı sayfaları (2..N slayt görselleriyle eşleşir)
        detay = (ilk_h.get("detay_metni") or ilk_h.get("ig_caption") or "").strip()
        paragraflar = [p.strip() for p in detay.split("\n\n") if len(p.strip()) > 20]

        hedef_adet = max(1, len(urller) - 1) if (urller and len(urller) > 1) else max(1, len(paragraflar))
        for idx in range(hedef_adet):
            if idx < len(paragraflar):
                p = paragraflar[idx]
                if idx == hedef_adet - 1 and ilk_h.get("sana_etkisi"):
                    se = ilk_h["sana_etkisi"].strip()
                    if len(f"{p}\n\n💡 {se}") <= 240:
                        p = f"{p}\n\n💡 {se}"
            elif idx == len(paragraflar) and ilk_h.get("sana_etkisi"):
                p = f"💡 Sana Etkisi:\n\n{ilk_h['sana_etkisi'].strip()}"
            elif ilk_h.get("etkilesim_sorusu"):
                p = f"💬 Sizce?\n\n{ilk_h['etkilesim_sorusu'].strip()}"
            else:
                break

            baslik_detay = "📋 İlk 11'ler" if (sablon == "spor_kadro" and idx == 0) else f"🔍 Detay ({idx + 1})"
            tw_detay = f"{baslik_detay}:\n\n{p}"
            if len(tw_detay) > 280:
                tw_detay = tw_detay[:277] + "…"
            halkalar.append(tw_detay)

        return [filtre.markdown_temizle(h) for h in halkalar]

    # 2. Durum: Ekonomi Turu Flood'u (1. Isı Haritası, 2. Piyasa Tablosu, 3..7 Finans Haberleri)
    if tur_turu == "ekonomi":
        toplam_haber = len(haberler)
        # 1. Halka: Piyasa Isı Haritası Slaytı ile eşleşir
        halkalar.append(
            "📊 Daily Brief | Piyasa & Ekonomi Turu 🧵\n\n"
            "Borsa İstanbul, döviz, emtia ve küresel piyasalarda anlık görünüm:\n\n"
            "Detaylı borsa karnesi ve günün kritik finans gelişmeleri zincirimizde 👇"
        )
        # 2. Halka: 3 Sütunlu Piyasa Tablosu Slaytı ile eşleşir (eğer 2. slayt varsa)
        if urller and len(urller) >= toplam_haber + 2:
            halkalar.append(
                "📋 Global & Yerel Piyasa Karnesi\n\n"
                "Borsa İstanbul, Wall Street ve Kripto Piyasaları güncel fiyat ve sektör değişim listesi 📈👇"
            )

        # 3..N Halkalar: Finans Haberlerinin kendi slayt görselleriyle eşleşir
        for i, h in enumerate(haberler, start=1):
            h_dict = dict(h)
            baslik = (h_dict.get("ig_baslik") or h_dict.get("baslik_orj") or "").strip()
            ozet = (h_dict.get("slayt_ozet") or h_dict.get("ig_caption") or "").strip()
            kaynak = kaynak_gosterim_adi(h_dict.get("kaynak", ""), ayarlar or {})

            if len(ozet) > 140:
                ozet = ozet[:135] + "…"

            parcalar = [f"{i}/{toplam_haber} 📌 {baslik}"]
            if ozet:
                parcalar.append(ozet)
            if kaynak:
                parcalar.append(f"Kaynak: {kaynak}")

            metin = "\n\n".join(parcalar)
            if len(metin) > 280:
                metin = metin[:277] + "…"
            halkalar.append(metin)

        return [filtre.markdown_temizle(h) for h in halkalar]

    # 3. Durum: Genel Gündem Turu (10 Haber)
    # Her tweet tam 1 habere ve onun slayt görseline (1..10) 1-e-1 karşılık gelir.
    toplam = len(haberler)
    for i, h in enumerate(haberler, start=1):
        h_dict = dict(h)
        baslik = (h_dict.get("ig_baslik") or h_dict.get("baslik_orj") or "").strip()
        ozet = (h_dict.get("slayt_ozet") or h_dict.get("ig_caption") or "").strip()
        kaynak = kaynak_gosterim_adi(h_dict.get("kaynak", ""), ayarlar or {})

        if len(ozet) > 135:
            ozet = ozet[:130] + "…"

        if i == 1:
            parcalar = [f"🗞️ Daily Brief | 1/{toplam} 📌 {baslik}"]
        else:
            parcalar = [f"{i}/{toplam} 📌 {baslik}"]

        if ozet:
            parcalar.append(ozet)
        if kaynak:
            parcalar.append(f"Kaynak: {kaynak}")

        if i == 1:
            parcalar.append(f"🧵 Günün {toplam} kritik gelişmesi zincirimizde 👇")

        metin = "\n\n".join(parcalar)
        if len(metin) > 280:
            metin = metin[:277] + "…"
        halkalar.append(metin)

    return [filtre.markdown_temizle(h) for h in halkalar]
