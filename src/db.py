"""
db.py — SQLite işlemleri.

Buradaki her fonksiyon tek bir SQL işi yapıyor.
SQL bildiğin için sorguları olduğu gibi görebilesin diye
ORM kullanmadım, düz SQL yazdım.
"""

import json
import logging
import sqlite3
from pathlib import Path

# Proje kök klasörü (bu dosya src/ içinde, bir üstü kök)
KOK = Path(__file__).resolve().parent.parent
DB_YOLU = KOK / "data" / "haber.db"


SEMA = """
CREATE TABLE IF NOT EXISTS haberler (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,

    -- RSS'ten gelen ham veri
    kaynak         TEXT    NOT NULL,
    kategori       TEXT    NOT NULL,          -- 'turkiye' | 'dunya'
    agirlik        INTEGER NOT NULL DEFAULT 0,
    baslik_orj     TEXT    NOT NULL,
    link           TEXT    NOT NULL UNIQUE,   -- <<< tekrar engelinin anahtarı
    ozet_orj       TEXT,
    yayin_tarihi   TEXT,                      -- ISO 8601, UTC
    cekilme_zamani TEXT    NOT NULL DEFAULT (datetime('now')),

    -- LLM ve görsel adımlarında dolacak (şimdilik boş)
    ig_baslik      TEXT,
    ig_caption     TEXT,
    ig_hashtag     TEXT,
    onem_puani     INTEGER,                   -- Gemini'nin verdiği 1-10 önem puanı
    gorsel_yolu    TEXT,
    gorsel_url     TEXT,

    -- Onay akışı
    tur                 TEXT,                 -- 'sabah' | 'aksam'
    telegram_message_id INTEGER,              -- mesajı sonradan güncellemek için
    gonderim_zamani     TEXT,                 -- Telegram'a gittiği an
    hatirlatma_sayisi   INTEGER NOT NULL DEFAULT 0,
    ertelenme_sayisi    INTEGER NOT NULL DEFAULT 0,

    -- Akış durumu
    durum          TEXT    NOT NULL DEFAULT 'yeni',
    ig_post_id     TEXT,
    hata_mesaji    TEXT
);

CREATE INDEX IF NOT EXISTS idx_durum   ON haberler(durum);
CREATE INDEX IF NOT EXISTS idx_tarih   ON haberler(yayin_tarihi);

-- Basit anahtar/değer tablosu (Telegram offset, son tur bilgisi vs.)
CREATE TABLE IF NOT EXISTS ayarlar (
    anahtar TEXT PRIMARY KEY,
    deger   TEXT
);

-- RED GÜNLÜĞÜ (23 Kas 2026)
--
-- ⚠️ NEDEN AYRI TABLO: `eski_kayitlari_temizle` yayınlanmamış her
-- kaydı siliyor (`kayit_saklama_gun`). Reddedilen haber `durum='iptal'`
-- oluyor ve birkaç gün sonra SİLİNİYOR — yani sistem kendi red
-- geçmişini yok ediyordu. ÖLÇÜLDÜ (23 Kas): veritabanında yalnızca 8
-- iptal kaydı kalmıştı ve 7'si tek bir olaydı; "insan 30 günde neyi
-- reddetti" sorusu ancak Actions log'ları tek tek okunarak
-- cevaplanabildi (%18,5 red oranı oradan çıktı).
--
-- Bu tablo temizlikten MUAF: satırlar küçük (birkaç yüz bayt) ve
-- "otomatik yayına geçsek ne olurdu" sorusunun tek kanıtı bu.
CREATE TABLE IF NOT EXISTS red_gunlugu (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    haber_id    INTEGER,
    zaman       TEXT DEFAULT (datetime('now')),
    baslik      TEXT,
    kategori    TEXT,
    onem_puani  INTEGER,
    karar       TEXT,     -- 'red' | 'yayin'
    sebep       TEXT,     -- kullanıcının seçtiği red sebebi
    basan       TEXT,
    golge_karar TEXT,     -- dört katman ne derdi: 'gecer' | 'reddeder'
    golge_not   TEXT      -- hangi katman, hangi gerekçe
);
CREATE INDEX IF NOT EXISTS idx_red_zaman ON red_gunlugu(zaman);
"""

# durum akışı:
#   yeni -> metin_hazir -> gorsel_hazir -> onay_bekliyor -> yayinlandi
#                                                        -> atlandi
#                                                        -> ertelendi (akşama kalır)
#   herhangi bir yerde -> hata

