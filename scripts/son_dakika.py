"""
son_dakika.py — Gün içinde önemli haber çıktıysa 2 slaytlık post hazırlar.

AKŞAM TURUNDAN FARKI:
    Akşam turu günün 10 haberini toplu veriyor. Bu script tek bir haberi,
    çıktığı anda veriyor. Format da farklı: 2 slayt — birincisi dikkat
    çeker (fotoğraf + başlık), ikincisi anlatır (sade zemin + detay).

KARARLAR (16 Ağu 2026, kullanıcıyla konuşuldu):
    * Eşik: onem_puani >= 8
    * Onay ŞART, ama 1 saat içinde onaylanmazsa kendiliğinden iptal.
      Bayat bir "son dakika" postu atmak, hiç atmamaktan kötü.
    * Günde en fazla 2 son dakika. Akşam turuyla birlikte günde 3 post —
      Instagram için sağlıklı aralık, takipçi yorulmuyor.

NEDEN ONAY KALDIRILMADI:
    Son dakika haberleri EN ÇOK düzeltilen haberlerdir; ilk dakikalarda
    sayılar ve isimler değişir. Doğrulama katmanımız "kaynakta ne yazıyorsa
    o" diyor ama kaynağın kendisi 20 dakika sonra güncelleniyor. Yani
    otomatik yayının en riskli olduğu yer tam burası.

ÇALIŞTIRMA:
    python scripts/son_dakika.py           (kontrol et, gerekiyorsa hazırla)
    python scripts/son_dakika.py --kuru    (Telegram'a GÖNDERME)
"""

import html
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

import yaml                                       # noqa: E402

from src import (                                  # noqa: E402
    aday, ayar, caption, db, db_senkron, hata_bildir, dogrula, facebook,
    fetch_article, fetch_kadro, fetch_kulup_logo, fetch_news, instagram,
    make_image, otomatik_onay, threads,
    secim, slaytlar, spor_yonetimi, telegram_bot, tur_icerigi, upload_image, yonetim,
)
from src import generate_text                      # noqa: E402
from src.generate_text import metinleri_uret       # noqa: E402

log = logging.getLogger("sondakika")

# Onaylanmayan son dakika turu kaç dakika sonra kendiliğinden düşsün (24 saat).
OMUR_DAKIKA = 24 * 60

# Haber kaç saatten eskiyse artık "son dakika" sayılmaz.
# ⚠️ Config'den okunuyor — sabit 3 saat ölçüldüğünde çok dar çıktı:
# havuzdaki 228 hazır metnin 224'ü bu filtreye takılıyordu ve tekil
# post 5 saat boyunca hiç çıkmadı (19 Ağu 2026).
TAZELIK_SAAT_VARSAYILAN = 5


def _tazelik_saat(ayarlar: dict | None = None) -> int:
    if not ayarlar:
        return TAZELIK_SAAT_VARSAYILAN
    return ayarlar["genel"].get("son_dakika_tazelik_saat",
                                TAZELIK_SAAT_VARSAYILAN)

# TR saatiyle gece aralığı. UTC+3 sabit (yaz saati yok).
GECE_BASI_TR, GECE_SONU_TR = 23, 7


def _tr_saat() -> int:
    """Şu anki TR saati. Türkiye UTC+3, yaz saati uygulaması yok."""
    return (datetime.now(timezone.utc) + timedelta(hours=3)).hour


def gece_mi() -> bool:
    saat = _tr_saat()
    return saat >= GECE_BASI_TR or saat < GECE_SONU_TR


def gecerli_esik(ayarlar: dict, kategori: str | None = None) -> int:
    """
    Bu haberin tekil post olabilmesi için gereken önem puanı.

    İKİ ŞEY BELİRLİYOR:

    1. GECE Mİ — gece eşiği daha yüksek. Gece hazırlanan post sabaha
       kalıyor, yani onaylandığında 5-8 saatlik bir haber oluyor; bu
       gecikmeyi ancak gerçekten büyük bir olay hak ediyor.

    2. KATEGORİ — ⚠️ TEK EŞİK SPOR VE EKONOMİYİ TAMAMEN DIŞLIYORDU.
       Ölçüldü (19 Ağu 2026, son 3 gün): ekonomi 18 haberin 8+ alanı
       SIFIR (en yükseği 7), spor 15 haberin 8+ alanı SIFIR (en yükseği
       7). Eşik 8 iken o kategorilerden tekil post çıkması matematiksel
       olarak imkansızdı.

       Sebep, önem puanının kendisinin kategoriye göre farklı
       dağılması: "ülke gündemi" haberleri doğaları gereği daha yüksek
       puan alıyor. Aynı çatı altında yarıştırmak yerine her kategoriye
       kendi eşiği veriliyor — bu, ön elemedeki kategori katsayısı
       mantığının tekil postlara uygulanmış hali.
    """
    g = ayarlar["genel"]
    taban = (g.get("gece_puan_esigi", 9) if gece_mi()
             else g.get("son_dakika_puan_esigi", 8))

    esikler = g.get("son_dakika_kategori_esikleri", {}) or {}
    if kategori and kategori in esikler:
        # Gece kuralı kategori eşiğinde de geçerli: bir puan daha zor.
        return esikler[kategori] + (1 if gece_mi() else 0)
    return taban


def bugunku_kategori_sayisi(con, kategori: str) -> int:
    """Bugün bu kategoriden kaç tekil post yayınlandı?"""
    return con.execute(
        "SELECT COUNT(*) FROM haberler WHERE son_dakika = 1 "
        "AND durum = 'yayinlandi' AND kategori = ? "
        "AND date(gonderim_zamani) = date('now')",
        (kategori,),
    ).fetchone()[0]


def omru_bitti_mi(gonderim: str, ayarlar: dict) -> bool:
    """
    Bu tur düşürülmeli mi?

    Görselleri üretilmiş bir haber 24 saat boyunca Telegram'da onaya hazır bekler.
    Kullanıcı onay verdiği sürece 24 saat boyunca yayınlanabilir.
    """
    try:
        t = datetime.fromisoformat(gonderim).replace(tzinfo=timezone.utc)
    except ValueError:
        return False

    simdi = datetime.now(timezone.utc)
    return simdi - t > tur_icerigi.SON_DAKIKA_ONAY_OMRU


def _bugun_anahtari() -> str:
    return "son_dakika_" + datetime.now(timezone.utc).strftime("%Y-%m-%d")


def bugunku_sayi(con) -> int:
    """
    Bugün YAYINLANMIŞ tekil post sayısı.

    ⚠️ ESKİDEN AYRI BİR SAYAÇ OKUNUYORDU ve o sayaç haber ONAYA
    SUNULDUĞUNDA artıyordu, yayınlandığında değil. 21 Ağu 2026'da
    ölçüldü: sayaç 10 (sınır dolu) ama gerçekte yalnızca 6 post
    yayınlanmıştı — onaylamadığın 4 haber günlük kotayı yemişti ve
    yeni seçimler sessizce reddediliyordu.

    Artık veritabanına soruyoruz: tek doğru kaynak yayının kendisi.
    """
    return con.execute(
        "SELECT COUNT(*) FROM haberler "
        "WHERE son_dakika = 1 AND durum = 'yayinlandi' "
        "AND date(gonderim_zamani, '+3 hours') = date('now', '+3 hours')"
    ).fetchone()[0]


def sayaci_artir(con) -> None:
    db.ayar_yaz(con, _bugun_anahtari(), bugunku_sayi(con) + 1)
    con.commit()


# Planlanan saatin ne kadar üstüne çıkılırsa yayın vazgeçilir.
# Sebep: cron atlanabiliyor (GitHub cron gecikmesi 5-30 dk, nadiren
# tamamen kaçıyor). 4 saat geciken bir "şimdi yayınla" kararı artık
# kullanıcının verdiği karar değil — haber bayatlamış olur.
PLAN_AZAMI_GECIKME_SAAT = 4


def planli_yayin_hatirlat(con, mesaj_id: int, baslik: str, an: datetime, gecikme_dk: int, neden: str = "gecikme") -> None:
    """
    Planlanan yayının saati geldiğinde/geçtiğinde veya bir aksaklık durumunda
    Telegram grubuna hatırlatma ve doğrudan yayınlama butonu gönderir.
    Mükerrer uyarıyı önlemek için her durum (gecikme / azami_gecikme / hata) en fazla bir kez uyarılır.
    """
    kilit_anahtar = f"plan_hatirlatildi_{mesaj_id}_{neden}"
    try:
        satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (kilit_anahtar,)).fetchone()
        if satir:
            return
    except Exception:
        pass

    tr_saat = an.astimezone(timezone(timedelta(hours=3))).strftime("%H:%M")
    if neden == "hata":
        baslik_metin = "⚠️ <b>Planlanan Yayın Gerçekleştirilemedi!</b>"
        aciklama = "Otomatik yayın akışında bir aksaklık oluştu, içerik askıda kaldı."
    elif neden == "azami_gecikme":
        baslik_metin = "⚠️ <b>Planlanan Yayın Zaman Aşımına Uğradı!</b>"
        aciklama = f"Planlanan saat ({tr_saat}) üzerinden uzun süre geçtiği için otomatik yayın durduruldu."
    else:
        baslik_metin = "⏰ <b>Planlanan Yayın Hatırlatması (Askıda / Gecikti)</b>"
        aciklama = f"Planlanan saat (TR {tr_saat}) üzerinden <b>{int(gecikme_dk)} dakika</b> geçti ancak yayın henüz tamamlanamadı."

    temiz_baslik = html.escape(baslik or "Planlanan Gönderi")
    mesaj = (
        f"{baslik_metin}\n\n"
        f"📰 <b>#{mesaj_id}:</b> {temiz_baslik}\n"
        f"🕒 <b>Planlanan Saat:</b> TR {tr_saat}\n"
        f"ℹ️ {aciklama}\n\n"
        f"İçeriği hemen yayına almak veya iptal etmek için:"
    )
    butonlar = [
        [
            {"text": "🚀 Hemen Şimdi Yayınla", "callback_data": f"yayinla:{mesaj_id}"},
            {"text": "🗑 İptal / Havuza At", "callback_data": f"iptal:{mesaj_id}"},
        ]
    ]
    try:
        telegram_bot.mesaj_gonder(mesaj, butonlar=butonlar, html=True)
        con.execute(
            "INSERT INTO ayarlar (anahtar, deger) VALUES (?, datetime('now')) "
            "ON CONFLICT(anahtar) DO UPDATE SET deger = datetime('now')",
            (kilit_anahtar,)
        )
        con.commit()
        log.info("Planlı yayın hatırlatması Telegram'a iletildi (%s, neden=%s)", mesaj_id, neden)
    except Exception as e:
        log.warning("Planlı yayın hatırlatması gönderilemedi (%s): %s", mesaj_id, e)


def planli_yayinlari_isle(con, ayarlar: dict) -> int:
    """
    Zamanı gelen planlanmış turları yayınlar.

    Bu, "yayınla" düğmesinin alt menüsünden seçilen gecikmeli yayının
    ikinci yarısı. Neden burada: GitHub Actions'ta "N dakika sonra
    çalıştır" diye bir şey YOK. İki seçenek vardı —
      * job içinde `sleep` beklemek: 2 saatlik plan 120 dakika Actions
        kotası yakardı, kota zaten sınırda (bkz. CLAUDE.md);
      * zamanı veritabanına yazıp mevcut bir cron'a baktırmak.
    İkincisi seçildi ve EK MALİYETİ SIFIR — bu kontrol zaten 30
    dakikada bir çalışıyor, tek eklenen bir SELECT.

    Bedeli hassasiyet: yayın planlanan saatle onu izleyen 30 dakika
    arasında çıkar. Menüdeki seçeneklerin 30'un katı olması bu yüzden.
    """
    simdi = datetime.now(timezone.utc)
    bekleyen = list(con.execute(
        "SELECT DISTINCT telegram_message_id AS mid, planlanan_yayin, yayin_kanallari "
        "FROM haberler WHERE planlanan_yayin IS NOT NULL "
        "AND durum IN ('onay_bekliyor', 'ertelendi') AND telegram_message_id IS NOT NULL"))
    if not bekleyen:
        return 0

    # onay_isle bu modülü import ediyor (çoklu seçimde tekil post
    # üretmek için); tepede import edersek döngü oluşur.
    from scripts import onay_isle                      # noqa: E402

    yayinlanan = 0
    for satir in bekleyen:
        mesaj_id = satir["mid"]
        try:
            an = datetime.fromisoformat(satir["planlanan_yayin"])
        except (TypeError, ValueError):
            log.warning("planlanan_yayin okunamadı (%s), plan siliniyor", mesaj_id)
            con.execute("UPDATE haberler SET planlanan_yayin = NULL "
                        "WHERE telegram_message_id = ?", (mesaj_id,))
            con.commit()
            continue

        haberler = onay_isle.turu_getir(con, mesaj_id)
        if not haberler:
            log.warning("planlı yayın %s: tur bulunamadı", mesaj_id)
            con.execute("UPDATE haberler SET planlanan_yayin = NULL "
                        "WHERE telegram_message_id = ?", (mesaj_id,))
            con.commit()
            continue

        ilk_baslik = haberler[0]["ig_baslik"] or haberler[0]["baslik_orj"] if haberler else ""

        if simdi < an:
            kalan = (an - simdi).total_seconds() / 60
            log.info("planlı yayın %s: %.0f dakika var", mesaj_id, kalan)
            continue

        gecikme = (simdi - an).total_seconds() / 3600
        gecikme_dk = (simdi - an).total_seconds() / 60

        # Eğer yayın planlanan saatten 15 dk veya daha fazla geciktiyse hatırlatma gönder
        if gecikme_dk >= 15:
            planli_yayin_hatirlat(con, mesaj_id, ilk_baslik, an, gecikme_dk, neden="gecikme")

        if gecikme > PLAN_AZAMI_GECIKME_SAAT:
            log.warning("planlı yayın %s %.1f saat gecikmiş, iptal", mesaj_id, gecikme)
            con.execute("UPDATE haberler SET planlanan_yayin = NULL "
                        "WHERE telegram_message_id = ?", (mesaj_id,))
            con.commit()
            planli_yayin_hatirlat(con, mesaj_id, ilk_baslik, an, gecikme_dk, neden="azami_gecikme")
            try:
                telegram_bot.sonucu_yaz(
                    mesaj_id,
                    f"⌛️ Planlanan yayın {gecikme:.0f} saat gecikti, "
                    "yapılmadı.\nHaber elenmedi — tur onay bekliyor.")
            except Exception as e:
                log.warning("gecikme mesajı yazılamadı: %s", e)
            continue

        log.info("planlı yayın zamanı geldi: %s", mesaj_id)
        oto_mu = otomatik_onay.oto_planli_mi(con, mesaj_id)
        otomatik_onay.oto_plan_temizle(con, mesaj_id)
        # Planı ÖNCE temizliyoruz: yayın yarıda patlarsa bir sonraki
        # kontrol aynı turu tekrar yayınlamaya kalkmasın (çift post).
        con.execute("UPDATE haberler SET planlanan_yayin = NULL "
                    "WHERE telegram_message_id = ?", (mesaj_id,))
        con.commit()

        if oto_mu:
            durak, _ = yonetim.duraklatildi_mi(con)
            if durak:
                log.info("planlı oto yayın %s: bot duraklatıldığı için beklemeye çekildi", mesaj_id)
                continue
            ok_mukerrer, not_mukerrer = otomatik_onay.katman0_mukerrer_denetimi(
                con, haberler[0], ayarlar
            )
            if not ok_mukerrer:
                log.warning("planlı oto yayın %s mükerrer denetimine takıldı: %s", mesaj_id, not_mukerrer)
                con.execute(
                    "UPDATE haberler SET son_dakika = 0, durum = 'metin_hazir' "
                    "WHERE telegram_message_id = ?",
                    (mesaj_id,),
                )
                con.commit()
                try:
                    telegram_bot.sonucu_yaz(
                        mesaj_id,
                        f"🔁 Bekleyen otomatik yayın durduruldu: {not_mukerrer}",
                    )
                except Exception:
                    pass
                continue

        if oto_mu:
            _oto_yayin_jitter_bekle(ayarlar)

        try:
            kanallar = satir["yayin_kanallari"] if "yayin_kanallari" in satir.keys() else None
            basan_etiket = "otomatik (planlı)" if oto_mu else "zamanlanmış"
            onay_isle.yayinla(con, ayarlar, haberler, mesaj_id, basan_etiket, kanallar=kanallar)
            sayaci_artir(con)
            yayinlanan += 1
        except Exception as e:
            log.exception("planlı yayın patladı (%s)", mesaj_id)
            planli_yayin_hatirlat(con, mesaj_id, ilk_baslik, an, gecikme_dk, neden="hata")
            try:
                # `nerede` önemli: hata mesajındaki eylem düğmesi buna
                # bakıyor. "son_dakika" yazmazsak "yeniden hazırla"
                # düğmesi akşam turunu tetikler (20 Ağu 2026'da oldu).
                hata_bildir.bildir("Zamanlanmış yayın yapılamadı", e,
                                   nerede="son_dakika.py")
            except Exception:
                pass
    return yayinlanan


