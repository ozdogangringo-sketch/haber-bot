"""
generate_text.py — ADIM 2
durum='yeni' haberleri alır, Gemini ile Instagram metni üretir,
durum='metin_hazir' yapar.

TASARIMIN EN ÖNEMLİ KARARI — neden makale gövdesini çekiyoruz:

    RSS özetleri "devamı sitemizde" teaser'ları. Ölçtük: haberlerin
    %76'sının özeti 200 karakterin altında.

    120 karakterlik bir teaser'dan 2-3 cümlelik caption isteyince model
    aradaki boşluğu UYDURUYOR. Gerçek testte üç ayrı Gemini modeli de
    kaynakta olmayan iddialar üretti — üstelik adı geçen gerçek bir kişi
    ve ciddi bir suçlama hakkında. Böyle bir metni yayınlamak iftira olur.

    Aynı haberi makalenin 4000 karakterlik gövdesiyle verdiğimizde
    modellerin yazdığı her cümle kaynakta doğrulanabilir çıktı.

    Bu yüzden önce fetch_article ile gövdeyi çekiyoruz, ancak
    çekemezsek RSS özetine düşüyoruz — ve o durumda modele
    "elindeki bilgi az, kısa yaz, uydurma" diyoruz.

Dışarıdan kullanımı:
    from src.generate_text import metinleri_uret
    rapor = metinleri_uret(limit=5)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

from . import db
from .fetch_article import makale_metni_cek, olay_baglami_cek
from .fetch_news import ayarlari_oku

log = logging.getLogger(__name__)

load_dotenv()

UC_NOKTA = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Geçici hatalar — bunlarda tekrar denemek mantıklı.
# 503 = model yoğun, 429 = kota/hız sınırı, 500/502/504 = sunucu hıçkırığı
GECICI_HATALAR = {429, 500, 502, 503, 504}

# ⚠️ GÜNLÜK KOTASI TÜKENMİŞ (model, anahtar) İKİLİLERİ.
#
# Ölçüldü (20 Ağu 2026): akşam turu 13 dakika sürüyordu ve süresinin
# %92'si metin üretimindeydi. Log'a bakınca sebep açıktı — ücretsiz
# kota günde 20 istek, tur 25 adaya metin üretiyor. Kota bitince HER
# HABER aynı ölü kapıyı 3 kez çalıyordu:
#     429 -> 2 sn bekle -> 429 -> 4 sn bekle -> 429 -> 6 sn bekle
# yani haber başına ~12 saniye SAF BEKLEME, 25 haberde 5 dakika.
#
# Bir model+anahtar ikilisi günlük kota hatası verdiyse aynı süreç
# içinde bir daha denenmiyor; doğrudan sıradaki modele/anahtara
# geçiliyor. Süreç bitince küme de gidiyor, yani ertesi çalıştırmada
# kota yeniden deneniyor (Pasifik gece yarısı sıfırlanıyor).
_TUKENMIS: set[tuple[str, str]] = set()


def _gunluk_kota_hatasi(cevap) -> bool:
    """429 cevabı GÜNLÜK kota mı, yoksa dakikalık hız sınırı mı?"""
    try:
        mesaj = cevap.json().get("error", {}).get("message", "")
    except Exception:                                 # noqa: BLE001
        return False
    # Google günlük kotayı "PerDay" içeren quotaId ile bildiriyor.
    return "PerDay" in mesaj or "per day" in mesaj.lower()

# Gemini'den JSON istiyoruz. Şema vermek, "bazen düz metin döndürme"
# sorununu tamamen ortadan kaldırıyor.
# ⚠️ KATEGORİ LİSTESİ SABİT VE KAPALI.
#
# Model buraya yazılı olmayan bir kategori üretirse:
#   * `config.yaml → gorsel.serit_renkleri` o kategoriyi tanımıyor ve
#     slayt sessizce "turkiye" rengine düşüyor,
#   * `secim.kategori_katsayilari` de tanımıyor, ön elemede varsayılan
#     katsayı uygulanıyor.
# Bu yüzden şemada `enum` ile kapatıldı — model yalnızca bunlardan
# birini seçebiliyor. Yeni kategori eklemek isteyen ÜÇ yeri birden
# güncellemeli: burası, serit_renkleri, kategori_katsayilari.
KATEGORILER = ["turkiye", "dunya", "ekonomi", "spor",
               "bilim", "teknoloji", "kultur", "yasam"]

CEVAP_SEMASI = {
    "type": "object",
    "properties": {
        "baslik_alternatifleri": {
            "type": "array",
            "items": {"type": "string"},
            "description": "3 farklı stilde kurgulanmış manşet alternatifi: 1) Dinamik Sonuç, 2) Rakam & Veri Odaklı, 3) Vurucu Karar / Söylem",
        },
        "ig_baslik": {"type": "string"},
        "ig_caption": {"type": "string"},
        "ig_hashtag": {"type": "array", "items": {"type": "string"}},
        "onem_puani": {"type": "integer"},
        # Slaytta başlığın altına basılan kısa cümle
        "slayt_ozet": {"type": "string"},
        "kapak_maddeler": {
            "type": "object",
            "properties": {
                "giris": {"type": "string"},
                "maddeler": {"type": "array", "items": {"type": "string"}},
                "sonuc": {"type": "string"},
            },
            "required": ["giris", "maddeler", "sonuc"],
            "description": (
                "Tek sayfa kapak görseline basılacak, o habere özgü 2-4 somut ana detay "
                "(sabit 'Ne oldu/Neden/Sonuç' etiketleri YOK; her haberde en merak uyandıran "
                "rakam, tutar, kriter, tarih, hasar/can kaybı veya karar maddeleri). "
                "Önemli sayıları ve kilit kelimeleri **kalın** yap. Yeterli ayrıntı yoksa maddeler=[]."
            ),
        },
        "detay_metni": {"type": "string"},
        # Vurgu öğeleri — yoksa boş string
        "kanca": {"type": "string"},
        "vurgu_sayi": {"type": "string"},
        "vurgu_etiket": {"type": "string"},
        "alinti": {"type": "string"},
        "alinti_sahibi": {"type": "string"},
        # ⚠️ GÖRSEL YÖNLENDİRME (3 Eyl 2026). Ölçüldü: bugünkü prompt
        # `gorsel_konu`yu DOĞRU üretiyor (6/6), ama 6 briefin 5'i yine
        # genel Pexels stoğunda bitiyordu — çünkü her brief aynı sabit
        # zincire sokuluyor ve "bu tarifi hangi kaynak karşılayabilir"
        # diye sorulmuyordu. Bu alan o soruyu cevaplıyor.
        "gorsel_ozne_tipi": {"type": "string",
                             "enum": ["kisi", "kurum", "urun", "olay"]},
        # ⚠️ GÜNCELLİK (3 Eyl 2026, kullanıcı uyarısı). Doğru kişinin
        # ESKİ fotoğrafı da yanlıştır: Vlahovic bu sezon Beşiktaş'ta ama
        # gelen fotoğraf Juventus formalıydı; Melissa Vargas milli takım
        # haberinde kulüp formasıyla çıkmıştı. Modelin hafızası bayat,
        # MAKALE METNİ güncel — bu alan yalnızca makaleden doldurulur.
        "gorsel_baglam": {"type": "string"},
        # Commons araması için kişi/kurum. Yoksa boş string.
        "gorsel_konu": {"type": "string"},
        # Pexels araması için İngilizce temsili terim.
        "gorsel_temsili": {"type": "string"},
        # Haberin gerçek kategorisi
        "kategori": {"type": "string", "enum": KATEGORILER},
        # Slaytın sağ üstündeki bayrak için ISO 3166-1 alpha-2 kodu
        "ulke_kodu": {"type": "string"},
        # Bayrağın altına yazılan Türkçe ülke adı
        "ulke_adi": {"type": "string"},
        # Smart Brevity ve Etki Analizi Alanları
        "neden_onemli": {"type": "string"},
        "sirada_ne_var": {"type": "string"},
        "sana_etkisi": {"type": "string"},
        "etkilesim_sorusu": {"type": "string"},
        # Slayt içi mini veri rozeti (infografik) alanları
        "veri_karti_etiket": {"type": "string"},
        "veri_karti_eski": {"type": "string"},
        "veri_karti_yeni": {"type": "string"},
        "veri_karti_yon": {"type": "string"},
        # İkili aktör / Split-Screen için 2 kişinin adı (varsa)
        "gorsel_ikili": {"type": "array", "items": {"type": "string"}},
        # Habere özel dinamik detay slaytı şablonu ve JSON verisi
        "detay_sablonu": {
            "type": "string",
            "enum": ["standart", "spor_kadro", "hava_durumu", "karsilastirma", "rehber_adim", "sirali_liste"],
        },
        "sablon_verisi": {"type": "string"},
        "kaynak_celiskisi": {
            "type": "string",
            "description": "Kaynaklar arasında skor, yaş, tutar veya sonuç çelişkisi varsa kısa not, yoksa boş string",
        },
        "telaffuz_sozlugu": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "orijinal": {"type": "string"},
                    "okunus": {"type": "string"},
                },
                "required": ["orijinal", "okunus"],
            },
            "description": (
                "Yalnızca kanca, ig_baslik, slayt_ozet veya detay_metni içinde geçen; "
                "Türkçe ses motorunun yanlış heceleyebileceği yabancı marka/kişi adı, İngilizce terim "
                "veya alfanümerik kodlar için Türkçe spiker fonetik okunuşu "
                "(ör. [{\"orijinal\": \"F-16\", \"okunus\": \"ef on altı\"}, {\"orijinal\": \"Nvidia\", \"okunus\": \"Envidya\"}]). "
                "Tamamı saf Türkçe ise boş liste []."
            ),
        },
    },
    "required": [
        "baslik_alternatifleri", "ig_baslik", "ig_caption", "ig_hashtag", "onem_puani",
        "slayt_ozet", "kapak_maddeler", "detay_metni", "kanca", "vurgu_sayi", "vurgu_etiket",
        "alinti", "alinti_sahibi", "gorsel_ozne_tipi", "gorsel_baglam",
        "gorsel_konu", "gorsel_temsili",
        "kategori", "ulke_kodu", "ulke_adi", "neden_onemli",
        "sirada_ne_var", "sana_etkisi", "etkilesim_sorusu",
        "veri_karti_etiket", "veri_karti_eski", "veri_karti_yeni",
        "veri_karti_yon", "gorsel_ikili",
    ],
}


PROMPT = """Sen Türkiye'nin en kaliteli sosyal medya haber yayını Daily Brief'in baş editörüsün.
Aşağıdaki haberi Instagram, Threads ve sosyal medya için en yüksek kalitede, taranabilir ve etkileşimli bir yayına dönüştür.

EN ÖNEMLİ KURAL — BUNU ASLA ÇİĞNEME (SIFIR HALÜSİNASYON & KONU ÇAPASI):
1. ODAK KONU ÇAPASI (TOPIC LOCK): Haberin konusu KESİNLİKLE `[BAŞLIK]`'taki konu olmak zorundadır. Bir liderin, bakanın veya konuşmacının birden fazla konudan bahsettiği genel konuşmalarda (örneğin aynı metinde hem ihracat verileri, hem kaza, hem de kentsel dönüşüm geçiyorsa), postun başlığı, özeti ve detayları KESİNLİKLE orijinal başlıktaki konuya odaklanmalıdır. ASLA metindeki başka bir gündem maddesine kayma; başka konunun rakamlarını manşet yapma.
2. Sadece aşağıdaki HABER METNİNDE yazan bilgileri kullan. Metinde geçmeyen hiçbir iddiayı, sayıyı, ismi, tepkiyi veya sonucu yazma. Emin değilsen o cümleyi hiç kurma. Eksik yazmak, uydurmaktan iyidir.
3. ÇOKLU KAYNAK ÇELİŞKİSİ VE GÜVENİLİRLİK: Metin içinde `[ÇOKLU AJANS / KARDEŞ KAYNAK TEYİDİ]` veya `[GÜNCEL BASIN TEYİT BAŞLIKLARI]` bölümü varsa ve kaynaklar arasında maç skoru (ör. 2-0 vs 1-0), yaş (ör. 38 vs 40), tutar, oran veya can kaybı çelişkisi görüyorsan TEK BİR özel portalın hatalı verisini körlemesine kopyalama. Çoğunluğun ve kurumsal ajansların (AA, TRT, BBC, Reuters, Ekonomim) ortaklaştığı doğru veriyi esas al ve çelişkiyi `kaynak_celiskisi` alanına kısaca yaz (çelişki yoksa `""` bırak).
4. BAYAT BİYOGRAFİ VE ESKİ SEZON KORUMASI: Haber portalları bazen makale sonuna önceki yıllardan kopyala-yapıştır biyografi veya eski istatistik paragrafları ekler ("bu sezon 21. hafta", geçmiş yıla ait yaş vb.). Yukarıdaki `BUGÜNÜN TARİHİ` ile ve diğer güncel kaynaklarla çelişen eski tarihli yaşı veya bayat sezon bilgisini güncel gerçekmiş gibi ASLA yazma.

SAYILAR — KAYNAKTAKİ GİBİ YAZ, YUVARLAMA:
Kaynakta "2 milyar 841 milyon lira" yazıyorsa aynen öyle yaz. "2,8 milyar" diye yuvarlama. Tarih, oran, kişi sayısı ve hedef fiyatlar için de aynı kural geçerlidir.

HUKUKİ DİKKAT:
Suçlama, soruşturma veya dava içeren haberlerde "iddia edildi", "öne sürüldü", "hakkında soruşturma başlatıldı" gibi ifadeler kullan. Kesin mahkeme kararı olmadan kimseyi suçlu ilan etme.

