"""
otomatik_onay.py — Gece otomatik yayın için çok katmanlı doğrulama.

NİYE VAR:
    Gece onaylayacak kimse uyanık değil. Büyük bir olay olduğunda hesabın
    sabaha kadar sessiz kalması kötü; ama insan onayını kaldırmak da
    doğruluk güvencesini kaldırıyor. Bu modül o güvenceyi otomatikleştirmeye
    çalışıyor — insan gözünün yerini tutmuyor, ama şüpheli her şeyi
    reddederek riski daraltıyor.

TEMEL İLKE — ŞÜPHEDE REDDET:
    Her katman "yayınlanabilir" demek zorunda. Bir tanesi bile tereddüt
    ederse otomatik yayın YAPILMIYOR, haber sabaha bırakılıyor. Yanlış
    haber yayınlamanın bedeli, doğru haberi kaçırmanın bedelinden çok
    daha yüksek.

DÖRT KATMAN:
    1. Deterministik denetim  — kaynakta olmayan sayı/isim, içi boş
       başlık, suçlama dili (dogrula.py'deki mevcut süzgeç)
    2. İkinci kaynak teyidi   — aynı olayı başka bir haber kaynağı da
       veriyor mu? Tek kaynağın hatasını devralmamak için.
    3. LLM çapraz denetim     — üreten modelden BAĞIMSIZ bir çağrı:
       "bu metin bu kaynakla tutarlı mı?" Anlam kaymasını yakalar.
    4. Riskli kategori engeli — ölüm sayısı, suçlama, savaş, çatışma.
       Bunlar ilk saatlerde en çok düzeltilen haberler.

NE YAPMIYOR:
    Kaynağın kendi hatasını tamamen eleyemiyor. İki kaynak da aynı
    yanlış ajans bültenini geçtiyse ikisi de aynı hatayı taşır. Bu
    riski sıfırlamanın yolu yok; katman 2 onu yalnızca azaltıyor.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time

import requests
from dotenv import load_dotenv

from . import dogrula

log = logging.getLogger(__name__)
load_dotenv()

# Bu kelimeler haberde geçiyorsa gece otomatik yayınlanmıyor.
#
# Gerekçe: hepsi ilk saatlerde sayıların ve isimlerin en çok değiştiği
# haber türleri. Deprem haberinde can kaybı gece boyunca güncelleniyor;
# yanlış sayıyla sabahlamak, hiç paylaşmamaktan kötü.
#
# NOT: bu liste "bu haberleri paylaşma" demiyor — "gece OTOMATİK
# paylaşma, sabah insana sor" diyor. Akşam turunda bu haberler normal
# şekilde çıkıyor.
def _tr_kucult(metin: str) -> str:
    """
    Türkçe küçültme — ŞAPKALI HARFLER KORUNUR.

    ⚠️ NİYE AYRI BİR NORMALİZER (23 Kas 2026): bu dosya riskli kelimeleri
    `dogrula._sadelestir` ile eşliyordu ve o fonksiyon aksanı SİLİYOR
    (`NFKD` + combining temizliği). Sonuç ölçüldü:

        _sadelestir("öldü") -> "oldu"
        _sadelestir("ölü")  -> "olu"

    Yani ölüm kelimeleri sıradan Türkçe kelimelere dönüşüyor ve
    *"Asgari ücret zammı belli oldu"* ile *"Yeni James Bond Robert
    Pattinson oldu"* ölüm haberi sayılıyordu. ÖLÇÜLDÜ: son 30 günün
    **92 yayınının 27'si (%29)** metinde hiçbir ölüm ifadesi geçmediği
    hâlde riskli-konu dalını tetikliyordu; başlıkta rakam da varsa
    (haberlerin %78'i) gece otomatik yayından REDDEDİLİYORDU.

    ⚠️ Bu, projedeki Türkçe karakter tuzağının **ALTINCI** tekrarı ve
    ilki ki bir GÜVENLİK katmanında. Önceki beşinde çözüm "`_sadelestir`
    kullan"dı; burada tam tersi gerekiyor — çünkü ayırt edici olan şey
    aksanın KENDİSİ. Ders: *bir normalizer evrensel çözüm değildir;
    neyi sildiğini sor.*

    ⚠️ BEDELİ: kaynak metin şapkasız yazılmışsa ("saldiri") eşleşme
    kaçar. Kabul edildi — bizim metinlerimizi Gemini üretiyor ve düzgün
    Türkçe yazıyor; yanlış alarmın bedeli (her üç haberden birini
    gereksiz reddetmek) kaçan eşleşmeden ağır.
    """
    return metin.replace("İ", "i").replace("I", "ı").lower()


RISKLI_KELIMELER = (
    "öldü", "ölü", "can kaybı", "hayatını kaybetti", "yaşamını yitirdi",
    "yaralı", "cenaze", "katliam", "saldırı", "patlama", "çatışma",
    "tutuklandı", "gözaltı", "şüpheli", "iddia", "soruşturma",
    "istismar", "taciz", "cinayet", "infaz", "idam",
)

# Saatlik gelişmelerde sayısı hızla güncellenen can kaybı / yaralı / afet olayları
# ("en az / yaklaşık" ihtiyatı aranır). Yargı/tutuklama haberlerindeki net kişi sayısı
# (örn. "2 şüpheli tutuklandı") zaten K1 ve K3 tarafından kaynakla doğrulanır.
_CAN_KAYBI_SAYI_KELIMELERI = (
    "öldü", "ölü", "can kaybı", "hayatını kaybetti", "yaşamını yitirdi",
    "yaralı", "cenaze", "katliam", "saldırı", "patlama", "çatışma",
)

# Sosyal medya topluluk kuralları ve ağır suç ban riski — bunlar HİÇBİR
# koşulda otomatik yayınlanmaz, yalnız insan onayına sunulur.
# Vefat / kaza / doğal afet ("hayatını kaybetti", "vefat etti") burada DEĞİLDİR;
# onlar K1-K4 + Vision grafik şiddet denetimi + gerçek basın foto kapısından geçer.
BAN_RISKI_KOKLER = (
    "intihar", "canına kıy", "kendini as", "kendini vur", "köprüden atla",
    "balkondan atla", "hayatına son ver", "çocuk istismar", "tecavüz",
    "fuhuş", "porno", "uyuşturucu", "kokain", "eroin", "esrar",
    "cinayet", "katlet", "infaz", "idam", "işkence", "katliam",
    "taciz", "istismar",
)

GORSEL_GUVENLIK_KELIMELERI = (
    "öldü", "ölü", "ölüm", "hayatını kaybetti", "yaşamını yitirdi",
    "vefat", "şehit", "cenaze", "otopsi", "morg", "kaza", "deprem",
    "patlama", "saldırı", "yaralı", "göçük", "enkaz", "yangın",
)

GERCEK_BASIN_KATMANLARI = ("haber", "web_haber")

UC_NOKTA = ("https://generativelanguage.googleapis.com/v1beta/"
            "models/{model}:generateContent")

DENETIM_ISTEMI = """Aşağıda bir haberin KAYNAK metni ve ondan üretilmiş
Instagram metni var. Görevin: üretilen metnin kaynakla TUTARLI olup
olmadığını denetlemek.

Şunlara bak:
1. Üretilen metindeki her iddia kaynakta var mı?
2. Anlam tersine dönmüş mü? ("reddetti" -> "kabul etti" gibi)
3. Kaynakta ihtiyatlı olan bir ifade kesinleştirilmiş mi?
   ("iddia edildi" -> "yaptı" gibi)
4. Kaynakta olmayan bir sonuç/yorum eklenmiş mi?
5. Sayılar ve isimler doğru mu?

Küçük bir kuşkun bile varsa "HAYIR" de. Bu metin insan onayı olmadan
yayınlanacak; şüphede reddetmek doğru davranıştır.

--- KAYNAK ---
{kaynak}

--- ÜRETİLEN BAŞLIK ---
{baslik}

--- ÜRETİLEN ÖZET ---
{ozet}

--- ÜRETİLEN AÇIKLAMA ---
{caption}
"""

CEVAP_SEMASI = {
    "type": "object",
    "properties": {
        "tutarli": {"type": "boolean"},
        "gerekce": {"type": "string"},
    },
    "required": ["tutarli", "gerekce"],
}


def katman1_deterministik(haber) -> tuple[bool, str]:
    """Mevcut süzgeç: sayı, isim, başlık kalıbı, suçlama dili."""
    sonuc = dogrula.haberi_dogrula(haber)
    if sonuc["temiz"]:
        return True, "deterministik denetim temiz"

    sebep = []
    if not sonuc["kaynak_var"]:
        sebep.append("kaynak metni yok")
    if sonuc.get("celiski_sorunlari"):
        sebep.append(f"kaynak çelişkisi: {'; '.join(sonuc['celiski_sorunlari'][:2])}")
    if sonuc["eksik_sayilar"]:
        sebep.append(f"kaynakta olmayan sayı: {', '.join(sonuc['eksik_sayilar'][:3])}")
    if sonuc["eksik_isimler"]:
        sebep.append(f"kaynakta olmayan isim: {', '.join(sonuc['eksik_isimler'][:3])}")
    sebep += sonuc["baslik_sorunlari"] + sonuc["suclama_sorunlari"]
    return False, "; ".join(sebep)


def katman2_ikinci_kaynak(con, haber, ayarlar: dict) -> tuple[bool, str]:
    """
    Aynı olayı başka bir haber kaynağı da veriyor mu?

    Tek kaynaktan gördüğü haberi otomatik yayınlamak, o kaynağın
    hatasını da devralmak demek. İki bağımsız kaynak aynı şeyi
    söylüyorsa güven ciddi biçimde artıyor — bu gerçek gazetecilik
    pratiği.

    Eşleştirme başlıklardaki ortak kelime köklerine bakıyor. Kaba ama
    yeterli: aynı olayı anlatan iki başlık kaçınılmaz olarak aynı özel
    isimleri ve sayıları taşıyor.
    """
    # YÜKSEK AĞIRLIKLI KAYNAK MUAFİYETİ
    # config'deki `agirlik` zaten "bu kaynağa ne kadar güveniyoruz"u
    # ölçüyor. TRT ve BBC Türkçe 10, AA 9 — bunlar kurumsal yayıncı,
    # teyit süreçleri var. Onlardan gelen bir haberi ikinci kaynak
    # bekleyerek geciktirmek gereksiz.
    #
    # Ölçüldü (17 Ağu 2026): aynı olayı iki kaynağın AYNI ŞEKİLDE
    # vermesi nadir — 136 haberlik havuzda tek eşleşme çıkmadı. Her
    # kaynak farklı açı seçiyor. Muafiyet olmadan bu katman her şeyi
    # reddediyordu.
    esik = ayarlar["genel"].get("tek_basina_yeterli_agirlik", 9)
    if (haber["agirlik"] or 0) >= esik:
        return True, f"{haber['kaynak']} tek başına yeterli (ağırlık {haber['agirlik']})"

    kendi_kok = {
        dogrula._kok(k) for k in (haber["baslik_orj"] or "").split()
        if len(k) > 4
    }
    if len(kendi_kok) < 3:
        return False, "başlık çok kısa, ikinci kaynak eşleştirilemedi"

    # Son 12 saatte gelen, BAŞKA kaynaktan haberler
    adaylar = con.execute(
        "SELECT kaynak, baslik_orj FROM haberler "
        "WHERE kaynak != ? AND yayin_tarihi >= datetime('now', '-12 hours')",
        (haber["kaynak"],),
    )

    for aday in adaylar:
        aday_kok = {
            dogrula._kok(k) for k in (aday["baslik_orj"] or "").split()
            if len(k) > 4
        }
        ortak = kendi_kok & aday_kok
        # 3 ortak kök: "Endonezya", "deprem", "hayatını" gibi. İki farklı
        # olayın 3 uzun kelimede birden buluşması pek olmuyor.
        if len(ortak) >= 3:
            return True, f"{aday['kaynak']} da doğruluyor"

    # Ek teyit: üretim aşamasında makale_metni içine gömülen çoklu ajans/basın teyitleri
    kaynaklar = dogrula._kaynak_bolumlerini_coz(haber)
    kendi_ad = (haber["kaynak"] or "").strip()
    diger_adlar = [ad for ad, _, _ in kaynaklar if ad and ad != kendi_ad]
    if diger_adlar:
        return True, f"{', '.join(dict.fromkeys(diger_adlar[:2]))} de doğruluyor"

    return False, (f"tek kaynak ({haber['kaynak']}, ağırlık "
                   f"{haber['agirlik']}) ve başka kaynak doğrulamıyor")


def katman3_llm_capraz(haber, ayarlar: dict) -> tuple[bool, str]:
    """
    Üreten modelden BAĞIMSIZ bir çağrıyla tutarlılık denetimi.

    Birincil ücretsiz anahtar günlük kotaya (HTTP 429) takılırsa,
    `generate_text._anahtarlar()` ile aynı sıra ve `_TUKENMIS` önbelleği
    kullanılarak yedek modele / yedek anahtara devreder.
    """
    from . import generate_text

    if not os.getenv("GEMINI_API_KEY", "").strip():
        return False, "GEMINI_API_KEY yok, çapraz denetim yapılamadı"

    anahtarlar = [(ad, val) for ad, val in generate_text._anahtarlar() if (val or "").strip()]
    if not anahtarlar:
        return False, "GEMINI_API_KEY yok, çapraz denetim yapılamadı"

    kaynak = (haber["makale_metni"] or haber["ozet_orj"] or "").strip()
    if len(kaynak) < 300:
        return False, "kaynak metni çok kısa, çapraz denetim güvenilmez"

    g = ayarlar["gemini"]
    istem = DENETIM_ISTEMI.format(
        kaynak=kaynak[: g["azami_makale_uzunlugu"]],
        baslik=haber["ig_baslik"] or "",
        ozet=haber["slayt_ozet"] or "",
        caption=haber["ig_caption"] or "",
    )

    modeller = [m for m in dict.fromkeys([g.get("model"), g.get("yedek_model")]) if m]
    son_hata = "denetim yapılamadı"

    for anahtar_adi, anahtar in anahtarlar:
        kota_doldu = False
        for model in modeller:
            if (model, anahtar_adi) in generate_text._TUKENMIS:
                kota_doldu = True
                continue
            for deneme in range(2):
                try:
                    cevap = requests.post(
                        UC_NOKTA.format(model=model),
                        headers={"x-goog-api-key": anahtar},
                        json={
                            "contents": [{"parts": [{"text": istem}]}],
                            "generationConfig": {
                                "temperature": 0,
                                "responseMimeType": "application/json",
                                "responseSchema": CEVAP_SEMASI,
                            },
                        },
                        timeout=g["zaman_asimi"],
                    )
                except requests.RequestException as e:
                    son_hata = f"çapraz denetim ağ hatası: {type(e).__name__}"
                    if deneme == 0:
                        time.sleep(2)
                        continue
                    break

                if cevap.status_code == 200:
                    if anahtar_adi != "birincil":
                        log.warning("çapraz denetim: Gemini %s anahtarı kullanıldı", anahtar_adi)
                        try:
                            from datetime import date
                            yol = os.path.join("data", "yedek_anahtar_kullanimi.txt")
                            os.makedirs("data", exist_ok=True)
                            with open(yol, "a", encoding="utf-8") as f:
                                f.write(f"{date.today().isoformat()}\n")
                        except Exception:
                            pass
                    try:
                        ham = cevap.json()["candidates"][0]["content"]["parts"][0]["text"]
                        sonuc = json.loads(ham)
                    except Exception as e:
                        return False, f"çapraz denetim cevabı okunamadı: {e}"

                    if sonuc.get("tutarli"):
                        return True, "çapraz denetim tutarlı buldu"
                    return False, f"çapraz denetim: {sonuc.get('gerekce', '')[:160]}"

                son_hata = f"çapraz denetim HTTP {cevap.status_code}"
                if cevap.status_code in (429, 503):
                    kota_doldu = True
                    if cevap.status_code == 429 and generate_text._gunluk_kota_hatasi(cevap):
                        generate_text._TUKENMIS.add((model, anahtar_adi))
                        break
                    if deneme == 0:
                        time.sleep(2)
                        continue
                break

        if not kota_doldu:
            break

    return False, son_hata


# Sayının değişebileceğini kabul eden ifadeler.
#
# NEDEN ÖNEMLİ: deprem/kaza haberlerinde can kaybı saatlik güncelleniyor.
# Farklı kaynakta farklı sayı görmek haberin YANLIŞ olduğu anlamına
# gelmiyor — sadece farklı ana ait olduğu anlamına geliyor. "En az 47
# kişi" demek bu yüzden hem doğru hem güvenli: sayı artsa bile ifade
# yanlış olmuyor.
SAYI_IHTIYATI = (
    "en az", "yaklasik", "yaklaşık", "askin", "aşkın", "uzeri", "üzeri",
    "civarinda", "civarında", "son verilere gore", "son verilere göre",
    "yukseldi", "yükseldi", "cikti", "çıktı",
)


def katman4_riskli_kategori(haber) -> tuple[bool, str]:
    """
    Ölüm, suçlama, savaş gibi konularda ek şart arıyor.

    ESKİ HÂLİ ÇOK KATIYDI: bu kelimeleri gören her haberi reddediyordu ve
    gece otomatik yayının yakalamak istediği büyük olaylar tam da bu
    kategorideydi — özellik kendi amacını baltalıyordu.

    YENİ KURAL: riskli kategori tek başına ret sebebi değil. Ret sebebi,
    riskli bir konuda SAYIYI KESİN DİLLE vermek. "47 kişi öldü" yarım
    saat sonra yanlış olur; "en az 47 kişi hayatını kaybetti" olmaz.

    Suçlama içeren haberlerde ise ihtiyat dili zaten katman 1'de
    (`suclama_dili_denetle`) denetleniyor.
    """
    # ⚠️ `_sadelestir` DEĞİL `_tr_kucult`: aksan korunmazsa "öldü" ile
    # "oldu" aynı kelimeye düşüyor (bkz. `_tr_kucult` açıklaması).
    metin = _tr_kucult(
        f"{haber['ig_baslik'] or ''} {haber['slayt_ozet'] or ''} "
        f"{haber['ig_caption'] or ''}"
    )

    # Kelime sınırı: "ölü" aranırken "ölüm/ölüler" eşleşmeli ama
    # başka bir kelimenin ortasına denk gelmemeli.
    bulunan = [k for k in _CAN_KAYBI_SAYI_KELIMELERI
               if re.search(r"\b" + re.escape(_tr_kucult(k)), metin)]
    if not bulunan:
        return True, "riskli kategori değil"

    # Riskli konu + sayı varsa, sayı ihtiyatlı verilmiş olmalı
    # ⚠️ Vefat yaşını ('89 yaşında hayatını kaybetti') can kaybı sayısıyla karıştırma
    baslik_ozet = re.sub(
        r"\b\d{1,3}\s*yaş[ıi]nda(?:ki)?\b", "",
        f"{haber['ig_baslik'] or ''} {haber['slayt_ozet'] or ''}",
        flags=re.IGNORECASE,
    )
    sayilar = dogrula._sayilar(baslik_ozet)
    if not sayilar:
        return True, f"riskli konu ('{bulunan[0]}') ama sayı iddiası yok"

    if any(dogrula._sadelestir(i).strip() in metin for i in SAYI_IHTIYATI):
        return True, f"riskli konu ama sayı ihtiyatlı verilmiş"

    return False, (f"riskli konu ('{bulunan[0]}') + kesin sayı — "
                   f"'en az / yaklaşık' gibi ihtiyat yok")


_K0_GENEL_KALIP = {
    "hayatını", "kaybetti", "yaşamını", "yitirdi", "vefat", "yaşında",
    "gözaltına", "alındı", "tutuklandı", "soruşturma", "başlatıldı",
    "istifa", "etti", "edildi", "oldu", "geldi", "verdi", "aldı",
    "açıklandı", "duyurdu", "karar", "kararı", "yeni", "son", "dakika",
    "büyük", "rekor", "başladı", "bitti", "çıktı",
}


def katman0_mukerrer_denetimi(con, haber, ayarlar: dict) -> tuple[bool, str]:
    """
    Son 48 saat içinde veritabanında (yayınlandı, onay bekliyor) veya Instagram'da
    benzer bir haber var mı denetler. Varsa otomatik yayın DERHAL DURDURULUR.
    """
    from . import secim
    h_dict = dict(haber) if hasattr(haber, "keys") else haber
    hid = h_dict.get("id")
    mid = h_dict.get("telegram_message_id")
    gecmis = secim.yayinlanmis_konular(
        con,
        ayarlar,
        haric_haber_id=int(hid) if hid else None,
        haric_mesaj_id=int(mid) if mid else None,
    )
    baslik = h_dict.get("ig_baslik") or h_dict.get("baslik_orj") or ""
    kelimeler, isimler = secim.konu_imzasi(baslik)
    ozgun_kelimeler = kelimeler - _K0_GENEL_KALIP

    for onceki_k, onceki_i in gecmis:
        ortak_k = secim.ortak_kelime(ozgun_kelimeler, onceki_k - _K0_GENEL_KALIP)
        ortak_i = secim.ortak_kelime(isimler, onceki_i)
        # Özel isimler de `ozgun_kelimeler` içinde sayıldığı için tek bir ortak
        # kelime/özel isim (örn. yalnızca "İran" veya "Boğazı") tek başına eşleşme
        # yaratmamalı; en az 2 anlamlı ortak sözcük şarttır.
        if len(ortak_k) >= 2 or len(ortak_i) >= 2:
            cakisan = ", ".join(ortak_i or list(ortak_k)[:2])
            return False, f"son 48 saatte benzer haber yayınlanmış/onayda ({cakisan})"

    return True, "mükerrer değil, taze ve özgün konu"


def ban_riski_var_mi(haber) -> tuple[bool, str]:
    """
    Ağır suç, cinsel şiddet, uyuşturucu ve intihar içeriklerini oto-yayından eler.
    Döner: `(ban_riskli_mi, aciklama)`.
    """
    h = dict(haber) if hasattr(haber, "keys") else haber
    parcalar = " ".join(
        str(h.get(a) or "")
        for a in ("baslik_orj", "ozet_orj", "ig_baslik", "slayt_ozet", "detay_metni", "ig_caption", "kanca")
    )
    metin_tr = _tr_kucult(parcalar)
    metin_sade = dogrula._sadelestir(parcalar)
    for kok in BAN_RISKI_KOKLER:
        kok_tr = _tr_kucult(kok)
        kok_sade = dogrula._sadelestir(kok).strip()
        if re.search(r"\b" + re.escape(kok_tr), metin_tr) or (kok_sade and re.search(r"\b" + re.escape(kok_sade), metin_sade)):
            return True, f"yasaklı/ban riski konusu ('{kok}') — yalnız insan onayıyla çıkar"
    return False, "ban riski yok"


def gercek_basin_fotograf_mi(haber) -> tuple[bool, str]:
    """Oto-yayın için görselin stok/arşiv/AI değil gerçek basın fotoğrafı olmasını şart koşar."""
    h = dict(haber) if hasattr(haber, "keys") else haber
    katman = (h.get("gorsel_kaynagi") or "").strip().lower()
    if katman in GERCEK_BASIN_KATMANLARI:
        return True, f"gerçek basın fotoğrafı ({katman})"
    return False, f"gerçek basın fotoğrafı değil ({katman or 'yok'}) — stok/arşiv oto-yayınlanmaz"


def katman_gorsel_guvenligi(haber, ayarlar: dict, gorsel_yolu=None) -> tuple[bool, str]:
    """
    Önce gerçek basın fotoğrafını doğrular; ardından ölüm/vefat/kaza/saldırı
    içeren haberlerde Vision ile grafik şiddet/kan/ceset taraması yapar.
    """
    ok_foto, not_foto = gercek_basin_fotograf_mi(haber)
    if not ok_foto:
        return False, not_foto

    h = dict(haber) if hasattr(haber, "keys") else haber
    metin = _tr_kucult(
        f"{h.get('ig_baslik') or h.get('baslik_orj') or ''} "
        f"{h.get('slayt_ozet') or ''} {h.get('ig_caption') or ''}"
    )
    riskli_gorsel_mi = any(
        re.search(r"\b" + re.escape(_tr_kucult(k)), metin)
        for k in GORSEL_GUVENLIK_KELIMELERI
    )
    if not riskli_gorsel_mi:
        return True, "görsel grafik denetim gerektirmiyor"

    yol = gorsel_yolu or h.get("gorsel_yolu")
    if not yol:
        return False, "vefat/kaza görseli doğrulanamadı (dosya yolu yok)"

    try:
        from PIL import Image
        from pathlib import Path
        from . import gorsel_denetim

        p = Path(yol)
        if not p.exists():
            return False, f"görsel dosyası bulunamadı ({p.name})"
        baslik = h.get("ig_baslik") or h.get("baslik_orj") or ""
        with Image.open(p) as im:
            foto = im.convert("RGB")
        return gorsel_denetim.gorsel_guvenligi_denetle(foto, baslik=baslik, ayarlar=ayarlar)
    except Exception as e:                            # noqa: BLE001
        return False, f"görsel güvenlik kontrolü hatası ({type(e).__name__})"


def otomatik_yayinlanabilir(con, haber, ayarlar: dict,
                            gorsel_yolu=None) -> tuple[bool, list[str]]:
    """
    Çok katmanlı otomatik yayın doğrulamasını sırayla uygular.

    HEPSİ geçmek zorunda. Biri bile reddederse otomatik yayın yok;
    haber öneri / manuel onaya bırakılır.
    """
    haber_dict = dict(haber) if hasattr(haber, "keys") else haber
    rapor = []

    def _ban_kontrol() -> tuple[bool, str]:
        riskli, aciklama = ban_riski_var_mi(haber_dict)
        return (not riskli), aciklama

    for ad, fn in (
        ("0 mükerrer denetimi", lambda: katman0_mukerrer_denetimi(con, haber_dict, ayarlar)),
        ("0b ban riski", _ban_kontrol),
        ("0c basın fotoğrafı", lambda: gercek_basin_fotograf_mi(haber_dict)),
        ("1 deterministik", lambda: katman1_deterministik(haber_dict)),
        ("2 kaynak güveni", lambda: katman2_ikinci_kaynak(con, haber_dict, ayarlar)),
        ("4 riskli kategori", lambda: katman4_riskli_kategori(haber_dict)),
    ):
        gecti, not_ = fn()
        rapor.append(f"{'✓' if gecti else '✗'} {ad}: {not_}")
        if not gecti:
            return False, rapor

    # Pahalı API katmanları en sonda (kotayı korumak için)
    gecti_llm, not_llm = katman3_llm_capraz(haber, ayarlar)
    rapor.append(f"{'✓' if gecti_llm else '✗'} 3 çapraz denetim: {not_llm}")
    if not gecti_llm:
        return False, rapor

    gecti_gorsel, not_gorsel = katman_gorsel_guvenligi(haber_dict, ayarlar, gorsel_yolu=gorsel_yolu)
    rapor.append(f"{'✓' if gecti_gorsel else '✗'} 5 görsel güvenlik: {not_gorsel}")
    return gecti_gorsel, rapor

OTO_BOS_TUR_ANAHTAR = "oto_bos_tur_sayaci"
OTO_PLAN_ONEK = "oto_planli_"
OTO_YAYIN_KANALLARI = "reels,story,threads,facebook,twitter,youtube,tiktok,ses_muzikli"


def bos_tur_sayaci_al(con) -> int:
    """Son haber yayınından bu yana yayına çıkmadan geçen otomatik tur sayısı."""
    if con is None:
        return 0
    try:
        satir = con.execute(
            "SELECT deger FROM ayarlar WHERE anahtar = ?",
            (OTO_BOS_TUR_ANAHTAR,),
        ).fetchone()
        return max(0, int(satir[0])) if satir and satir[0] is not None else 0
    except Exception:                                   # noqa: BLE001
        return 0


def bos_tur_sayacini_artir(con) -> int:
    """Boş geçen haber turu sayacını 1 artırır ve güncel değeri döner."""
    if con is None:
        return 0
    yeni = bos_tur_sayaci_al(con) + 1
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
        (OTO_BOS_TUR_ANAHTAR, str(yeni)),
    )
    con.commit()
    return yeni


def bos_tur_sayacini_sifirla(con) -> None:
    """Herhangi bir haber (oto veya elle) yayınlandığında sayacı sıfırlar."""
    if con is None:
        return
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, '0') "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = '0'",
        (OTO_BOS_TUR_ANAHTAR,),
    )
    con.commit()


def oto_plan_isaretle(con, mesaj_id: int) -> None:
    """Bu `telegram_message_id`'li planın otomatik yayın kuyruğundan geldiğini işaretler."""
    if con is None or not mesaj_id:
        return
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, '1') "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = '1'",
        (f"{OTO_PLAN_ONEK}{mesaj_id}",),
    )
    con.commit()