def suresi_gecmisi_iptal_et(con, ayarlar: dict) -> None:
    """
    1 saati dolmuş, onaylanmamış son dakika turunu düşürür.

    Haber ELENMİYOR — havuza dönüyor ve akşam turunda yeniden yarışıyor.
    Sadece "son dakika" olarak yayınlanma hakkını kaybediyor.
    """
    bekleyen = list(con.execute(
        "SELECT DISTINCT telegram_message_id, gonderim_zamani FROM haberler "
        "WHERE son_dakika = 1 AND durum = 'onay_bekliyor' "
        "AND gonderim_zamani IS NOT NULL "
        # ⚠️ Planlanmış tur bu kuraldan MUAF. Ömür 60 dakika olduğu
        # için "1 saat sonra yayınla" planı yayın anı gelmeden kendi
        # kendini iptal ederdi.
        "AND planlanan_yayin IS NULL"
    ))

    for satir in bekleyen:
        if not omru_bitti_mi(satir["gonderim_zamani"], ayarlar):
            continue
        mesaj_id = satir["telegram_message_id"]
        # Metni olan haber 'metin_hazir'e dönüyor: 'yeni' yapılırsa
        # sonraki tur onu Gemini'ye tekrar gönderiyor, kota boşa gidiyor
        # ve hata alınırsa haber havuzdan düşüyor.
        con.execute(
            "UPDATE haberler SET son_dakika = 0, telegram_message_id = NULL, "
            "durum = CASE WHEN ig_baslik IS NOT NULL THEN 'metin_hazir' "
            "             ELSE 'yeni' END "
            "WHERE telegram_message_id = ?",
            (mesaj_id,),
        )
        con.commit()
        try:
            telegram_bot.sonucu_yaz(
                mesaj_id,
                "⌛️ Post onaylanmadı, iptal edildi.\n"
                "Haber elenmedi — taze havuzda yeniden değerlendirilebilir.",
            )
        except Exception as e:
            log.warning("iptal mesajı yazılamadı: %s", e)
        log.info("süresi geçen son dakika turu iptal edildi (%s)", mesaj_id)


# `onerileri_gonder` bu değeri döndürdüğünde: öneri GÖNDERİLMEDİ,
# bunun yerine yüksek puanlı bir habere metin üretildi. Çağıran taraf
# yeniden aday aramalı — o haber artık otomatik yayın akışına girebilir.
METIN_URETILDI = -1


def oneri_esigi(ayarlar: dict, kategori: str | None) -> int:
    """
    ÖNERİ aşamasının eşiği — tam metin eşiğinden ayrı.

    ⚠️ Toplu başlık puanlaması aynı habere tam metin puanlamasından
    ortalama 1.5-1.8 puan DÜŞÜK veriyor (ölçüldü). Aynı eşiği
    kullanmak öneri akışını tamamen kilitliyordu: hiçbir başlık 8'e
    ulaşamadığı için öneri hiç gönderilmiyordu.

    ⚠️ GECE KURALI BURADA UYGULANMIYOR — bilerek. Yayın eşiğinde gece
    +1 var, çünkü gece çıkan post kimsenin onayından geçmeden yayında
    kalıyor. Ama ÖNERİ yayın değil, yalnızca insana sunma: mesaj gece
    gelir, kullanıcı sabah bakıp seçer.
    """
    g = ayarlar["genel"]
    esikler = g.get("oneri_kategori_esikleri", {}) or {}
    return esikler.get(kategori, 6)


def _oneri_genis_ozet(con, h_row, kuru: bool = False) -> str:
    """Öneri kartında genişleyebilir blok için zengin 2-4 cümlelik haber özeti hazırlar."""
    h = dict(h_row) if hasattr(h_row, "keys") else dict(h_row or {})
    govde = (h.get("makale_metni") or "").strip()
    if len(govde) < 120 and not kuru and h.get("link"):
        try:
            cekilen = fetch_article.makale_metni_cek(
                h["link"], baslik=h.get("baslik_orj"), zaman_asimi=8
            )
            if cekilen and len(cekilen.strip()) >= 120:
                govde = cekilen.strip()
                if con is not None and h.get("id"):
                    con.execute(
                        "UPDATE haberler SET makale_metni = ? WHERE id = ?",
                        (govde, h["id"]),
                    )
                    con.commit()
        except Exception as e_cek:                      # noqa: BLE001
            log.debug("öneri özeti çekilemedi #%s: %s", h.get("id"), e_cek)

    if len(govde) >= 120:
        baslik = (h.get("baslik_orj") or "").strip()
        satirlar = [s.strip() for s in re.split(r"\n+", govde) if s.strip() and not s.strip().startswith("[")]
        temiz_govde = " ".join(satirlar)
        if baslik and temiz_govde.lower().startswith(baslik.lower()):
            temiz_govde = temiz_govde[len(baslik):].lstrip(" :.-—")
        if temiz_govde:
            return temiz_govde[:650]

    return (h.get("slayt_ozet") or "") or (h.get("ozet_orj") or "")


def _oto_hemen_yayinla(con, ayarlar: dict, taze: dict, sonuclar: list[dict],
                       katman_raporu: list[str]) -> tuple[bool, int | None]:
    """9+ puanlı, tüm katmanları geçmiş haberi anında tüm kanallara sesli yayınlar."""
    from scripts import onay_isle

    yuklemeler = upload_image.hepsini_yukle([s["yol"] for s in sonuclar], ayarlar)
    urller = [y["url"] for y in yuklemeler]
    if not urller:
        return False, None
    story_url = urller[0]
    baslik_esc = html.escape(taze.get("ig_baslik") or taze.get("baslik_orj") or "")
    rapor_metin = "\n".join(html.escape(r) for r in katman_raporu)

    mesaj_id = telegram_bot.mesaj_gonder(
        f"⚡ <b>OTOMATİK YAYIN BAŞLATILDI (9+ · Tüm Kanallar)</b>\n\n"
        f"📰 <b>{baslik_esc}</b>\n\n"
        f"{rapor_metin}",
        html=True,
    )
    con.execute(
        "UPDATE haberler SET son_dakika = 1, telegram_message_id = ?, "
        "gorsel_url = ?, detay_url = ?, story_url = ?, "
        "yayin_kanallari = ?, gonderim_zamani = datetime('now') WHERE id = ?",
        (mesaj_id, urller[0], json.dumps(urller[1:]), story_url,
         otomatik_onay.OTO_YAYIN_KANALLARI, taze["id"]),
    )
    sayaci_artir(con)
    con.commit()
    guncel = dict(con.execute("SELECT * FROM haberler WHERE id = ?", (taze["id"],)).fetchone())
    onay_isle.yayinla(
        con, ayarlar, [guncel], mesaj_id, "otomatik (9+)",
        kanallar=otomatik_onay.OTO_YAYIN_KANALLARI,
    )
    return True, mesaj_id


def _oto_ig_ab_karari(haber_id: int | None, ayarlar: dict, acil: bool = False) -> tuple[str, bool | None, str]:
    """
    Instagram Format & Hareket seçimi (23 Ara 2026 A/B kazananı):
      - `oto_ig_carousel_ab_aktif: false` iken tüm haberler Reels'te kalır.
      - `oto_reels_hareket_tum: true` iken tüm tek slaytlı Reels'ler %3.5 zoompan alır.
      - Eski A/B kolları config üzerinden tekrar açılabilir.
    Döner: `(kanallar_str, tek_sayfa_zorla, kisa_etiket)`.
    """
    g = ayarlar.get("genel") or {}
    varsayilan = otomatik_onay.OTO_YAYIN_KANALLARI
    hid = int(haber_id) if haber_id is not None and str(haber_id).isdigit() else -1
    if not acil and hid >= 0 and bool(g.get("oto_ig_carousel_ab_aktif", False)):
        mod = max(2, int(g.get("oto_ig_carousel_mod", 4)))
        if hid % mod == 0:
            parcalar = [("ig" if p == "reels" else p) for p in varsayilan.split(",") if p.strip()]
            return ",".join(parcalar), False, "AB:Carousel"
    if bool(g.get("oto_reels_hareket_ab_aktif", False)):
        if bool(g.get("oto_reels_hareket_tum", False)):
            return varsayilan, None, "Hareket"
        if hid >= 0 and hid % 2 == 1:
            return varsayilan, None, "AB:Hareket"
    return varsayilan, None, "AB:Sabit"


def _oto_zamanli_planla(con, ayarlar: dict, taze: dict, sonuclar: list[dict],
                        katman_raporu: list[str], dakika: int = 30,
                        mod_etiket: str = "",
                        kanallar: str | None = None) -> tuple[bool, str, int | None]:
    """8 veya 2-tur 7 puanlı (ya da 2. 9+) haberi dakika sonra yayınlanmak üzere kuyruğa alır."""
    secili_kanallar = kanallar or otomatik_onay.OTO_YAYIN_KANALLARI
    yerel_yollar = [s["yol"] for s in sonuclar if s.get("yol")]
    yuklemeler = upload_image.hepsini_yukle(yerel_yollar, ayarlar)
    urller = [y["url"] for y in yuklemeler]
    if not urller:
        return False, "", None
    story_url = urller[0]
    etiketler = ["Haber"] + [f"Ayrıntı {i}/{len(urller)-1}" if len(urller) > 2 else "Ayrıntı" for i in range(1, len(urller))]
    try:
        telegram_bot.slaytlari_gonder(urller, etiketler, yerel_yollar=yerel_yollar)
    except Exception as e_sl:
        log.debug("planlı oto slayt önizlemesi atlandı: %s", e_sl)

    utc_hedef = datetime.now(timezone.utc) + timedelta(minutes=dakika)
    tr_hedef = utc_hedef.astimezone(timezone(timedelta(hours=3)))
    saat_str = f"{tr_hedef:%H:%M}"
    baslik_esc = html.escape(taze.get("ig_baslik") or taze.get("baslik_orj") or "")
    rapor_metin = "\n".join(html.escape(r) for r in katman_raporu)
    etiket_satir = f" ({html.escape(mod_etiket)})" if mod_etiket else ""

    mesaj_id = telegram_bot.mesaj_gonder(
        f"⏳ <b>OTOMATİK YAYIN PLANLANDI ({dakika} dk sonra)</b>\n\n"
        f"📰 <b>{baslik_esc}</b>\n"
        f"📊 Puan: <b>{taze.get('onem_puani')}/10</b>{etiket_satir} · "
        f"🕒 <b>Yayın saati: TR {saat_str}</b>\n\n"
        f"{rapor_metin}\n\n"
        f"<i>Başka haber seçsen de bu oto yayın iptal olmaz. Durdurmak istersen aşağıdaki düğmeye bas:</i>",
        butonlar=[
            [
                {"text": "🚀 Beklemeden Şimdi Yayınla", "callback_data": "yayinla"},
                {"text": "⏹ Oto Yayını İptal Et", "callback_data": "plan_iptal"},
            ]
        ],
        html=True,
    )
    con.execute(
        "UPDATE haberler SET durum = 'onay_bekliyor', son_dakika = 1, "
        "telegram_message_id = ?, gorsel_url = ?, detay_url = ?, story_url = ?, "
        "planlanan_yayin = ?, yayin_kanallari = ?, gonderim_zamani = datetime('now') "
        "WHERE id = ?",
        (mesaj_id, urller[0], json.dumps(urller[1:]), story_url,
         utc_hedef.isoformat(), secili_kanallar, taze["id"]),
    )
    otomatik_onay.oto_plan_isaretle(con, mesaj_id)
    con.commit()
    return True, saat_str, mesaj_id


_OTO_ELENDI_ANAHTAR = "oto_elendi_idler"


def _oto_elendi_oku(con) -> set[int]:
    """Kalıcı oto-yayın kapılarından (ban/pexels/K1/K2/K4/LLM ret) elenmiş son haber ID'leri."""
    if con is None:
        return set()
    try:
        satir = con.execute(
            "SELECT deger FROM ayarlar WHERE anahtar = ?",
            (_OTO_ELENDI_ANAHTAR,),
        ).fetchone()
        if not satir or not satir[0]:
            return set()
        ham = json.loads(satir[0])
        return {int(x) for x in ham if str(x).isdigit()}
    except Exception:                                   # noqa: BLE001
        return set()


def _oto_elendi_ekle(con, haber_id: int) -> None:
    """Kalıcı kapıda elenen haberi sonraki havuz taramalarında tekrar denememek için kaydeder."""
    if con is None or not haber_id:
        return
    try:
        mevcut = list(_oto_elendi_oku(con))
        if int(haber_id) not in mevcut:
            mevcut.append(int(haber_id))
        mevcut = mevcut[-150:]
        con.execute(
            "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
            "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
            (_OTO_ELENDI_ANAHTAR, json.dumps(mevcut)),
        )
        con.commit()
    except Exception:                                   # noqa: BLE001
        pass