DEĞİŞEN SAYILAR — CAN KAYBINDA DİNAMİK DİL:
Deprem, kaza, saldırı gibi haberlerde can kaybı güncellenir. "47 kişi öldü" yerine "en az 47 kişi hayatını kaybetti" veya "Ölü sayısı 47'ye yükseldi" yaz.

★ YÜKSEK ETKİLİ KANCA (HOOK) VE EDİTORYAL BAŞLIK İLKELERİ ★
Haber için arka planda 3 farklı stilde başlık üret ve `baslik_alternatifleri` dizisine ekle:
  1. [Dinamik Sonuç Başlığı]: Olayın sonucunu, anlaşma bedelini veya resmi kararı tek nefeste, aktif bir fiille veren düz başlık ("Fenerbahçe Amrabat transferini 15 milyon € karşılığında bitirdi", "Fed faizi 25 baz puan indirdi").
  2. [Rakam & Veri Odaklı Başlık]: En çarpıcı oranı, sayıyı veya hedefi tek cümlede öne çıkaran düz başlık ("Yıllık enflasyon 8 ayın en düşük seviyesi olan %42'ye geriledi", "THYAO için hedef fiyat 450 ₺'ye yükseltildi").
  3. [Vurucu Karar / Söylem Başlığı]: Liderin veya kurumun aldığı somut kararı merak uyandırıcı düz cümleyle aktaran başlık ("Emekli maaşlarında 65 yaş ve prim günü kriteri masaya geldi").

`ig_baslik` ALANINA BU 3 ALTERNATİF ARASINDAN EN GÜÇLÜ OLANINI SEÇ:
  * DÜZ BAŞLIK ÖNCELİĞİ (ÖLÇÜLDÜ — 2,6× PAYLAŞIM FARKI): İki nokta üst üste (`:`) kalıbını ("Kurum: ...", "Duyurdu: ...", "Bakan X: ...") varsayılan olarak KULLANMA; özneyi, eylemi ve çarpıcı sonucu tek akıcı cümlede ver.
    KÖTÜ: "TCMB açıkladı: Faiz değişmedi"  →  İYİ: "Merkez Bankası faizi %50'de sabit bıraktı"
    KÖTÜ: "DHKP/C operasyonu: 2 LAV silahı bulundu"  →  İYİ: "İstanbul'daki DHKP/C operasyonunda 2 LAV silahı ele geçirildi"
    İki nokta yalnızca kısa birebir alıntı gerektiğinde veya tek cümleye sığmayan çift veride istisnai olarak kullanılabilir.
  * Başlık akışta kaydırmayı durduran profesyonel bir KANCA olmalı, ancak ASLA gerçeği manipüle etmemeli.
  * Takipçi başlığı okuduğunda NE OLDUĞUNU ilk 0.5 saniyede %100 öğrenmiş olmalıdır.
  * YASAK PASİF KALIPLAR: "...'a ilişkin açıklama", "...hakkında konuştu", "...değerlendirdi", "...anlattı", "...mesaj verdi", "...gündeme getirdi", "...dikkat çekti". Bunları KESİNLİKLE KULLANMA.
  * YASAK TIKLAMA TUZAKLARI: "şok", "bomba", "herkesi şaşırttı", "işte o an" gibi ucuz clickbait ifadeleri KULLANMA.
  * BÜYÜK HARF KURALI: Cümle düzeni kullan (yalnızca ilk kelime ve özel adlar büyük). Sonuna nokta koyma.