# Şema büyüdükçe buraya ekleyeceğimiz kolonlar.
# kur() bunları eksikse ALTER TABLE ile ekler; veritabanını silmene gerek kalmaz.
EK_KOLONLAR = {
    # --- PAYLAŞILABİLİRLİK (18 Eyl 2026) ---
    # ⚠️ "Önemli" ile "paylaşılır" AYNI ŞEY DEĞİL ve `onem_puani` tek
    # başına ikincisini ölçmüyor: "Gazze'de can kaybı 73 bine yükseldi"
    # önem 9 alır ama kimse arkadaşına göndermez; "KYK başvuruları
    # uzatıldı" önem 6 alır ama öğrenci anında DM atar.
    #
    # Kullanıcı isteği: keşfete düşmek ve hesabın büyümesi için
    # gönderilen/kaydedilen haberler lazım, bunlar puan olarak zayıf
    # kalıp elenmesin.
    #
    # ⚠️ ÖLÇÜLDÜ (18 Eyl 2026, Instagram insights — 245 gönderi):
    # fayda haberleri gönderilerin %11'i ama kaydetmenin %44'ü ve
    # paylaşımın %52'si. Paylaşım/gönderi 24.11 vs 2.91 (8.3 kat),
    # erişim 3010 vs 825 (3.6 kat). Ayrıntı: config.yaml
    # `paylasim_esigi` yorumu.
    "paylasim_puani": "INTEGER",
    # --- TEK SAYFA KAPAK MADDELERİ (30 Ara 2026) ---
    # Habere özgü 2-4 somut ana detay (JSON: {"giris", "maddeler", "sonuc"}).
    # Sabit "Ne oldu/Neden/Sonuç" şablonu yoktur; boş/NULL ise klasik slayt_ozet çizilir.
    "kapak_maddeler": "TEXT",
    # --- GÖRSEL BRIEF (3 Eyl 2026) ---
    # Görselin hangi kaynaktan aranacağını belirler: kisi/kurum/urun/olay.
    # ⚠️ Ölçüldü: `gorsel_konu` doğru üretiliyordu ama 6 briefin 5'i yine
    # genel Pexels stoğunda bitiyordu — her brief aynı sabit zincire
    # sokuluyor ve "bu tarifi hangi kaynak karşılayabilir" sorulmuyordu.
    "gorsel_ozne_tipi": "TEXT",
    # Fotoğrafın GÜNCEL olması için gereken bağlam ("Beşiktaş forması").
    # ⚠️ Doğru kişinin ESKİ fotoğrafı da yanlıştır — kullanıcı uyarısı
    # (3 Eyl 2026): Vlahovic bu sezon Beşiktaş'ta ama gelen fotoğraf
    # Juventus formalıydı. Yalnızca MAKALE METNİNDEN doldurulur.
    "gorsel_baglam": "TEXT",
    # Kullanılan stok fotoğrafın kaynaktaki id'si (Pexels).
    # Aynı fotoğrafın tekrar tekrar seçilmesini engellemek için
    # saklanıyor — bkz. fetch_stock.fotograf_ara(kullanilmis=...).
    "gorsel_kaynak_id": "TEXT",
    # Bu haber en son ne zaman turdan atlandı? (ISO, UTC)
    #
    # ⚠️ SKOR CEZASI TEK BAŞINA YETMİYOR. 20 Ağu 2026'da ölçüldü:
    # atlanan 10 haberin 5'i bir sonraki turda geri geldi. Sebep havuzun
    # dar olması — 8 puanlık bir haber 15 puan ceza yese bile 6 puanlık
    # taze haberin önünde kalıyor. Kullanıcının "atla" demesi
    # "sıralamada geri at" değil, "şimdi bunu istemiyorum" demek.
    "atlanma_zamani": "TEXT",
    # Bu haber daha önce (tekil post olarak) yayınlandı mı?
    #
    # Muafiyetle tura giren 9+ puanlı haberler için: haber turda KALIYOR
    # ama EN SON sıraya iniyor. Kullanıcı kararı (20 Ağu 2026):
    # "kalsın havuzda ama gündüz yayınlandıysa en son sırada olsun".
    # Gerekçe: takipçi o haberi gün içinde zaten gördü; başa koymak
    # turun ilk izlenimini tekrarla harcıyor.
    "daha_once_yayinlandi": "INTEGER DEFAULT 0",
    # Zamanlanmış yayın: bu tur ne zaman yayınlanacak (ISO 8601, UTC).
    #
    # ⚠️ HASSASİYET ±30 DAKİKA. Zamanı gelen turu son dakika kontrolü
    # yayınlıyor ve o cron 30 dakikada bir çalışıyor. Daha hassas olması
    # için cron sıklaştırılmalı; ölçüldü (20 Ağu 2026): 15 dakikaya
    # çıkarmak Actions kullanımını 594'ten 1122 dk/ay'a taşıyor.
    "planlanan_yayin": "TEXT",
    # "🔀 Başka fotoğraf" düğmesine kaç kez basıldı — Commons/Pexels
    # aday listesinde kaçıncı sıradayız.
    #
    # ⚠️ Bu sayaç olmadan düğme HİÇ İŞE YARAMIYORDU: katmanlar her
    # zaman `adaylar[0]` döndürüyordu, yani kaç kez basılırsa basılsın
    # aynı fotoğraf geliyordu (20 Ağu 2026).
    "gorsel_deneme": "INTEGER DEFAULT 0",
    # Değiştirilen görselin ADAY URL'si — kullanıcı onaylayana kadar
    # `gorsel_url` üzerine yazılmıyor.
    "gorsel_url_aday": "TEXT",
    # "Başka fotoğraf" üç aday sunuyor; seçilene kadar hepsi burada
    # JSON listesi olarak duruyor (url, story_url, katman, atif, yol).
    "gorsel_adaylari": "TEXT",
    "story_url_aday": "TEXT",
    "gorsel_yolu_aday": "TEXT",
    "gorsel_kaynagi_aday": "TEXT",
    "gorsel_atif_aday": "TEXT",
    # Bu haber TEKİL post olarak bir daha sunulmasın — yalnızca
    # carousel turunda yayınlansın.
    #
    # ⚠️ NEDEN GEREKTİ (20 Ağu 2026): "Türkiye'de yağışlar son 66 yılın
    # zirvesinde" haberi 23 dakika arayla İKİ KEZ tekil post olarak
    # onaya sunuldu. Kullanıcı "atla" dediğinde haber havuza dönüyor
    # (`durum='metin_hazir'`, `son_dakika=0`) ve bir sonraki kontrolde
    # yeniden aday oluyor — kısır döngü. "Onay verilmezse haber
    # ELENMEZ" kararı doğru, ama tekil post olarak ısrar etmek yanlış.
    # Bu işaret haberi turda bırakıyor, tekil adaylıktan çıkarıyor.
    "sadece_tur": "INTEGER DEFAULT 0",
    # Tekil post için BAŞLIK ÖNERİSİ olarak Telegram'a gönderildi mi?
    #
    # ⚠️ Aynı haberi her kontrolde tekrar önermeyi engelliyor. Kontrol
    # 20 dakikada bir çalışıyor; işaret olmadan aynı üç başlık gün boyu
    # tekrar tekrar gelir ve öneri mesajı gürültüye dönerdi.
    "oneri_gonderildi": "INTEGER DEFAULT 0",
    # Threads'e paylaşıldıysa zincirin ana gönderi id'si.
    #
    # ⚠️ MÜKERRER PAYLAŞIMI ÖNLÜYOR. `gecmisi_paylas.py` önce bu kolona
    # bakıyor; doluysa turu atlıyor. Olmadığında script her çalıştırmada
    # baştan başlıyordu ve 18 Ağu 2026'da aynı tur üç kez yayınlandı
    # (biri `--adet 1` denemesinden, ikisi sonraki çalıştırmadan).
    "threads_post_id": "TEXT",
    # Facebook albüm postunun id'si.
    #
    # ⚠️ SİLEBİLMEK İÇİN ŞART. Önce yalnızca loga yazılıyordu; yayınlanan
    # bir postu geri almak gerektiğinde id elde olmadığı için Facebook'a
    # elle girmek gerekiyordu. Instagram'da silme API'den mümkün DEĞİL
    # (Graph API izin vermiyor), ama Facebook ve Threads silinebiliyor.
    "facebook_post_id": "TEXT",
    "facebook_reel_id": "TEXT",
    # Story id'leri: story 24 saatte kendiliğinden düşüyor, yine de
    # yayından kaldırırken birlikte silinebilsin diye tutuluyor.
    "story_post_id": "TEXT",
    "twitter_post_id": "TEXT",
    "youtube_post_id": "TEXT",
    "tiktok_post_id": "TEXT",
    "onem_puani": "INTEGER",
    "tur": "TEXT",
    "telegram_message_id": "INTEGER",
    "gonderim_zamani": "TEXT",
    "hatirlatma_sayisi": "INTEGER NOT NULL DEFAULT 0",
    "ertelenme_sayisi": "INTEGER NOT NULL DEFAULT 0",
    # Haberin sitesinden çekilen tam gövde metni (Adım 2).
    # İki işe yarıyor:
    #   1) Gemini'ye RSS teaser'ı yerine bunu veriyoruz — ölçtük, teaser'la
    #      model bilgi boşluğunu uyduruyor.
    #   2) Onay aşamasında kaynak metni görebilesin diye saklıyoruz:
    #      "modelin yazdığı bu cümle haberde gerçekten var mı?"
    "makale_metni": "TEXT",
    # --- Adım 3: slayt görselini besleyen alanlar ---
    # Başlığın altına basılan tek cümlelik özet
    "slayt_ozet": "TEXT",
    # Commons araması için kişi/kurum adı (tanınmış biri yoksa boş)
    "gorsel_konu": "TEXT",
    # Pexels araması için İngilizce temsili terim
    "gorsel_temsili": "TEXT",
    # Sağ üstteki bayrak: ISO 3166-1 alpha-2 kodu + Türkçe ülke adı
    "ulke_kodu": "TEXT",
    "ulke_adi": "TEXT",
    # Smart Brevity editoryal alanları
    "neden_onemli": "TEXT",
    "sirada_ne_var": "TEXT",
    "sana_etkisi": "TEXT",
    "etkilesim_sorusu": "TEXT",
    # Slayt içi mini veri rozeti (infografik) alanları
    "veri_karti_etiket": "TEXT",
    "veri_karti_eski": "TEXT",
    "veri_karti_yeni": "TEXT",
    "veri_karti_yon": "TEXT",
    # İkili aktör / Split-Screen için JSON listesi
    "gorsel_ikili": "TEXT",
    # Görselin hangi katmandan geldiği: commons / pexels / gradyan / ai.
    # Onay mesajında göstermek ve sonradan "hangi katman ne sıklıkta
    # tutuyor" diye ölçebilmek için tutuluyor.
    "gorsel_kaynagi": "TEXT",
    # Fotoğrafın atıf metni ("Foto: X / Y / CC BY 4.0").
    # DB'de duruyor çünkü caption yayın ANINDA yeniden kuruluyor: hazırlık
    # ile onay arasında saatler geçebiliyor ve o sırada süreç ölüyor.
    # Bellekte tutulsaydı Commons'ın CC BY atfı yayında kaybolurdu — bu
    # lisans ihlali olurdu.
    "gorsel_atif": "TEXT",
    # Bu haber "son dakika" olarak mı sunuldu? Akşam turundan ayırmak
    # için: son dakika turunun 1 saatlik ömrü var, akşam turunun yok.
    "son_dakika": "INTEGER DEFAULT 0",
    # Bu tur/post hangi kanallarda yayınlanacak? ("ig,story,threads,facebook")
    # Kullanıcı onay aşamasında butonlarla seçiyor; zamanlanmış yayınlar
    # ve yeniden yayınlama bu tercihi hatırlasın diye saklanıyor.
    "yayin_kanallari": "TEXT",
    # Tur içindeki slayt sırası (1, 2, 3... 10). Kullanıcı slaytları
    # yukarı/aşağı taşıdığında veya manşet yaptığında bu sıra güncellenir.
    "slayt_sirasi": "INTEGER DEFAULT 0",
    # Turun story görselinin imgbb adresi. Turun İLK haberine yazılıyor;
    # story tur başına tek olduğu için her satıra kopyalamaya gerek yok.
    "story_url": "TEXT",
    # Son dakika postunun İKİNCİ slaytı (detay sayfası).
    # Ayrı kolon şart: `gorsel_url` tek adres tutuyor ve son dakika
    # turu 2 slayt üretiyor. Bu kolon olmadan ikinci slayt yayın
    # anında kayboluyor ve Instagram "carousel en az 2 görsel ister"
    # diye reddediyor — 17 Ağu 2026 sabahı tam olarak bu oldu.
    "detay_url": "TEXT",
    # Son dakika slaytlarındaki uzun anlatım (ig_caption'dan AYRI).
    # ig_caption Instagram açıklaması için 2-3 cümle; bu ise slaytlara
    # yayılan 120-220 kelimelik metin. Sayfa başına ~75 kelime sığıyor,
    # yani 2-3 slayt ediyor.
    "detay_metni": "TEXT",
    # --- Vurgu öğeleri (opsiyonel, yoksa NULL) ---
    # Detay sayfalarında iri rakam ve alıntı bloğu olarak basılıyor.
    # Alıntı kaynakta birebir doğrulanıyor (dogrula.alintiyi_denetle);
    # doğrulanamazsa kullanılmıyor — uydurma alıntı en ağır hata.
    "kanca": "TEXT",
    "golge_karar": "TEXT",
    "vurgu_sayi": "TEXT",
    "vurgu_etiket": "TEXT",
    "alinti": "TEXT",
    "alinti_sahibi": "TEXT",
    # --- Sosyal Medya Algoritma ve Etkileşim Metrikleri (Faz 3) ---
    "erisim": "INTEGER DEFAULT 0",
    "kaydetme": "INTEGER DEFAULT 0",
    "paylasim": "INTEGER DEFAULT 0",
    "yorum": "INTEGER DEFAULT 0",
    "begeni": "INTEGER DEFAULT 0",
    "metrik_zamani": "TEXT",
    # --- Yatay Odak / Kadraj Konumu (0=sol, 50=orta, 100=sağ) ---
    "odak_x_yuzde": "INTEGER DEFAULT 50",
    "odak_kilitli": "INTEGER DEFAULT 0",
    # --- Dinamik Özel Detay Slaytı Şablonları (src/sablonlar/) ---
    "detay_sablonu": "TEXT DEFAULT 'standart'",
    "sablon_verisi": "TEXT",
    "video_url": "TEXT",
    # --- Çoklu Kaynak Teyidi & Çelişki Notu ---
    "kaynak_celiskisi": "TEXT",
    # --- Habere Özel Türkçe Telaffuz Sözlüğü (JSON: {"F-16": "ef on altı"}) ---
    "telaffuz_sozlugu": "TEXT",
}