def _gecici_red_mi(rapor: list[str]) -> bool:
    """Reddin geçici API hatasından (429/503/ağ) kaynaklanıp kaynaklanmadığını döner."""
    son = " ".join(rapor).lower()
    return any(k in son for k in ("http 429", "http 503", "ağ hatası", "zaman aşımı"))


def _havuzdan_oto_yedekler(
    con,
    haric_idler: set[int],
    min_puan: int,
    limit: int = 8,
    saat_penceresi: int = 4,
) -> list:
    """
    Bu saatlik taze önerilerde uygun aday yoksa son `saat_penceresi` saatlik havuzdan
    (varsayılan 4 saat — örn. önceki turda Gemini 503/timeout veya 429 alan 8+ puanlılar)
    henüz elenmemiş ve yayınlanmamış adayları döndürür.
    """
    pencere = max(1, int(saat_penceresi))
    try:
        satirlar = list(con.execute(
            """SELECT * FROM haberler
               WHERE durum IN ('yeni', 'metin_hazir')
                 AND COALESCE(onem_puani, 0) >= ?
                 AND (son_dakika IS NULL OR son_dakika = 0)
                 AND COALESCE(tur, '') != 'spor_otomatik'
                 AND (sadece_tur IS NULL OR sadece_tur = 0)
                 AND atlanma_zamani IS NULL
                 AND yayin_tarihi >= datetime('now', ?)
               ORDER BY COALESCE(onem_puani, 0) DESC, id DESC
               LIMIT 25""",
            (min_puan, f"-{pencere} hours"),
        ))
    except Exception:                                   # noqa: BLE001
        return []

    adaylar = []
    for r in satirlar:
        if r["id"] in haric_idler:
            continue
        gk = (r["gorsel_kaynagi"] if "gorsel_kaynagi" in r.keys() else "") or ""
        if r["durum"] == "metin_hazir" and gk and gk not in otomatik_onay.GERCEK_BASIN_KATMANLARI:
            continue
        adaylar.append(r)
        if len(adaylar) >= limit:
            break
    return adaylar


_TR_TZ = timezone(timedelta(hours=3))


def _tr_simdi() -> datetime:
    """Türkiye yerel saatini (UTC+3) döndürür (testlerde patchlenebilir)."""
    return datetime.now(_TR_TZ)