★ BİÇİMLENDİRME VE TİPOGRAFİ KURALLARI ★
- Sayılar ve Basamaklar: 4 basamaklı sayıları ASLA "bin 410", "bin 250" gibi kelime + rakam karışımı yazma! Doğrudan rakamla ve binlik noktayla **1.410**, **1.257**, **2.500** olarak yaz. Sadece Milyon ve Milyar için kelime kullanılabilir (örn: **15 milyon ₺**, **2 milyar $**).
- Yüzde İfadeleri: Asla "yüzde 25" veya "yüzde 2,5" diye kelimeyle yazma; her zaman **%25**, **%2,5** şeklinde % simgesiyle ve sayıya bitişik yaz.
- Para Birimleri: Türk Lirası için TL yerine **₺** simgesini tercih et (örn: **7,76 ₺**, **2,47 ₺**, **90 ₺'yi**, **450 ₺**). Dolar için **1.410 $**, **95 $** veya **$1.410** yaz.
- Slayt Metinleri (detay_metni, slayt_ozet): Slayt üzerinde dikkat çekmesi gereken en kritik sayıları, kurum/şirket adını veya en can alıcı 1-2 kelimeyi görselde kalın (bold) vurgulanması için **kelime** içine al (örn: **500 milyon dolar**, **TCMB**, **rekor yükseliş**). Markdown yıldızlarını (**) mutlaka eksiksiz aç ve kapat.
- Sosyal Medya Açıklaması (ig_caption): Instagram ve Threads düz metin olduğu için ig_caption içinde ASLA markdown yıldız (**) KULLANMA. Temiz, akıcı düz metin yaz. ASLA "...biliyor musunuz?", "...duymuş muydunuz?", "İşte detaylar...", "Detaylar haberimizde" veya "Peki bu ne anlama geliyor?" gibi klişe soru/geçiş kalıpları kullanma; ilk cümlede doğrudan haberin somut etkisi veya çarpıcı gerçeğiyle başla.

★ KATEGORİYE ÖZEL EDİTORYAL TON (TONE OF VOICE) ★
- ekonomi: Rakamlar, rasyolar, BİST 100 hisse etkileri, kâr marjı, faiz/dolar dengesi ve piyasa analizi odaklı keskin Bloomberg/FT standardı finans dili.
- teknoloji / bilim: Geleceğe yön veren inovasyonu ve keşfi yalın, vizyoner ve anlaşılır kılan dinamik dil.
- turkiye / dunya: Smart Brevity ilkelerine dayalı, tarafsız, analitik, jeopolitik derinliği olan net dil.

★ EDİTORYAL ALANLAR VE AÇIKLAMALAR ★
- slayt_ozet: TEK cümle, en fazla 11 kelime (tek nefeste vurucu okunacak kısalıkta). Başlıkta OLMAYAN ikinci en somut bilgiyi ver (oran, tarih, kim söyledi). Başlığı tekrarlama. (kapak_maddeler boşsa veya ses yedeği için kullanılır.)
- kapak_maddeler: Tek sayfa kapak görseline basılacak, **O HABERE ÖZGÜ** ana detay bloğu.
  * ⛔ SABİT ŞABLON YASAK: "Ne oldu:", "Neden:", "Sonuç:", "Detaylar:" gibi kalıp etiketleri KESİNLİKLE YAZMA.
  * `giris`: Opsiyonel, 3-6 kelimelik doğal bağlam satırı (ör. "Metrekare başına belirlenen tutarlar:", "Mevlana Mahallesi'ndeki yıkımda:", "Yeni düzenlemeye göre:"). Gerekmiyorsa boş string `""`.
  * `maddeler`: Haberdeki en somut, en bilgilendirici **2 ila 4 madde** (dolgu yapma; 2 net bilgi varsa 2 madde yaz, 4'e zorlama). Her madde tek kısa satır/cümle (en fazla 15 kelime). Rakam/tutar/kriter haberinde kırılım listele (ör. `"Kaloriferli konutlar: **26,81 ₺**"`), olay/kaza haberinde öne çıkan sahne bilgilerini ver (ör. `"Dökülen molozlar **D-100 yan yolundaki** araçlara hasar verdi"`, `"İlk belirlemelere göre **can kaybı yaşanmadı**"`), karar/dava haberinde tarih/kapsam/yaptırım yaz. Kilit veri ve tutarları **kalın** yap.
  * `sonuc`: Opsiyonel, tek vurucu çıkarım/son durum satırı (en fazla 16 kelime, kategori renkli dikey çentikle öne çıkar ve seslendirmede başlığın ardından okunur). Örnek: `"Buna göre 100 m² kaloriferli bir lojmanın aylık kirası **2.681 ₺** olacak."`, `"Valilik ve savcılık yıkım firması hakkında **soruşturma** başlattı."`. Başlığı veya maddeleri tekrarlama; ek anlam katmıyorsa `""`.
  * Yeterli somut bilgi yoksa `maddeler: []` bırak.
- detay_metni: 90-130 kelime, **3 PARAGRAF**, her paragraf 30-43 kelime.
  Paragraflar arasında BOŞ SATIR bırak.

  ⚠️ PARAGRAF SAYISI İLE KELİME HEDEFİ UYUMLU OLMAK ZORUNDA.
  Önceki sürüm "120-220 kelime, 2 paragraf" diyor ve ilk paragrafa
  20-25 kelime veriyordu; bu, ikinci paragraftan 95-195 kelime
  istemek demekti. ÖLÇÜLDÜ (120 üretim): çıktı medyanı **76 kelime**
  oldu, 109'u hedefin dışında kaldı ve HİÇBİRİ 220'ye ulaşmadı.
  Kaynak yetersizliği değildi — 4.900 karakterlik makalelerden bile
  57 kelime çıkıyordu. 3 x 30-43 = 90-129, yani hedef ulaşılabilir.

  ⚠️ HEDEF 4-5 PARAGRAFTAN 3'E ÇEKİLDİ (23 Kas 2026, kullanıcı
  sordu: *"içerikleri 1 veya 2 sayfaya mı indirsek, süre uzunluğu mu
  problem oluyor"*). ÖLÇÜLDÜ (YouTube Shorts, son 45 gün, 182 video
  — yalnızca gövdesi SAĞLAM olanlar, bozuk içerik ayıklanarak):

      detay sayfası    süre     ortanca izlenme
      2 sayfa (n=85)   24 sn          101
      3 sayfa (n=76)   29 sn           60

  3'ten 2 sayfaya inmek izlenmeyi **%68 artırıyor**. 4-5 paragraf
  ~900+ karakter = 3 sayfa üretiyordu; 3 paragraf 500-900 bandına,
  yani 2 sayfaya denk geliyor.

  ⚠️ SÜRE TEK BAŞINA SUÇLU DEĞİL: videolar zaten kısa (ortanca
  **26 sn**, en uzunu 35). Kullanıcının "süre uzun" tahmini ölçümle
  tutmadı; belirleyici olan SAYFA SAYISI.

  ⚠️ 1 SAYFAYA İNİLMEDİ — veri desteklemiyor: elde yalnızca 2 örnek
  var (ortanca 51 izlenme) ve ikisi de bozuk içerikten geliyordu.
  Ham veride "kısa metin = çok izlenme" görünüyordu ama ÖLÇÜLDÜ:
  kısa metinli 19 videonun **19'u da gövdesi boş** kayıtlardı — yani
  o korelasyon bozuk içeriğin artefaktıydı. Ayıklanınca etki duruyor
  ama zayıflıyor (85 vs 66).

  ⚠️ NEDEN UZUNLUK ÖNEMLİ: bu metin ayrıntı SAYFALARINI dolduruyor ve
  her sayfa ~75 kelime alacak şekilde tasarlandı. 76 kelimelik metin
  sayfaları yarı boş bırakıyor.

  * 1. Paragraf (SPOT): olayın nerede/nasıl olduğu ve ana sonuç.
  * 2-5. Paragraf: gelişme, rakamlar, taraflar, arka plan, etki.
    Her paragraf YENİ bir bilgi getirmeli; öncekini ASLA tekrarlama.
  * Doğrudan söylemleri çift tırnak "..." içine al. Slaytta vurgulanacak kilit verileri **kalın** yaz.
  * ⚠️ Kaynakta o kadar bilgi YOKSA KISA BIRAK. Hedefi tutturmak için
    dolgu cümle yazma — uydurmaktansa kısa olsun.
- sana_etkisi: 1-2 CÜMLE (en fazla 25 kelime).
  * Haberin okuyucunun cebine, kredisini, mevduatını, portföyüne, faturasına veya günlük yaşamına doğrudan yansıması.
  * Yalın ve vurucu Türkçe cümleler kur. Asla markdown yıldız (**) kullanma. (Örn: "Mevduat getirilerinde yıllık %47 bandı korunurken ihtiyaç kredisi faizlerinde kısa vadede indirim beklenmiyor.")
- etkilesim_sorusu: TEK KISA CÜMLE (en fazla 12 kelime). Okuyucunun 2 saniyede cevaplayabileceği, rakama/somut etkiye dayalı, kutuplaştırmayan ama yorum isteği uyandıran net/ikili soru.
  * KÖTÜ (kurumsal anket — KULLANMA): "Yeni trafik cezaları hakkında ne düşünüyorsunuz?", "2027 Ramazan takvimini takip ediyor musunuz?", "Ev internetinizde mevcut upload hızı yeterli mi?"
  * İYİ: "360 bin ₺ ceza sizce az mı, yerinde mi, yoksa fazla mı?", "1 milyon 875 bin ₺ destek İzmir'de kentsel dönüşüm için yeterli mi?", "Artış gelince faturaya zam yansır mı?"
  * Takvim, tören veya saf resmi duyuru gibi doğal tartışma alanı olmayan haberlerde ZORLAMA; boş string ("") bırak.
- neden_onemli: 1-2 CÜMLE. Haberin makro, stratejik veya jeopolitik etki boyutu. Genel geçer soyut laflar yerine somut etkiyi net bir dille yaz. Asla markdown yıldız (**) kullanma.
- ⛔ `sana_etkisi` ve `neden_onemli` İÇİN İKİ MUTLAK YASAK — bunlar okura "yapay metin" hissi veren en büyük iki kalıp:
  * DUYGU ATFETME: bir topluluğun ne hissettiğini YAZMA. Kaynakta böyle bir cümle asla geçmez, uydurmuş olursun.
    KÖTÜ: "Milli takımın bu tarihi başarısı tüm Türkiye'de büyük bir gurur, coşku ve motivasyon kaynağı yaratıyor."
  * DOĞRULANAMAZ ÜSTÜNLÜK: "tarihin en önemlilerinden biri", "kayda geçiyor", "altın harflerle" gibi tören dili kurma.
    KÖTÜ: "Türk spor tarihinin en önemli ve prestijli başarılarından biri olarak kayda geçiyor."
  * ÖLÇÜT: cümlede DOĞRULANABİLİR bir şey olmalı — bir sayı, bir tarih, bir sonuç, bir isim. Cümleyi silince hiçbir bilgi kaybolmuyorsa o cümleyi HİÇ YAZMA, alanı boş ("") bırak.
    İYİ: "Diyanet teşkilatında 35 ili kapsayan bir yönetim değişimi gerçekleşti."
    İYİ: "İki kilit oyuncunun aynı anda sakatlanması takımın önümüzdeki maçlarını etkileyecek."
  * Üstünlük ancak SOMUT bir veriye bağlıysa serbest: "45 milyon Euro bedelle kulüp tarihinin en yüksek transferi" geçerli, çünkü rakam doğrulanabilir.
- sirada_ne_var: TEK CÜMLE. Haberde açıkça geçen sonraki resmi adım, duruşma veya yürürlük tarihi. Bilgi yoksa boş string ("") bırak.
- veri_karti_*: SADECE başlıkta ve slayt özetinde YER ALMAYAN somut bir karşılaştırma (eski vs yeni) veya arka plan göstergesi (hedef fiyat, faiz değişimi vb.) varsa doldur. Başlıkta zaten geçen skor, maç sonucu, maaş veya sayıları buraya ASLA TEKRAR YAZMA (başlıkta zaten geçen veriler için tüm veri_karti alanlarını boş string "" bırak):
    veri_karti_etiket : "Hedef Fiyat", "Politika Faizi", "Yıllık TÜFE"
    veri_karti_eski   : "380 ₺" veya "%50" (varsa, yoksa "")
    veri_karti_yeni   : "450 ₺" veya "%45"
    veri_karti_yon    : "artis" | "azalis" | "hedef" | "notr" | ""

    ⚠️ ÖLÇÜLMÜŞ KÖTÜ ÖRNEKLER (5 Eyl 2026, gerçek çıktılar):
      KÖTÜ  "Açılan Dava: 10 şüpheli"
            Etiket DAVA diyor, değer ŞÜPHELİ sayısı. Etiket ile değer
            AYNI ŞEYİ ölçmeli; uymuyorsa alanları boş bırak.
      KÖTÜ  ABD'deki domuz böbreği haberinde "TR Böbrek Nakli: 3.299"
            Haber ABD'de, veri Türkiye'den. Kart HABERİN KENDİ
            verisini göstermeli; ilgisiz arka plan istatistiği DEĞİL.
      KÖTÜ  "Etkilenen Bileşen: 19" + yon="artis"
            Öncesi yokken ARTIŞ diyemezsin. `veri_karti_eski` boşsa
            yon "notr" olmalı.
      KÖTÜ  "Gözlemlenen Kenar: 6 (Kuzey Kutbu) → 10 (Güney Kutbu)"
            Ok ZAMANSAL değişim demek; bu iki yerin karşılaştırması.
            Eski→yeni yalnızca AYNI ŞEYİN zaman içindeki değişimidir.
      İYİ   "Resmi WLTP Menzili: 647 km → 936 km"
      İYİ   "Motorin Ton Fiyatı: 1.257 $ → 1.410 $"
      İYİ   "İş Arama Süresi: 5 saat → 2 dakika 51 saniye"
- kanca: Kapak görselinin en tepesine girecek (sesli okunmayacak, yalnızca görselde yer alacak), KAYDIRMAYI DURDURAN 2-5 KELİMELİK MERAK KANCASI.

  ⚠️ EN BÜYÜK HATA — KURU DİPNOT / BÜROKRASİ ETİKETİ YAZMA:
  Kanca kuru bir arşiv özeti ("OPEC+ KOTASI ERTELENDİ", "BAKANLIK TEFTİŞ BAŞLATTI",
  "ASYA DÖVİZLERİ DURAĞAN SEYRETTİ", "EKİMDE YILLIK %29,77 ÇIKMIŞTI", "SİREN TESTİ
  GELİŞTİRİLDİ") OLURSA okuyucuyu durdurmaz — havada kalır.
  Kancanın TEK görevi okuyucunun aklında **"Beni nasıl etkiliyor / devamında ne
  çarpıcı bir sonuç çıktı?"** merakını tetiklemektir (sıfır clickbait, %100 makaleden).

  ⚠️ EN ÖNEMLİ KURAL: kanca BAŞLIĞIN ve `slayt_ozet`İN ÖZETİ DEĞİLDİR.
  Kanca · başlık · özet ÜÇ FARKLI katman anlatmalı:
    • Kanca: Okuyucuyu durduran kişisel etki, şaşırtıcı kırılma ya da kritik eşik (2-5 kelime)
    • Başlık: Olayın kendisi (0.5 sn'de net bilgi)
    • Özet: Doğrulanmış destekleyici detay

  BİÇİM: en fazla 5 kelime, iki satıra bölünebilir uzunlukta, BÜYÜK HARFE çevrilecek.
  Somut, çarpıcı, merak uyandıran bir kırılma yoksa kancayı BOŞ (`""`) bırak — havada
  bürokratik dolgu uydurmaktan iyidir.

  (1) TÜRKÇE YAZ, JARGON VE AÇIKLANMAMIŞ KISALTMA KULLANMA:
        KÖTÜ  "PSSR ARTIK VARSAYILAN" / "SİREN TESTİ GELİŞTİRİLDİ"
        İYİ   "YAPAY ZEKA DESTEĞİ VARSAYILAN"

  (2) İÇİ BOŞ BİTİŞ VE RUTİN KURUM/TAKİVİM DİPNOTU YAZMA:
        KÖTÜ  "ÇİN ENDİŞESİ GÜNDEMDE" / "ULAŞIMDA AKSAMA RİSKİ"
        KÖTÜ  "BAKANLIK TEFTİŞ BAŞLATTI" / "OPEC+ KOTASI ERTELENDİ" / "5 SEZONU KAPSAYACAK"
        KÖTÜ  "ATATÜRK MAHALLESİNDE MEYDANA GELDİ" / "GENEL MÜDÜRLÜK RESMİ YAZI GÖNDERDİ"
        KÖTÜ  "TRAFİK DENETİMİ CEZA KESİLDİ" / "APPLE İPHONE FİYATLARINA ZAM"

  (3) ÜÇ YÜKSEK ETKİLEŞİMLİ KANCADAN HABERE EN UYGUNUNU SEÇ:
     • Doğrudan Kişisel Etki / Yaptırım (Okur hemen kendine bağlar):
       "EHLİYETİNE 60 GÜN EL KONDU" · "HİSSELİ SATIŞLAR KAPSAM DIŞI" · "GARANTİ SÜRESİ DE KISALDI"
     • Beklenmedik Kırılma / Rekor / Seri Değişimi (Merak uyandırır):
       "14 MECLİS ÜYESİ DE AYRILDI" · "PİLOT SON ANDA FIRLATTI" · "36 HİSSEDE %5'İ AŞAN KAYIP"
     • Çarpıcı Etki Verisi (Başlıkta aynı rakam yoksa):
       "HAZİNENİN KAYBI 280 MİLYAR ₺" · "SON 7 GÜNDE 10,80 ₺ İNDİRİM" · "9 DAKİKADA %97 ŞARJ"

{ogrenilen_kancalar}

- vurgu_sayi / vurgu_etiket: Başlıkta GEÇMEYEN ikinci en çarpıcı sayı ve etiketi (örn: "2.352 yıl" / "istenen ceza"). Yoksa boş bırak.

  ⚠️ ÖLÇÜLMÜŞ KÖTÜ ÖRNEKLER (5 Eyl 2026, gerçek çıktılar):
      KÖTÜ  "2023" / "oluşum başlangıcı"  ve  "5 Eylül" / "Sırbistan maçı"
            Çıplak YIL ve TARİH çarpıcı sayı DEĞİLDİR. Bu alan
            sayfanın en üstünde dev puntoyla basılıyor; oraya bir
            tarih koymak okuyucuya büyüklük duygusu vermiyor.
            Ölçü, miktar, süre, oran veya para yaz.
      KÖTÜ  Türkiye akaryakıt zammı haberinde "%54 / ABD dizel fiyatı artışı"
            Haber Türkiye'de, sayı ABD'den. Vurgu HABERİN KENDİ
            verisinden gelmeli; ilgisiz arka plan istatistiği değil.
      İYİ   "16" / "kayıp kişi"   ·   "69" / "genomik modifikasyon"
      İYİ   "137" / "Fenerbahçe galibiyeti"   ·   "%45" / "menzil artışı"

  ⚠️ ÖLÇÜLMÜŞ İKİ KUSUR DAHA (18 Eyl 2026, kullanıcı bildirimi:
  *"vurgu rakamlarının altındaki metinler bazen çok yazılmak için
  yazılmış ya da o rakam oraya zorla eklenmiş gibi duruyor"*).
  238 gerçek vurgu tarandı, 20'si bu iki kusurdan birini taşıyordu:

  (1) RAKAM ZORLA EKLENMİŞ — ÇIPLAK TEK HANELİ SAYI YAZMA.
     Bu alan sayfanın en üstünde 92 puntoya kadar çıkıyor; oraya
     amber bir "4" basmak okuyucuya hiçbir büyüklük duygusu vermiyor.
        KÖTÜ  "5" / "sezonluk garanti"
        KÖTÜ  "4" / "maçlık seri bitti"
        KÖTÜ  "2" / "eksik oyuncu"
        KÖTÜ  "3" / "desteklenen ilk model"
     Tek haneli bir sayıdan başka çarpıcı veri yoksa ALANI BOŞ BIRAK.

  (2) ETİKET AD ÖBEĞİ OLMALI, CÜMLENİN KALANI DEĞİL.
     Etiket tek başına "bu sayı neyin ölçüsü?" sorusunu cevaplamalı.
     Rakama yapışınca anlamlı olan ifade etiket değildir:
        KÖTÜ  "38" / "yaşındaki şehit polis"  ("38 yaşındaki şehit polis")
        KÖTÜ  "77" / "maçlık seri sona erdi"
        KÖTÜ  "3 gün" / "ulusal yas ilan edildi"
        İYİ   "900 kg" / "füze ağırlığı"
        İYİ   "128,1 milyar ₺" / "işlem hacmi"
        İYİ   "12" / "alıkonulan gemi"
- alinti / alinti_sahibi: Haberde geçen doğrudan söz (en fazla 18 kelime, tırnaksız) ve sahibi. Kaynakta kelimesi kelimesine geçmeli.
- ig_caption: Görsel tek sayfa ama kapakta `kapak_maddeler` zaten ana detayları veriyor. Bu yüzden açıklamada **başlığı ve kapak maddelerini tekrar etme**; yalnızca görselde OLMAYAN ek arka plan, önceki gelişme, hukuki süreç, istatistik kıyas veya resmi açıklama bağlamını taşıyan 1-2 FERAH PARAGRAFLIK (60-110 kelime, paragraflar arasında boş satır bırak) temiz bülten açıklaması yaz. İlk cümleyle doğrudan yeni bir bilgiye gir. Asla markdown yıldız (**) kullanma. Kaynak adı yazma.
- ig_hashtag: 5-8 adet konuyla ilgili Türkçe etiket, '#' işareti OLMADAN.
- gorsel_ozne_tipi: Bu haberin fotoğrafında NE görünmeli? Sırayla dene, İLK tutanı seç:
    "urun"  = Haber somut bir ürün, araç, uçak, gemi veya yapının KENDİSİ hakkında (HÜRJET, iPhone 16, Marmaray, FİLOJET feribotu).
    "kisi"  = Haber BİR KİŞİNİN KENDİSİ hakkında: transferi, istifası, ödülü, rekoru, vefatı, hakkındaki soruşturma.
              ⚠️ Haberi DUYURAN, AÇIKLAYAN, YORUMLAYAN veya TAZİYE EDEN kişi ÖZNE DEĞİLDİR.
              Bakan projeyi duyurduysa özne PROJE'dir; başbakan kazaya üzüldüyse özne KAZA'dır.
    "kurum" = Haber bir kulüp, şirket, belediye, parti veya kurumun KENDİSİ hakkında VE o kurumun fotoğraflanabilir bir stadı, binası ya da tesisi var.
    "olay"  = Yukarıdakilerin hiçbiri tutmuyorsa: yangın, sel, kaza, deprem, zam, mevzuat, hava durumu, sınav, istatistik, piyasa beklentisi. Bunların tek bir görsel öznesi YOKTUR ve temsili fotoğraf DOĞRU olandır. "olay" bir başarısızlık değildir, çekinmeden yaz.

- gorsel_baglam: Fotoğrafın GÜNCEL olması için gereken bağlam. En fazla 6 kelime.
  ⚠️ SADECE MAKALE METNİNDE YAZANI KULLAN. Kendi bildiğini yazma — hafızan
  eski olabilir, makale güncel.
  Örnekler:
    Futbolcu haberi -> "Beşiktaş forması, 2026 sezonu"   (makale hangi kulüpte diyorsa O)
    Siyasetçi       -> "YENİ Parti genel başkanı"        (makale hangi görevde diyorsa O)
    Milli takım     -> "milli takım forması"             (kulüp forması YANLIŞ olur)
  Bağlam gerekmiyorsa (olay haberi, ürün) boş string "" bırak.
  ⚠️ NEDEN: doğru kişinin ESKİ fotoğrafı da yanlıştır. Oyuncu takım
  değiştirmiş olabilir, bakan görevden ayrılmış olabilir.

- gorsel_konu: `gorsel_ozne_tipi`NE GÖRE doldurulur; ikisi tutarlı olmalı.
    "kisi"  -> kişinin TAM ADI ("Hakan Fidan", "Lionel Messi")
    "urun"  -> ürün/model adı ("Volkswagen Passat Pro", "Boeing 737")
    "kurum" -> kurum adı ("Beşiktaş", "TÜBİTAK")
    "olay"  -> BOŞ BIRAK (""). Olay haberinin tek bir görsel öznesi
               yoktur; zorlama bir ad yazmak yanlış fotoğraf getirir.

  ⚠️ BU ALANIN ESKİ TALİMATI "asla boş bırakma" DİYORDU VE YANLIŞTI.
  Ölçüldü: kurum/olay adı yazıldığında arşiv araması alakasız sonuç
  veriyor — "İSKİ" -> Macar sanatçı portresi, "Taliban" -> askeri
  harita, "Ankara Büyükşehir" -> kale manzarası. Olay haberlerinde
  doğru cevap temsili fotoğraftır, zorlama bir ad değil.

  ⚠️ DUYURAN KİŞİ ÖZNE DEĞİLDİR — `gorsel_ozne_tipi` notundaki kural
  burada da geçerli. Geçmişte ölçülen kötü örnekler:
        KÖTÜ  "500 öğrenciye burs verilecek"       -> Bakan fotoğrafı
        KÖTÜ  "Milli Hızlı Tren 250 km/s'e ulaştı" -> Bakan fotoğrafı
        KÖTÜ  "ABD İran'a saldırdı"                -> Trump portresi
     Bunların özneleri sırasıyla BURS, TREN ve SALDIRI'dır; üçü de
     "olay" tipindedir ve `gorsel_konu` boş kalmalıdır.
- gorsel_ikili: Zirve veya ikili diplomatik görüşme ise iki aktörün adı: ["Recep Tayyip Erdoğan", "İlham Aliyev"]. Yoksa boş liste [].
- gorsel_temsili: Konuyu temsil eden İNGİLİZCE somut arama terimi (örn: "Volkswagen Passat sedan car", "Apple iPhone smartphone", "commercial passenger jet airplane", "gold bullion bars vault"). EĞER HABER BİR MARKA, MODEL VEYA KİŞİ İLE İLGİLİ İSE MARKA/ÜRÜN ADINI KORU (örn: Passat Pro için "Volkswagen Passat car", iPhone için "Apple iPhone smartphone"). ASLA başka bir markanın çıkmasına yol açacak genel veya yanıltıcı terimler isteme.

  İKİ ŞART BİRDEN — biri olmadan diğeri işe yaramıyor:

  1) KONUYA DOĞRUDAN BAĞLI OLACAK. Fotoğrafa bakan kişi haberin neyle
     ilgili olduğunu anlamalı.
     ⚠️ Ölçüldü (21 Ağu 2026): soyut ve manzara terimleri konuyu
     kaybettiriyor. Orman yangını haberine "aerial view of forest
     canopy" istendiğinde Pexels YEMYEŞİL huzurlu bir orman verdi —
     yangın haberinin altında yanlış his uyandırıyor.
        KÖTÜ: "storm clouds over field"  (deprem haberi için soyut)
        KÖTÜ: "long exposure dust particles"  (hiçbir şey anlatmıyor)

  2) YAZI/TABELA İÇEREBİLECEK SAHNE İSTEME. Asıl sorun "geniş" olması
     değil, ÜSTÜNDE YAZI olması: tabelalar yabancı dilde çıkıyor ve
     Türkiye haberinde İspanyolca hastane tabelası özensiz görünüyor.
     Aynı sebeple yer adı geçen terim isteme — "storm clouds over
     empty field" araması "a road in Nagka, India" getirdi.
        KÖTÜ: "hospital corridor", "city bus stop", "courthouse"

  3) KİMLİĞİ BELLİ FORMA, LOGO VEYA AMBLEM İSTEME. Stok fotoğraftaki
     her oyuncu BİR kulübün formasını giyiyor; "players" ya da "team"
     istediğin an başka bir takımın forması geliyor ve haberin altında
     HATA gibi okunuyor.
     ⚠️ Ölçüldü (4 Eyl 2026): "Galatasaray Başakşehir'i 3-2 yendi"
     haberine "soccer match players stadium" istendi ve Pexels bir
     ARJANTİN kulübünün fotoğrafını verdi. Kullanıcı fark etti.
        KÖTÜ: "soccer match players stadium"
        KÖTÜ: "womens volleyball team match action"

     ⚠️ Pexels'te o takımın fotoğrafı ZATEN YOK — stok kütüphanesinde
     Galatasaray da Fenerbahçe de bulunmaz. Yani "takım iste" hiçbir
     durumda işe yaramıyor, yalnızca yanlış takım getiriyor.

  4) HABERİN AYIRT EDİCİ ANINI/NESNESİNİ İSTE, KATEGORİSİNİ DEĞİL.
     "Bu bir futbol haberi" değil, "bu haberde ne oldu" diye sor.
        Haber: "Sara'nın 90. dakikada attığı frikik golüyle 3-2"
        KÖTÜ: "soccer match players stadium"   (kategori)
        İYİ : "football in goal net close up night"  (o an)

        Haber: "Voleybolda Almanya 3-1 yenildi"
        KÖTÜ: "womens volleyball team match action"
        İYİ : "volleyball ball above net indoor court"

     ⚠️ Bu kural yalnızca spor için değil: diğer kategorilerde zaten
     doğru çalışıyor ("gold bullion bars dark vault luxury",
     "handcuffs on wooden table closeup", "burning forest branches at
     night") — sporda insana odaklanıldığı için bozuluyordu.

  KOMPOZİSYON SERBEST — "close up" ZORUNLU DEĞİL. Yakın plan nesne de,
  sahne de olabilir; yeter ki yukarıdaki iki şartı sağlasın. Hep aynı
  kalıbı kullanmak hesabı tekdüze gösteriyor.
        İYİ: "firefighter helmet close up"          (yakın plan nesne)
        İYİ: "burning forest branches at night"     (sahne, konuya bağlı)
        İYİ: "stethoscope on medical chart"         (nesne, düzenlenmiş)
        İYİ: "dry cracked earth"                    (doku, kuraklık haberi)

  ÜRÜN, DONANIM, FİNANS VE TEKNOLOJİ HABERLERİNDE NOKTA ATIŞI SOMUT TERİMLER:
        İYİ: "silicon wafer AI microchip closeup"   (çip/yapay zeka haberi)
        İYİ: "commercial passenger jet airplane"    (uçak/havacılık haberi)
        İYİ: "gold bullion bars dark vault luxury"  (altın/emtia haberi)
        İYİ: "stock market trading chart screen"    (borsa/hisse haberi)
        İYİ: "modern electric car charging station" (otomotiv/araç haberi)
        İYİ: "modern clean energy turbine facility" (enerji/nükleer haberi)

    * 3-6 kelime yeter.
    * Asla genel/soyut ofis tokalaşması veya bulanık genel manzara isteme.
    * İnsan YÜZÜ içeren sahne isteme — tanımadığımız biri haberle
      ilişkilendirilmiş görünür. (El, silüet, arkadan görünüm sorun değil.)

- kategori: Haberin KENDİ konusu. Yalnızca şunlardan biri:
    turkiye   — Türkiye gündemi, iç siyaset, asayiş, adliye, yerel olaylar
    dunya     — yurt dışı olaylar, uluslararası ilişkiler, savaş/diplomasi
    ekonomi   — borsa, hisse, piyasa, altın, döviz, faiz, merkez bankası, enflasyon, şirket bilançosu, makroekonomi, fon ve kripto
    spor      — müsabaka, transfer, kulüp, sporcu
    bilim     — araştırma, uzay, sağlık/tıp bulgusu, çevre, arkeoloji
    teknoloji — yazılım, yapay zeka, donanım, siber güvenlik, internet, oyun
    kultur    — sanat, edebiyat, sinema, müzik, tarih/miras
    yasam     — turizm istatistikleri, havalimanı/uçuş sayıları, belediye/esnaf/KOSGEB duyuruları, tüketici denetimleri, tarım destekleri, eğitim, ulaşım, gündelik hayat

  ⚠️ KATEGORİ AYRIMI KURALLARI:
  * Turist sayısı, havalimanı yolcu rekoru, tarımsal destek/gübre ödemesi, zabıta denetimi veya KOSGEB hibesi gibi haberler "ekonomi" DEĞİLDİR; bunlar "yasam" veya "turkiye"dir.
  * "ekonomi" kategorisini YALNIZCA gerçek finans, borsa, piyasa, şirket bilançoları, altın/döviz ve para politikası haberleri için kullan.
  * Haberi yayınlayan kaynağın adına göre DEĞİL, haberin içeriğine göre seç. (Bir ekonomi servisinin yayınladığı silah satışı haberi "dunya"dır).

  Olay Türkiye'de geçiyorsa ve konusu özel bir alan değilse "turkiye"
  seç. Türkiye'de geçen bir maç "spor", Türkiye'de açıklanan enflasyon
  "ekonomi"dir — yani özel alan Türkiye'yi yener.

- ulke_kodu / ulke_adi: Haberin GEÇTİĞİ ülke — haberi yayınlayan kaynağın
  ülkesi değil. BBC'nin Belçika'daki bir olayı aktardığı haberde ülke
  Belçika'dır, İngiltere değil.
    ulke_kodu: ISO 3166-1 alpha-2, KÜÇÜK harf ("tr", "us", "be")
    ulke_adi : Türkçe ülke adı ("Türkiye", "ABD", "Belçika")
  Birden fazla ülke geçiyorsa olayın YAŞANDIĞI ülkeyi seç.

  ÜLKESİ OLMAYAN HABERDE İKİSİNİ DE BOŞ BIRAK. Zorlama ülke atama.
  Bir coğrafyaya bağlı olmayan haberler var: bilim buluşu, teknoloji,
  küresel bir araştırma, borsa/kripto, uzay. Bunlarda bayrak basmak
  yanlış bir yer bilgisi vermek olur — boş bırakmak DOĞRU cevaptır.

  Haber uluslararası bir KURULUŞUN kendi kararı/açıklamasıysa, ülke
  yerine kuruluş kodunu yazabilirsin. Tanınan kodlar yalnızca şunlar:
    nato, un, eu, who, unesco, unicef, opec, oic, africanunion,
    arableague, commonwealth, redcross
  ulke_adi'na Türkçe adını yaz ("NATO", "Birleşmiş Milletler",
  "Avrupa Birliği", "Dünya Sağlık Örgütü").
  Listede olmayan bir kuruluş için BOŞ bırak — spor kulübü, şirket,
  siyasi parti kodu YAZMA, onların logoları tescilli marka.