log = logging.getLogger(__name__)

def baglan():
    """
    Veritabanına bağlan. Dosya yoksa oluşturur.

    ⚠️ "database is locked" HATASININ ÇÖZÜMÜ BURADA (20 Ağu 2026).
    Öneri listesinden iki haber seçildiğinde ilki üretiliyor, ikincisi
    bu hatayla düşüyordu. Sebep: `onay_isle` kendi bağlantısını açık
    tutarken `son_dakika`yı çağırıyor, o da AYRI bir bağlantı açıp
    yazmaya çalışıyor.

    Varsayılan `journal_mode=delete`'te tek yazar bütün veritabanını
    kilitliyor. WAL modunda okuyucular yazarı engellemiyor ve iki
    bağlantı yan yana çalışabiliyor. `busy_timeout` da 5 sn'den 30
    sn'ye çıkarıldı: görsel üretimi ve imgbb yüklemesi sırasında
    yazma birkaç saniye bekleyebiliyor, 5 saniye dar kalıyordu.
    """
    DB_YOLU.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_YOLU, timeout=30)
    con.row_factory = sqlite3.Row       # sonuçlara sütun adıyla erişebilmek için
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA busy_timeout = 30000")
    return con


def kur(con=None):
    """
    Tabloları yoksa yaratır, varsa eksik kolonları ekler.
    Her çalıştırmada güvenle çağrılabilir — mevcut veriye dokunmaz.
    `con` verilirse o bağlantıyı kullanır, verilmezse varsayılan DB_YOLU'na bağlanır.
    """
    def _uygula(c):
        c.executescript(SEMA)
        mevcut = {s["name"] for s in c.execute("PRAGMA table_info(haberler)")}
        for kolon, tanim in EK_KOLONLAR.items():
            if kolon not in mevcut:
                c.execute(f"ALTER TABLE haberler ADD COLUMN {kolon} {tanim}")
        c.commit()

    if con is not None:
        _uygula(con)
    else:
        with baglan() as c:
            _uygula(c)