def _zaman_utc_coz(deger: str | None) -> datetime | None:
    """SQLite veya ISO-8601 tarih metnini UTC-aware datetime'a çevirir."""
    if not deger:
        return None
    metin = str(deger).strip()
    if not metin:
        return None
    if metin.endswith("Z"):
        metin = metin[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(metin)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _oto_gece_sukunet_mi(ayarlar: dict, simdi_tr: datetime | None = None) -> bool:
    """Rutin 7-8 oto-yayının durduğu gece sükûneti penceresi (varsayılan TR 01:30–08:30)."""
    g = ayarlar.get("genel") or {}
    bas = float(g.get("oto_gece_baslangic_saat", 1.5))
    bit = float(g.get("oto_gece_bitis_saat", 8.5))
    if bas == bit:
        return False
    an = simdi_tr or _tr_simdi()
    saat = an.hour + (an.minute / 60.0)
    if bas < bit:
        return bas <= saat < bit
    return saat >= bas or saat < bit


def _bugunku_oto_kullanim(con, simdi_tr: datetime | None = None) -> int:
    """Bugün (TR) yayınlanmış veya yayın sırasına alınmış tekil haber sayısı (spor/ekonomi hariç)."""
    an_tr = simdi_tr or _tr_simdi()
    bugun_tr = an_tr.date()
    satirlar = con.execute(
        """SELECT durum, gonderim_zamani, planlanan_yayin
           FROM haberler
           WHERE son_dakika = 1
             AND COALESCE(tur, '') NOT IN ('ekonomi', 'spor_otomatik')
             AND COALESCE(detay_sablonu, '') NOT IN ('spor_kadro', 'spor_mac_sonu')
             AND (
                 durum = 'yayinlandi'
                 OR (durum = 'onay_bekliyor' AND planlanan_yayin IS NOT NULL)
             )"""
    ).fetchall()
    sayac = 0
    for r in satirlar:
        zaman_str = r["planlanan_yayin"] if r["durum"] == "onay_bekliyor" else r["gonderim_zamani"]
        dt_utc = _zaman_utc_coz(zaman_str)
        if dt_utc is not None and dt_utc.astimezone(_TR_TZ).date() == bugun_tr:
            sayac += 1
    return sayac


def _son_yayindan_gecen_saat(con, simdi_utc: datetime | None = None) -> float:
    """Son yayınlanan (veya bekleyen planlı) tekil haberden bu yana geçen saat (spor/ekonomi hariç)."""
    an_utc = simdi_utc or _tr_simdi().astimezone(timezone.utc)
    satirlar = con.execute(
        """SELECT durum, gonderim_zamani, planlanan_yayin
           FROM haberler
           WHERE son_dakika = 1
             AND COALESCE(tur, '') NOT IN ('ekonomi', 'spor_otomatik')
             AND COALESCE(detay_sablonu, '') NOT IN ('spor_kadro', 'spor_mac_sonu')
             AND (
                 (durum = 'yayinlandi' AND gonderim_zamani IS NOT NULL)
                 OR (durum = 'onay_bekliyor' AND planlanan_yayin IS NOT NULL)
             )"""
    ).fetchall()
    en_yakin_gecen: float | None = None
    for r in satirlar:
        if r["durum"] == "onay_bekliyor" and r["planlanan_yayin"]:
            dt = _zaman_utc_coz(r["planlanan_yayin"])
            if dt is not None and dt >= an_utc:
                return 0.0
            if dt is not None:
                fark_saat = max(0.0, (an_utc - dt).total_seconds() / 3600.0)
                en_yakin_gecen = fark_saat if en_yakin_gecen is None else min(en_yakin_gecen, fark_saat)
        elif r["gonderim_zamani"]:
            dt = _zaman_utc_coz(r["gonderim_zamani"])
            if dt is not None:
                fark_saat = max(0.0, (an_utc - dt).total_seconds() / 3600.0)
                en_yakin_gecen = fark_saat if en_yakin_gecen is None else min(en_yakin_gecen, fark_saat)
    return 999.0 if en_yakin_gecen is None else en_yakin_gecen


def _oto_plan_dakikasi_sec(ayarlar: dict) -> int:
    """Robotik sabit dakika imzasını (:51) kırmak için rastgele gecikme (varsayılan 18–46 dk) seçer."""
    g = ayarlar.get("genel") or {}
    min_dk = int(g.get("oto_plan_min_dakika", 18))
    maks_dk = int(g.get("oto_plan_maks_dakika", 46))
    if min_dk > maks_dk:
        min_dk, maks_dk = maks_dk, min_dk
    return random.randint(max(5, min_dk), max(5, maks_dk))


def _oto_yayin_jitter_bekle(ayarlar: dict) -> int:
    """
    Cloudflare KV */10 alarmının :50 -> :51 yuvarlama imzasını tamamen kırmak için
    planlı oto-yayın öncesinde kısa rastgele saniye bekler (varsayılan 0–360 sn).
    """
    g = ayarlar.get("genel") or {}
    maks_sn = max(0, int(g.get("oto_yayin_jitter_sn_maks", 0)))
    if maks_sn <= 0:
        return 0
    bekle = random.randint(0, maks_sn)
    if bekle > 0:
        log.info("oto-yayın dakika jitter'ı: %d sn bekleniyor", bekle)
        time.sleep(bekle)
    return bekle


def _oto_kalite_yeterli_mi(
    haber,
    puan: int,
    mutabakat_sayisi: int,
    bos_tur: int,
    ayarlar: dict,
) -> tuple[bool, str]:
    """
    23 Ara 2026 editoryal reyting kalibrasyonu (kategori yasağı yok):
      - 9+ her zaman geçer.
      - 8 puan: yüksek reyting/gündem/yargı/derbi/magazin çekimi (`reyting_cekimi_var_mi`)
        OR çoklu kaynak (mutabakat>=2) OR paylasim>=5 OR (agirlik>=8 ve kuru bülten değil).
      - 7 puan (2 boş tur sonrası): `reyting_cekimi_var_mi` OR mutabakat>=2
        OR (paylasim>=6 ve kuru bülten değil).
      - Kuru kurum duyurusu / soyut yabancı dolgu tek kaynak ve düşük çekimle oto-yayına geçmez.
    """
    h = dict(haber) if hasattr(haber, "keys") else (haber or {})
    paylasim = int(h.get("paylasim_puani") or 0)
    agirlik = int(h.get("agirlik") or 0)
    g = ayarlar.get("genel") or {}
    bos_tur_esigi = int(g.get("oto_7p_bos_tur_esigi", 2))
    reyting_var = secim.reyting_cekimi_var_mi(h)
    kuru_mu = secim.kuru_bulten_mi(h)

    if puan >= 9:
        return True, "9+ acil öncelik"
    if puan == 8:
        if reyting_var:
            return True, "yüksek reyting/gündem çekimi"
        if mutabakat_sayisi >= 2:
            return True, f"çoklu kaynak teyidi ({mutabakat_sayisi})"
        if kuru_mu:
            return False, "kuru bülten/soyut dolgu (tek kaynak)"
        if paylasim >= 5:
            return True, f"güçlü reyting/paylaşım çekimi ({paylasim}/10)"
        if agirlik >= 8 and paylasim >= 4:
            return True, f"güvenilir ajans + gündem (ağırlık={agirlik}, paylaşım={paylasim})"
        return False, f"tek kaynak ve düşük çekim (mutabakat={mutabakat_sayisi}, paylaşım={paylasim})"
    if puan == 7:
        if bos_tur < bos_tur_esigi:
            return False, f"7 puan boş tur eşiği dolmadı ({bos_tur}/{bos_tur_esigi})"
        if reyting_var:
            return True, f"{bos_tur_esigi + 1} tur kuralı + yüksek reyting çekimi"
        if mutabakat_sayisi >= 2 and not kuru_mu:
            return True, f"{bos_tur_esigi + 1} tur kuralı + çoklu kaynak ({mutabakat_sayisi})"
        if paylasim >= 6 and not kuru_mu:
            return True, f"{bos_tur_esigi + 1} tur kuralı + güçlü çekim ({paylasim}/10)"
        return False, f"7 puan çekim yetersiz (mutabakat={mutabakat_sayisi}, paylaşım={paylasim}, kuru={kuru_mu})"
    return False, "6 ve altı oto-yayınlanmaz"


def _oto_yayin_degerlendir(con, ayarlar: dict, uygunlar: list,
                           mutabakat: dict[int, int]) -> tuple[dict[int, str], bool]:
    """
    Akıllı Otomatik Yayın Motoru (15 Ara 2026 erişim optimizasyonu):
      - Günlük oto kota: varsayılan 4 rutin (+1 acil 9+ payı => en fazla 5 oto/gün; elle onay serbest)
      - Gece sükûneti (TR 00:00–08:30): rutin 7-8 durur, yalnızca 9+ acil çıkar
      - Asgari yayın aralığı (3.5 saat): rutin 7-8 için önceki yayından beri en az 3.5 saat beklenir
      - Rastgele plan gecikmesi (22–41 dk): sabit dakika (:51) robotik imzasını kırar
      - Konudan/kategoriden bağımsız evrensel kalite kapısı (hiçbir kategori yasaklanmaz)
      - 2 boş tur sonrası 3. turda çoklu kaynaklı/yüksek çekimli 7 puan (6 ve altı ASLA çıkmaz)
      - 12 saatlik bayat havuz kurtarma varsayılan kapalı (oto_havuz_yedek_aktif: false)
      - Ban riski, K0-K4, LLM K3, gerçek basın fotoğrafı ve vefat grafik güvenlik kapısı ZORUNLUDUR.
    Döner: `({haber_id: oto_etiket}, bu_turda_hemen_yayinlandi_mi)`.
    """
    isaretler: dict[int, str] = {}
    g = ayarlar.get("genel") or {}
    if not g.get("otomatik_yayin_aktif", True):
        return isaretler, False

    esik_oto = int(g.get("oneri_otomatik_uretim_esigi", 8))
    dokuz_esik = max(9, esik_oto + 1)
    azami = int(g.get("son_dakika_gunluk_azami", 18))
    if bugunku_sayi(con) >= azami:
        log.info("oto-yayın atlandı: günlük genel sınır dolu (%s/%s)", bugunku_sayi(con), azami)
        return isaretler, False

    oto_gunluk_azami = int(g.get("oto_gunluk_azami", 4))
    oto_acil_ek_pay = max(0, int(g.get("oto_acil_ek_pay", 1)))
    oto_tavan = oto_gunluk_azami + oto_acil_ek_pay
    oto_min_aralik = float(g.get("oto_min_aralik_saat", 3.5))
    bos_tur_esigi = int(g.get("oto_7p_bos_tur_esigi", 2))
    havuz_yedek_aktif = bool(g.get("oto_havuz_yedek_aktif", False))

    simdi_tr = _tr_simdi()
    simdi_utc = simdi_tr.astimezone(timezone.utc)
    oto_kullanim = _bugunku_oto_kullanim(con, simdi_tr=simdi_tr)
    if oto_kullanim >= oto_tavan:
        log.info("oto-yayın atlandı: günlük oto tavanı dolu (%d/%d)", oto_kullanim, oto_tavan)
        return isaretler, False

    gece_sukuneti = _oto_gece_sukunet_mi(ayarlar, simdi_tr=simdi_tr)
    gecen_saat = _son_yayindan_gecen_saat(con, simdi_utc=simdi_utc)
    aralik_yeterli = gecen_saat >= oto_min_aralik
    rutin_kota_var = oto_kullanim < oto_gunluk_azami
    rutin_izin = rutin_kota_var and (not gece_sukuneti) and aralik_yeterli
    if not rutin_izin:
        nedenler = []
        if not rutin_kota_var:
            nedenler.append(f"rutin kota dolu ({oto_kullanim}/{oto_gunluk_azami})")
        if gece_sukuneti:
            nedenler.append(f"gece sükûneti (TR {simdi_tr:%H:%M})")
        if not aralik_yeterli:
            nedenler.append(f"asgari aralık dolmadı ({gecen_saat:.1f}/{oto_min_aralik:.1f} sa)")
        log.info("oto-yayın rutin 7-8 beklemede (%s) — yalnızca 9+ acil aktif", ", ".join(nedenler))

    bos_tur = otomatik_onay.bos_tur_sayaci_al(con)
    elendi_set = _oto_elendi_oku(con)
    bekleyen_plan_var = con.execute(
        "SELECT 1 FROM haberler WHERE durum = 'onay_bekliyor' "
        "AND planlanan_yayin IS NOT NULL AND son_dakika = 1 LIMIT 1"
    ).fetchone() is not None

    sirali = sorted(
        uygunlar,
        key=lambda h: (
            int(h["onem_puani"] or 0),
            secim.gizli_oncelik(h, ayarlar, mutabakat=mutabakat.get(h["id"], 1)),
        ),
        reverse=True,
    )

    oto_sayac = 0
    hemen_yayinlandi = False
    secili_8_veya_7_var = False
    hazirlik_denemesi = 0
    AZAMI_HAZIRLIK = 6

    def _hazirla_ve_dogrula(h_row) -> tuple[dict | None, list[dict] | None, list[str]]:
        nonlocal hazirlik_denemesi
        if h_row["id"] in elendi_set or hazirlik_denemesi >= AZAMI_HAZIRLIK:
            return None, None, []
        ham_puan = int(h_row["onem_puani"] or 0)
        if ham_puan < 9:
            if not rutin_izin or (oto_kullanim + oto_sayac) >= oto_gunluk_azami:
                return None, None, []
            kalite_ok_on, kalite_neden_on = _oto_kalite_yeterli_mi(
                h_row, ham_puan, mutabakat.get(h_row["id"], 1), bos_tur, ayarlar
            )
            if not kalite_ok_on:
                log.info("oto-yayın kalite filtresi (%s): #%s", kalite_neden_on, h_row["id"])
                return None, None, []

        banli, ban_neden = otomatik_onay.ban_riski_var_mi(h_row)
        if banli:
            log.info("oto-yayın ön-eleme (%s): #%s", ban_neden, h_row["id"])
            elendi_set.add(h_row["id"])
            _oto_elendi_ekle(con, h_row["id"])
            return None, None, []
        ok0, neden0 = otomatik_onay.katman0_mukerrer_denetimi(con, h_row, ayarlar)
        if not ok0:
            log.info("oto-yayın mükerrer ön-eleme (%s): #%s", neden0, h_row["id"])
            return None, None, []

        hazirlik_denemesi += 1
        taze = dict(con.execute("SELECT * FROM haberler WHERE id = ?", (h_row["id"],)).fetchone() or h_row)
        if not taze.get("ig_baslik"):
            try:
                metinleri_uret(ayarlar=ayarlar, haberler=[h_row])
            except Exception as e_m:
                log.warning("oto-yayın metin üretilemedi #%s: %s", h_row["id"], e_m)
                return None, None, []
            taze = dict(con.execute("SELECT * FROM haberler WHERE id = ?", (h_row["id"],)).fetchone() or h_row)
        if not taze.get("ig_baslik"):
            return None, None, []

        final_puan = int(taze.get("onem_puani") or 0)
        if final_puan < 7:
            log.info("oto-yayın tam metin sonrası %d puana düştü, elendi #%s", final_puan, taze["id"])
            elendi_set.add(taze["id"])
            _oto_elendi_ekle(con, taze["id"])
            return None, None, []
        if final_puan < 9:
            if not rutin_izin or (oto_kullanim + oto_sayac) >= oto_gunluk_azami:
                log.info("oto-yayın tam metin sonrası %d puana düştü, rutin beklemede #%s", final_puan, taze["id"])
                return None, None, []
            if final_puan == 7 and (bos_tur < bos_tur_esigi or bekleyen_plan_var or secili_8_veya_7_var):
                log.info("oto-yayın 7 puan koşulu sağlanmıyor (bos_tur=%d/%d) #%s", bos_tur, bos_tur_esigi, taze["id"])
                return None, None, []
            kalite_ok, kalite_neden = _oto_kalite_yeterli_mi(
                taze, final_puan, mutabakat.get(taze["id"], 1), bos_tur, ayarlar
            )
            if not kalite_ok:
                log.info("oto-yayın tam metin sonrası kalite filtresi (%s) #%s", kalite_neden, taze["id"])
                return None, None, []

        gk_mevcut = (taze.get("gorsel_kaynagi") or "").strip().lower()
        if taze.get("durum") == "metin_hazir" and gk_mevcut and gk_mevcut not in otomatik_onay.GERCEK_BASIN_KATMANLARI:
            log.info("  [oto #%s] ✗ 0c basın fotoğrafı: önbellekte stok/arşiv (%s)", taze["id"], gk_mevcut)
            elendi_set.add(taze["id"])
            _oto_elendi_ekle(con, taze["id"])
            return None, None, []

        # Rutin 7-8 adaylarda IG Reels vs Carousel A/B kararı (~%25 çok sayfalı Carousel)
        ab_kanallar, tek_sayfa_zorla, ab_etiket = _oto_ig_ab_karari(
            taze["id"], ayarlar, acil=(final_puan >= 9)
        )
        taze["_ab_kanallar"] = ab_kanallar
        taze["_ab_etiket"] = ab_etiket
        try:
            sonuclar = slaytlar.son_dakika_uret(
                taze, ayarlar, con,
                **({"tek_sayfa_zorla": tek_sayfa_zorla} if tek_sayfa_zorla is not None else {}),
            )
        except Exception as e_s:
            log.warning("oto-yayın slayt üretilemedi #%s: %s", taze["id"], e_s)
            return None, None, []
        taze = dict(con.execute("SELECT * FROM haberler WHERE id = ?", (taze["id"],)).fetchone() or taze)
        taze["_ab_kanallar"] = ab_kanallar
        taze["_ab_etiket"] = ab_etiket
        kapak_yol = sonuclar[0]["yol"] if sonuclar else None
        uygun_mu, rapor = otomatik_onay.otomatik_yayinlanabilir(
            con, taze, ayarlar, gorsel_yolu=kapak_yol
        )
        for sat in rapor:
            log.info("  [oto #%s] %s", taze["id"], sat)
        if not uygun_mu:
            if not _gecici_red_mi(rapor) and "✗ 0 mükerrer denetimi" not in " ".join(rapor):
                elendi_set.add(taze["id"])
                _oto_elendi_ekle(con, taze["id"])
            return None, None, rapor
        return taze, sonuclar, rapor

    # 1. Aşama: Önce tüm 9+ acil adaylarını değerlendir (düşen 8'ler rutin izin varsa sıraya alınır)
    kalan_acil = max(0, min(2, oto_tavan - oto_kullanim))
    bekleyen_8ler: list[tuple[dict, list[dict], list[str]]] = []
    dokuzlar_hazir: list[tuple[dict, list[dict], list[str]]] = []
    for h in sirali:
        if len(dokuzlar_hazir) >= kalan_acil:
            break
        if int(h["onem_puani"] or 0) < dokuz_esik:
            continue
        taze, sonuclar, rapor = _hazirla_ve_dogrula(h)
        if not taze or not sonuclar:
            continue
        final_puan = int(taze.get("onem_puani") or 0)
        if final_puan >= 9:
            dokuzlar_hazir.append((taze, sonuclar, rapor))
        elif final_puan == 8 and rutin_izin:
            bekleyen_8ler.append((taze, sonuclar, rapor))

    for taze, sonuclar, rapor in dokuzlar_hazir[:kalan_acil]:
        if (oto_kullanim + oto_sayac) >= oto_tavan:
            break
        if oto_sayac == 0:
            ok_y, _ = _oto_hemen_yayinla(con, ayarlar, taze, sonuclar, rapor)
            if ok_y:
                isaretler[taze["id"]] = "⚡ OTO YAYINLANDI"
                oto_sayac += 1
                hemen_yayinlandi = True
        elif oto_sayac == 1:
            ok_p, saat_s, _ = _oto_zamanli_planla(
                con, ayarlar, taze, sonuclar, rapor, dakika=5, mod_etiket="2. 9+ haber (5 dk)"
            )
            if ok_p:
                isaretler[taze["id"]] = f"⏳ {saat_s} OTO YAYIN"
                oto_sayac += 1
                secili_8_veya_7_var = True

    # 2. Aşama: Bu turda henüz yayın yoksa ve rutin izin (kota + gündüz + 3.5 sa aralık) açıksa
    # en yüksek gizli_oncelik'li ve kalite kapısından geçmiş 1 adet 8 puan (22–41 dk rastgele gecikme)
    if (
        rutin_izin
        and oto_sayac == 0
        and (oto_kullanim + oto_sayac) < oto_gunluk_azami
        and not secili_8_veya_7_var
        and not bekleyen_plan_var
    ):
        for taze_8, sonuclar_8, rapor_8 in bekleyen_8ler:
            ok0_ek, _ = otomatik_onay.katman0_mukerrer_denetimi(con, taze_8, ayarlar)
            if not ok0_ek:
                continue
            dk = _oto_plan_dakikasi_sec(ayarlar)
            ab_kan = taze_8.get("_ab_kanallar")
            ab_lbl = taze_8.get("_ab_etiket") or ""
            etiket_8 = f"8 puan · {dk} dk" + (f" · {ab_lbl}" if ab_lbl else "")
            ok_p, saat_s, _ = _oto_zamanli_planla(
                con, ayarlar, taze_8, sonuclar_8, rapor_8, dakika=dk, mod_etiket=etiket_8,
                **({"kanallar": ab_kan} if ab_kan and ab_kan != otomatik_onay.OTO_YAYIN_KANALLARI else {}),
            )
            if ok_p:
                isaretler[taze_8["id"]] = f"⏳ {saat_s} OTO YAYIN"
                oto_sayac += 1
                secili_8_veya_7_var = True
                break

        if not secili_8_veya_7_var:
            for h in sirali:
                ham_p = int(h["onem_puani"] or 0)
                if not (esik_oto <= ham_p < dokuz_esik):
                    continue
                taze, sonuclar, rapor = _hazirla_ve_dogrula(h)
                if not taze or not sonuclar:
                    continue
                final_puan = int(taze.get("onem_puani") or 0)
                if final_puan >= 9 and (oto_kullanim + oto_sayac) < oto_tavan:
                    ok_y, _ = _oto_hemen_yayinla(con, ayarlar, taze, sonuclar, rapor)
                    if ok_y:
                        isaretler[taze["id"]] = "⚡ OTO YAYINLANDI"
                        oto_sayac += 1
                        hemen_yayinlandi = True
                        break
                elif final_puan >= 7 and not secili_8_veya_7_var and (
                    final_puan == 8 or (oto_sayac == 0 and bos_tur >= bos_tur_esigi)
                ):
                    dk = _oto_plan_dakikasi_sec(ayarlar)
                    ab_kan = taze.get("_ab_kanallar")
                    ab_lbl = taze.get("_ab_etiket") or ""
                    temel_et = (
                        f"8 puan · {dk} dk"
                        if final_puan == 8
                        else f"{bos_tur_esigi + 1} tur kuralı · 7 puan"
                    )
                    ok_p, saat_s, _ = _oto_zamanli_planla(
                        con, ayarlar, taze, sonuclar, rapor,
                        dakika=dk,
                        mod_etiket=temel_et + (f" · {ab_lbl}" if ab_lbl else ""),
                        **({"kanallar": ab_kan} if ab_kan and ab_kan != otomatik_onay.OTO_YAYIN_KANALLARI else {}),
                    )
                    if ok_p:
                        isaretler[taze["id"]] = f"⏳ {saat_s} OTO YAYIN"
                        oto_sayac += 1
                        secili_8_veya_7_var = True
                        break

    # 3. Aşama: Yeterli boş tur sonrası hiç yayın yoksa -> yüksek çekimli/çoklu kaynaklı 7 puan
    if (
        rutin_izin
        and oto_sayac == 0
        and bos_tur >= bos_tur_esigi
        and (oto_kullanim + oto_sayac) < oto_gunluk_azami
        and not bekleyen_plan_var
    ):
        for h in sirali:
            if int(h["onem_puani"] or 0) != 7:
                continue
            taze, sonuclar, rapor = _hazirla_ve_dogrula(h)
            if not taze or not sonuclar:
                continue
            final_puan = int(taze.get("onem_puani") or 0)
            if final_puan >= 9 and (oto_kullanim + oto_sayac) < oto_tavan:
                ok_y, _ = _oto_hemen_yayinla(con, ayarlar, taze, sonuclar, rapor)
                if ok_y:
                    isaretler[taze["id"]] = "⚡ OTO YAYINLANDI"
                    oto_sayac += 1
                    hemen_yayinlandi = True
                    break
            elif final_puan >= 7:
                dk = _oto_plan_dakikasi_sec(ayarlar)
                ab_kan = taze.get("_ab_kanallar")
                ab_lbl = taze.get("_ab_etiket") or ""
                ok_p, saat_s, _ = _oto_zamanli_planla(
                    con, ayarlar, taze, sonuclar, rapor,
                    dakika=dk,
                    mod_etiket=f"{bos_tur_esigi + 1} tur kuralı · {final_puan} puan" + (f" · {ab_lbl}" if ab_lbl else ""),
                    **({"kanallar": ab_kan} if ab_kan and ab_kan != otomatik_onay.OTO_YAYIN_KANALLARI else {}),
                )
                if ok_p:
                    isaretler[taze["id"]] = f"⏳ {saat_s} OTO YAYIN"
                    oto_sayac += 1
                    break

    # 4. Aşama: Taze havuzdan kurtarma (varsayılan 4 saat — Gemini 503/timeout kayıplarını telafi eder)
    if (
        havuz_yedek_aktif
        and oto_sayac == 0
        and not bekleyen_plan_var
        and not secili_8_veya_7_var
    ):
        havuz_saat = int(g.get("oto_havuz_yedek_saat", 4))
        min_havuz_puan = (
            dokuz_esik
            if not rutin_izin
            else (7 if bos_tur >= bos_tur_esigi else esik_oto)
        )
        yedekler = _havuzdan_oto_yedekler(
            con,
            haric_idler={h["id"] for h in sirali} | elendi_set,
            min_puan=min_havuz_puan,
            saat_penceresi=havuz_saat,
        )
        yedekler.sort(
            key=lambda h: (int(h["onem_puani"] or 0), secim.gizli_oncelik(h, ayarlar, mutabakat=1)),
            reverse=True,
        )
        for h in yedekler:
            taze, sonuclar, rapor = _hazirla_ve_dogrula(h)
            if not taze or not sonuclar:
                continue
            final_puan = int(taze.get("onem_puani") or 0)
            if final_puan >= 9 and (oto_kullanim + oto_sayac) < oto_tavan:
                ok_y, _ = _oto_hemen_yayinla(con, ayarlar, taze, sonuclar, rapor)
                if ok_y:
                    isaretler[taze["id"]] = "⚡ OTO YAYINLANDI"
                    hemen_yayinlandi = True
                    break
            elif final_puan >= 7 and rutin_izin and (oto_kullanim + oto_sayac) < oto_gunluk_azami:
                dk = _oto_plan_dakikasi_sec(ayarlar)
                ab_kan = taze.get("_ab_kanallar")
                ab_lbl = taze.get("_ab_etiket") or ""
                mod_etiket = (
                    (f"havuz 8 puan · {dk} dk" if final_puan == 8 else f"{bos_tur_esigi + 1} tur havuz · 7 puan")
                    + (f" · {ab_lbl}" if ab_lbl else "")
                )
                ok_p, saat_s, _ = _oto_zamanli_planla(
                    con, ayarlar, taze, sonuclar, rapor, dakika=dk, mod_etiket=mod_etiket,
                    **({"kanallar": ab_kan} if ab_kan and ab_kan != otomatik_onay.OTO_YAYIN_KANALLARI else {}),
                )
                if ok_p:
                    isaretler[taze["id"]] = f"⏳ {saat_s} OTO YAYIN"
                    break

    return isaretler, hemen_yayinlandi


def onerileri_gonder(con, ayarlar: dict, kuru: bool = False,
                     elle_tetiklendi: bool = False,
                     durum_id: int | None = None) -> int:
    """
    Taze başlıkları ucuz yoldan puanlayıp Telegram'a ÖNERİ gönderir.

    ⚠️ İKİ AŞAMALI AKIŞIN BİRİNCİ AŞAMASI (19 Ağu 2026).
    Eskiden kontrol job'ı taze haberlere TAM metin üretiyor (~4400
    token/haber), sonra puanına bakıp eşiği geçmiyorsa atıyordu —
    üretilen metnin çoğu çöpe gidiyordu. Şimdi yalnızca başlıklar
    toplu ve ucuz biçimde puanlanıyor (10 başlık tek istekte,
    ~1500 token); tam metin YALNIZCA kullanıcının seçtiği haber için
    üretiliyor.

    elle_tetiklendi=True ise daha önce önerilmiş haberler de havuza
    dahil edilir ve sonuç boşsa Telegram'a bildirim gönderilir.

    Döner: gönderilen öneri sayısı (0 = önerilecek haber yok).
    """
    tazelik = _tazelik_saat(ayarlar)
    sinir = (datetime.now(timezone.utc) - timedelta(hours=tazelik)).isoformat()
    azami = ayarlar["genel"].get("oneri_aday_adedi", 10)

    # Henüz ÖNERİLMEMİŞ taze haberler — puanı olsun ya da olmasın.
    #
    # ⚠️ Önce burada `onem_puani IS NULL` şartı da vardı ve haberi bir
    # kez puanlamak onu havuzdan DÜŞÜRÜYORDU: puanlanmış ama önerilmemiş
    # 78 haber bu şekilde görünmez oldu (kuru test çalıştırmaları
    # puanları yazdığı için). Puanın varlığı haberin değerlendirilmiş
    # olduğunu göstermez — `oneri_gonderildi` işareti onu gösterir.
    # ⚠️ SIRALAMA AĞIRLIĞA GÖRE YAPILMIYOR — KATEGORİ BAZLI.
    #
    # Önce `ORDER BY agirlik DESC LIMIT 10` vardı ve öneri akışını
    # pratikte tek kaynağa kilitliyordu. Ölçüldü (20 Ağu 2026): taze
    # havuzda ağırlığı 9-10 olan **85 haber** var, yani 10'luk dilim
    # HER ZAMAN TRT/BBC/AA'dan doluyordu. Ağırlığı 8 olan NTV Teknoloji
    # bu dilime matematiksel olarak hiç giremiyordu — kullanıcının
    # istediği "Google öğrencilere Gemini verdi" tipi haberler tam da
    # o kaynaklardan geliyor.
    #
    # Kanıt: tarih boyunca `oneri_gonderildi=1` olan yalnızca 11 haber
    # vardı ve 7'si TRT'ydi.
    #
    # Çözüm, `secim.on_eleme`'de zaten ölçülmüş olan kalıp: haberler
    # önce KENDİ kategorisinde sıralanıyor, sonra kategori katsayısıyla
    # ağırlıklandırılıyor. O değişiklik ön elemede kategori çeşidini
    # 2'den 5'e çıkarmıştı.
    if elle_tetiklendi:
        # Elle çağrılınca önceden önerilmiş haberler de dahil edilir.
        # Kullanıcı /sondakika yazdığında önceki öneriyi görmek ister;
        # filtre kalkarsa daha geniş havuz sunulur.
        havuz = list(con.execute(
            """SELECT * FROM haberler
               WHERE durum = 'yeni' AND yayin_tarihi >= ?
                 AND (sadece_tur IS NULL OR sadece_tur = 0)""",
            (sinir,),
        ))
    else:
        havuz = list(con.execute(
            """SELECT * FROM haberler
               WHERE durum = 'yeni' AND yayin_tarihi >= ?
                 AND (oneri_gonderildi IS NULL OR oneri_gonderildi = 0)
                 AND (sadece_tur IS NULL OR sadece_tur = 0)""",
            (sinir,),
        ))
    # ⚠️ PUANLANIP ELENMİŞ HABER SLOT İŞGAL ETMESİN (18 Eyl 2026).
    #
    # `oneri_gonderildi` işareti yalnızca GÖNDERİLEN 5 habere konuyor.
    # Puanlanan 24'ün kalan 19'u işaretsiz kalıyor ve 8 saatlik pencere
    # boyunca HER çalıştırmada aynı slotları yeniden tutuyordu.
    #
    # ÖLÇÜLDÜ: 564 haberlik havuzda 43 haber "puanlanmış ama kendi
    # kategorisinin eşiğini geçemez" durumda (puanlar 2-5). Bunların
    # puanı bir daha DEĞİŞMİYOR — yani sonsuza kadar elenecekler ama
    # sonsuza kadar da yarışıyorlardı.
    #
    # ⚠️ YALNIZCA EŞİĞİ GEÇEMEYENLER ELENİYOR, puanlananların hepsi
    # değil: eşiği geçip ilk 5'e giremeyen haber İYİ bir adaydır ve
    # sonraki turda yeniden yarışmalı. Kategori günlük sınırına ya da
    # mükerrer denetimine takılanlar da havuzda kalıyor — onların
    # durumu yarın değişebilir, puan ise değişmez.
    onceki = len(havuz)
    havuz = [h for h in havuz
             if h["onem_puani"] is None
             or h["onem_puani"] >= oneri_esigi(ayarlar, h["kategori"])]
    if onceki != len(havuz):
        log.info("puanlanıp eşiği geçemeyen %d haber havuzdan düştü",
                 onceki - len(havuz))

    if not havuz:
        log.info("önerilecek taze haber yok")
        if not kuru and not elle_tetiklendi and (ayarlar.get("genel") or {}).get("otomatik_yayin_aktif", True):
            otomatik_onay.bos_tur_sayacini_artir(con)
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 4, 4, "Tarama tamamlandı (havuzda yeni haber yok).")
        if elle_tetiklendi and not kuru:
            telegram_bot.mesaj_gonder(
                f"⏳ <b>Son {tazelik} saatte paylaşılmaya değer taze haber yok.</b>\n\n"
                "Saatlik tarama devam ediyor, öne çıkan haber geldiğinde bildirim alacaksın."
            )
        return 0

    # ⚠️ SIRALAMA KURALI ARTIK `secim.oneri_adaylari`'NDA — TEK KAPI.
    #
    # Burada kopya bir kategori-katmanlı sıralama vardı ve üç kusuru
    # birden taşıyordu (18 Eyl 2026'da ölçüldü):
    #   (1) `agirlik` terimi HİÇ yoktu — ağırlığı 6 olan Sözcü, ağırlığı
    #       10 olan TRT'nin önüne geçiyordu
    #   (2) mükerrer eleme SEÇİMDEN SONRA çalışıyordu; 24 adayın 3'ü
    #       aynı olaydı (Messi ×2, Gazze ×2) ve slotlar çoktan yanmıştı
    #   (3) kategori slotu havuz büyüklüğünü gözetmiyordu; 5 haberlik
    #       `kultur` 2 slot alırken 228 haberlik `turkiye` 5 alıyordu
    #
    # Üçü de aynı sıralamayı değiştirdiği için tek fonksiyonda toplandı;
    # ayrı ayrı yamamak bu projenin en sık hatası olan "aynı kural iki
    # yerde yaşıyor" desenini üretirdi.
    ham = secim.oneri_adaylari(
        havuz,
        ayarlar,
        azami,
        gecmis_konular=(
            None
            if elle_tetiklendi
            else secim.yayinlanmis_konular(con, ayarlar, dahil_onerilen=True)
        ),
    )

    # Mutabakat sayısı Telegram mesajında rozet olarak gösteriliyor
    # ("🔥 6 kaynak"). `oneri_adaylari` bunu içeride zaten hesaplıyor
    # ama dışarı vermiyor; yeniden hesaplamak 56 ms sürüyor (722
    # haberlik pencerede ölçüldü) ve global durum taşımaktan iyidir.
    mutabakat = secim.kaynak_mutabakati(
        havuz, (ayarlar.get("secim", {}) or {}).get("konu_ortak_kelime_esigi", 2))

    # Yalnızca PUANSIZ olanlara Gemini çağrısı — puanı olan haberin
    # puanını yeniden üretmek kotayı boşa harcar.
    # ⚠️ ARTIK İKİ PUAN: (onem, paylasim). Bkz. generate_text
    # TOPLU_PUAN_PROMPT — "önemli" ile "paylaşılır" ayrı sorular.
    puansiz = [h for h in ham if h["onem_puani"] is None]
    puanlar = {h["id"]: (h["onem_puani"],
                         h["paylasim_puani"] if "paylasim_puani" in h.keys()
                         else 0)
               for h in ham if h["onem_puani"] is not None}
    if puansiz:
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 2, 4, f"{len(puansiz)} haber başlığı yapay zeka ile puanlanıyor…")
        yeni_puanlar = generate_text.basliklari_puanla(puansiz, ayarlar)
        if not yeni_puanlar and not puanlar:
            log.warning("başlıklar puanlanamadı, öneri gönderilmedi")
            return 0
        puanlar.update(yeni_puanlar)
    if not puanlar:
        log.info("puanlanabilen başlık yok")
        return 0

    # Puanları sakla — bir daha puanlamaya gerek kalmasın.
    #
    # ⚠️ KURU ÇALIŞMADA YAZMIYORUZ. `--kuru`nun sözleşmesi net: üretir,
    # Telegram'a göndermez, VERİTABANINA YAZMAZ. Bu blok kuru modda da
    # yazınca test çalıştırmaları öneri havuzunu tüketiyordu: puanlanan
    # haber `onem_puani IS NULL` filtresine artık takılmadığı için bir
    # daha öneriye giremiyordu. 20 Ağu 2026'da yapılan yapısal
    # çalışmanın kuru testleri 82 haberi bu şekilde havuzdan düşürdü.
    #
    # Kuru modda puanlar yalnızca bellekte kalıyor; gerçek çalıştırma
    # onları yeniden üretir (tek toplu istek, ~1500 token).
    if not kuru:
        for haber_id, (puan, pay) in puanlar.items():
            con.execute("UPDATE haberler SET onem_puani = ?, "
                        "paylasim_puani = ? WHERE id = ?",
                        (puan, pay or None, haber_id))
        con.commit()

    idler = [h["id"] for h in ham]
    if kuru:
        puanli_ham = [dict(h,
                           onem_puani=puanlar.get(h["id"], (None, 0))[0],
                           paylasim_puani=puanlar.get(h["id"], (None, 0))[1])
                      for h in ham]
    else:
        isaret = ",".join("?" * len(idler))
        puanli_ham = list(con.execute(
            f"SELECT * FROM haberler WHERE id IN ({isaret})", idler))
    # Orijinal sırayı koru (ağırlık + tazelik sırası)
    sira = {hid: i for i, hid in enumerate(idler)}
    puanli_ham.sort(key=lambda h: sira.get(h["id"], 999))

    if durum_id:
        telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 3, 4, "Editoryal filtreler ve paylaşım potansiyeli hesaplanıyor…")

    baglam = aday.Baglam.kur(
        aday.ONERI, ayarlar, con, dahil_onerilen=not elle_tetiklendi
    )
    uygunlar = aday.sec(puanli_ham, baglam)

    oto_isaretler: dict[int, str] = {}
    hemen_oto_yayinlandi = False
    if not kuru and not elle_tetiklendi:
        oto_isaretler, hemen_oto_yayinlandi = _oto_yayin_degerlendir(
            con, ayarlar, uygunlar, mutabakat
        )
        # Oto-yayında tam metin güncellenmiş veya havuzdan kurtarılmış adayları listeye işle
        if oto_isaretler:
            mevcut_idler = {u["id"] for u in uygunlar}
            ekstra_idler = [hid for hid in oto_isaretler if hid not in mevcut_idler]
            tum_idler = [u["id"] for u in uygunlar] + ekstra_idler
            isaret_u = ",".join("?" * len(tum_idler))
            guncel_harita = {
                r["id"]: r
                for r in con.execute(
                    f"SELECT * FROM haberler WHERE id IN ({isaret_u})", tum_idler
                )
            }
            uygunlar = [guncel_harita.get(u["id"], u) for u in uygunlar]
            for ek_id in ekstra_idler:
                if ek_id in guncel_harita:
                    uygunlar.append(guncel_harita[ek_id])

    adaylar = [{
        "id": h["id"],
        "puan": h["onem_puani"],
        "paylasim": (h["paylasim_puani"] if "paylasim_puani" in h.keys() else 0),
        "gizli": secim.gizli_oncelik(h, ayarlar, mutabakat=mutabakat.get(h["id"], 1)),
        "mutabakat": mutabakat.get(h["id"], 1),
        "baslik": h["ig_baslik"] if ("ig_baslik" in h.keys() and h["ig_baslik"]) else h["baslik_orj"],
        "kaynak": h["kaynak"],
        "kategori": h["kategori"] or "-",
        "link": h["link"] if "link" in h.keys() else "",
        "ozet": (h["slayt_ozet"] if "slayt_ozet" in h.keys() else "") or (h["ozet_orj"] if "ozet_orj" in h.keys() else ""),
        "oto_etiket": oto_isaretler.get(h["id"], ""),
        "_row": h,
    } for h in uygunlar]

    pay_agirlik = ayarlar["genel"].get("paylasim_siralama_agirligi", 0.5)
    adaylar.sort(
        key=lambda a: (
            1 if a.get("oto_etiket") else 0,
            (a["puan"] or 0) + pay_agirlik * max(0, (a.get("paylasim") or 0) - 5),
            a.get("gizli", 0),
        ),
        reverse=True,
    )

    if not adaylar:
        log.info("puanlanan %d başlığın hiçbiri eşiği geçmedi", len(puanlar))
        if not kuru and not elle_tetiklendi and not hemen_oto_yayinlandi and (ayarlar.get("genel") or {}).get("otomatik_yayin_aktif", True):
            otomatik_onay.bos_tur_sayacini_artir(con)
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 4, 4, "Tarama tamamlandı (editoryal eşiği geçen yeni haber yok).")
        if elle_tetiklendi and not kuru:
            telegram_bot.mesaj_gonder(
                f"🔍 <b>Son Dakika Taraması Tamamlandı</b>\n\n"
                f"Son {tazelik} saatteki {len(puanlar)} güncel haber Gemini ile puanlandı ancak hiçbiri son dakika editoryal eşiğini geçemedi.\n\n"
                "💡 <i>Aklında belirli bir haber varsa /link, /arastir veya /dosya komutlarıyla anında post hazırlatabilirsin.</i>",
                html=True,
            )
        return 0

    gosterilecek = adaylar[:5]
    # Seçilen 5 haber için genişleyebilir açıklama metnini tam makaleden zenginleştir
    for a in gosterilecek:
        h_satir = a.pop("_row", None)
        if h_satir is not None:
            genis = _oneri_genis_ozet(con, h_satir, kuru=kuru)
            if genis:
                a["ozet"] = genis

    if not kuru and not elle_tetiklendi and not hemen_oto_yayinlandi:
        if (ayarlar.get("genel") or {}).get("otomatik_yayin_aktif", True):
            otomatik_onay.bos_tur_sayacini_artir(con)

    if kuru:
        print("\n--- ÖNERİ (kuru çalışma, Telegram'a gönderilmedi) ---")
        for a in gosterilecek:
            print(f"  [{a['puan']}] {a['kategori']:9} {a['baslik'][:60]}")
        return len(gosterilecek)

    if durum_id:
        telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 4, 4, f"En güncel {len(gosterilecek)} haber önerisi hazırlandı.")

    telegram_bot.oneri_gonder(gosterilecek)
    # Gönderilenleri işaretle: aynı başlık her kontrolde tekrar gelmesin
    for a in gosterilecek:
        con.execute("UPDATE haberler SET oneri_gonderildi = 1 WHERE id = ?",
                    (a["id"],))
    con.commit()
    db_senkron.hemen_kaydet("Tekil post önerisi")
    log.info("%d başlık öneri olarak gönderildi", len(gosterilecek))
    return len(gosterilecek)