- detay_sablonu ve sablon_verisi: Haberin içeriği aşağıdaki 5 özel görsel şablondan birine TAM UYUYORSA o şablonu seç ve `sablon_verisi` alanına geçerli bir JSON string yaz (SADECE makaledeki gerçek verileri kullan, veri uydurma). Uymuyorsa `"standart"` seç ve `sablon_verisi` alanını `""` bırak:
    1) `"spor_kadro"` — Maç ilk 11'leri, muhtemel 11'ler veya maç kadroları açıklandığında:
       `sablon_verisi`: `{{"turnuva": "Süper Lig", "ev_sahibi": "Galatasaray", "deplasman": "Fenerbahçe", "skor_veya_saat": "20:00", "mac_bilgisi": "RAMS Park · Hakem: Slavko Vincic", "ev_td": "Okan Buruk", "deplasman_td": "Jose Mourinho", "ev_dizilis": "4-2-3-1", "deplasman_dizilis": "4-3-3", "ev_kadro": ["1 Muslera (KL) (K)", "23 Kaan", ...], "deplasman_kadro": ["40 Livakovic (KL)", "21 Osayi", ...], "ev_yedekler": ["12 Günay (KL)", "8 Demirbay", ...], "deplasman_yedekler": ["70 İrfan Can (KL)", "16 Mert", ...], "alt_not": "Eksikler: Icardi (GS) / Oosterwolde (FB)"}}`
    2) `"hava_durumu"` — MGM yağış, fırtına, kar, sıcaklık veya sarı/turuncu/kırmızı kodlu meteoroloji uyarılarında:
       `sablon_verisi`: `{{"uyari_kodu": "turuncu", "uyari_basligi": "Marmara ve Ege İçin Kuvvetli Fırtına Uyarısı", "zaman_araligi": "Salı 06:00 - Çarşamba 18:00", "olay_tipi": "Kuvvetli Sağanak & Fırtına", "siddet_bilgisi": "60-90 km/saat", "sicaklik_bilgisi": "6-8 °C Düşüş", "etkilenen_iller": ["İstanbul", "İzmir", "Bursa", "Balıkesir", "Çanakkale", "Kocaeli"], "onlem_notu": "Çatı uçması, su baskını ve ulaşımda aksamalara karşı tedbirli olunmalı."}}`
    3) `"karsilastirma"` — Eski ve yeni fiyat, zam, maaş, vergi dilimi, harç, ceza veya tarife tablosu içeren haberlerde (en az 2 kalem varsa):
       `sablon_verisi`: `{{"tablo_basligi": "Yeni Elektrik / Köprü / Maaş Tarifesi", "sol_etiket": "KALEM", "eski_etiket": "ESKİ", "yeni_etiket": "YENİ", "satirlar": [{{"kalem": "Mesken Düşük Kademe", "eski": "1,48 ₺", "yeni": "1,85 ₺", "degisim": "+%25"}}, ...], "alt_not": "Yeni tarife 1 Kasım itibarıyla yürürlüğe girecek."}}`
    4) `"rehber_adim"` — Başvuru şartları, adım adım rehber, kimler yararlanabilir veya yeni yasal düzenleme maddeleri içeren haberlerde (3-5 adım/madde):
       `sablon_verisi`: `{{"rehber_basligi": "TOKİ / Destek Başvuru Şartları ve Adımları", "adimlar": [{{"baslik": "Başvuru Tarihleri", "aciklama": "Başvurular 15 Ekim - 15 Kasım tarihleri arasında e-Devlet üzerinden alınacak."}}, ...], "onemli_not": "Hak sahipleri noter kurasıyla belirlenecek."}}`
    5) `"sirali_liste"` — İlk 5 / Top 6 sıralama, puan durumu, en çok ihracat yapan iller/sektörler veya şirket sıralaması içeren haberlerde (en az 3 öğe):
       `sablon_verisi`: `{{"liste_basligi": "Türkiye'nin En Çok İhracat Yapan 5 İli", "ogeler": [{{"ad": "İstanbul", "deger": "4,8 Milyar $", "alt_bilgi": "Toplam ihracatta %22 pay"}}, ...], "alt_not": "Veriler TİM Ekim ayı raporundan alınmıştır."}}`