def oto_planli_mi(con, mesaj_id: int) -> bool:
    if con is None or not mesaj_id:
        return False
    try:
        satir = con.execute(
            "SELECT deger FROM ayarlar WHERE anahtar = ?",
            (f"{OTO_PLAN_ONEK}{mesaj_id}",),
        ).fetchone()
        return bool(satir and str(satir[0]) == "1")
    except Exception:                                   # noqa: BLE001
        return False


def oto_plan_temizle(con, mesaj_id: int | None) -> None:
    if con is None or not mesaj_id:
        return
    con.execute(
        "DELETE FROM ayarlar WHERE anahtar = ?",
        (f"{OTO_PLAN_ONEK}{mesaj_id}",),
    )
    con.commit()


def golge_degerlendir(con, haber, ayarlar: dict) -> tuple[str, str]:
    """
    GÖLGE MOD — katmanlar bu haberi yayınlar mıydı? (yayın YAPMAZ)

    ⚠️ NİYE (23 Kas 2026, kullanıcı kararı): tam otomatik yayına
    geçmeden önce *"katman ne dedi / insan ne dedi"* çapraz tablosu
    lazım. ÖLÇÜLDÜ: dört katman, insanın ONAYLADIĞI 50 postun yalnızca
    **9-10'unu (%18-20)** geçiriyor; insan ise %18,5 reddediyor. İki
    süzgeç aynı şeyi ölçmüyor — katmanlar kaynak tutarlılığını,
    insan editoryal değeri ölçüyor. Katmanları körlemesine açmak
    "otomatikleştirdik" değil "yayını durdurduk" sonucu verirdi.

    ⚠️ KATMAN 3 (LLM) VARSAYILAN OLARAK ÇALIŞMIYOR. Her öneride bir
    Gemini çağrısı demek ve ücretsiz kota model başına günde 20 istek;
    bugünkü kullanım zaten ~33/gün. `golge_llm: true` ile açılır —
    açılmazsa karar "LLM katmanı ölçülmedi" notuyla raporlanıyor.

    Döner: `("gecer"|"reddeder", gerekçe)`.
    """
    gerekceler: list[str] = []
    try:
        ok1, s1 = katman1_deterministik(haber)
        if not ok1:
            gerekceler.append(f"K1 {s1}")
        ok2, s2 = katman2_ikinci_kaynak(con, haber, ayarlar)
        if not ok2:
            gerekceler.append(f"K2 {s2}")
        ok4, s4 = katman4_riskli_kategori(haber)
        if not ok4:
            gerekceler.append(f"K4 {s4}")

        ok3, s3 = True, "LLM katmanı ölçülmedi (golge_llm kapalı)"
        if (ayarlar.get("genel") or {}).get("golge_llm"):
            ok3, s3 = katman3_llm_capraz(haber, ayarlar)
            if not ok3:
                gerekceler.append(f"K3 {s3}")
    except Exception as e:                             # noqa: BLE001
        # ⚠️ Gölge mod ASLA akışı bozmamalı: yayın kararı insanın,
        # bu yalnızca bir gözlem. Patlarsa sessizce "ölçülemedi" de.
        log.warning("gölge değerlendirme hatası: %s", e)
        return "olculemedi", f"{type(e).__name__}"

    if gerekceler:
        return "reddeder", " · ".join(gerekceler)[:300]
    ek_not = "" if (ayarlar.get("genel") or {}).get("golge_llm") else " (K3 ölçülmedi)"
    return "gecer", f"dört katman da geçirirdi{ek_not}"