def populer_onerileri_gonder(con, ayarlar: dict, kuru: bool = False) -> int:
    """
    Son 24 saatteki haberleri tarar; gündelik hayata dokunan, merak uyandıran
    ve yüksek sosyal medya etkileşimi (yorum/kaydetme/paylaşım) potansiyeli
    taşıyan en iyi haberleri Gemini ile puanlayıp Telegram'a önerir.

    Kullanıcı talebi (/popüler):
      "insanların görünce merak ettiği takip edeceği tarzda haber önerileri
       versin, puanı 4'ten büyük olsa bile olur (KYK, burs, zam, fırsat vb.)"
    """
    tazelik = 24  # Popüler/etkileşimli içerikler için 24 saatlik havuz
    sinir = (datetime.now(timezone.utc) - timedelta(hours=tazelik)).isoformat()
    azami = ayarlar.get("genel", {}).get("oneri_aday_adedi", 15)

    havuz = list(con.execute(
        """SELECT * FROM haberler
           WHERE durum = 'yeni' AND yayin_tarihi >= ?
             AND (sadece_tur IS NULL OR sadece_tur = 0)""",
        (sinir,),
    ))
    if not havuz:
        log.info("popüler havuzda taze haber yok")
        if not kuru:
            telegram_bot.mesaj_gonder(
                f"⏳ <b>Son {tazelik} saatte değerlendirilecek haber bulunamadı.</b>"
            )
        return 0

    # Sosyal medyada yorum, kaydetme ve merak getiren anahtar kelimeler
    viral_desen = re.compile(
        r"\b(kyk|burs|yurt|zam|fiyat|indirim|emekli|asgari|maaş|maas|ikramiye|"
        r"bayram|tatil|kira|fatura|vergi|pasaport|ehliyet|askerlik|başvuru|basvuru|"
        r"sınav|sinav|yks|kpss|ösym|osym|meb|toki|kredi|faiz|altın|altin|gümüş|gumus|"
        r"kampanya|ücretsiz|ucretsiz|fırsat|firsat|destek|yardım|yardim|hak|ceza|"
        r"skandal|ifşa|ifsa|şok|sok|şaşırtan|sasirtan|akıl almaz|akil almaz|"
        r"dolandır|dolandir|operasyon|yakalandı|yakalandi|gözaltı|gozalti|"
        r"sızdı|sizdi|tanıtıldı|tanitildi|özellik|ozellik|yapay zeka|iphone|apple|"
        r"tesla|google|dava|cinayet|kumar|vurgun|yasak|düzenleme|duzenleme)\b",
        re.IGNORECASE,
    )

    on_puanli = []
    for h in havuz:
        baslik = h["baslik_orj"] or ""
        ipucu_var = bool(viral_desen.search(baslik))
        mevcut_puan = h["onem_puani"] or 0
        skor = (4.0 if ipucu_var else 0.0) + (mevcut_puan * 0.5)
        on_puanli.append((skor, h))

    on_puanli.sort(key=lambda x: x[0], reverse=True)
    aday_havuzu = [h for _, h in on_puanli[:azami]]

    puanlar = generate_text.basliklari_populerlik_puanla(aday_havuzu, ayarlar)
    if not puanlar:
        puanlar = {h["id"]: max(h["onem_puani"] or 0, 6 if viral_desen.search(h["baslik_orj"] or "") else 4)
                   for h in aday_havuzu}

    gecerliler = []
    gorulen_imzalar = []
    gorulen_ozetler = []
    gorulen_ikililer = []
    gecmis_oneri = secim.yayinlanmis_konular(con, ayarlar, dahil_onerilen=True)
    for h in aday_havuzu:
        p = puanlar.get(h["id"], 0)
        # Kullanıcının talebi: 4'ten büyük olsa bile olur (puan >= 4)
        if p < 4:
            continue

        baslik = h["baslik_orj"] or ""
        imza = secim.konu_imzasi(baslik)
        oz_imza = secim.ozet_konu_imzasi(h)
        ikili = secim.ikili_ifadeler(baslik)
        if any(
            secim.olay_tekrari_mi(
                imza, gi, 2, 3, oz1=oz_imza, oz2=go, ikili1=ikili, ikili2=gik
            )
            for gi, go, gik in zip(gorulen_imzalar, gorulen_ozetler, gorulen_ikililer)
        ):
            continue
        if any(
            secim.olay_tekrari_mi(imza, ok, 2, 3, tek_ozel_ve_kelime=True)
            for ok in gecmis_oneri
        ):
            continue
        gorulen_imzalar.append(imza)
        gorulen_ozetler.append(oz_imza)
        gorulen_ikililer.append(ikili)

        gecerliler.append({
            "id": h["id"],
            "puan": p,
            "baslik": baslik,
            "kaynak": h["kaynak"],
            "kategori": h["kategori"] or "-",
            "link": h["link"] if "link" in h.keys() else "",
            "ozet": (h["ozet_orj"] if "ozet_orj" in h.keys() else "") or (h["slayt_ozet"] if "slayt_ozet" in h.keys() else ""),
        })

    gecerliler.sort(key=lambda x: x["puan"], reverse=True)

    if not gecerliler:
        log.info("popüler eşiği (>=4) geçen haber bulunamadı")
        if not kuru:
            telegram_bot.mesaj_gonder(
                "⏳ <b>Şu an etkileşim potansiyeli yüksek bir haber bulunamadı.</b>\n\n"
                "Havuzdaki haberler popülerlik ölçütlerini karşılayamadı."
            )
        return 0

    if kuru:
        print("\n--- POPÜLER ÖNERİ (kuru çalışma) ---")
        for a in gecerliler[:5]:
            print(f"  [{a['puan']}] {a['kategori']:9} {a['baslik'][:60]}")
        return len(gecerliler[:5])

    telegram_bot.oneri_gonder(
        gecerliler[:5],
        azami=5,
        baslik_metni="🔥 <b>Günün Popüler & Merak Edilen Haber Önerileri</b>",
    )

    for a in gecerliler[:5]:
        con.execute("UPDATE haberler SET oneri_gonderildi = 1 WHERE id = ?",
                    (a["id"],))
    con.commit()
    db_senkron.hemen_kaydet("Popüler post önerisi")
    log.info("%d popüler başlık öneri olarak gönderildi", len(gecerliler[:5]))
    return len(gecerliler[:5])