def ayar_oku(con, anahtar: str, varsayilan=None):
    satir = con.execute(
        "SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar,)
    ).fetchone()
    return satir["deger"] if satir else varsayilan


def ayar_yaz(con, anahtar: str, deger):
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
        (anahtar, str(deger)),
    )


def haber_ekle(con, haber: dict) -> bool:
    """
    Tek bir haberi ekler.
    Aynı link daha önce eklendiyse SQLite sessizce yok sayar (INSERT OR IGNORE).
    Gerçekten eklendiyse True, tekrar olduğu için atlandıysa False döner.
    """
    imlec = con.execute(
        """
        INSERT OR IGNORE INTO haberler
            (kaynak, kategori, agirlik, baslik_orj, link, ozet_orj, yayin_tarihi)
        VALUES
            (:kaynak, :kategori, :agirlik, :baslik_orj, :link, :ozet_orj, :yayin_tarihi)
        """,
        haber,
    )
    return imlec.rowcount > 0


def durum_guncelle(con, haber_id: int, durum: str, hata: str | None = None):
    """Bir haberin akıştaki durumunu değiştirir."""
    con.execute(
        "UPDATE haberler SET durum = ?, hata_mesaji = ? WHERE id = ?",
        (durum, hata, haber_id),
    )


OZNE_TIPLERI = ("kisi", "kurum", "urun", "olay")