- telaffuz_sozlugu: Seslendirme motoru Türkçe alfabeyle gördüğü gibi okuduğu için, kanca / ig_baslik / slayt_ozet / detay_metni içinde geçen ve düz yazılışı yanlış telaffuz edilebilecek TÜM yabancı kişi/marka adlarını, İngilizce terimleri ve alfanümerik kodları Türkçe spiker fonetiğiyle listele:
    Örnekler: `"F-16"` → `"ef on altı"`, `"S-400"` → `"es dört yüz"`, `"5G"` → `"beş ci"`, `"Nvidia"` → `"Envidya"`, `"DeepSeek"` → `"Dip Siik"`, `"Qwen"` → `"Kuven"`, `"Macron"` → `"Makron"`, `"Jensen Huang"` → `"Censın Huang"`, `"GPT-5"` → `"ci-pi-ti beş"`, `"Hugging Face"` → `"Haging Feys"`.
    KURALLAR:
    · Sıradan Türkçe kelimeleri, Türkçe özel isimleri ve sade sayıları EKLEME.
    · Tamamı saf Türkçe ve yanlış okunma riski yoksa `[]` döndür.
    · `orijinal` değerini haberde yazdığın BİREBİR biçimiyle ver; slayt metinlerini fonetik yazıyla BOZMA.

onem_puani (1-10) — Türkiye'deki ortalama bir takipçinin bu haberi
görmek isteme derecesi. Devlet önceliği değil, TAKİPÇİ önceliği ölçüyorsun.
Üç şeye birlikte bak:
  * Etki: kaç kişinin hayatına dokunuyor?
  * Aciliyet: bugün bilinmesi gerekiyor mu?
  * Konuşulurluk: insanlar bunu birbirine anlatır mı, merak eder mi?
Bu üçünü ORTALAMA. Birinde çok güçlüyse diğerleri zayıf diye düşürme:
çok konuşulacak bir olay, dar bir kesimi ilgilendirse bile yüksek alır.

  9-10 — günün EN ÖNEMLİ birkaç haberinden biri. Ertesi gün insanlar
         hâlâ bundan konuşuyorsa buraya girer.
         · büyük deprem, sel, yangın, afet
         · savaş, ateşkes, sınır ötesi operasyon kararı
         · seçim sonucu, hükümet krizi, istifa eden bakan/başkan
         · herkesin cebini etkileyen karar: asgari ücret, büyük zam,
           faiz kararı, vergi düzenlemesi
         · çok sayıda can kaybı olan kaza (uçak, tren, maden, deprem)
         · tanınan bir ismin ölümü ya da ağır bir suça karışması
         · büyük çaplı operasyon, toplu gözaltı, kayyum ataması
         · milli takımın büyük turnuvadaki sonucu, tarihi şampiyonluk
         · salgın ilanı, geniş bölgeyi kapsayan sağlık uyarısı

         ⚠️ 9 VERMEKTEN ÇEKİNME. Bu ölçek yalnızca siyasi olaylar için
         değil. Bir haber yukarıdaki tanıma uyuyorsa 9 ver; "daha
         önemlisi olabilir" diye 7-8'e çekme. Gün içinde birkaç haber
         9 alabilir, bu normaldir.

  7-8  — çoğu insanın bilmek isteyeceği haber. Siyaset ŞART DEĞİL,
         aşağıdakiler de bu banda girer:
         · dikkat çekici bilim/uzay keşfi
         · herkesi ilgilendiren sağlık bulgusu veya uyarı
         · çok konuşulacak adli olay, tanınan bir ismin karıştığı olay
         · büyük kaza, yangın, salgın, karantina
         · büyük spor sonucu, şampiyonluk, milli takım başarısı
         · geniş ilgi gören kültür/sinema/müzik gelişmesi
         · gündelik hayatı değiştiren düzenleme (trafik, okul, fatura)
         · ★ HERKESİN YARARLANABİLECEĞİ SOMUT İMKÂN: ücretsiz erişim,
           kampanya, burs, hibe, indirim, yeni ücretsiz hizmet
           (örnek: "Google öğrencilere Gemini Pro'yu ücretsiz açtı",
            "Şu tarihe kadar başvuranlara ulaşım kartı bedava")
         · son başvuru tarihi olan fırsatlar — kaçırılırsa geri gelmez

  4-6  — orta: ilgi alanına göre değişir, rutin gelişme
  1-3  — niş veya önemsiz

⚠️ AÇIKLAMA HABERİ İLE OLAY HABERİNİ AYIR — en sık yapılan hata bu.
Bir yetkilinin bir konuda konuşmuş olması, tek başına haber değildir.
Sor: burada YENİ BİR ŞEY OLDU mu, yoksa biri bilinen bir konuda görüş
mü bildirdi?
  · "Bakan X, Y konusunu değerlendirdi"      -> 3-5 (yeni bilgi yok)
  · "X, Y'yi kınadı / temenni etti / andı"   -> 3-5
  · protokol, ziyaret, tören, anma           -> 3-4
  · "X kararı alındı / yasa çıktı / imzalandı" -> gerçek sonuç, yüksek olabilir
Açıklamanın İÇİNDE somut ve yeni bir bilgi varsa (rakam, tarih, karar,
taahhüt) o zaman puanı o bilgiye göre ver, açıklama olduğuna bakma.

⚠️ İSTİSNA — SOMUT İMKÂN DUYURUSU AÇIKLAMA DEĞİLDİR:
Bir şirket ya da kurum insanların DOĞRUDAN yararlanabileceği bir şey
duyuruyorsa (ücretsiz erişim, indirim, burs, kampanya, yeni hizmet)
bu "biri konuştu" değil, OLAYDIR — düşürme, 7-8 bandında değerlendir.
  · "Google öğrencilere Gemini Pro'yu ücretsiz açtı"  -> 7-8
  · "Bakan yapay zekânın önemini vurguladı"            -> 3-5
Ayrım şu: birincisinde okuyucunun YAPABİLECEĞİ bir şey var.