def aday_bul(con, ayarlar: dict):
    """
    Son dakika adayı: yüksek puanlı, taze ve henüz yayınlanmamış haber.

    Yalnızca metni ZATEN hazır olanlara bakıyoruz — kontrol job'ı artık
    metin üretmiyor, yalnızca başlık öneriyor (bkz. `onerileri_gonder`).
    Buradaki iş, daha önce üretilmiş metinlerin arasından fırlayanı
    seçmek.

    ⚠️ ELEME KURALLARI `src/aday.py`'DE. Tazelik, kategori eşiği,
    kategori günlük sınırı ve geçmiş tekrarı denetimi orada tek yerde
    duruyor. Bu fonksiyon önce kuralları kendi içinde tekrar ediyordu
    ve geçmiş tekrar denetimi buraya KONMAMIŞTI — 20 Ağu 2026'da sabah
    turunda yayınlanan Kiev saldırısı bir saat sonra tekil post olarak
    yeniden çıktı (1p). Kapıya bağlanınca o hata sınıfı kapandı.
    """
    baglam = aday.Baglam.kur(aday.TEKIL, ayarlar, con)

    # SQL ön filtresi yalnızca PERFORMANS için: kategori eşikleri
    # farklı olduğundan en düşüğüyle çekip asıl elemeyi aday kapısına
    # bırakıyoruz. Havuz zaten 'metin_hazir' ile sınırlı.
    esikler = list(
        (ayarlar["genel"].get("son_dakika_kategori_esikleri") or {}).values())
    taban = min([baglam.varsayilan_esik] + esikler) if esikler \
        else baglam.varsayilan_esik

    havuz = list(con.execute(
        "SELECT * FROM haberler WHERE durum = 'metin_hazir' "
        "AND ig_baslik IS NOT NULL AND onem_puani >= ? "
        "AND (son_dakika IS NULL OR son_dakika = 0) "
        # ⚠️ Kullanıcı "tura bırak" dediyse bir daha tekil aday olmasın.
        # Bu işaret olmadan haber her kontrolde yeniden sunuluyordu.
        "AND (sadece_tur IS NULL OR sadece_tur = 0) "
        "ORDER BY onem_puani DESC, yayin_tarihi DESC",
        (taban,),
    ))

    secilen = aday.sec(havuz, baglam, adet=1)
    return secilen[0] if secilen else None


def gece_otomatik_yayinla(con, ayarlar, aday, taze, urller,
                          story_url, metin) -> tuple[bool, list]:
    """
    Gece: dört katmanlı denetimden geçen haberi insan onayı olmadan yayınlar.

    Döner: `(yayinlandi, katman_raporu)`.

    ⚠️ RAPOR DA DÖNÜYOR — yalnızca bool yetmiyor. Gece otomatik yayın
    reddedildiğinde haber onaya sunuluyor ve o onay mesajında HANGİ
    katmanın reddettiği yazılı olmalı; insan kararını ona bakarak
    veriyor. İlk bölme denemesinde yalnızca bool dönüyordu ve rapor
    sessizce kayboluyordu.

    ⚠️ Bu blok `main()` içinde 104 satır olarak duruyordu ve fonksiyonu
    334 satıra çıkaran en büyük parçaydı. Davranış AYNEN korundu —
    yalnızca yeri değişti.

    Gece kimse uyanık değil; büyük bir olayda hesabın sabaha kadar
    sessiz kalması kötü. Ama insan onayını kaldırmak doğruluk
    güvencesini de kaldırıyor, o yüzden yerine dört katman kondu.
    ŞÜPHEDE REDDET: biri bile tereddüt ederse sabaha bırakılıyor.
    """
    # --- 6a) GECE: dört katmanlı denetimden geçerse otomatik yayınla ---
    #
    # Gece kimse uyanık değil; büyük bir olayda hesabın sabaha kadar
    # sessiz kalması kötü. Ama insan onayını kaldırmak doğruluk
    # güvencesini kaldırıyor, o yüzden yerine dört katman kondu.
    # ŞÜPHEDE REDDET: biri bile tereddüt ederse sabaha bırakılıyor.
    if not (gece_mi() and ayarlar["genel"].get("gece_otomatik_yayin", False)):
        return False, []

    taze = dict(taze) if hasattr(taze, "keys") else (taze or {})
    aday = dict(aday) if hasattr(aday, "keys") else (aday or {})

    uygun, katman_raporu = otomatik_onay.otomatik_yayinlanabilir(
        con, taze, ayarlar
    )
    for satir in katman_raporu:
        log.info("  %s", satir)

    if uygun:
        post_id = instagram.carousel_yayinla(urller, metin, ayarlar)
        baglanti = instagram.post_baglantisi(post_id, ayarlar)
        # ⚠️ ID'LER SAKLANIYOR. Gece yayını insan onayı olmadan
        # çıkıyor; sabah geri alınabilmesi için Facebook ve
        # Threads kimlikleri şart. Önce yalnızca Instagram id'si
        # yazılıyordu ve o postlar geri alınamıyordu.
        fb_id = None
        story_id = None
        if story_url:
            try:
                story_id = instagram.story_yayinla(story_url, ayarlar)
            except Exception as e:
                log.warning("story yayınlanamadı: %s", e)
        if (ayarlar.get("sosyal", {}) or {}).get("facebooka_da_at"):
            try:
                fb_id = facebook.albüm_yayinla(urller, metin, ayarlar)
                if story_url:
                    facebook.story_yayinla(story_url, ayarlar)
            except Exception as e:
                log.warning("Facebook paylaşılamadı: %s", e)
        th_gonderi_id = None
        if ((ayarlar.get("sosyal", {}) or {}).get("threadse_de_at")
                and threads.kullanilabilir_mi()):
            try:
                # Zincir: ana halka haberin kendisi, sonraki
                # halkalar ayrıntı sayfaları. Threads'in 500
                # karakter sınırı tek gönderiye sığdırmaya izin
                # vermiyor.
                # tarihli=False: haber ŞU AN oluyor, Threads
                # gönderinin yaşını zaten gösteriyor.
                halkalar = caption.threads_halkalari(
                    [taze], urller, son_dakika=True,
                    ayarlar=ayarlar, tarihli=False,
                )
                th_id, th_adet = threads.zincir_yayinla(halkalar)
                th_gonderi_id = th_id
                if th_adet < len(halkalar):
                    log.warning("Threads zinciri yarım: %s/%s halka",
                                th_adet, len(halkalar))
            except Exception as e:
                log.warning("Threads paylaşılamadı: %s", e)

        con.execute(
            "UPDATE haberler SET durum = 'yayinlandi', son_dakika = 1, "
            "ig_post_id = ?, gorsel_url = ?, detay_url = ?, story_url = ?, "
            "facebook_post_id = ?, threads_post_id = ?, story_post_id = ?, "
            "gonderim_zamani = datetime('now') WHERE id = ?",
            (post_id, urller[0], json.dumps(urller[1:]),
             story_url, fb_id, th_gonderi_id, story_id, aday["id"]),
        )
        try:
            from src import gorsel_kalite as _gk
            _gk.son_kapak_hash_onayla(con, aday["id"], kapak_yol)
        except Exception:
            pass
        con.commit()
        sayaci_artir(con)

        # Sabah görmek için: ne yayınlandı, hangi denetimlerden
        # geçti. Beğenilmezse Instagram'dan silinebilir.
        telegram_bot.slaytlari_gonder(urller, ["Haber"] if len(urller) == 1 else ["Haber", "Ayrıntı"])
        bildirim_id = telegram_bot.mesaj_gonder(
            "🌙 <b>GECE OTOMATİK YAYINLANDI</b>\n\n"
            f"📰 <b>{html.escape(taze['ig_baslik'] or '')}</b>\n\n"
            + "\n".join(katman_raporu)
            + f"\n\n{baglanti or post_id}\n\n"
            "Uygun bulmazsan aşağıdaki düğmeyle geri alabilirsin: "
            "Facebook ve Threads otomatik silinir, Instagram'ı "
            "elle silmen gerekir.",
            html=True,
        )

        # ⚠️ TUR KİMLİĞİ OLARAK BİLDİRİM MESAJININ ID'Sİ.
        # Gece yayını onay mesajı üretmiyor, yani ortada bir
        # `telegram_message_id` yok; kaldırma komutu turu bununla
        # buluyor. Yazılmazsa "kaldır" düğmesi turu bulamıyor —
        # üstelik geri almanın en çok gerektiği senaryo bu, çünkü
        # post insan onayı olmadan çıkıyor.
        con.execute(
            "UPDATE haberler SET telegram_message_id = ? WHERE id = ?",
            (bildirim_id, aday["id"]),
        )
        con.commit()
        telegram_bot.butonlari_ayarla(
            bildirim_id,
            [[{"text": "🗑 Bu yayını kaldır",
               "callback_data": f"kaldir:{bildirim_id}"}]],
        )
        try:
            con.close()
        except Exception:
            pass
        # Onay dallarında olduğu gibi burada da hemen push:
        # "kaldır" düğmesi GitHub'daki veritabanına bakıyor ve
        # workflow'un son adımını beklemek gereksiz risk.
        db_senkron.hemen_kaydet("Gece otomatik yayın")
        log.info("gece otomatik yayınlandı: %s", post_id)
        return True, katman_raporu

    log.info("otomatik yayın reddedildi, sabaha bırakılıyor")
    return False, katman_raporu