def _gecerli_ozne_tipi(deger) -> str | None:
    """
    Görsel özne tipini beyaz listeden geçirir.

    ⚠️ ŞEMADAKİ `enum` TEK BAŞINA YETMİYOR — `_gecerli_kategori` ile aynı
    gerekçe: model şemayı ihlal edebiliyor ve eski kayıtlar başka
    yollardan geliyor. Tanınmayan değer None kalır; `arkaplan_sec` o
    durumda eski (tip bilmeyen) davranışına düşer, yani sessizce yanlış
    kaynağa gitmez.
    """
    d = (deger or "").strip().lower()
    return d if d in OZNE_TIPLERI else None


def _gecerli_kategori(deger) -> str | None:
    """
    Modelin verdiği kategoriyi doğrular.

    ⚠️ BEYAZ LİSTE ZORUNLU. Listede olmayan bir kategori sessiz hasar
    veriyor: `gorsel.serit_renkleri` onu tanımadığı için slayt
    "turkiye" rengine düşüyor, `secim.kategori_katsayilari` de
    tanımadığı için ön elemede varsayılan katsayı uygulanıyor —
    ikisi de hata vermeden yanlış çalışıyor.

    Şemada `enum` var ama tek savunma o olmamalı: model şemayı
    ihlal edebiliyor ve eski kayıtlar başka yollardan da geliyor.
    """
    from .generate_text import KATEGORILER
    ad = (deger or "").strip().lower()
    return ad if ad in KATEGORILER else None