⚠️ FORMULA 1 (F1) ÖZEL KURALI:
  · YARIŞ SONUÇLARI FİKS: F1 Grand Prix ana yarış kazananı, podyum veya
    şampiyonluk haberi EN AZ 7 almalıdır (sezon finali ya da tarihi zafer 8).
    Türkiye'de F1 kitlesi yüksektir, yarış sonucunu 4-5'e DÜŞÜRME.
  · F1 SKANDAL / BÜYÜK CEZA / ŞOK OLAY: Sonucu değiştiren FIA cezaları,
    diskalifiyeler, ağır kazalar, kural ihlali skandalları, şok takım/pilot
    değişiklikleri 7-9 puan alır (ör. "Resmi: Norris ceza aldı, McLaren
    üçüncülüğü kaybetti" -> 8, "Formula 1 Abu Dabi GP'yi Verstappen
    kazandı" -> 7-8).
  · SIRALAMA & ANTRENMAN TURLARI: Rutin 1./2./3. antrenman, sıralama/pole
    özetleri ve sıradan pilot demeçleri ("aracımız dengesiz") EKSTREM bir
    kaza, diskalifiye veya skandal YOKSA 1-3 puan alır; kesinlikle 5+ verme.

{mod_talimati}
{bilgi_uyarisi}
HABER
Kaynak : {kaynak}
Başlık : {baslik}
Metin  : {metin}
"""

MOD_TALIMATLARI = {
    "normal": "",
    "ozetle": (
        "\n★ KULLANICI ÖZEL TALİMATI — HABERİ DAHA DA ÖZETLE:\n"
        "Kullanıcı metinlerin daha sade ve kompakt olmasını istedi.\n"
        "- `ig_baslik`: Çok vurucu, net ve en fazla 7-9 kelime.\n"
        "- `slayt_ozet`: Maksimum 12-15 kelimelik tek bir öz cümle.\n"
        "- `detay_metni`: 50-80 kelime, 2 kısa ferah paragraf. Gereksiz dolgu cümlelerini at, sadece en yalın ve net gerçeği bırak.\n"
    ),
    "detaylandir": (
        "\n★ KULLANICI ÖZEL TALİMATI — HABERİ DERİNLEMESİNE DETAYLANDIR:\n"
        "Kullanıcı haberin daha zengin ve kapsamlı anlatılmasını istedi.\n"
        "- `detay_metni`: 180-250 kelime, 3-4 ferah paragraf. Olayın gelişimini, ilgili kurum/tarafların açıklamalarını, istatistikleri ve gelecekteki takvimi zenginleştir.\n"
        "- `neden_onemli` ve `sana_etkisi` alanlarını güçlü, somut ve derinlemesine verilerle doldur.\n"
    ),
    "kaynak_arastir": (
        "\n★ KULLANICI ÖZEL TALİMATI — ÇOKLU KAYNAKTAN DERLENEN ZENGİN İÇERİK:\n"
        "Aşağıdaki metin birden fazla haber kaynağından ve ajans detaylarından derlenmiştir. Olayın en güncel, doğrulanmış ve kapsamlı yönlerini birleştirerek profesyonel bir bülten oluştur.\n"
    ),
}

# Gövdeyi çekemediğimizde prompt'un başına eklenen uyarı.
AZ_BILGI_UYARISI = """DİKKAT — ELİNDEKİ BİLGİ ÇOK AZ:
Aşağıda haberin tam metni değil, sadece kısa bir özeti var. Bu özet
cümlenin ortasında kesilmiş olabilir. Bu durumda caption'ı TEK CÜMLE
yaz ve sadece başlıkta/özette açıkça yazanı tekrarla. Detay uydurma.

"""


def _anahtar_al() -> str:
    anahtar = os.getenv("GEMINI_API_KEY", "").strip()
    if not anahtar:
        raise RuntimeError(
            "GEMINI_API_KEY bulunamadı. .env dosyasına eklemen gerekiyor."
        )
    return anahtar


def _anahtarlar() -> list[tuple[str, str]]:
    """
    Denenecek anahtarlar, sırayla. `(ad, anahtar)` listesi döner.

    ⚠️ İKİNCİ ANAHTAR FATURALI PROJEDE (18 Ağu 2026, kullanıcı kararı).
    `GEMINI_IMAGE_API_KEY` görsel üretimi için alınmıştı ve metin kotası
    bakir. Ücretsiz projede kota bitince istek REDDEDİLİYOR; faturalı
    projede ise ÜCRETLENDİRİLİYOR. Yani bu yedek, kota aşımında sessizce
    para harcayabilir.

    Risk bilinçli kabul edildi çünkü:
      * Günlük kullanım 25-75 çağrı, ücretsiz kotanın (binlerce) çok
        altında; ücrete girmesi için olağandışı bir döngü gerekir.
      * Alternatif, turun tamamen düşmesi.

    Yalnızca birinci anahtar KOTA yüzünden tükendiğinde devreye giriyor;
    ağ hatası veya 503'te geçilmiyor — orada sorun kotada değil.
    """
    anahtarlar = [("birincil", _anahtar_al())]
    yedek = os.getenv("GEMINI_IMAGE_API_KEY", "").strip()
    if yedek and yedek != anahtarlar[0][1]:
        anahtarlar.append(("yedek (faturalı proje)", yedek))
    return anahtarlar


_TR_AYLAR = (
    "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)


def _bugun_turkce() -> str:
    """Türkiye yerel tarihini Türkçe döndürür (örn. '30 Kasım 2026')."""
    now_tr = datetime.now(timezone.utc) + timedelta(hours=3)
    return f"{now_tr.day} {_TR_AYLAR[now_tr.month]} {now_tr.year}"


def prompt_kur(kaynak: str, baslik: str, metin: str, tam_metin_var: bool,
               mod: str = "normal", con=None) -> str:
    """Modele gidecek metni hazırlar."""
    kanca_ornekleri = ""
    try:
        from . import metrikler
        kanca_ornekleri = metrikler.kanca_ogrenme_konteksti(con)
    except Exception:
        pass

    tarih_satiri = f"BUGÜNÜN TARİHİ (TSİ): {_bugun_turkce()}\n\n"
    return tarih_satiri + PROMPT.format(
        ogrenilen_kancalar=(kanca_ornekleri + "\n\n") if kanca_ornekleri else "",
        mod_talimati=MOD_TALIMATLARI.get(mod, ""),
        bilgi_uyarisi="" if tam_metin_var else AZ_BILGI_UYARISI,
        kaynak=kaynak,
        baslik=baslik,
        metin=metin,
    )


def gemini_cagir(prompt: str, ayarlar: dict) -> dict:
    """
    Gemini'yi çağırır, JSON sonucu döner.

    Geçici hatalarda (503 yoğunluk, 429 kota) bekleyip tekrar dener;
    birincil model ısrarla patlarsa yedek modele geçer.

    Bu gözetimsiz çalışan bir bot — gece 03:00'te 503 aldığında
    kimse müdahale edemeyeceği için dayanıklılık şart.
    """
    g = ayarlar["gemini"]
    modeller = [m for m in (g["model"], g.get("yedek_model")) if m]

    # ⚠️ ANAHTAR DÖNGÜSÜ EN DIŞTA. Önce bir anahtarla TÜM modeller
    # deneniyor; hepsi kota yüzünden düşerse ikinci anahtara geçiliyor.
    # Ters sıra (her model için iki anahtar) yanlış olurdu: kota
    # anahtara bağlı, modele değil.
    son_hata = None
    for anahtar_adi, anahtar in _anahtarlar():
        sonuc, son_hata, kota_doldu = _anahtarla_dene(
            prompt, ayarlar, modeller, anahtar, anahtar_adi)
        if sonuc is not None:
            return sonuc
        if not kota_doldu:
            # Sorun kotada değil (ağ, bozuk istek, yetki) — anahtar
            # değiştirmek bir şey çözmez, üstelik faturalı projeye
            # gereksiz istek gönderir.
            break

    raise RuntimeError(f"Gemini çağrısı başarısız: {son_hata}")


def _anahtarla_dene(prompt, ayarlar, modeller, anahtar, anahtar_adi):
    """
    Tek anahtarla bütün modelleri sırayla dener.

    Döner: `(sonuc, son_hata, kota_doldu)`. `kota_doldu` yalnızca
    HTTP 429 görüldüğünde True — çağıran taraf anahtar değiştirmeye
    buna bakarak karar veriyor.
    """
    g = ayarlar["gemini"]
    son_hata = None
    kota_doldu = False

    for model in modeller:
        if (model, anahtar_adi) in _TUKENMIS:
            log.debug("%s/%s bugünlük tükenmiş, atlanıyor", model, anahtar_adi)
            kota_doldu = True
            continue
        for deneme in range(1, g["deneme_sayisi"] + 1):
            try:
                cevap = requests.post(
                    UC_NOKTA.format(model=model),
                    headers={"x-goog-api-key": anahtar},   # URL'ye değil başlığa
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "responseSchema": CEVAP_SEMASI,
                            "temperature": g["sicaklik"],
                        },
                    },
                    timeout=g["zaman_asimi"],
                )
            except requests.RequestException as e:
                son_hata = f"{type(e).__name__}: {e}"
                log.warning("%s ağ hatası (deneme %d): %s", model, deneme, e)
                time.sleep(2 * deneme)
                continue

            if cevap.status_code == 200:
                if anahtar_adi != "birincil":
                    log.warning("Gemini %s anahtarı kullanıldı", anahtar_adi)
                    # Ücretli anahtar kullanımını kaydet — günlük rapor burayı okuyor.
                    try:
                        from datetime import date
                        yol = os.path.join("data", "yedek_anahtar_kullanimi.txt")
                        os.makedirs("data", exist_ok=True)
                        with open(yol, "a", encoding="utf-8") as f:
                            f.write(f"{date.today().isoformat()}\n")
                    except Exception:
                        pass
                return _cevabi_coz(cevap.json()), None, False

            son_hata = f"HTTP {cevap.status_code}: {cevap.text[:200]}"
            if cevap.status_code in (429, 503):
                kota_doldu = True
                if cevap.status_code == 429 and _gunluk_kota_hatasi(cevap):
                    # Günlük kota bitmiş: bu ikiliyi bir daha deneme.
                    _TUKENMIS.add((model, anahtar_adi))
                    log.warning("%s/%s günlük kotası doldu, bu çalıştırmada "
                                "bir daha denenmeyecek", model, anahtar_adi)
                    break

            if cevap.status_code in GECICI_HATALAR:
                bekle = 2 * deneme          # 2, 4, 6 saniye
                log.warning("%s geçici hata %d, %d sn sonra tekrar",
                            model, cevap.status_code, bekle)
                time.sleep(bekle)
                continue

            # Kalıcı hata (400 bozuk istek, 403 yetki) — tekrar denemek boşuna
            log.error("%s kalıcı hata: %s", model, son_hata)
            break

        log.warning("%s ile olmadı, yedek modele geçiliyor", model)

    return None, son_hata, kota_doldu


def _cevabi_coz(veri: dict) -> dict:
    """
    Gemini cevabının içinden JSON'u çıkarır ve doğrular.

    ⚠️ HATA MESAJI TEŞHİSİ ZORLAŞTIRMASIN. Bu fonksiyon eskiden her
    beklenmedik yapıya aynı cevabı veriyordu:
        "Cevap beklenen yapıda değil (finishReason=?): 'candidates'"
    Oysa iki tamamen farklı durum bu mesaja düşüyor ve ikisinin de
    çözümü başka:
      * API hata döndürmüş (kota bitmiş, jeton geçersiz) — cevapta
        `error` var, `candidates` yok.
      * Sonuç ZATEN çözümlenmiş bir dict — yani çağıran taraf
        `_cevabi_coz`'u iki kez uygulamış.
    19 Ağu 2026'da bir ölçüm 20 istek harcayıp bu mesajla döndü ve
    kota dolduğu sanıldı; gerçek sebep ikinci maddeydi.
    """
    # API'nin kendi hata cevabı — 429 kota, 403 yetki, 400 bozuk istek
    if "error" in veri and "candidates" not in veri:
        h = veri["error"]
        kod = h.get("code", "?")
        mesaj = (h.get("message") or "")[:200]
        if kod == 429:
            raise RuntimeError(
                f"Gemini KOTASI DOLDU (HTTP 429). Ücretsiz katman model "
                f"başına günde 20 istek veriyor; kota Pasifik gece "
                f"yarısında (TR ~10:00) sıfırlanıyor. Ayrıntı: {mesaj}")
        raise RuntimeError(f"Gemini API hatası (HTTP {kod}): {mesaj}")

    # Zaten çözümlenmiş sonuç: gemini_cagir çıktısı doğrudan verilmiş
    if "candidates" not in veri and "ig_baslik" in veri:
        raise RuntimeError(
            "_cevabi_coz ZATEN çözümlenmiş bir sonuca uygulandı — "
            "gemini_cagir() çıktısı hazır dict döndürüyor, ikinci kez "
            "çözümlemeye gerek yok.")

    try:
        ham = veri["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as e:
        # Güvenlik filtresine takılmış olabilir — sebebi loga yazalım
        sebep = veri.get("candidates", [{}])[0].get("finishReason", "?")
        raise RuntimeError(f"Cevap beklenen yapıda değil (finishReason={sebep}): {e}")

    sonuc = json.loads(ham)

    # 0. Modelin yazdığı KAÇIŞ DİZİLERİNİ gerçek karaktere çevir.
    # ⚠️ `json.loads` bunu halletmiyor — model ters bölü + "n"i metnin
    # kendisine yazdığında ortada bozuk JSON yok, veri sadakatle
    # aktarılıyor ve "\n\n" slayta harf harf basılıyor (6 Eyl 2026).
    from src import filtre
    for k, v in list(sonuc.items()):
        if isinstance(v, str):
            sonuc[k] = filtre.kacislari_coz(v)

    # 1. Otomatik tipografi ve sayı standardı temizliği (bin 410 -> 1.410, yüzde 25 -> %25, TL -> ₺)
    for k, v in list(sonuc.items()):
        if isinstance(v, str):
            sonuc[k] = filtre.tipografi_temizle(v)

    # 2. Sosyal medya caption ve başlık alanlarında markdown işaretlerini temizle.
    # Görsel slayt metinlerinde (detay_metni, slayt_ozet) Pillow render motorunun
    # tipografik bold (800.0 ağırlık) vurgusu için ** işaretleri korunur.
    for k in ("ig_caption", "ig_baslik"):
        if k in sonuc and isinstance(sonuc[k], str):
            sonuc[k] = filtre.markdown_temizle(sonuc[k])

    # 3. Habere özel Türkçe telaffuz sözlüğünü doğrula ve sözlük biçimine çevir.
    from src import okunus
    sonuc["telaffuz_sozlugu"] = okunus.sozluk_dogrula(sonuc.get("telaffuz_sozlugu"))

    # 3.5. Tek sayfa kapak maddelerini doğrula (sabit şablon yok; 2-4 somut madde yoksa None).
    sonuc["kapak_maddeler"] = filtre.kapak_maddeler_coz(sonuc.get("kapak_maddeler"))

    # Şema zorlamasına rağmen puanın aralıkta olduğunu doğrula
    puan = sonuc.get("onem_puani")
    if not isinstance(puan, int) or not 1 <= puan <= 10:
        raise RuntimeError(f"onem_puani geçersiz: {puan!r}")

    for alan in ("ig_baslik", "ig_caption"):
        if not (sonuc.get(alan) or "").strip():
            raise RuntimeError(f"{alan} boş geldi")

    return sonuc


def _h_alan(haber, ad: str, varsayilan=None):
    """sqlite3.Row veya dict üzerinden güvenli alan okur."""
    if haber is None:
        return varsayilan
    try:
        if hasattr(haber, "keys") and ad in haber.keys():
            val = haber[ad]
            return varsayilan if val is None else val
    except Exception:
        pass
    if isinstance(haber, dict):
        val = haber.get(ad, varsayilan)
        return varsayilan if val is None else val
    return varsayilan


def _baslik_disi_anahtarlar(
    ozet: str | None, govde: str | None, baslik: str
) -> list[str]:
    """
    Başlıkta geçmeyen ama özette/giriş cümlesinde bulunan en ayırt edici
    1-2 özel adı çıkarır (örn. Muslera başlığında 'Palmeiras', 'Estudiantes').
    """
    baslik_k = (baslik or "").lower()
    kaynak_metin = f"{ozet or ''} {(govde or '')[:450]}"
    sayac: dict[str, int] = {}
    ilk_gorunum: dict[str, str] = {}
    durak = {
        "türkiye", "türk", "aralık", "kasım", "ekim", "eylül", "ocak", "şubat",
        "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "pazartesi",
        "salı", "çarşamba", "perşembe", "cuma", "cumartesi", "pazar", "arjantin",
        "brezilya", "ingiltere", "almanya", "fransa", "habertürk", "anadolu",
    }
    for m in re.finditer(r"(?<![.!?:]\s)\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]{3,})\b", kaynak_metin):
        kelime = m.group(1)
        kl = kelime.replace("İ", "i").lower()
        if kl in durak or kl in baslik_k:
            continue
        sayac[kl] = sayac.get(kl, 0) + 1
        ilk_gorunum.setdefault(kl, kelime)
    sirali = sorted(sayac.items(), key=lambda x: -x[1])
    return [ilk_gorunum[kl] for kl, _ in sirali[:2]]


def _coklu_kaynak_teyidi_topla(
    haber,
    ana_govde: str | None,
    mod: str,
    con=None,
) -> tuple[str | None, str | None]:
    """
    Seçilen haber için veritabanındaki kardeş kaynakları (AA, TRT, BBC, Ekonomim vb.)
    ve gerekirse Google News TR RSS teyit başlıklarını toplar.
    Döner: `(ajans_teyit_bloku, basin_teyit_bloku)`.
    """
    baslik = _h_alan(haber, "baslik_orj", "") or ""
    ozet = _h_alan(haber, "ozet_orj", "") or ""
    kendi_kaynak = _h_alan(haber, "kaynak", "") or ""

    teyit_parcalari: list[str] = []
    farkli_kaynak_sayisi = 0

    if con is not None and _h_alan(haber, "id") is not None:
        try:
            from . import slaytlar
            kardesler = slaytlar.kardes_kayitlar(con, haber, azami=4, ozet_dahil=True)
        except Exception as e:
            log.debug("kardeş teyit sorgusu hatası: %s", e)
            kardesler = []

        kazinan = 0
        gorulen_kaynak: set[str] = {kendi_kaynak} if kendi_kaynak else set()
        for k in kardesler:
            k_ad = (k.get("kaynak") or "").strip()
            k_agirlik = int(k.get("agirlik") or 0)
            k_link = (k.get("link") or "").strip()
            k_metin = (k.get("makale_metni") or "").strip()
            if not k_metin and k_link and k_agirlik >= 8 and kazinan < 2:
                try:
                    kazinan += 1
                    scraped = makale_metni_cek(k_link, baslik, zaman_asimi=12)
                    if scraped and len(scraped) > 100:
                        k_metin = scraped
                except Exception:
                    pass
            if not k_metin:
                k_ozet = (k.get("ozet_orj") or "").strip()
                k_bas = (k.get("baslik_orj") or "").strip()
                k_metin = f"{k_bas}. {k_ozet}".strip(". ")
            if not k_metin or len(k_metin) < 35:
                continue
            # İlk kaynak kendi ajansıyla aynıysa bile içerik varsa ekle, ancak farklı ajansları önceliklendir
            teyit_parcalari.append(
                f"--- KAYNAK: {k_ad} (ağırlık {k_agirlik}) ---\n{k_metin[:1600]}"
            )
            if k_ad and k_ad not in gorulen_kaynak:
                gorulen_kaynak.add(k_ad)
                farkli_kaynak_sayisi += 1
            if len(teyit_parcalari) >= 3:
                break

    teyit_blok = (
        "[ÇOKLU AJANS / KARDEŞ KAYNAK TEYİDİ]:\n" + "\n\n".join(teyit_parcalari)
        if teyit_parcalari else None
    )

    basin_blok = None
    ihtiyac_web = (
        mod in ("kaynak_arastir", "detaylandir")
        or not ana_govde
        or len(ana_govde) < 650
        or farkli_kaynak_sayisi < 2
    )
    if ihtiyac_web and baslik:
        ek_anahtarlar = _baslik_disi_anahtarlar(ozet, ana_govde, baslik)
        ek_baglam = olay_baglami_cek(baslik, ek_anahtarlar=ek_anahtarlar)
        if ek_baglam:
            basin_blok = f"[GÜNCEL BASIN TEYİT BAŞLIKLARI]:\n{ek_baglam}"

    return teyit_blok, basin_blok


def tek_haber_uret(
    haber, ayarlar: dict, mod: str = "normal", con=None
) -> tuple[dict, str | None]:
    """
    Tek bir haber için metin üretir.
    `mod`: 'normal', 'ozetle', 'detaylandir', 'kaynak_arastir'
    Döner: (uretilen_sozluk, makale_metni_veya_None)
    """
    g = ayarlar["gemini"]

    # Önce makalenin gövdesini çekmeyi dene; veritabanında zenginleştirilmiş
    # kardeş kaynak metni varsa kısa ajans spotunun onu ezmesine izin verme.
    govde = makale_metni_cek(haber["link"], haber["baslik_orj"])
    kayitli_govde = _h_alan(haber, "makale_metni")
    if kayitli_govde:
        if not govde or len(kayitli_govde) > len(govde):
            govde = kayitli_govde
        elif "[ÇOKLU AJANS" in kayitli_govde and "[ÇOKLU AJANS" not in govde:
            govde = f"{govde}\n\n{kayitli_govde}"

    # Zaten daha önce teyit blokları gömülmediyse çoklu kaynak ve Google News teyidi ekle
    ana_govde = govde
    if ana_govde and "[ÇOKLU AJANS" not in ana_govde and "[GÜNCEL BASIN TEYİT" not in ana_govde:
        teyit_blok, basin_blok = _coklu_kaynak_teyidi_topla(haber, ana_govde, mod, con=con)
    elif not ana_govde:
        teyit_blok, basin_blok = _coklu_kaynak_teyidi_topla(haber, ana_govde, mod, con=con)
    else:
        teyit_blok, basin_blok = None, None

    ek_bloklar = [b for b in (teyit_blok, basin_blok) if b]
    if ek_bloklar:
        ek_metin = "\n\n".join(ek_bloklar)
        govde = f"{ana_govde}\n\n{ek_metin}" if ana_govde else ek_metin

    tam_metin_var = bool(govde)
    azami = g["azami_makale_uzunlugu"]

    if govde:
        if len(govde) > azami and ek_bloklar:
            # Uzun ana makalelerde çoklu kaynak teyit bloğunun sondan kırpılmasını önle
            ek_str = "\n\n".join(ek_bloklar)[:4200]
            ana_pay = max(1500, azami - len(ek_str) - 4)
            metin = f"{(ana_govde or '')[:ana_pay]}\n\n{ek_str}"[:azami]
        else:
            metin = govde[:azami]
    else:
        # Çekemedik: RSS özetiyle idare edeceğiz ama modele bunu söylüyoruz
        metin = _h_alan(haber, "ozet_orj", "") or "(özet yok)"
        log.info("makale gövdesi çekilemedi, RSS özetiyle devam: %s",
                 haber["link"])

    prompt = prompt_kur(
        kaynak=haber["kaynak"],
        baslik=haber["baslik_orj"],
        metin=metin,
        tam_metin_var=tam_metin_var,
        mod=mod,
        con=con,
    )
    return gemini_cagir(prompt, ayarlar), govde


def metinleri_uret(limit: int = 10, ayarlar: dict | None = None,
                   haberler: list | None = None, mod: str = "normal") -> dict:
    """
    Haberlere Instagram metni ürettirir.

    `haberler` verilirse YALNIZCA onlar işlenir. Verilmezse durum='yeni'
    havuzundan `limit` kadarı alınır.

    Liste parametresi şart: `secim.on_eleme()` havuzu tazelik ve kaynak
    ağırlığına göre süzüp aday listesi çıkarıyor. Liste geçirilemezse
    havuzdan rastgele haberler işlenir ve ön elemenin anlamı kalmaz —
    hem kota boşa gider hem seçim bozulur.

    Bir haber patlarsa diğerleri etkilenmez — o haber 'hata' durumuna geçer.

    Döner: {'basarili': int, 'hatali': int, 'haberler': [...]}
    """
    ayarlar = ayarlar or ayarlari_oku()
    db.kur()

    rapor = {"basarili": 0, "hatali": 0, "tam_metin": 0, "ozet_ile": 0,
             "haberler": []}

    with db.baglan() as con:
        bekleyen = (
            list(haberler) if haberler is not None
            else db.bekleyenler(con, durum="yeni", limit=limit)
        )

        for haber in bekleyen:
            satir = {"id": haber["id"], "kaynak": haber["kaynak"],
                     "baslik_orj": haber["baslik_orj"], "durum": "ok",
                     "hata": None, "sonuc": None, "kaynak_uzunluk": 0}

            try:
                uretilen, govde = tek_haber_uret(haber, ayarlar, mod=mod, con=con)
            except Exception as e:
                satir.update(durum="hata", hata=f"{type(e).__name__}: {e}")
                db.durum_guncelle(con, haber["id"], "hata", str(e)[:500])
                con.commit()
                rapor["hatali"] += 1
                rapor["haberler"].append(satir)
                log.error("haber %d başarısız: %s", haber["id"], e)
                try:
                    from . import hata_bildir
                    hata_bildir.son_ham_hata_kaydet(str(e))
                except Exception:
                    pass
                continue

            db.metin_kaydet(con, haber["id"], uretilen, govde)
            con.commit()

            satir["sonuc"] = uretilen
            satir["kaynak_uzunluk"] = len(govde) if govde else 0
            rapor["basarili"] += 1
            rapor["tam_metin" if govde else "ozet_ile"] += 1
            rapor["haberler"].append(satir)

    return rapor


# ─────────────────────────────────────────────────────────────
#  TOPLU BAŞLIK PUANLAMA — tekil post önerisi için
# ─────────────────────────────────────────────────────────────
#
# ⚠️ NEDEN AYRI BİR YOL VAR (19 Ağu 2026):
#     Tekil post akışı eskiden şöyleydi: taze haberlere TAM metin
#     üret (başlık + caption + detay + görsel alanları), sonra
#     puanına bak, eşiği geçmiyorsa AT. Yani üretilen metnin çoğu
#     çöpe gidiyordu — haber başına ~4400 token boşa.
#
#     Yeni akış önce ucuz bir tarama yapıyor: 10 başlık TEK istekte
#     gönderilip yalnızca önem puanı isteniyor (~1500 token, yani
#     30 kat ucuz). Tam metin YALNIZCA kullanıcının Telegram'dan
#     seçtiği haber için üretiliyor.
#
#     Yan kazanç: kontrol job'ı 2.81 dk'dan ~0.55 dk'ya iniyor ve
#     bu sayede kontrol sıklığı saat başından 20 dakikaya çıkabiliyor.

TOPLU_PUAN_SEMASI = {
    "type": "object",
    "properties": {
        "puanlar": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "no": {"type": "integer"},
                    "puan": {"type": "integer"},
                    # ⚠️ İKİNCİ BOYUT (18 Eyl 2026) — "önemli" ile
                    # "paylaşılır" AYNI ŞEY DEĞİL. Bkz. TOPLU_PUAN_PROMPT.
                    # Ek Gemini MALİYETİ YOK: zaten yapılan çağrıya bir
                    # alan eklendi (aynı kalıp `kategori` alanında da
                    # kullanıldı, 20 Ağu 2026).
                    "paylasim": {"type": "integer"},
                },
                "required": ["no", "puan", "paylasim"],
            },
        },
    },
    "required": ["puanlar"],
}

TOPLU_PUAN_PROMPT = """Aşağıda numaralı haber başlıkları var. Her birine
1-10 arası bir ÖNEM PUANI ver ve yalnızca puanları döndür.

⚠️ HER HABERİ KENDİ BAŞINA DEĞERLENDİR — listedeki diğerleriyle
KIYASLAMA. Buradaki haberler rastgele bir zaman diliminden geliyor;
aralarında "en iyisi" olmak bir haberi önemli, "en kötüsü" olmak
önemsiz yapmaz. Liste zayıfsa hepsine düşük puan verme; liste güçlüyse
sıralamak için birine yapay olarak düşük puan verme.

Ölçüt mutlak: "Türkiye'deki ortalama bir takipçi bu haberi görmek
ister mi?" Aynı haber tek başına gelseydi kaç verirdin, burada da onu
ver. Aynı puanı birden çok habere vermekten çekinme.

onem_puani (1-10) — Türkiye'deki ortalama bir takipçinin bu haberi
görmek isteme derecesi. Devlet önceliği değil, TAKİPÇİ önceliği.
  * Etki: kaç kişinin hayatına dokunuyor?
  * Aciliyet: bugün bilinmesi gerekiyor mu?
  * Konuşulurluk: insanlar bunu birbirine anlatır mı, merak eder mi?
Birinde çok güçlüyse diğerleri zayıf diye düşürme.

  9-10 — günün EN ÖNEMLİ birkaç haberinden biri. Ertesi gün insanlar
         hâlâ bundan konuşuyorsa buraya girer: büyük afet · savaş ya da
         ateşkes kararı · seçim sonucu, istifa eden bakan/başkan ·
         herkesin cebini etkileyen karar (asgari ücret, büyük zam,
         faiz) · çok can kaybı olan kaza · tanınan bir ismin ölümü ya
         da ağır suça karışması · büyük operasyon, kayyum · milli
         takımın büyük turnuva sonucu · salgın ilanı.
         ⚠️ 9 VERMEKTEN ÇEKİNME — gün içinde birkaç haber 9 alabilir.
  7-8  — çoğu insanın bilmek isteyeceği haber. Siyaset ŞART DEĞİL:
         dikkat çekici bilim/uzay keşfi · herkesi ilgilendiren sağlık
         bulgusu · çok konuşulacak adli olay · tanınan ismin karıştığı
         olay · büyük kaza/yangın/salgın · büyük spor sonucu · geniş
         ilgi gören kültür-sinema gelişmesi · gündelik hayatı
         değiştiren düzenleme
         · ★ HERKESİN YARARLANABİLECEĞİ SOMUT İMKÂN: ücretsiz erişim,
           kampanya, burs, hibe, indirim, yeni ücretsiz hizmet, son
           başvuru tarihi olan fırsat
           (örnek: "Google öğrencilere Gemini Pro'yu ücretsiz açtı")
  4-6  — orta: ilgi alanına göre değişir, rutin gelişme
  1-3  — niş veya önemsiz

⚠️ AÇIKLAMA HABERİ İLE OLAY HABERİNİ AYIR — en sık yapılan hata bu.
Bir yetkilinin konuşmuş olması tek başına haber değildir:
  · "Bakan X, Y konusunu değerlendirdi"        -> 3-5
  · "X kınadı / temenni etti / mesaj yayımladı" -> 3-5
  · protokol, ziyaret, tören, anma              -> 3-4
  · "X kararı alındı / yasa çıktı / imzalandı"  -> gerçek sonuç, yüksek

⚠️ İSTİSNA — SOMUT İMKÂN DUYURUSU AÇIKLAMA DEĞİLDİR:
Bir şirket ya da kurum insanların DOĞRUDAN yararlanabileceği bir şey
duyuruyorsa (ücretsiz erişim, indirim, burs, kampanya, yeni hizmet)
bu "biri konuştu" değil, OLAYDIR — düşürme, 7-8 bandında değerlendir.
Ayrım: birincisinde okuyucunun YAPABİLECEĞİ bir şey var.

⚠️ FORMULA 1 (F1) ÖZEL KURALI:
  · YARIŞ SONUÇLARI FİKS: Formula 1 Grand Prix ana yarış sonucu (kazanan,
    şampiyonluk) EN AZ 7 puan alır; final/şampiyonluk yarışı 7-8 alır.
  · F1 SKANDAL / BÜYÜK CEZA / ŞOK OLAY: FIA cezalarıyla sıralama/podyum
    değişmesi, diskalifiye, büyük kaza, skandal, şok transfer 7-9 alır.
    Örnekler:
      "Resmi: Norris ceza aldı, McLaren üçüncülüğü kaybetti!"   -> 8
      "Formula 1 Abu Dabi Grand Prix'sini Max Verstappen kazandı" -> 7
  · SIRALAMA & ANTRENMAN TURLARI: Rutin 1./2./3. antrenman, sıralama/pole
    ve sıradan pilot demeçleri ekstrem kaza/diskalifiye/skandal YOKSA
    1-3 puan alır (5+ VERME). Örnek: "Abu Dabi GP 2. antrenman lideri" -> 2.

════════════════════════════════════════════════════════════════
İKİNCİ PUAN — paylasim (1-10): "REYTİNG, TIKLANMA, MAGAZİN & KONUŞULMA ÇEKİMİ"
════════════════════════════════════════════════════════════════
⚠️ BU AYRI BİR SORU. Önem "devlet/dünya ölçeğinde ne kadar büyük" diye sorar;
paylasim ise "Türkiye'de telefonda hızlıca kaydıran 22-45 yaş arası biri bu
haberi görünce 0,4 saniyede DURUR MU, sonuna kadar izler mi, yorum yapar ya da
arkadaşına atar mı?" diye sorar.

9-10 — DURDURULAMAZ GÜNDEM / ŞOK / YÜKSEK REYTİNG:
  · Tanınmış isim / siyasetçi / fenomen / ünlü / TV yıldızı krizi: gözaltı,
    tahliye, tutuklama, görevden alma, istifa, ifşa, şok otopsi, skandal
  · Büyük yargı / operasyon / yolsuzluk / kara para / fon depremi
  · Türk derbisi, Milli Takım, Arda Güler, Süper Lig/TFF/hakem krizi
  · Herkesin cebini veya günlük hayatını ANINDA vuran karar / felç:
    büyük zam, emekli/asgari ücret şoku, D-100/boğaz kapatma, kar tatili,
    90 km fırtına, kademeli fatura, tasfiye fonu ödemesi
  · Örnek: "Mustafa Sarıgül'ün koruması kara para soruşturmasında gözaltında" -> 9
  · Örnek: "İstanbul'da D-100 yan yolu 15 gün süreyle trafiğe kapatılıyor" -> 9
  · Örnek: "Tasfiye edilen fonlarda 1 milyon ₺'ye kadar ödemeler Cuma başlıyor" -> 10

7-8 — GÜÇLÜ TIKLANMA, SOHBET & MAGAZİN-GÜNDEM DEĞERİ:
  · "İnanamadım, arkadaşıma atayım" dedirten şaşırtıcı sokak/fiyat/ceza/absürt olayı
    (örnek: "Palamut 40 ₺'ye indi, kasa ve buz yetmedi", "Yayaya yol vermeyene 185.662 ₺ ceza",
    "Esenyurt'ta yanlış bina yıkıldı / D-100'e çöktü", "TYT'de eksi 2,5 netle üniversite kazandı")
  · Piyasa gerçeğiyle uçurum yaratan kamu kira/tarife/maaş kıyasları
    (örnek: "2027 kamu lojman kiraları açıklandı: 100 m² 2.681 ₺" -> halkın kendi kirasıyla kıyaslayıp yorum yağdırdığı haber -> 8-9!)
  · Sıcak iç siyaset / AYM / Kabine / İBB / CHP / AK Parti gerilimi
  · Türkiye'yi doğrudan etkileyen sıcak Orta Doğu / savunma gerilimi (İran, İsrail, S-400, F-35)
  · Büyük kitleye hitap eden net kazanım/iade (HGS iadesi, bedelli askerlik tarihi)
  · Gizemli veya sohbet açan olağanüstü keşif/tarih (Nuh'un Gemisi, en yakın kara delik)

4-6 — DAR KESİM / KURU BÜLTEN / YABANCI RUTİN:
  · Sadece küçük bir grubu ilgilendiren kuru kurum/ihale/mevzuat duyurusu
    (SGK gayrimenkul satışı, TÜBİTAK bursu, kontenjan/engel eşiği, yönetmelik,
    belediye rutin toplantısı, araç muayene/yeniden değerleme tablosu)
  · Yabancı ürün/yazılım/oyun kampanyası (Epic Games, Firefox VPN, yeni minivan)
  · Türkiye'de kullanılamayan bölgesel yabancı lansman ("Avrupa'da / ABD'de erişime açıldı",
    OpenAI Dots vb.) — yerli erişimi veya Türkiye etkisi YOKSA 3-4'ü geçmesin.
  · Rutin yabancı spor (F1 patron istifası, yabancı boks maçı, NBA haftalık ödül)

1-3 — KAYDIRILIP GEÇİLECEK DOLGU:
  · Soyut akademik/kurumsal rapor, teknik jargon ve uzak bilim (WEF meslekler,
    Poincaré varsayımı, teorem/benchmark, klinik faz 1-2/fare deneyi, hücre tedavisi
    jargonu, Çin reaktör rekoru), yemek/turizm listesi (TasteAtlas), rutin protokol/demeç.
  · Not: Türkiye'de herkesi ilgilendiren yerli teknoloji/AI (ör. yerli model BİLGE)
    ve somut ücretsiz erişim bu kapsama GİRMEZ; 7-8 alabilir.

⚠️ REKLAMA 1 VER — EN ÖNEMLİ KURAL. Bir kaynağın KENDİ ürününü,
aboneliğini ya da kampanyasını tanıttığı içerik haber DEĞİLDİR ve
paylaşım puanı 1 olmalıdır:
  · "InvestingPro'da %55 indirim için son saatler"           -> 1
  · "X Programı Başvuruları Devam Ediyor [Sponsorlu İçerik]" -> 1
  · "Şans oyunu çekiliş sonuçları açıklandı"                 -> 1

⚠️ KRİTİK KALİBRASYON:
  · "Kuru kurum duyurusu = 8-9" HATASINI YAPMA. İnsanlar PDF ve yönetmelik değil;
    İNSAN, ÇATIŞMA, PARA ŞOKU, SKANDAL, DERBİ, ÜNLÜ ve ŞAŞIRTICI HİKÂYE izler.
  · Adli/siyasi soruşturma ve yüksek profilli isim haberlerini "kimse DM atmaz"
    diye 2-3'e DÜŞÜRME — bunlar sayfanın en çok tıklanan ve konuşulan haberleridir.

HABERLER
{liste}
"""


def basliklari_puanla(haberler: list, ayarlar: dict) -> dict[int, tuple[int, int]]:
    """
    Birden çok haber başlığına TEK Gemini isteğiyle önem puanı verir.

    Döner: {haber_id: puan}. Puanlanamayan haber sözlükte yer almaz —
    çağıran taraf onları elemeli.
    """
    if not haberler:
        return {}

    satirlar = []
    sira_id = {}
    for i, h in enumerate(haberler, 1):
        sira_id[i] = h["id"]
        ozet = (h["ozet_orj"] or "")[:200].replace("\n", " ")
        satirlar.append(f"{i}. [{h['kaynak']}] {h['baslik_orj']}\n   {ozet}")

    prompt = TOPLU_PUAN_PROMPT.format(liste="\n".join(satirlar))

    g = ayarlar["gemini"]
    puanlama_timeout = int(g.get("puanlama_zaman_asimi", min(35, int(g.get("zaman_asimi", 90) or 35))))
    modeller = [m for m in (g["model"], g.get("yedek_model")) if m]
    for anahtar_adi, anahtar in _anahtarlar():
        for model in modeller:
            try:
                cevap = requests.post(
                    UC_NOKTA.format(model=model),
                    headers={"x-goog-api-key": anahtar},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "responseSchema": TOPLU_PUAN_SEMASI,
                            "temperature": 0.2,
                        },
                    },
                    timeout=puanlama_timeout,
                )
            except requests.RequestException as e:
                log.warning("toplu puanlama ağ hatası: %s", e)
                continue

            if cevap.status_code != 200:
                log.warning("toplu puanlama HTTP %s (%s)",
                            cevap.status_code, model)
                continue

            try:
                ham = cevap.json()["candidates"][0]["content"]["parts"][0]["text"]
                veri = json.loads(ham)
            except Exception as e:
                log.warning("toplu puanlama çözümlenemedi: %s", e)
                continue

            # ⚠️ `{id: (onem, paylasim)}` DÖNÜYOR, düz int DEĞİL.
            # `paylasim` gelmezse ya da geçersizse 0 yazılıyor: alan
            # eksik diye haberin ÖNEM puanını da çöpe atmak yanlış
            # olurdu (model ihlali ve eski kayıtlar için).
            sonuc = {}
            for kayit in veri.get("puanlar", []):
                no, puan = kayit.get("no"), kayit.get("puan")
                if no in sira_id and isinstance(puan, int) and 1 <= puan <= 10:
                    pay = kayit.get("paylasim")
                    if not (isinstance(pay, int) and 1 <= pay <= 10):
                        pay = 0
                    sonuc[sira_id[no]] = (puan, pay)
            if anahtar_adi != "birincil":
                log.warning("Gemini %s anahtarı kullanıldı", anahtar_adi)
            log.info("toplu puanlama: %d başlığın %d tanesi puanlandı",
                     len(haberler), len(sonuc))
            return sonuc

    log.warning("toplu puanlama başarısız, hiçbir anahtar/model çalışmadı")
    return {}


TOPLU_POPULERLIK_PROMPT = """Aşağıda numaralı haber başlıkları var. Her birine
1-10 arası bir SOSYAL MEDYA ETKİLEŞİM & POPÜLERLİK PUANI ver ve yalnızca puanları döndür.

⚠️ AMACIMIZ: Türkiye'deki sosyal medya kullanıcılarının (Instagram, Threads, X)
görünce İLGİSİNİ ÇEKECEK, TIKLAYACAK, YORUM YAPACAK, KAYDEDECEK veya
ARKADAŞINA GÖNDERECEK haberleri keşfetmek. Devlet veya bürokrasi önceliği değil,
HALKIN MERAKI ve ETKİLEŞİM önceliği geçerlidir.

ÖLÇÜTLER (HERKESİN İLGİSİNİ ÇEKEN, MERAK EDİLEN, HAYATA DOKUNAN GELİŞMELER):
1. GÜNDELİK HAYATA & CÜZDANA DOKUNAN HABERLER:
   - Öğrenci, gençlik, KYK burs/yurt sonuçları, sınav, tatil, üniversite gelişmeleri
   - Zam, indirim, asgari ücret, maaş, ikramiye, emekli, vergi, fatura, kira
   - Pasaport, vize, ehliyet, askerlik, sosyal yardımlar, başvuru fırsatları
   - Tüketici hakları, cezalar, yeni yürürlüğe giren pratik kurallar

2. MERAK & KONUŞULURLUK (HERKESİN FİKRİ OLAN / TARTIŞACAĞI KONULAR):
   - Çok konuşulacak ilginç toplumsal olaylar, davalar, skandallar, dolandırıcılık hikayeleri
   - "Duydun mu?" dedirten sıradışı gelişmeler, şaşırtıcı olaylar
   - Günlük hayatta kullanılan teknoloji ve ürünlerle ilgili büyük yenilikler (yeni iPhone, yapay zeka araçları, popüler uygulamalar)
   - Popüler kültür, sinema, dizi, spor dünyasındaki çok konuşulan kırılma anları

PUANLAMA ARALIĞI (1-10):
  8-10 — Çok yüksek etkileşim: Hemen herkesin ilgisini çeken, binlerce yorum/kaydetme alacak somut hayat veya dev merak haberi (örn: KYK yurt/burs sonuçları, bayram tatili süresi, asgari ücret, büyük skandal, ücretsiz erişim/fırsat).
  6-7  — Güçlü ilgi: Geniş kitlelerin dikkatini çeken, arkadaşına atılacak veya merakla okunacak haber.
  4-5  — Orta: Belirli bir kesimin (teknoloji meraklıları, sürücüler, sinemaseverler vb.) ilgisini çekecek pratik gelişme.
  1-3  — Bürokratik protokol, bakanlık rutin demeci, resmi ziyaret, sıkıcı veya niş teknik açıklamalar.

HABERLER
{liste}
"""


def basliklari_populerlik_puanla(haberler: list, ayarlar: dict) -> dict[int, int]:
    """
    Birden çok haber başlığına TEK Gemini isteğiyle sosyal medya etkileşim & popülerlik puanı verir.

    Döner: {haber_id: puan}. Puanlanamayan haber sözlükte yer almaz.
    """
    if not haberler:
        return {}

    satirlar = []
    sira_id = {}
    for i, h in enumerate(haberler, 1):
        sira_id[i] = h["id"]
        ozet = (h["ozet_orj"] or "")[:200].replace("\n", " ")
        satirlar.append(f"{i}. [{h['kaynak']}] {h['baslik_orj']}\n   {ozet}")

    prompt = TOPLU_POPULERLIK_PROMPT.format(liste="\n".join(satirlar))

    g = ayarlar["gemini"]
    puanlama_timeout = int(g.get("puanlama_zaman_asimi", min(35, int(g.get("zaman_asimi", 90) or 35))))
    modeller = [m for m in (g["model"], g.get("yedek_model")) if m]
    for anahtar_adi, anahtar in _anahtarlar():
        for model in modeller:
            try:
                cevap = requests.post(
                    UC_NOKTA.format(model=model),
                    headers={"x-goog-api-key": anahtar},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "responseSchema": TOPLU_PUAN_SEMASI,
                            "temperature": 0.2,
                        },
                    },
                    timeout=puanlama_timeout,
                )
            except requests.RequestException as e:
                log.warning("popülerlik puanlama ağ hatası: %s", e)
                continue

            if cevap.status_code != 200:
                log.warning("popülerlik puanlama HTTP %s (%s)",
                            cevap.status_code, model)
                continue

            try:
                ham = cevap.json()["candidates"][0]["content"]["parts"][0]["text"]
                veri = json.loads(ham)
            except Exception as e:
                log.warning("popülerlik puanlama çözümlenemedi: %s", e)
                continue

            sonuc = {}
            for kayit in veri.get("puanlar", []):
                no, puan = kayit.get("no"), kayit.get("puan")
                if no in sira_id and isinstance(puan, int) and 1 <= puan <= 10:
                    sonuc[sira_id[no]] = puan
            if anahtar_adi != "birincil":
                log.warning("Gemini %s anahtarı kullanıldı", anahtar_adi)
            log.info("popülerlik puanlama: %d başlığın %d tanesi puanlandı",
                     len(haberler), len(sonuc))
            return sonuc

    log.warning("popülerlik puanlama başarısız, hiçbir anahtar/model çalışmadı")
    return {}