def onaya_sun(con, ayarlar, aday, taze, urller, story_url, metin,
              uyari, katman_raporu, story_detay_url: str | None = None,
              story_detay_urller: list[str] | None = None,
              yerel_yollar: list | None = None) -> int:
    """
    Hazırlanan tekil postu Telegram'da onaya sunar.
    """
    taze = dict(taze) if hasattr(taze, "keys") else (taze or {})
    aday = dict(aday) if hasattr(aday, "keys") else (aday or {})

    # --- 6b) Onaya sun ---
    # Telegram'a gönderilen albüm 9:16 Story formatında sunulur (Kapak + Detay 1 + Detay 2...)
    telegram_urller = [story_url] if story_url else [urller[0]]
    if story_detay_urller:
        telegram_urller.extend(story_detay_urller)
    elif story_detay_url:
        telegram_urller.append(story_detay_url)
    elif len(urller) > 1:
        telegram_urller.extend(urller[1:])

    etiketler = []
    for idx in range(len(telegram_urller)):
        if idx == 0:
            etiketler.append("Haber")
        elif len(telegram_urller) == 2:
            etiketler.append("Ayrıntı")
        else:
            etiketler.append(f"Ayrıntı {idx}/{len(telegram_urller)-1}")

    # ⚠️ GÖLGE MOD (23 Kas 2026, kullanıcı kararı): dört katman bu
    # haberi yayınlar mıydı? YAYIN KARARI DEĞİŞMİYOR — yalnızca
    # gözlem. ÖLÇÜLDÜ: katmanlar insanın ONAYLADIĞI 50 postun yalnızca
    # %18-20'sini geçiriyor, insan ise %18,5 reddediyor; iki süzgeç
    # aynı şeyi ölçmüyor. Körlemesine açmak "otomatikleştirdik" değil
    # "yayını durdurduk" sonucu verirdi. Birkaç hafta bu satır birikince
    # `db.golge_capraz_tablo` ile karar verilecek.
    golge_satiri = ""
    golge = ("", "")
    if (ayarlar.get("genel") or {}).get("golge_mod", True):
        try:
            from src import otomatik_onay as _oo
            golge = _oo.golge_degerlendir(con, taze, ayarlar)
            simge = {"gecer": "🟢", "reddeder": "🔴"}.get(golge[0], "⚪️")
            golge_satiri = f"\n{simge} <i>gölge: katmanlar {golge[0]} — {html.escape(golge[1][:120])}</i>"
        except Exception as e:                         # noqa: BLE001
            log.warning("gölge mod hatası: %s", e)

    albom_idler = telegram_bot.slaytlari_gonder(telegram_urller, etiketler, yerel_yollar=yerel_yollar)
    baslik_goster = html.escape(taze.get("ig_baslik") or taze.get("baslik_orj") or "")
    mesaj_id = telegram_bot.onay_iste(
        metin, len(telegram_urller),
        uyari=(uyari or ""),
        ozet=(f"🔴 <b>SON DAKİKA ÖNERİSİ</b>  ·  puan {taze.get('onem_puani', '?')}/10\n"
              f"📰 <b>{baslik_goster}</b>\n"
              "⌛️ 24 saat boyunca onaya hazır bekler\n"
              + ("\n".join(katman_raporu) if katman_raporu else "")
              + golge_satiri),
    )

    con.execute(
        "UPDATE haberler SET durum = 'onay_bekliyor', son_dakika = 1, "
        "telegram_message_id = ?, gorsel_url = ?, detay_url = ?, "
        "story_url = ?, gonderim_zamani = datetime('now') WHERE id = ?",
        (mesaj_id, urller[0], json.dumps(urller[1:]),
         story_url, aday["id"]),
    )
    # Gölge kararı haber kaydına yazılıyor ki `cope_at`/`yayinla`
    # anında red günlüğüne birlikte düşsün (çapraz tablo için).
    if golge[0]:
        try:
            con.execute("UPDATE haberler SET golge_karar = ? WHERE id = ?",
                        (f"{golge[0]}|{golge[1][:200]}", aday["id"]))
        except Exception as e:                         # noqa: BLE001
            log.warning("gölge kararı yazılamadı: %s", e)
    sayaci_artir(con)
    con.commit()
    try:
        con.close()
    except Exception:
        pass

    # Onay butonu GitHub'daki veritabanına bakıyor. Workflow'un
    # sonundaki commit adımını beklersek kullanıcı o aralıkta
    # onayladığında yayın job'ı turu göremiyor — 17 Ağu 2026'da
    # tam olarak bu oldu. O yüzden hemen kaydediyoruz.
    db_senkron.hemen_kaydet("Son dakika onaya sunuldu")

    log.info("son dakika onaya sunuldu (message_id=%s)", mesaj_id)
    return 0

def _spor_taramasi_calissin_mi(con: sqlite3.Connection, sadece_planli: bool) -> bool:
    """
    Spor taramasının gereksiz yere (haber-only `--sadece-planli` uyanışlarında
    veya askıdaki aynı anahtar için art arda) API-Football'u vurmasını önler.
    """
    bekleme = spor_yonetimi.api_beklemede_mi(con)
    if bekleme:
        spor_yonetimi.vadesi_gecmis_spor_alarmlarini_temizle(con)
        log.info("Spor taraması geçici bekleme modunda (anahtar değişirse anında açılır): %s", bekleme)
        return False

    if not sadece_planli:
        return True

    simdi = datetime.now(timezone.utc)
    sinir = simdi + timedelta(minutes=5)
    for satir in con.execute("SELECT anahtar, deger FROM ayarlar WHERE anahtar LIKE 'spor_alarm_%'").fetchall():
        dt = spor_yonetimi._parse_utc_dt(satir["deger"])
        if dt is not None and dt <= sinir:
            return True

    bitenler = con.execute(
        "SELECT anahtar FROM ayarlar WHERE anahtar LIKE 'spor_mac_bitti_zamani_%'"
    ).fetchall()
    for satir in bitenler:
        f_id = satir["anahtar"].replace("spor_mac_bitti_zamani_", "")
        sonu_var = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_mac_sonu_{f_id}",)).fetchone()
        if not sonu_var:
            return True

    log.info("hafif mod (--sadece-planli): vadesi gelen spor alarmı yok, API-Football çağrısı atlanıyor")
    return False