_TELAFFUZ_ONEK = "telaffuz:"


def telaffuz_onbellek_al(con=None) -> dict[str, str]:
    """Veritabanındaki öğrenen telaffuz sözlüğünü (ayarlar 'telaffuz:*') döndürür."""
    from . import okunus
    if con is None:
        if not DB_YOLU.exists():
            return {}
        try:
            with sqlite3.connect(f"file:{DB_YOLU}?mode=ro", uri=True, timeout=5) as c:
                c.row_factory = sqlite3.Row
                return telaffuz_onbellek_al(c)
        except Exception:
            return {}
    try:
        satirlar = con.execute(
            "SELECT anahtar, deger FROM ayarlar WHERE anahtar LIKE ?",
            (f"{_TELAFFUZ_ONEK}%",),
        ).fetchall()
    except Exception:
        return {}
    ham = {
        s["anahtar"][len(_TELAFFUZ_ONEK):]: s["deger"]
        for s in satirlar
        if s["anahtar"] and s["deger"]
    }
    return okunus.sozluk_dogrula(ham)


def telaffuz_onbellek_kaydet(con, sozluk) -> int:
    """Bağlamdan bağımsız güvenli yeni telaffuzları ayarlar tablosuna (satır bazlı) kaydeder."""
    from . import okunus
    dogrulanmis = okunus.sozluk_dogrula(sozluk)
    eklenen = 0
    for k, v in dogrulanmis.items():
        if okunus.onbellege_uygun_mu(k):
            ayar_yaz(con, f"{_TELAFFUZ_ONEK}{k}", v)
            eklenen += 1
    return eklenen


def metin_kaydet(con, haber_id: int, uretilen: dict, makale_metni: str | None = None):
    """
    Gemini'nin ürettiği Instagram metnini kaydeder ve haberi
    'metin_hazir' durumuna geçirir.

    `uretilen` sözlüğü şunları içermeli:
        ig_baslik, ig_caption, ig_hashtag (liste), onem_puani (int),
        slayt_ozet, gorsel_konu, gorsel_temsili, ulke_kodu, ulke_adi

    Hashtag'i veritabanında boşlukla ayrılmış tek metin olarak tutuyoruz
    ('#' işareti olmadan). Böyle saklamak SQL'de aramayı kolaylaştırıyor;
    '#' işaretini gösterirken ekliyoruz.
    """
    etiketler = uretilen.get("ig_hashtag") or []
    if isinstance(etiketler, str):
        etiketler = etiketler.split()

    from . import filtre, okunus
    telaffuz_dict = okunus.sozluk_dogrula(uretilen.get("telaffuz_sozlugu"))
    telaffuz_json = json.dumps(telaffuz_dict, ensure_ascii=False) if telaffuz_dict else None
    km = filtre.kapak_maddeler_coz(uretilen.get("kapak_maddeler"))
    km_json = json.dumps(km, ensure_ascii=False) if km else None

    con.execute(
        """
        UPDATE haberler
           SET ig_baslik         = ?,
               ig_caption        = ?,
               ig_hashtag        = ?,
               onem_puani        = ?,
               slayt_ozet        = ?,
               detay_metni       = ?,
               kanca             = ?,
               vurgu_sayi        = ?,
               vurgu_etiket      = ?,
               alinti            = ?,
               alinti_sahibi     = ?,
               gorsel_ozne_tipi  = ?,
               gorsel_baglam     = ?,
               gorsel_konu       = ?,
               gorsel_temsili    = ?,
               kategori          = COALESCE(?, kategori),
               ulke_kodu         = ?,
               ulke_adi          = ?,
               neden_onemli      = ?,
               sirada_ne_var     = ?,
               sana_etkisi       = ?,
               etkilesim_sorusu  = ?,
               veri_karti_etiket = ?,
               veri_karti_eski   = ?,
               veri_karti_yeni   = ?,
               veri_karti_yon    = ?,
               gorsel_ikili      = ?,
               detay_sablonu     = COALESCE(?, detay_sablonu, 'standart'),
               sablon_verisi     = COALESCE(?, sablon_verisi),
               kaynak_celiskisi  = ?,
               telaffuz_sozlugu  = ?,
               kapak_maddeler    = ?,
               makale_metni      = COALESCE(?, makale_metni),
               durum             = 'metin_hazir',
               hata_mesaji       = NULL
         WHERE id = ?
        """,
        (
            uretilen.get("ig_baslik"),
            uretilen.get("ig_caption"),
            " ".join(e.lstrip("#") for e in etiketler),
            uretilen.get("onem_puani"),
            uretilen.get("slayt_ozet"),
            uretilen.get("detay_metni"),
            (uretilen.get("kanca") or "").strip() or None,
            (uretilen.get("vurgu_sayi") or "").strip() or None,
            (uretilen.get("vurgu_etiket") or "").strip() or None,
            (uretilen.get("alinti") or "").strip() or None,
            (uretilen.get("alinti_sahibi") or "").strip() or None,
            _gecerli_ozne_tipi(uretilen.get("gorsel_ozne_tipi")),
            (uretilen.get("gorsel_baglam") or "").strip() or None,
            (uretilen.get("gorsel_konu") or "").strip() or None,
            (uretilen.get("gorsel_temsili") or "").strip() or None,
            _gecerli_kategori(uretilen.get("kategori")),
            (uretilen.get("ulke_kodu") or "").strip().lower() or None,
            (uretilen.get("ulke_adi") or "").strip() or None,
            (uretilen.get("neden_onemli") or "").strip() or None,
            (uretilen.get("sirada_ne_var") or "").strip() or None,
            (uretilen.get("sana_etkisi") or "").strip() or None,
            (uretilen.get("etkilesim_sorusu") or "").strip() or None,
            (uretilen.get("veri_karti_etiket") or "").strip() or None,
            (uretilen.get("veri_karti_eski") or "").strip() or None,
            (uretilen.get("veri_karti_yeni") or "").strip() or None,
            (uretilen.get("veri_karti_yon") or "").strip() or None,
            json.dumps(uretilen.get("gorsel_ikili", [])) if isinstance(uretilen.get("gorsel_ikili"), list) else None,
            (uretilen.get("detay_sablonu") or "").strip().lower() or None,
            (
                json.dumps(uretilen["sablon_verisi"], ensure_ascii=False)
                if isinstance(uretilen.get("sablon_verisi"), dict)
                else ((uretilen.get("sablon_verisi") or "").strip() or None)
            ),
            (uretilen.get("kaynak_celiskisi") or "").strip() or None,
            telaffuz_json,
            km_json,
            makale_metni,
            haber_id,
        ),
    )
    if telaffuz_dict:
        try:
            telaffuz_onbellek_kaydet(con, telaffuz_dict)
        except Exception:
            pass


def bekleyenler(con, durum: str = "yeni", limit: int = 10):
    """
    Belirli durumdaki haberleri, önce ağırlığı yüksek ve yeni olanlar
    gelecek şekilde getirir. Bir sonraki adım (Gemini) bunu kullanacak.
    """
    return con.execute(
        """
        SELECT *
        FROM haberler
        WHERE durum = ?
        ORDER BY agirlik DESC, yayin_tarihi DESC
        LIMIT ?
        """,
        (durum, limit),
    ).fetchall()


def ozet_istatistik(con):
    """Hangi durumda kaç haber var — ekrana basmak için."""
    return con.execute(
        "SELECT durum, COUNT(*) AS adet FROM haberler GROUP BY durum ORDER BY adet DESC"
    ).fetchall()


def kaynak_dagilimi(con):
    """Hangi kaynaktan kaç haber geldi."""
    return con.execute(
        "SELECT kaynak, COUNT(*) AS adet FROM haberler GROUP BY kaynak ORDER BY adet DESC"
    ).fetchall()


# VACUUM eşiği: bu kadar kayıt silinmediyse dosyayı yeniden yazmıyoruz.
#
# ⚠️ VACUUM'U HER GÜN ÇALIŞTIRMA. Dosyanın tamamını yeniden düzenliyor;
# `haber.db` her job'da git'e commit edildiği için bu, git'in delta
# sıkıştırmasını işe yaramaz hale getiriyor ve geçmişi tam boyutta bir
# kopya daha büyütüyor. Ancak kayda değer bir küçülme varsa değer.
VACUUM_ESIGI = 100