def main(zorla_haber_id: int | None = None, elle: bool = False,
         populer: bool = False, durum_id: int | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    kuru = "--kuru" in sys.argv
    elle = elle or ("--elle" in sys.argv)
    if zorla_haber_id is None and "--haber-id" in sys.argv:
        zorla_haber_id = int(sys.argv[sys.argv.index("--haber-id") + 1])
    if durum_id is None:
        durum_env = os.getenv("DURUM_MESAJ_ID", "").strip()
        if durum_env.isdigit() and int(durum_env) > 0:
            durum_id = int(durum_env)
        elif "--durum-id" in sys.argv:
            try:
                durum_id = int(sys.argv[sys.argv.index("--durum-id") + 1])
            except (ValueError, IndexError):
                durum_id = None
    ayarlar = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))
    db.kur()
    con = db.baglan()
    ayar.uygula(con, ayarlar)

    # Popüler haber önerileri modu (/populer)
    if populer or "--populer" in sys.argv:
        try:
            return populer_onerileri_gonder(con, ayarlar, kuru=kuru)
        finally:
            try:
                con.commit()
            except Exception:
                pass
            con.close()

    # ⚠️ BOT DURAKLATILDI MI KONTROLÜ (Acil durum / Mute)
    # Kullanıcı elle bir haber seçtiyse (zorla_haber_id) engellenmez;
    # yalnızca otomatik periyodik tarama duraklatılır.
    if not zorla_haber_id:
        duraklatildi, kalan = yonetim.duraklatildi_mi(con)
        if duraklatildi:
            log.info("Bot duraklatılmış durumda (kalan: %s), son dakika kontrolü atlandı.", kalan)
            con.close()
            return 0

    # ⚠️ MÜKERRER TETİKLEME KORUMASI (Cloudflare Edge veya Actions tekrarı engeli)
    # Elle tetikleme (--elle, /tur, /sondakika), tekil post seçimi (zorla_haber_id),
    # popüler modu (--populer), planlı yayın modu (--sadece-planli) veya durum takipli
    # işlemler (durum_id) haricindeki otomatik saatlik cron taramaları son 15 dakika içinde
    # zaten çalıştıysa mükerrer tetikleme atlanır.
    if not zorla_haber_id and not elle and not populer and "--sadece-planli" not in sys.argv and not durum_id and not kuru:
        satir = con.execute(
            "SELECT deger FROM ayarlar WHERE anahtar = 'son_dakika_calisma_zamani'"
        ).fetchone()
        if satir and satir["deger"]:
            try:
                son_dt = datetime.fromisoformat(satir["deger"])
                if son_dt.tzinfo is None:
                    son_dt = son_dt.replace(tzinfo=timezone.utc)
                fark_dk = (datetime.now(timezone.utc) - son_dt).total_seconds() / 60.0
                if fark_dk < 15.0:
                    log.info(
                        "Son dakika kontrolü %.1f dakika önce zaten çalıştı — mükerrer tetikleme atlanıyor.",
                        fark_dk,
                    )
                    con.close()
                    return 0
            except Exception as e:
                log.warning("son_dakika_calisma_zamani okuma hatası: %s", e)

        con.execute(
            "INSERT INTO ayarlar (anahtar, deger) VALUES ('son_dakika_calisma_zamani', ?) "
            "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
            (datetime.now(timezone.utc).isoformat(),),
        )
        con.commit()

    try:
        # --- 0) Kota/ağ hatası almış haberleri havuza geri al ---
        # Gemini 429 verdiğinde haber 'hata' durumunda kalıyor ve bir
        # daha aday olamıyor. Bu haberin kusuru değil; metni varsa
        # 'metin_hazir', yoksa 'yeni' olarak havuza dönüyor.
        # son_dakika işareti de temizleniyor: yayınlanmamış bir turdan
        # kalan işaret haberi `aday_bul`un gözünden düşürüyor ("bu haber
        # zaten son dakika yapıldı" sanılıyor) ve haber bir daha
        # seçilemiyor.
        onarilan = con.execute(
            "UPDATE haberler SET hata_mesaji = NULL, son_dakika = 0, "
            "telegram_message_id = NULL, "
            "durum = CASE WHEN ig_baslik IS NOT NULL THEN 'metin_hazir' "
            "             ELSE 'yeni' END "
            "WHERE durum = 'hata' "
            "AND COALESCE(tur, '') != 'spor_otomatik' "
            "AND COALESCE(detay_sablonu, '') NOT IN ('spor_kadro', 'spor_mac_sonu')"
        ).rowcount

        # Yayınlanmamış ama son_dakika işareti takılı kalmış haberler
        # (iptal edilmiş turlardan artakalan) da temizleniyor.
        onarilan += con.execute(
            "UPDATE haberler SET son_dakika = 0 "
            "WHERE son_dakika = 1 AND durum NOT IN ('yayinlandi', 'onay_bekliyor')"
        ).rowcount
        con.commit()
        if onarilan:
            log.info("%s haber 'hata' durumundan havuza döndürüldü", onarilan)

        # --- 1) Süresi geçmiş turu düşür ---
        planli_yayinlari_isle(con, ayarlar)
        suresi_gecmisi_iptal_et(con, ayarlar)

        # --- 1.5) 4 Büyükler Spor Maç Takip Motoru (Planlı alarmlarla da tetiklenebilmesi için) ---
        if not zorla_haber_id and _spor_taramasi_calissin_mi(con, "--sadece-planli" in sys.argv):
            try:
                spor_rapor = spor_yonetimi.otomatik_spor_taramasi(con, ayarlar, telegrama_gonder=(not kuru))
                if spor_rapor.get("kadro_hazirlanan") or spor_rapor.get("mac_sonu_hazirlanan"):
                    log.info("Spor otomasyonu: %s", spor_rapor)
            except Exception as e_spor:
                log.warning("Spor maç takip taramasında hata: %s", e_spor)

        # --- 1.6) Milli ve Dini Bayram Özel Afiş Otomasyonu (Sabah TR 08:00 - 11:30) ---
        if not zorla_haber_id and not kuru:
            try:
                from src import bayramlar
                bayram_tetiklendi = bayramlar.otomatik_bayram_taramasi(con, ayarlar)
                if bayram_tetiklendi:
                    log.info("Bugünün bayramı için 3 öneri Telegram'a sunuldu.")
            except Exception as e_bayram:
                log.warning("Bayram otomatik taramasında hata: %s", e_bayram)

        # ⚠️ HAFİF MOD: yalnızca planlı yayınları işle ve çık.
        #
        # NEDEN (5 Eyl 2026, kullanıcı isteği): zamanlanmış yayın
        # `son_dakika`nın SAATLİK cron'una bağlıydı, yani "30 dk sonra"
        # seçeneği gerçekte 0-60+ dakika demekti; TR gece yarısı
        # planlanan bir yayın cron boşluğuna denk gelip 1.5-2 saat
        # bekleyebiliyordu (Worker cron'u UTC 0,1,3,4,21,22'yi
        # kapsamıyor).
        #
        # ⚠️ SIKLIĞI ARTIRMAK ÇÖZÜM DEĞİL — ölçüldü: son_dakika günde
        # 21 kez ve job başına 63 sn (dakikaya yuvarlanınca 2 dk) =
        # ~1260 dk/ay, kotanın %42'si. 30 dakikaya çekmek +1620 dk/ay
        # getirir ve 3000'lik kotayı patlatır.
        #
        # Çözüm: Cloudflare KV'de "çalar saat" tutuluyor, Worker 10
        # dakikada bir BEDAVA kontrol ediyor ve GitHub yalnızca gerçekten
        # zamanı gelince uyanıyor — o zaman da bu hafif moda giriyor.
        # Tam akış birkaç SELECT; haber taraması, Gemini, görsel YOK.
        if "--sadece-planli" in sys.argv:
            log.info("hafif mod: yalnızca planlı yayınlar işlendi, çıkılıyor")
            return 0

        # --- 2) Zaten onay bekleyen son dakika varsa yenisini kurma ---
        #
        # ⚠️ KULLANICI SEÇİMİNDE BU KURAL UYGULANMIYOR. Öneri
        # listesinden birden fazla haber seçilebiliyor ve hepsi sırayla
        # hazırlanıyor; ilk tur onay beklerken durursa ikinci ve üçüncü
        # seçim hiç üretilmez, kullanıcı da neden gelmediğini anlamaz.
        # Kendiliğinden kurulan turlarda kural geçerli: aynı anda iki
        # otomatik tekil post onayda bekleyip karışmasın.
        # ⚠️ BU KAPI ARTIK ÖNERİYİ DURDURMUYOR — yalnızca TUR KURMAYI.
        #
        # Ölçüldü (20 Ağu 2026): onay ömrü 60 dakika, kontrol 30 dakikada
        # bir çalışıyor. Yani onayda bekleyen HER tur, iki kontrolü
        # öneri göstermeden yakıyordu. Son dört günde 25 tekil post
        # yayınlandı; her biri +1 saatlik öneri sessizliği demek.
        # Kullanıcı "yarım saatte bir gelen öneriler gelmiyor" derken
        # bunu görüyordu.
        #
        # Öneri göndermek YAYIN DEĞİL, yalnızca başlık listesi sunmak.
        # Mükerrer gönderimi `oneri_gonderildi` ve `sadece_tur`
        # işaretleri zaten engelliyor.
        acik_tur_var = False
        if not zorla_haber_id:
            acik_tur_var = con.execute(
                "SELECT COUNT(*) FROM haberler WHERE son_dakika = 1 "
                "AND durum = 'onay_bekliyor'"
            ).fetchone()[0] > 0
            if acik_tur_var:
                log.info("onay bekleyen tur var — tur kurulmayacak, "
                         "öneri akışı yine de çalışacak")

        # --- 3) Günlük sınır ---
        azami = ayarlar["genel"].get("son_dakika_gunluk_azami", 2)
        bugun = bugunku_sayi(con)
        if bugun >= azami:
            # ⚠️ İNSAN SEÇİMİ SINIRDAN MUAF. Kullanıcı Telegram'da bir
            # haberi açıkça seçtiyse makinenin onu sessizce reddetmesi
            # yanlış — 21 Ağu 2026'da tam bu oldu: iki haber seçildi,
            # job "başarılı" döndü, hiçbir şey üretilmedi ve kullanıcı
            # "hazırlanıyor" yazısında kaldı.
            if zorla_haber_id:
                log.info("günlük sınır dolu (%s/%s) ama haber elle "
                         "seçilmiş, devam ediliyor", bugun, azami)
            else:
                log.info("günlük son dakika sınırı dolu (%s/%s)", bugun, azami)
                return 0

        # --- 3.5) Hafta içi Piyasa Bülteni Otomatik Telafi ve Öncelik Denetimi ---
        if not zorla_haber_id:
            tr_simdi = datetime.now(timezone.utc) + timedelta(hours=3)
            hafta_ici = tr_simdi.weekday() < 5
            saat = tr_simdi.hour
            dakika = tr_simdi.minute
            bugun_str = tr_simdi.date().isoformat()

            if hafta_ici:
                # 10:00 - 10:20 arası açılış bülteni yayın anı: öneri gönderilmez
                # (Kullanıcı kararı: Akşam piyasa kapanış bülteni kaldırıldı, öneri kısıtı yok)
                if (saat == 10 and dakika < 20):
                    log.info(
                        "Hafta içi Piyasa Açılış Bülteni saat dilimi (%02d:%02d TR) — saatlik öneri bültene öncelik tanımak için atlanıyor.",
                        saat, dakika
                    )
                    return 0

                # Sabah bülteni geciktiyse (10:15 - 11:30 TR) ve bugün açılış bülteni hiç atılmadıysa otomatik telafi et
                if (saat == 10 and dakika >= 15) or (saat == 11 and dakika <= 30):
                    anahtar_acilis = f"piyasa_bulteni_acilis_{bugun_str}"
                    zaten_acilis = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar_acilis,)).fetchone()
                    if not zaten_acilis:
                        log.warning("Sabah Piyasa Açılış Bülteni henüz yayınlanmamış! Otomatik telafi yayını başlatılıyor...")
                        try:
                            from scripts import piyasa_otomatik
                            eski_argv = sys.argv
                            sys.argv = ["piyasa_otomatik.py", "--mod", "acilis"]
                            piyasa_otomatik.main()
                            sys.argv = eski_argv
                        except Exception as e:
                            log.error("Piyasa bülteni telafi yayını hatası: %s", e)

        # --- 4) Taze haber çek, sonra aday ara ---
        if not zorla_haber_id and durum_id:
            telegram_bot.durum_guncelle(durum_id, "Taze Haber Taraması", 1, 4, "RSS kaynakları (AA, TRT, Bloomberg, Reuters) taranıyor…")
        # Yalnızca yüksek ağırlıklı gündem kaynakları — Actions kotası
        # için (bkz. fetch_news.haberleri_cek). Akşam turu hepsini tarıyor.
        rapor = fetch_news.haberleri_cek(
            ayarlar,
            asgari_agirlik=ayarlar["genel"].get("son_dakika_asgari_agirlik", 9),
        )
        log.info("RSS: %s yeni haber", rapor["eklenen"])

        if zorla_haber_id:
            # Kullanıcı Telegram'da bir ÖNERİYİ seçti. Eşik/tazelik
            # denetimleri burada uygulanmıyor — insan zaten bakıp
            # seçti, makinenin ikinci kez elemesi anlamsız olurdu.
            if durum_id:
                telegram_bot.durum_guncelle(durum_id, "Haber Hazırlanıyor", 1, 4, "Metin ve editoryal analiz üretiliyor…")
            aday = con.execute("SELECT * FROM haberler WHERE id = ?",
                               (zorla_haber_id,)).fetchone()
            if aday is None:
                log.error("haber bulunamadı: %s", zorla_haber_id)
                if durum_id:
                    telegram_bot.durum_guncelle(durum_id, "Haber Hazırlanıyor", 1, 4, f"Hata: #{zorla_haber_id} haber bulunamadı.")
                return 1
            if not aday["ig_baslik"]:
                log.info("seçilen haberin metni üretiliyor: %s",
                         aday["baslik_orj"][:60])
                metinleri_uret(ayarlar=ayarlar, haberler=[aday])
                aday = con.execute("SELECT * FROM haberler WHERE id = ?",
                                   (zorla_haber_id,)).fetchone()
            if not aday or not aday["ig_baslik"]:
                log.error("metin üretilemedi, tur kurulamadı")
                if durum_id:
                    telegram_bot.durum_guncelle(durum_id, "Haber Hazırlanıyor", 1, 4, "Yapay zeka metin üretemedi.")
                telegram_bot.hata_bildir(
                    "Seçilen haber hazırlanamadı",
                    "Gemini metni üretemedi (kota ya da güvenlik filtresi "
                    "olabilir). Haber havuzda duruyor, tekrar denenebilir.")
                return 1
        elif acik_tur_var or (ayarlar.get("genel") or {}).get("otomatik_yayin_aktif", True):
            # Saatlik akışta öneri listesi her zaman sunulur (7/24 oto-yayın da burada değerlendirilir).
            onerileri_gonder(con, ayarlar, kuru=kuru, elle_tetiklendi=elle, durum_id=durum_id)
            return 0
        else:
            # Metni ZATEN hazır bir aday var mı? (daha önce seçilmiş
            # ama tur kurulamamış olabilir)
            aday = aday_bul(con, ayarlar)

        if not zorla_haber_id and not aday:
            # ⚠️ BURADA ARTIK TAM METİN ÜRETİLMİYOR.
            # Eskiden taze haberlere tam metin üretilir (~4400 token),
            # sonra puanına bakılıp eşiği geçmiyorsa ATILIRDI — üretilen
            # metnin çoğu çöpe gidiyordu ve kontrol job'ı 2.81 dk
            # sürüyordu (Actions kotasının en büyük kalemi).
            #
            # Şimdi başlıklar toplu ve ucuz biçimde puanlanıp kullanıcıya
            # öneriliyor; tam metin yalnızca seçilen haber için üretiliyor.
            sonuc = onerileri_gonder(con, ayarlar, kuru=kuru, elle_tetiklendi=elle, durum_id=durum_id)
            if sonuc == METIN_URETILDI:
                # Yüksek puanlı bir habere metin üretildi; artık
                # otomatik yayın akışına girebilir.
                aday = aday_bul(con, ayarlar)
            if not aday:
                log.info("metni hazır aday yok — öneri aşamasında kalındı")
                return 0

        log.info("aday: [%s] %s", aday["onem_puani"], aday["ig_baslik"])

        katman_raporu: list[str] = []

        # --- 5) İki slaytı üret ---
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Haber Hazırlanıyor", 2, 4, "1080x1920 infografik slaytlar çiziliyor…")
        sonuclar = slaytlar.son_dakika_uret(aday, ayarlar, con)
        taze = con.execute("SELECT * FROM haberler WHERE id = ?",
                           (aday["id"],)).fetchone()
        taze = dict(taze) if taze else {}

        # %100 SAF NATIVE 9:16 (1080x1920) slaytların tümünü yükle (Kapak + Detay 1 + Detay 2)
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Haber Hazırlanıyor", 3, 4, "Slaytlar CDN ve Cloudflare R2'ye yükleniyor…")
        yuklemeler = upload_image.hepsini_yukle(
            [s["yol"] for s in sonuclar], ayarlar
        )
        urller = [y["url"] for y in yuklemeler]
        story_url = urller[0] if urller else None
        story_detay_urller = urller[1:] if len(urller) > 1 else []

        metin = caption.son_dakika_caption(taze, sonuclar, ayarlar)
        uyari, isaretli = dogrula.turu_dogrula([taze])

        if kuru:
            print("\n" + "=" * 70)
            print("KURU ÇALIŞMA — Telegram'a gönderilmedi")
            print("=" * 70)
            print(metin)
            print("=" * 70)
            for s in sonuclar:
                print(f"  [{s['katman']:<8}] {s['yol']}")
            return 0

        # --- 6a) GECE: dört katmanlı denetimden geçerse otomatik yayınla ---
        yayinlandi, katman_raporu = gece_otomatik_yayinla(
            con, ayarlar, aday, taze, urller, story_url, metin)
        if yayinlandi:
            return 0


        yerel_yollar = [s["yol"] for s in sonuclar] if sonuclar else None
        sonuc_onay = onaya_sun(con, ayarlar, aday, taze, urller,
                              story_url, metin, uyari, katman_raporu,
                              story_detay_urller=story_detay_urller,
                              yerel_yollar=yerel_yollar)
        if durum_id:
            telegram_bot.durum_guncelle(durum_id, "Haber Hazırlandı", 4, 4, "Onay kartı ve önizleme slaytları sunuldu.")
        return sonuc_onay

    except Exception as e:
        log.exception("son dakika turu hazırlanamadı")
        # Ham metni her durumda sakla — "🔍 Ham hata metni" düğmesi
        # bunu okuyor.
        hata_bildir.son_ham_hata_kaydet(traceback.format_exc())
        # ⚠️ KULLANICI SEÇİMİNDE BURADAN BİLDİRİM GÖNDERİLMİYOR.
        # `onay_isle.oneriyi_hazirla` zaten hangi haberlerin
        # hazırlanamadığını ve DOĞRU tekrar düğmesini ("bu haberleri
        # yeniden dene") gönderiyor. Buradan da bildirirsek kullanıcı
        # iki mesaj alıyor ve buradaki düğme yanlış oluyor: "Turu
        # yeniden hazırla" AKŞAM turunu tetikliyor, seçilen haberi
        # değil.
        if not kuru and not zorla_haber_id:
            hata_bildir.bildir("Son dakika turu hazırlanamadı", e, nerede="son_dakika.py")
        return 1

    finally:
        # ⚠️ BAĞLANTIYI KAPAT — "database is locked" hatasının ASIL
        # sebebi buydu (20 Ağu 2026).
        #
        # `main()` bir bağlantı açıyor ama hiç kapatmıyordu. Tek
        # çalıştırmada zararsızdı (süreç bitince kapanıyor), ama çoklu
        # seçimde `onay_isle` bu fonksiyonu ARKA ARKAYA çağırıyor:
        # birinci çağrının bağlantısı hâlâ açıkken ikincisi yeni bir
        # bağlantı açıp yazmaya çalışıyor ve kilide takılıyordu.
        # Kullanıcı "2 tanesini seçtim birini oluşturdu" derken tam
        # olarak bunu görüyordu.
        #
        # WAL modu tek başına yetmiyor: WAL okuyucu-yazar
        # eşzamanlılığını çözüyor, İKİ YAZARI değil.
        try:
            con.commit()
        except Exception:                             # noqa: BLE001
            pass
        con.close()


if __name__ == "__main__":
    if "--spor" in sys.argv:
        from src import spor_yonetimi
        con = db.baglan()
        ayarlar = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))
        res = spor_yonetimi.otomatik_spor_taramasi(con, ayarlar, telegrama_gonder=("--kuru" not in sys.argv))
        print("Spor taraması sonucu:", res)
        con.close()
        sys.exit(0)
    populer_mi = "--populer" in sys.argv
    raise SystemExit(main(populer=populer_mi))