def eski_kayitlari_temizle(con, gun: int = 7) -> int:
    """
    Yayınlanmamış eski haberleri siler. Silinen kayıt sayısını döner.

    ⚠️ YAYINLANMIŞ HABER ASLA SİLİNMEZ. Mükerrer engeli geçmişe
    bakıyor (`secim.yayinlanmis_konular`) ve o kayıtlar aynı haberin
    tekrar yayınlanmasını önlüyor; silmek 1j/1z'deki mükerrer
    sorununu geri getirir.

    ⚠️ NEDEN GEREKTİ (21 Ağu 2026): hiç temizlik yoktu. 8 günde 3134
    kayıt birikti ve `.git` klasörü **237 MB**'a çıktı — veritabanı her
    job'da commit ediliyor ve ikili dosya olduğu için git onu
    sıkıştıramıyor. Ölçüldü: 30 MB/gün büyüme, 6 ay sonra ~5 GB
    (GitHub'ın yumuşak limiti).

    Silinen haberler zaten kullanılamaz durumda: tazelik sınırı 36
    saat, yani 7 günlük bir kayıt hiçbir akışta aday olamıyor.
    """
    silinen = con.execute(
        "DELETE FROM haberler "
        "WHERE durum != 'yayinlandi' "
        "  AND cekilme_zamani < datetime('now', ?)",
        (f"-{gun} day",),
    ).rowcount
    con.commit()

    if silinen >= VACUUM_ESIGI:
        # ⚠️ VACUUM işlem dışında çalışmalı; açık işlem varsa hata verir.
        con.isolation_level = None
        try:
            con.execute("VACUUM")
        finally:
            con.isolation_level = ""
        log.info("veritabanı sıkıştırıldı (VACUUM)")

    if silinen:
        log.info("%s eski kayıt silindi (%s günden eski, yayınlanmamış)",
                 silinen, gun)
    return silinen

# ---------------------------------------------------------------- red günlüğü

RED_SEBEPLERI = {
    "hata":     "olgusal hata / yanlış bilgi",
    "ilgisiz":  "ilgi çekmez / sıkıcı",
    "tekrar":   "bunu zaten paylaştık",
    "gorsel":   "görsel kötü veya alakasız",
    "dil":      "başlık/metin kötü",
    "riskli":   "hassas veya riskli konu",
}


def red_gunlugune_yaz(con, haber, karar: str, sebep: str = "",
                      basan: str = "", golge: tuple[str, str] | None = None) -> None:
    """
    Bir yayın/red kararını kalıcı günlüğe yazar.

    ⚠️ NİYE AYRI TABLO: `eski_kayitlari_temizle` yayınlanmamış kaydı
    siliyor, reddedilen haber `durum='iptal'` olup birkaç gün sonra
    yok oluyordu — sistem kendi red geçmişini siliyordu. ÖLÇÜLDÜ
    (23 Kas): DB'de yalnızca 8 iptal kaydı kalmıştı, 7'si tek olay;
    30 günlük %18,5'lik red oranı ancak Actions log'ları tek tek
    okunarak çıkarılabildi.

    ⚠️ Günlük ASLA akışı bozmamalı — yazma patlarsa sessizce geçiyor.
    """
    try:
        h = dict(haber) if hasattr(haber, "keys") else (haber or {})
        gk, gn = (golge or ("", ""))
        con.execute(
            "INSERT INTO red_gunlugu (haber_id, baslik, kategori, onem_puani, "
            "karar, sebep, basan, golge_karar, golge_not) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (h.get("id"), (h.get("ig_baslik") or h.get("baslik_orj") or "")[:300],
             h.get("kategori"), h.get("onem_puani"), karar, sebep, basan, gk, gn),
        )
        con.commit()
    except Exception as e:                             # noqa: BLE001
        log.warning("red günlüğüne yazılamadı: %s", e)


def golge_capraz_tablo(con, gun: int = 30) -> dict:
    """
    "Katman ne dedi / insan ne dedi" çapraz tablosu.

    Otomatik yayına geçiş kararının dayanağı bu olacak: katmanların
    insanla ne kadar örtüştüğünü ölçer. Dört hücre — katman geçirir
    + insan yayınlar (uyum), katman reddeder + insan yayınlar (katman
    fazla katı), katman geçirir + insan reddeder (katman kör),
    ikisi de reddeder (uyum).
    """
    satirlar = con.execute(
        "SELECT karar, golge_karar, COUNT(*) n FROM red_gunlugu "
        f"WHERE zaman >= datetime('now','-{int(gun)} day') "
        "GROUP BY karar, golge_karar").fetchall()
    tablo: dict = {}
    for r in satirlar:
        tablo[(r[0], r[1])] = r[2]
    return tablo

