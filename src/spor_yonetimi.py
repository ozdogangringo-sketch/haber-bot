"""
spor_yonetimi.py — 4 Büyükler Futbol Otomasyon & Yayın Motoru.

Kullanıcı Kuralları (21 Ekim 2026):
  1. 4 Büyüklerin (Galatasaray, Fenerbahçe, Beşiktaş, Trabzonspor) her maçından önce
     kadro Carousel gönderisi (Split Arena Kapak + Monokrom Lüks Kadro).
     - Kesinlikle Carousel (Reels/Video YOK).
  2. Her maçından sonra maç skoru & analiz haberi:
     - En az 15 dakika bekleme penceresi (basın toplantısı, kesin istatistik ve fotoğrafların netleşmesi için).
     - Seslendirmeli (ElevenLabs Alex bariton spiker + fon müziği) Reels video formatında.
     - Aynı zamanda Instagram Akışına 4:5 Carousel.
  3. Mükerrer yayın koruması: Her maçın kadrosu ve maç sonu bülteni SQLite 'ayarlar'
     üzerinden izlenir ve yalnızca bir kez üretilir.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests
from dotenv import load_dotenv

from . import (
    caption,
    db,
    fetch_kadro,
    fetch_kulup_logo,
    filtre,
    generate_text,
    make_image,
    okunus,
    sablonlar,
    telegram_bot,
    upload_image,
)

load_dotenv()
log = logging.getLogger(__name__)

KOK = Path(__file__).resolve().parent.parent

# Otomatik spor yayın kanal listeleri (haber otomasyonundan tamamen izole)
SPOR_KADRO_KANALLARI = "ig,story,threads,facebook,twitter,tiktok"
SPOR_MAC_SONU_KANALLARI = "reels,story,threads,facebook,twitter,youtube,tiktok,ses_muzikli"


def _spor_otomatik_yayin_acik_mi(ayarlar: dict | None) -> bool:
    """Maç önü kadro ve maç sonu bültenlerinin otomatik yayınlanıp yayınlanmayacağını döner."""
    return bool(((ayarlar or {}).get("genel") or {}).get("spor_otomatik_yayin", True))


def _ayar_yaz(con: sqlite3.Connection, anahtar: str, deger: str) -> None:
    """`ayarlar` tablosuna anahtar-değer çiftini atomik yazar (commit çağıranındır)."""
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
        (anahtar, deger),
    )


def _alarm_sil(con: sqlite3.Connection, anahtar: str) -> None:
    """Tamamlanmış veya geçersiz kalmış spor alarmını `ayarlar` tablosundan siler."""
    con.execute("DELETE FROM ayarlar WHERE anahtar = ?", (anahtar,))


def _onay_isle_yukle():
    """Döngüsel import oluşturmadan `scripts.onay_isle` modülünü yükler."""
    if str(KOK) not in sys.path:
        sys.path.insert(0, str(KOK))
    from scripts import onay_isle
    return onay_isle


def _spor_haberi_kaydet(
    con: sqlite3.Connection,
    *,
    baslik: str,
    link: str,
    spot: str,
    caption_metni: str,
    detay_metni: str,
    detay_sablonu: str,
    sablon_verisi: dict,
    yol_kapak: Path,
    urller: list[str],
    onem_puani: int = 8,
) -> int:
    """Spor bültenini haber otomasyonundan tamamen izole (`son_dakika=0`, `tur='spor_otomatik'`) kaydeder."""
    cursor = con.execute(
        """INSERT OR REPLACE INTO haberler (
            kaynak, kategori, agirlik, baslik_orj, link, ozet_orj,
            ig_baslik, slayt_ozet, ig_caption, detay_metni, onem_puani,
            detay_sablonu, sablon_verisi, gorsel_yolu, gorsel_url,
            story_url, detay_url, son_dakika, tur, durum,
            yayin_tarihi, cekilme_zamani, gonderim_zamani
        ) VALUES (
            'Daily Brief Spor', 'spor', 10, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, 0, 'spor_otomatik', 'onay_bekliyor',
            datetime('now'), datetime('now'), datetime('now')
        )""",
        (
            baslik,
            link,
            spot,
            baslik,
            spot,
            caption_metni,
            detay_metni,
            onem_puani,
            detay_sablonu,
            json.dumps(sablon_verisi, ensure_ascii=False),
            str(yol_kapak),
            urller[0],
            urller[0],
            json.dumps(urller[1:]),
        ),
    )
    haber_id = cursor.lastrowid
    _ayar_yaz(con, f"tur_gorselleri_{haber_id}", json.dumps(urller))
    con.commit()
    return haber_id


def _spor_sonucu_sun_veya_yayinla(
    con: sqlite3.Connection,
    ayarlar: dict,
    *,
    haber_id: int,
    urller: list[str],
    slayt_basliklar: list[str],
    onay_mesaji: str,
    oto_mesaji: str,
    kanallar: str,
    basan_etiket: str,
    tur_etiket: str,
    telegrama_gonder: bool,
    otomatik_yayin: bool,
) -> bool:
    """Slaytları Telegram'a iletir; otomatik modda kanallara yayınlar, yoksa onay menüsü açar."""
    if not telegrama_gonder:
        return True

    telegram_bot.slaytlari_gonder(urller, basliklar=slayt_basliklar)

    if not otomatik_yayin:
        menu = telegram_bot.ana_menu(adet=len(urller))
        onay_mesaj_id = telegram_bot.mesaj_gonder(onay_mesaji, butonlar=menu["inline_keyboard"], html=True)
        con.execute(
            "UPDATE haberler SET telegram_message_id = ? WHERE id = ?",
            (onay_mesaj_id, haber_id),
        )
        con.commit()
        return True

    onay_mesaj_id = telegram_bot.mesaj_gonder(oto_mesaji, html=True)
    sutunlar = {col[1] for col in con.execute("PRAGMA table_info(haberler)").fetchall()}
    if "yayin_kanallari" in sutunlar:
        con.execute(
            "UPDATE haberler SET telegram_message_id = ?, yayin_kanallari = ? WHERE id = ?",
            (onay_mesaj_id, kanallar, haber_id),
        )
    else:
        con.execute(
            "UPDATE haberler SET telegram_message_id = ? WHERE id = ?",
            (onay_mesaj_id, haber_id),
        )
    con.commit()

    guncel_satir = dict(con.execute("SELECT * FROM haberler WHERE id = ?", (haber_id,)).fetchone())
    try:
        onay_isle = _onay_isle_yukle()
        onay_isle.yayinla(
            con,
            ayarlar,
            [guncel_satir],
            onay_mesaj_id,
            basan_etiket,
            kanallar=kanallar,
        )
        return True
    except Exception as e:
        log.exception("Otomatik %s yayını başarısız (haber_id=%s): %s", tur_etiket, haber_id, e)
        con.execute("UPDATE haberler SET durum = 'iptal' WHERE id = ?", (haber_id,))
        con.commit()
        try:
            telegram_bot.mesaj_gonder(
                f"⚠️ <b>Otomatik {html.escape(tur_etiket)} yayını başarısız oldu</b>\n\n"
                f"<code>{html.escape(str(e)[:300])}</code>",
                html=True,
            )
        except Exception:
            pass
        return False

# 4 Büyükler standart slug ve arama anahtarları
DORT_BUYUKLER = {
    "galatasaray",
    "fenerbahce",
    "fenerbahçe",
    "besiktas",
    "beşiktaş",
    "trabzonspor",
}


def dort_buyuk_mu(takim_adi: str) -> bool:
    """Verilen takımın 4 Büyükler A Takımı olup olmadığını doğrular."""
    if not takim_adi:
        return False
    t_lower = takim_adi.lower()
    # Altyapı, gençlik, rezerv ve kadın takımlarını hariç tut (Yalnızca A Takımı resmi maçları)
    if any(k in t_lower for k in ("u19", "u21", "u18", "u17", "u23", "women", "kadin", "kadın", "youth", "b takimi")):
        return False
    slug = fetch_kulup_logo.takim_slug_yap(takim_adi)
    return any(b in slug or slug in b for b in ("galatasaray", "fenerbahce", "besiktas", "trabzonspor"))


def dort_buyukler_maci_mi(ev_ad: str, dep_ad: str) -> bool:
    """Karşılaşmada ev sahibi veya deplasman takımından en az birinin 4 Büyükler olduğunu denetler."""
    return dort_buyuk_mu(ev_ad) or dort_buyuk_mu(dep_ad)


def gunun_dort_buyuk_maclari(tarih: str | None = None) -> list[dict]:
    """
    Günün (veya belirtilen tarihin) fikstürünü çeker ve yalnızca 4 Büyüklerin
    maçlarını (Süper Lig, Türkiye Kupası, Şampiyonlar Ligi, Avrupa Ligi, Konferans Ligi) döner.
    """
    tum_maclar = fetch_kadro.gunun_maclarini_getir(tarih)
    secilenler = []
    for f in tum_maclar:
        league_name = (f.get("league", {}).get("name") or "").lower()
        if any(k in league_name for k in ("youth", "u19", "u21", "women", "kadin", "kadın")):
            continue
        h_name = f.get("teams", {}).get("home", {}).get("name", "")
        a_name = f.get("teams", {}).get("away", {}).get("name", "")
        if dort_buyukler_maci_mi(h_name, a_name):
            secilenler.append(f)
    return secilenler


def _parse_utc_dt(iso_str: str | None) -> datetime | None:
    """ISO zaman damgasını UTC timezone'lu datetime olarak çözer."""
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def gunun_maclari_icin_alarmlari_kur(
    con: sqlite3.Connection,
    tarih: str | None = None,
    maclar: list[dict] | None = None,
) -> list[dict]:
    """
    Günün 4 Büyükler maçlarını tarar ve yalnızca geleceğe dönük:
      1. Maçtan 40 dk öncesi için KADRO ÇALAR SAATİ'ni (plan:spor_kadro:{f_id})
      2. Maç başlangıcından 105 dk (veya FT + 15 dk) sonrası için MAÇ SONU ÇALAR SAATİ'ni (plan:spor_macsonu:{f_id})
    hesaplayıp SQLite ayarlar tablosuna kaydeder.

    Geçmişte kalan bir alarm KV'ye geri basılmaz; pencere hâlâ açıksa sonraki
    kontrol +15 dk ileri kaydırılır, pencere kapandıysa alarm silinir.
    """
    if maclar is None:
        maclar = gunun_dort_buyuk_maclari(tarih)
    alarmlar = []
    simdi = datetime.now(timezone.utc)

    for f in maclar:
        f_id = f.get("fixture", {}).get("id")
        if not f_id:
            continue
        h_name = f.get("teams", {}).get("home", {}).get("name", "")
        a_name = f.get("teams", {}).get("away", {}).get("name", "")
        status = f.get("fixture", {}).get("status", {}).get("short", "NS")
        elapsed = f.get("fixture", {}).get("status", {}).get("elapsed") or 0
        mac_dt = _parse_utc_dt(f.get("fixture", {}).get("date", ""))
        if mac_dt is None:
            continue

        # 1. KADRO ALARMI: Maçtan tam 40 dakika öncesi (kullanıcı kararı)
        kadro_zamani = mac_dt - timedelta(minutes=40)
        anahtar_kadro = f"spor_alarm_kadro_{f_id}"
        zaten_yayinlandi = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_kadro_{f_id}",)).fetchone()
        kadro_penceresi_kapandi = (
            status in ("FT", "AET", "PEN", "PST", "CANC", "ABD", "AWD", "WO", "HT", "2H", "ET", "BT", "P")
            or (status == "1H" and elapsed > 15)
            or simdi >= (mac_dt + timedelta(minutes=15))
        )

        if zaten_yayinlandi or kadro_penceresi_kapandi:
            _alarm_sil(con, anahtar_kadro)
        elif status in ("NS", "TBD") or (status == "1H" and elapsed <= 15):
            # Geçmiş alarm KV'ye basılmasın: maç başlangıcına kadar +15 dk aralıkla yeniden dene
            if kadro_zamani <= simdi:
                kadro_zamani = simdi + timedelta(minutes=15)
            if kadro_zamani <= (mac_dt + timedelta(minutes=15)):
                _ayar_yaz(con, anahtar_kadro, kadro_zamani.isoformat())
                ttl = max(3600, int((mac_dt - simdi).total_seconds()) + 7200)
                alarmlar.append({
                    "anahtar": f"plan:spor_kadro:{f_id}",
                    "calisacak_zaman": kadro_zamani.isoformat(),
                    "ttl": ttl,
                    "tanim": f"{h_name} vs {a_name} Kadro (Maçtan 40 dk önce)",
                })
            else:
                _alarm_sil(con, anahtar_kadro)

        # 2. MAÇ SONU ALARMI: Maç başlangıcından 105 dakika sonrası (veya FT + 15 dk)
        anahtar_macsonu = f"spor_alarm_macsonu_{f_id}"
        zaten_macsonu = con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_mac_sonu_{f_id}",)).fetchone()
        mac_iptal = status in ("PST", "CANC", "ABD", "AWD", "WO")

        if zaten_macsonu or mac_iptal:
            _alarm_sil(con, anahtar_macsonu)
        else:
            macsonu_zamani = mac_dt + timedelta(minutes=105)
            bitis_satir = con.execute(
                "SELECT deger FROM ayarlar WHERE anahtar = ?",
                (f"spor_mac_bitti_zamani_{f_id}",),
            ).fetchone()
            bitis_dt = _parse_utc_dt(bitis_satir["deger"]) if (bitis_satir and bitis_satir["deger"]) else None
            if bitis_dt is not None:
                macsonu_zamani = bitis_dt + timedelta(minutes=15)
            elif macsonu_zamani <= simdi:
                if simdi < (mac_dt + timedelta(minutes=210)) and status not in ("FT", "AET", "PEN"):
                    macsonu_zamani = simdi + timedelta(minutes=15)
                else:
                    macsonu_zamani = None

            if macsonu_zamani is not None and macsonu_zamani > simdi:
                _ayar_yaz(con, anahtar_macsonu, macsonu_zamani.isoformat())
                ttl_ms = max(3600, int((macsonu_zamani - simdi).total_seconds()) + 7200)
                alarmlar.append({
                    "anahtar": f"plan:spor_macsonu:{f_id}",
                    "calisacak_zaman": macsonu_zamani.isoformat(),
                    "ttl": ttl_ms,
                    "tanim": f"{h_name} vs {a_name} Maç Sonu (Bitiş + 15 dk)",
                })
            else:
                _alarm_sil(con, anahtar_macsonu)

    con.commit()
    return alarmlar


def bekleme_suresi_doldu_mu(fixture_id: int, con: sqlite3.Connection, asgari_dakika: int = 15) -> tuple[bool, float]:
    """
    Maç bitimi üzerinden en az `asgari_dakika` (varsayılan 15 dk) geçip geçmediğini denetler.
    İlk kez FT görüldüğünde zaman damgası SQLite ayarlar tablosuna kaydedilir.

    Döner: `(sure_doldu_mu, gecen_dakika)`
    """
    anahtar = f"spor_mac_bitti_zamani_{fixture_id}"
    satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar,)).fetchone()
    simdi = datetime.now(timezone.utc)

    if not satir or not satir["deger"]:
        con.execute(
            "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
            "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
            (anahtar, simdi.isoformat()),
        )
        con.commit()
        log.info("Fikstür #%s maç sonu (FT) ilk kez tespit edildi. 15 dk bekleme penceresi başlatıldı.", fixture_id)
        return False, 0.0

    try:
        bitis_dt = datetime.fromisoformat(satir["deger"])
        if bitis_dt.tzinfo is None:
            bitis_dt = bitis_dt.replace(tzinfo=timezone.utc)
        fark_dakika = (simdi - bitis_dt).total_seconds() / 60.0
        return (fark_dakika >= asgari_dakika), fark_dakika
    except Exception as e:
        log.warning("Fikstür #%s bitiş zamanı okunamadı (%s), sıfırlanıyor", fixture_id, e)
        con.execute("DELETE FROM ayarlar WHERE anahtar = ?", (anahtar,))
        con.commit()
        return False, 0.0


# =============================================================================
# 1. MAÇ ÖNÜ KADRO CAROUSEL AKIŞI
# =============================================================================

def kadro_haberi_hazirla_ve_sun(
    fixture_id: int,
    con: sqlite3.Connection,
    ayarlar: dict,
    telegrama_gonder: bool = True,
    otomatik_yayin: bool = False,
) -> dict | None:
    """
    4 Büyüklerin maçından önce resmi ilk 11'ler açıklandığında 2 slaytlık
    Carousel gönderisini hazırlar; `otomatik_yayin=True` ise doğrudan kanallara yayınlar,
    aksi hâlde Telegram onay grubuna sunar.
    """
    anahtar_yayin = f"spor_kadro_{fixture_id}"
    zaten = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar_yayin,)).fetchone()
    if zaten:
        log.info("Fikstür #%s kadro gönderisi zaten hazırlanmış/yayınlanmış, atlanıyor.", fixture_id)
        return None

    # Kadro verisini çek ve doğrula
    fetch_kadro.son_hatayi_temizle()
    kadro_verisi = fetch_kadro.mac_kadrosunu_cek(fixture_id)
    if not kadro_verisi or not kadro_verisi.get("kadro_hazir"):
        api_hata = fetch_kadro.son_hata()
        if api_hata:
            api_hatasi_uyar_gerekirse(con, api_hata, telegrama_gonder=telegrama_gonder)
        log.info("Fikstür #%s için henüz resmi kadrolar yayınlanmamış.", fixture_id)
        return None

    ev_ad = kadro_verisi["ev_sahibi"]
    dep_ad = kadro_verisi["deplasman"]
    turnuva = kadro_verisi["turnuva"]
    saat = kadro_verisi.get("skor_veya_saat", "20:00")

    baslik = f"{ev_ad} - {dep_ad} Maçının İlk 11'leri Belli Oldu"
    spot = (
        f"{turnuva} heyecanında dev karşılaşmanın resmi kadroları açıklandı. "
        f"Saat {saat}'de başlayacak maç öncesinde takımların ilk 11'leri ve yedek kulübeleri sahada."
    )

    cikti_klasor = KOK / "data" / "output"
    cikti_klasor.mkdir(parents=True, exist_ok=True)

    haber = {
        "id": fixture_id,
        "kategori": "spor",
        "kaynak": "Daily Brief Spor",
        "ig_baslik": baslik,
        "slayt_ozet": spot,
        "detay_sablonu": "spor_kadro",
        "sablon_verisi": json.dumps(kadro_verisi, ensure_ascii=False),
        "paylas_reels": False,  # KATI KURAL: Sadece Carousel Gönderi!
        "paylas_video": False,
    }

    # 1. Kapak ve Kadro Slaytlarını Çiz
    img_kapak = sablonlar.ozel_kapak_slayti_uret(haber, ayarlar, sayfa=1, toplam_sayfa=2)
    img_kadro = sablonlar.ozel_detay_slayti_uret(haber, ayarlar, sayfa=2, toplam_sayfa=2)

    yol_kapak = cikti_klasor / f"mac_kadro_{fixture_id}_1_kapak.jpg"
    yol_kadro = cikti_klasor / f"mac_kadro_{fixture_id}_2_kadro.jpg"
    img_kapak.save(yol_kapak, "JPEG", quality=95, optimize=True)
    img_kadro.save(yol_kadro, "JPEG", quality=95, optimize=True)

    # 2. R2 / ImgBB Görsel Yüklemesi
    yukleme_sonuclari = upload_image.hepsini_yukle([yol_kapak, yol_kadro], ayarlar)
    if len(yukleme_sonuclari) < 2:
        raise RuntimeError(f"Fikstür #{fixture_id} kadro görselleri CDN'e yüklenemedi!")

    url_kapak = yukleme_sonuclari[0]["url"]
    url_kadro = yukleme_sonuclari[1]["url"]
    urller = [url_kapak, url_kadro]

    # 3. Instagram & Sosyal Medya Açıklama Metni (SIFIR MARKDOWN KURALI)
    ev_11_str = ", ".join(kadro_verisi.get("ev_kadro", [])[:11])
    dep_11_str = ", ".join(kadro_verisi.get("deplasman_kadro", [])[:11])
    detay_metni = f"{ev_ad} İlk 11: {ev_11_str}\n{dep_ad} İlk 11: {dep_11_str}".strip()
    caption_metni = filtre.markdown_temizle(
        f"{baslik}\n\n"
        f"{spot}\n\n"
        f"{ev_ad} İlk 11: {ev_11_str}\n\n"
        f"{dep_ad} İlk 11: {dep_11_str}\n\n"
        f"Stat: {kadro_verisi.get('mac_bilgisi', '')}\n\n"
        f"#DailyBrief #{fetch_kulup_logo.takim_slug_yap(ev_ad)} #{fetch_kulup_logo.takim_slug_yap(dep_ad)} #SüperLig #Kadro"
    )

    # 4. Veritabanına Kaydet (haber otomasyonundan tamamen izole)
    haber_id = _spor_haberi_kaydet(
        con,
        baslik=baslik,
        link=f"https://dailybrief.co/kadro/{fixture_id}",
        spot=spot,
        caption_metni=caption_metni,
        detay_metni=detay_metni,
        detay_sablonu="spor_kadro",
        sablon_verisi=kadro_verisi,
        yol_kapak=yol_kapak,
        urller=urller,
        onem_puani=8,
    )

    # 5. Telegram'a Sun veya Otomatik Yayınla
    mac_bilgisi = html.escape(kadro_verisi.get("mac_bilgisi", "") or "")
    onay_bilgi = (
        f"📋 <b>RESMİ MAÇ KADROSU ONAYI</b>\n\n"
        f"⚽ <b>{html.escape(baslik)}</b>\n\n"
        f"⏱️ Başlama Saati: {html.escape(str(saat))}\n"
        f"🏟️ {mac_bilgisi}\n\n"
        f"📌 <i>Bu gönderi Carousel olarak (IG, Threads, FB, X) paylaşılacaktır.</i>"
    )
    oto_bilgi = (
        f"⚡ <b>OTOMATİK MAÇ KADROSU YAYINLANIYOR</b>\n\n"
        f"⚽ <b>{html.escape(baslik)}</b>\n"
        f"⏱️ Başlama Saati: {html.escape(str(saat))}\n"
        f"🏟️ {mac_bilgisi}\n\n"
        f"📤 Kanallar: IG Carousel, Story, Facebook, Threads, X, TikTok Carousel"
    )
    basarili = _spor_sonucu_sun_veya_yayinla(
        con,
        ayarlar,
        haber_id=haber_id,
        urller=urller,
        slayt_basliklar=[baslik, "İlk 11 Kadrosu"],
        onay_mesaji=onay_bilgi,
        oto_mesaji=oto_bilgi,
        kanallar=SPOR_KADRO_KANALLARI,
        basan_etiket="otomatik (spor kadro)",
        tur_etiket="maç kadrosu",
        telegrama_gonder=telegrama_gonder,
        otomatik_yayin=otomatik_yayin,
    )
    if not basarili:
        return None

    # İşlendi olarak işaretle ve bekleyen KV alarmını temizle
    _ayar_yaz(con, anahtar_yayin, datetime.now(timezone.utc).isoformat())
    _alarm_sil(con, f"spor_alarm_kadro_{fixture_id}")
    con.commit()
    log.info("Fikstür #%s kadro carousel postu başarıyla tamamlandı (haber_id=%s, oto=%s).", fixture_id, haber_id, otomatik_yayin)
    return haber


# =============================================================================
# 2. MAÇ SONU SESLENDİRMELİ REELS & CAROUSEL AKIŞI
# =============================================================================

def mac_sonu_haberi_hazirla_ve_sun(
    fixture_id: int,
    con: sqlite3.Connection,
    ayarlar: dict,
    telegrama_gonder: bool = True,
    otomatik_yayin: bool = False,
) -> dict | None:
    """
    Maç bittikten en az 15 dakika sonra çalışan maç sonu bülten motoru:
      - API-Football'dan skor, goller, kartlar ve istatistikleri çeker.
      - Gemini ile editoryal maç hikayesi, analiz ve puan tablosu metnini yazar.
      - 3 Slaytlık infografik seti üretir; `otomatik_yayin=True` ise ElevenLabs
        seslendirmeli Reels + Shorts + FB Reels + Carousel kanallarına otomatik dağıtır.
    """
    anahtar_yayin = f"spor_mac_sonu_{fixture_id}"
    zaten = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar_yayin,)).fetchone()
    if zaten:
        log.info("Fikstür #%s maç sonu bülteni zaten yayınlanmış, atlanıyor.", fixture_id)
        return None

    # 15 Dakika bekleme şartı kontrolü
    doldu, gecen = bekleme_suresi_doldu_mu(fixture_id, con, asgari_dakika=15)
    if not doldu:
        log.info("Fikstür #%s maç sonu için 15 dakika bekleme penceresinde (geçen: %.1f dk).", fixture_id, gecen)
        return None

    # Fikstür maç sonu detaylarını çek
    fetch_kadro.son_hatayi_temizle()
    fix_res = fetch_kadro.api_football_istek("fixtures", {"id": fixture_id})
    f_list = fix_res.get("response", [])
    if not f_list:
        api_hata = fetch_kadro.son_hata()
        if api_hata:
            api_hatasi_uyar_gerekirse(con, api_hata, telegrama_gonder=telegrama_gonder)
        log.warning("Fikstür #%s bulunamadı", fixture_id)
        return None

    fix_data = f_list[0]
    fixture_info = fix_data.get("fixture", {})
    status_short = fixture_info.get("status", {}).get("short", "")
    if status_short not in ("FT", "AET", "PEN"):
        log.info("Fikstür #%s henüz tamamlanmamış (durum: %s).", fixture_id, status_short)
        return None

    teams = fix_data.get("teams", {})
    goals = fix_data.get("goals", {})
    league = fix_data.get("league", {})
    events = fix_data.get("events", [])

    ev_ad = teams.get("home", {}).get("name", "")
    dep_ad = teams.get("away", {}).get("name", "")
    g_ev = goals.get("home", 0)
    g_dep = goals.get("away", 0)
    turnuva = (league.get("name") or "FUTBOL KARŞILAŞMASI").upper()
    skor_str = f"{g_ev} - {g_dep}"

    # Gol atanları ve kritik olayları özetle
    goller = []
    for ev in events:
        if ev.get("type") == "Goal":
            dakika = ev.get("time", {}).get("elapsed", "")
            oyuncu = ev.get("player", {}).get("name", "")
            takim = ev.get("team", {}).get("name", "")
            detail = ev.get("detail") or ""
            ek = " (P)" if "Penalty" in detail else (" (KK)" if "Own Goal" in detail else "")
            goller.append(f"{dakika}' {oyuncu}{ek} ({takim})")

    gol_ozeti = ", ".join(goller) if goller else "Gol sesi çıkmadı"

    # İstatistik sorgusu
    stats_res = fetch_kadro.api_football_istek("fixtures/statistics", {"fixture": fixture_id})
    stats_list = stats_res.get("response", [])
    stats_text = ""
    for st in stats_list:
        tname = st.get("team", {}).get("name", "")
        s_dict = {s.get("type"): s.get("value") for s in st.get("statistics", [])}
        stats_text += f"{tname}: Şut: {s_dict.get('Total Shots', 0)} (İsabet: {s_dict.get('Shots on Goal', 0)}), Topla Oynama: {s_dict.get('Ball Possession', '50%')}\n"

    # Gemini ile editoryal maç sonu analizi yaz
    prompt = f"""Aşağıdaki resmi futbol karşılaşması verilerini kullanarak Daily Brief için yüksek kaliteli, tarafsız ve profesyonel bir MAÇ SONU HABERİ hazırla.

Karşılaşma: {ev_ad} {skor_str} {dep_ad}
Turnuva: {turnuva}
Goller: {gol_ozeti}
İstatistikler:
{stats_text}

Format Kuralları:
- SIFIR MARKDOWN KURALI: Metinlerde ASLA ** (yıldız) veya kalıp etiketler kullanma!
- Doğal Tümce Düzeni (Sentence Case).
- ig_baslik: Çarpıcı, prestijli Türkçe başlık (max 80 karakter).
- slayt_ozet: 1-2 cümlelik vurucu özet (maçın galibi, golleri ve genel atmosfer).
- detay_metni: 2 ferah paragraflık editoryal analiz. 1. paragrafta goller ve maçın hikayesi, 2. paragrafta puan durumu ve takımlara etkisi.
- ig_caption: 2-3 paragraflık akıcı Instagram ve sosyal medya metni.
- onem_puani: 1 ile 10 arasında bir tam sayı (örn: 9).
- vurgu_sayi: "{skor_str}"
- vurgu_etiket: "Maç Sonucu"
- neden_onemli: Puan tablosu ve derbi/lig dengesi açısından önemi.
- sana_etkisi: Şampiyonluk yarışı ve taraftara yansıması.

Şu JSON formatında döndür:
{{
  "ig_baslik": "...",
  "slayt_ozet": "...",
  "detay_metni": "...",
  "ig_caption": "...",
  "onem_puani": 9,
  "vurgu_sayi": "{skor_str}",
  "vurgu_etiket": "Maç Sonucu",
  "neden_onemli": "...",
  "sana_etkisi": "..."
}}
Sadece saf JSON döndür."""

    try:
        metinler = generate_text.gemini_cagir(prompt, ayarlar)
        if isinstance(metinler, list) and metinler and isinstance(metinler[0], dict):
            metinler = metinler[0]
        if not isinstance(metinler, dict):
            raise ValueError("Gemini yanıtı sözlük formatında değil")
    except Exception as e:
        log.error("Gemini maç sonu metin üretiminde hata: %s", e)
        # Güvenli fallback metni
        metinler = {
            "ig_baslik": f"{ev_ad} {skor_str} {dep_ad} Maç Sonucu",
            "slayt_ozet": f"{turnuva} mücadelesinde {ev_ad} ile {dep_ad} arasındaki karşılaşma {skor_str} sona erdi. Goller: {gol_ozeti}.",
            "detay_metni": f"{ev_ad} ve {dep_ad} sahadan {skor_str} skorla ayrıldı. Karşılaşmada atılan goller: {gol_ozeti}.",
            "ig_caption": f"{turnuva} mücadelesinde {ev_ad} ile {dep_ad} karşı karşıya geldi. Maç {skor_str} bitti.",
            "onem_puani": 8,
            "vurgu_sayi": skor_str,
            "vurgu_etiket": "Maç Sonucu",
            "neden_onemli": "Zirve yarışında kritik puanlar dağıtıldı.",
            "sana_etkisi": "Süper Lig puan durumunda sıralama güncellendi.",
        }

    baslik = filtre.markdown_temizle(metinler.get("ig_baslik") or f"{ev_ad} {skor_str} {dep_ad}")
    spot = filtre.markdown_temizle(metinler.get("slayt_ozet") or "")
    detay_metni_temiz = filtre.markdown_temizle(metinler.get("detay_metni") or "")
    neden_onemli_temiz = filtre.markdown_temizle(metinler.get("neden_onemli") or "") or None
    sana_etkisi_temiz = filtre.markdown_temizle(metinler.get("sana_etkisi") or "") or None
    try:
        onem_puani_degeri = int(metinler.get("onem_puani") or 9)
    except (TypeError, ValueError):
        onem_puani_degeri = 9

    cikti_klasor = KOK / "data" / "output"
    cikti_klasor.mkdir(parents=True, exist_ok=True)

    # Maç Sonu 3D Skor Tahtası Kapak Slaytı
    kapak_veri = {
        "ev_sahibi": ev_ad,
        "deplasman": dep_ad,
        "skor_veya_saat": skor_str,
        "turnuva": turnuva,
        "mac_bilgisi": f"Maç Sonucu · Goller: {gol_ozeti[:50]}",
        "mac_sonu": True,
    }
    haber_kapak = {
        "id": fixture_id,
        "kategori": "spor",
        "kaynak": "Daily Brief Spor",
        "ig_baslik": baslik,
        "slayt_ozet": spot,
        "sablon_verisi": json.dumps(kapak_veri, ensure_ascii=False),
    }

    img_kapak = sablonlar.spor_kapak.spor_kapak_slayti_ciz(haber_kapak, kapak_veri, ayarlar, kaynak="Daily Brief Spor")
    yol_kapak = cikti_klasor / f"mac_sonu_{fixture_id}_1_kapak.jpg"
    img_kapak.save(yol_kapak, "JPEG", quality=95, optimize=True)

    # Detay Slaytları (Pillow Tipografi Motoru: 1080x1920 4:5 Safe Area)
    detay_sayfalar = make_image.detay_sayfalara_bol(
        detay_metni_temiz,
        ayarlar,
        vurgu=(skor_str, "Maç Sonucu"),
        neden_onemli=neden_onemli_temiz,
        sana_etkisi=sana_etkisi_temiz,
    )

    detay_yollari = [yol_kapak]
    toplam_sayfa = 1 + max(1, len(detay_sayfalar))

    for i, satirlar in enumerate(detay_sayfalar[:2], start=2):
        story_d = make_image.story_detay(
            baslik,
            detay_metni_temiz,
            "Daily Brief Spor",
            ayarlar,
            kategori="spor",
            satirlar=satirlar,
            sayfa=i,
            toplam_sayfa=toplam_sayfa,
        )
        yol_d = cikti_klasor / f"mac_sonu_{fixture_id}_detay_{i}.jpg"
        story_d.save(yol_d, "JPEG", quality=95, optimize=True)
        detay_yollari.append(yol_d)

    # Görselleri CDN'e yükle
    yuklenenler = upload_image.hepsini_yukle(detay_yollari, ayarlar)
    urller = [y["url"] for y in yuklenenler]
    if not urller:
        raise RuntimeError(f"Fikstür #{fixture_id} maç sonu görselleri CDN'e yüklenemedi!")

    # Veritabanı kaydı (haber otomasyonundan tamamen izole)
    caption_metni = filtre.markdown_temizle(
        f"{baslik}\n\n"
        f"{metinler.get('ig_caption', spot)}\n\n"
        f"⚽ Skor: {ev_ad} {skor_str} {dep_ad}\n"
        f"🥅 Goller: {gol_ozeti}\n\n"
        f"#DailyBrief #MaçSonucu #SüperLig #{fetch_kulup_logo.takim_slug_yap(ev_ad)} #{fetch_kulup_logo.takim_slug_yap(dep_ad)}"
    )

    haber_id = _spor_haberi_kaydet(
        con,
        baslik=baslik,
        link=f"https://dailybrief.co/mac-sonu/{fixture_id}",
        spot=spot,
        caption_metni=caption_metni,
        detay_metni=detay_metni_temiz,
        detay_sablonu="spor_mac_sonu",
        sablon_verisi=kapak_veri,
        yol_kapak=yol_kapak,
        urller=urller,
        onem_puani=onem_puani_degeri,
    )

    # Telegram'a Sun veya Otomatik Yayınla
    slayt_basliklar = [baslik, "Maçın Özeti & Goller", "Puan Durumu"][:len(urller)]
    onay_bilgi = (
        f"⚽ <b>RESMİ MAÇ SONU BÜLTENİ ONAYI</b>\n\n"
        f"🏆 <b>{html.escape(baslik)}</b>\n\n"
        f"⏱️ <b>Skor:</b> {html.escape(ev_ad)} {html.escape(skor_str)} {html.escape(dep_ad)}\n"
        f"🥅 <b>Goller:</b> {html.escape(gol_ozeti)}\n\n"
        f"📌 <i>Yayınla dediğinde video (Reels, Shorts, TikTok) ve 4:5 Carousel Akışı otomatik oluşturulup dağıtılacaktır.</i>"
    )
    oto_bilgi = (
        f"⚡ <b>OTOMATİK MAÇ SONU BÜLTENİ YAYINLANIYOR</b>\n\n"
        f"🏆 <b>{html.escape(baslik)}</b>\n"
        f"⏱️ <b>Skor:</b> {html.escape(ev_ad)} {html.escape(skor_str)} {html.escape(dep_ad)}\n"
        f"🥅 <b>Goller:</b> {html.escape(gol_ozeti)}\n\n"
        f"📤 Kanallar: IG Reels (🎙️ Sesli), Story, Facebook + Reels, Threads, X, Shorts, TikTok Carousel"
    )
    basarili = _spor_sonucu_sun_veya_yayinla(
        con,
        ayarlar,
        haber_id=haber_id,
        urller=urller,
        slayt_basliklar=slayt_basliklar,
        onay_mesaji=onay_bilgi,
        oto_mesaji=oto_bilgi,
        kanallar=SPOR_MAC_SONU_KANALLARI,
        basan_etiket="otomatik (spor maç sonu)",
        tur_etiket="maç sonu bülteni",
        telegrama_gonder=telegrama_gonder,
        otomatik_yayin=otomatik_yayin,
    )
    if not basarili:
        return None

    # İşlendi olarak kaydet ve bekleyen KV alarmını temizle
    _ayar_yaz(con, anahtar_yayin, datetime.now(timezone.utc).isoformat())
    _alarm_sil(con, f"spor_alarm_macsonu_{fixture_id}")
    con.commit()
    log.info("Fikstür #%s maç sonu seslendirmeli bülteni tamamlandı (haber_id=%s, oto=%s).", fixture_id, haber_id, otomatik_yayin)
    return haber_kapak


# =============================================================================
# 3. ANA OTOMATİK TARAMA & ZAMANLAYICI MOTORU
# =============================================================================

API_HATA_UYARI_ANAHTARI = "spor_api_son_hata_uyari"
API_HATA_BEKLEME_SAAT = 12
API_OTOMATIK_BEKLEME_ANAHTARI = "spor_api_oto_bekleme"
API_OTOMATIK_BEKLEME_SAAT = 6
SPOR_FIKSTUR_ONBELLEK_ANAHTARI = "spor_gunluk_fikstur_onbellek"
SPOR_FIKSTUR_ONBELLEK_SAAT = 4


def _mac_yakin_pencere_mi(con: sqlite3.Connection, mac: dict, simdi: datetime) -> bool:
    """Önbellekteki bir maçın canlı kadro veya maç sonu API sorgusu gerektirip gerektirmediğini döner."""
    f_info = mac.get("fixture") or {}
    f_id = f_info.get("id")
    status = (f_info.get("status") or {}).get("short") or "NS"
    mac_dt = _parse_utc_dt(f_info.get("date"))
    if not f_id or mac_dt is None:
        return True

    kadro_var = bool(con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_kadro_{f_id}",)).fetchone())
    mac_sonu_var = bool(con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_mac_sonu_{f_id}",)).fetchone())

    if not kadro_var and status in ("NS", "TBD", "1H"):
        if (mac_dt - timedelta(minutes=45)) <= simdi <= (mac_dt + timedelta(minutes=25)):
            return True

    if not mac_sonu_var and status not in ("PST", "CANC", "ABD", "AWD", "WO"):
        if (mac_dt + timedelta(minutes=90)) <= simdi <= (mac_dt + timedelta(minutes=240)):
            return True
        if status in ("FT", "AET", "PEN"):
            return True

    return False


def _onbellek_fiksturleri_oku(con: sqlite3.Connection, bugun: str, simdi: datetime) -> list[dict] | None:
    """Aynı gün için yakın pencere dışı fikstür önbelleği taze ise döner; aksi hâlde None."""
    # Aktif API hata kaydı veya otomatik bekleme varsa canlı iyileşme kontrolü yapılabilmeli
    if con.execute(
        "SELECT 1 FROM ayarlar WHERE anahtar IN (?, ?)",
        (API_HATA_UYARI_ANAHTARI, API_OTOMATIK_BEKLEME_ANAHTARI),
    ).fetchone():
        return None

    satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (SPOR_FIKSTUR_ONBELLEK_ANAHTARI,)).fetchone()
    if not satir or not satir["deger"]:
        return None
    try:
        kayit = json.loads(satir["deger"])
        if kayit.get("tarih") != bugun:
            return None
        zaman_dt = _parse_utc_dt(kayit.get("zaman"))
        if zaman_dt is None or (simdi - zaman_dt) >= timedelta(hours=SPOR_FIKSTUR_ONBELLEK_SAAT):
            return None
        maclar = kayit.get("maclar")
        if not isinstance(maclar, list):
            return None
        if any(_mac_yakin_pencere_mi(con, m, simdi) for m in maclar):
            return None
        return maclar
    except Exception:
        return None


def _onbellek_fiksturleri_yaz(con: sqlite3.Connection, bugun: str, maclar: list[dict], simdi: datetime) -> None:
    """Başarılı gün içi fikstür sorgusunu gereksiz API-Football kotası harcamamak için SQLite'a yazar."""
    kayit = json.dumps(
        {"tarih": bugun, "zaman": simdi.isoformat(), "maclar": maclar},
        ensure_ascii=False,
    )
    _ayar_yaz(con, SPOR_FIKSTUR_ONBELLEK_ANAHTARI, kayit)
    con.commit()


def vadesi_gecmis_spor_alarmlarini_temizle(con: sqlite3.Connection, simdi: datetime | None = None) -> int:
    """Zamanı geçmiş spor alarmlarını temizler; Worker KV'de 10 dk'lık döngüyü engeller."""
    ref = simdi or datetime.now(timezone.utc)
    satirlar = con.execute("SELECT anahtar, deger FROM ayarlar WHERE anahtar LIKE 'spor_alarm_%'").fetchall()
    silinen = 0
    for s in satirlar:
        dt = _parse_utc_dt(s["deger"])
        if dt is None or dt <= ref:
            con.execute("DELETE FROM ayarlar WHERE anahtar = ?", (s["anahtar"],))
            silinen += 1
    if silinen:
        con.commit()
    return silinen


def _api_bekleme_kaydet(con: sqlite3.Connection, hata: str, simdi: datetime) -> None:
    kucuk = (hata or "").lower()
    if not any(k in kucuk for k in ("suspend", "limit", "quota", "requests")):
        return
    kayit = json.dumps(
        {"hata": hata, "zaman": simdi.isoformat(), "anahtar": fetch_kadro.anahtar_ipucu()},
        ensure_ascii=False,
    )
    _ayar_yaz(con, API_OTOMATIK_BEKLEME_ANAHTARI, kayit)
    con.commit()


def _api_bekleme_temizle(con: sqlite3.Connection) -> None:
    con.execute("DELETE FROM ayarlar WHERE anahtar = ?", (API_OTOMATIK_BEKLEME_ANAHTARI,))
    con.commit()


def api_beklemede_mi(
    con: sqlite3.Connection,
    bekleme_saat: int = API_OTOMATIK_BEKLEME_SAAT,
) -> str | None:
    """
    Aynı API_FOOTBALL_KEY için yakın zamanda suspended/kota hatası alındıysa
    otomatik döngünün askıdaki anahtarı tekrar tekrar vurmasını önler.
    Anahtar değiştirilirse bekleme anında kalkar.
    """
    satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (API_OTOMATIK_BEKLEME_ANAHTARI,)).fetchone()
    if not satir or not satir["deger"]:
        return None
    try:
        kayit = json.loads(satir["deger"])
        kayit_anahtar = kayit.get("anahtar") or ""
        if kayit_anahtar and kayit_anahtar != fetch_kadro.anahtar_ipucu():
            return None
        zaman_dt = _parse_utc_dt(kayit.get("zaman"))
        if zaman_dt is None:
            return None
        if (datetime.now(timezone.utc) - zaman_dt) < timedelta(hours=bekleme_saat):
            return kayit.get("hata") or "API-Football bekleme modunda"
    except Exception:
        return None
    return None


def _api_hata_mesaji_kur(hata: str) -> str:
    """API-Football hatası için anlaşılır ve aksiyon alınabilir Telegram HTML uyarısı kurar."""
    ipucu = fetch_kadro.anahtar_ipucu()
    kucuk = hata.lower()
    if "suspend" in kucuk:
        ek_not = (
            "<b>Ne yapmalı?</b>\n"
            "• <code>dashboard.api-football.com</code> → <b>My Access / My Subscriptions</b> altında aktif anahtarı kontrol et (panel açık görünse bile farklı/eski hesap anahtarı askıya alınmış olabilir).\n"
            "• Gerekirse yeni anahtarı <code>.env</code> ve GitHub Secrets <code>API_FOOTBALL_KEY</code> içine güncelle."
        )
    elif "plan" in kucuk or "limit" in kucuk or "quota" in kucuk or "requests" in kucuk:
        ek_not = (
            "<b>Ne yapmalı?</b>\n"
            "• API-Football günlük/plan limiti aşıldı veya tarih kısıtına takıldı; abonelik kotasını kontrol et."
        )
    else:
        ek_not = (
            "<b>Ne yapmalı?</b>\n"
            "• <code>.env</code> ve GitHub Secrets <code>API_FOOTBALL_KEY</code> değerini ve API-Football erişimini kontrol et."
        )

    return (
        "⚠️ <b>API-FOOTBALL UYARISI (SPOR ŞABLONLARI)</b>\n\n"
        "Maç önü kadro ve maç sonu şablonları şu an fikstür/kadro verisi çekemiyor.\n\n"
        f"🚫 <b>Hata:</b> <code>{html.escape(hata)}</code>\n"
        f"🔑 <b>Kullanılan anahtar:</b> <code>{html.escape(ipucu)}</code>\n\n"
        f"{ek_not}"
    )


def api_hatasi_uyar_gerekirse(
    con: sqlite3.Connection,
    hata: str,
    telegrama_gonder: bool = True,
) -> bool:
    """
    API-Football hatası oluştuğunda Telegram'a spam yapmadan (aynı hata için 12 saatte bir)
    uyarı gönderir; bağlantı normale döndüğünde aktif uyarıyı temizleyip bildirir.
    """
    satir = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (API_HATA_UYARI_ANAHTARI,)).fetchone()
    simdi = datetime.now(timezone.utc)

    if not hata:
        _api_bekleme_temizle(con)
        if satir:
            con.execute("DELETE FROM ayarlar WHERE anahtar = ?", (API_HATA_UYARI_ANAHTARI,))
            con.commit()
            if telegrama_gonder:
                try:
                    telegram_bot.mesaj_gonder(
                        "✅ <b>API-FOOTBALL BAĞLANTISI DÜZELDİ</b>\n\n"
                        "4 Büyükler maç fikstürü, kadro ve maç sonu şablon takibi yeniden aktif.",
                        html=True,
                    )
                except Exception as e:
                    log.warning("API-Football düzelme bildirimi gönderilemedi: %s", e)
        return False

    _api_bekleme_kaydet(con, hata, simdi)
    if not telegrama_gonder:
        return False

    mevcut_anahtar = fetch_kadro.anahtar_ipucu()
    gonderilsin = True
    if satir and satir["deger"]:
        try:
            onceki = json.loads(satir["deger"])
            onceki_hata = onceki.get("hata") or ""
            onceki_anahtar = onceki.get("anahtar") or mevcut_anahtar
            onceki_dt = datetime.fromisoformat(onceki.get("zaman") or "")
            if onceki_dt.tzinfo is None:
                onceki_dt = onceki_dt.replace(tzinfo=timezone.utc)
            if (
                onceki_hata == hata
                and onceki_anahtar == mevcut_anahtar
                and (simdi - onceki_dt) < timedelta(hours=API_HATA_BEKLEME_SAAT)
            ):
                gonderilsin = False
        except Exception:
            gonderilsin = True

    if not gonderilsin:
        return False

    try:
        telegram_bot.mesaj_gonder(_api_hata_mesaji_kur(hata), html=True)
    except Exception as e:
        log.warning("API-Football hata uyarısı Telegram'a gönderilemedi: %s", e)
        return False

    kayit = json.dumps(
        {"hata": hata, "zaman": simdi.isoformat(), "anahtar": mevcut_anahtar},
        ensure_ascii=False,
    )
    con.execute(
        "INSERT INTO ayarlar (anahtar, deger) VALUES (?, ?) "
        "ON CONFLICT(anahtar) DO UPDATE SET deger = excluded.deger",
        (API_HATA_UYARI_ANAHTARI, kayit),
    )
    con.commit()
    return True


def otomatik_spor_taramasi(con: sqlite3.Connection, ayarlar: dict, telegrama_gonder: bool = True) -> dict:
    """
    Her periyodik döngüde (saatlik veya maç alarmında) çalışan ana spor tarama motoru:
      1. Günün 4 Büyükler maçlarını bulur (yakın pencere dışında SQLite önbelleğini kullanır) ve alarmları kurar.
      2. Maçtan 45 dk öncesi ile başlama saati arasındaki (veya ilk 15 dk içindeki) maçların resmi kadrolarını çeker.
      3. Maç bittikten (FT) en az 15 dakika geçtiyse Maç Sonu Sesli Reels bültenini hazırlar.
    """
    simdi = datetime.now(timezone.utc)
    bugun = fetch_kadro.bugun_tr()
    fetch_kadro.son_hatayi_temizle()

    onbellek_maclar = _onbellek_fiksturleri_oku(con, bugun, simdi)
    if onbellek_maclar is not None:
        maclar = onbellek_maclar
        api_hata = ""
        log.debug("Spor fikstür önbelleği kullanıldı (%s, %s maç).", bugun, len(maclar))
    else:
        maclar = gunun_dort_buyuk_maclari()
        api_hata = fetch_kadro.son_hata()

    if api_hata:
        api_hatasi_uyar_gerekirse(con, api_hata, telegrama_gonder=telegrama_gonder)
        if not maclar:
            vadesi_gecmis_spor_alarmlarini_temizle(con, simdi)
            log.warning("API-Football hatası nedeniyle spor taraması atlandı: %s", api_hata)
            return {
                "taranan_mac_sayisi": 0,
                "kadro_hazirlanan": [],
                "mac_sonu_hazirlanan": [],
                "beklemede": [],
                "hata": api_hata,
            }
    else:
        api_hatasi_uyar_gerekirse(con, "", telegrama_gonder=telegrama_gonder)
        if onbellek_maclar is None:
            _onbellek_fiksturleri_yaz(con, bugun, maclar, simdi)

    # 1. Günün maçları için 40 dk öncesi alarmları kur ve güncelle (tek API çağrısı sonucu paylaşılır)
    try:
        gunun_maclari_icin_alarmlari_kur(con, maclar=maclar)
    except Exception as e_alarm:
        log.warning("Spor maç alarmları kurulurken hata: %s", e_alarm)

    rapor = {
        "taranan_mac_sayisi": len(maclar),
        "kadro_hazirlanan": [],
        "mac_sonu_hazirlanan": [],
        "beklemede": [],
    }

    if not maclar:
        log.info("Bugün 4 Büyüklerin planlanmış bir karşılaşması bulunamadı.")
        return rapor

    simdi = datetime.now(timezone.utc)
    oto_yayin = _spor_otomatik_yayin_acik_mi(ayarlar)

    for f in maclar:
        f_id = f.get("fixture", {}).get("id")
        h_name = f.get("teams", {}).get("home", {}).get("name", "")
        a_name = f.get("teams", {}).get("away", {}).get("name", "")
        status = f.get("fixture", {}).get("status", {}).get("short", "NS")
        elapsed = f.get("fixture", {}).get("status", {}).get("elapsed") or 0

        mac_tanim = f"#{f_id} {h_name} vs {a_name} ({status})"

        # A) MAÇ SONU KONTROLÜ (FT / AET / PEN)
        if status in ("FT", "AET", "PEN"):
            anahtar_son = f"spor_mac_sonu_{f_id}"
            zaten_son = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar_son,)).fetchone()
            if not zaten_son:
                doldu, gecen = bekleme_suresi_doldu_mu(f_id, con, asgari_dakika=15)
                if doldu:
                    log.info("Maç bitti ve 15 dk doldu (geçen: %.1f dk): %s", gecen, mac_tanim)
                    try:
                        res = mac_sonu_haberi_hazirla_ve_sun(
                            f_id,
                            con,
                            ayarlar,
                            telegrama_gonder=telegrama_gonder,
                            otomatik_yayin=oto_yayin,
                        )
                        if res:
                            rapor["mac_sonu_hazirlanan"].append(mac_tanim)
                    except Exception as e_ms:
                        log.error("Maç sonu bülteni hazırlama hatası (%s): %s", mac_tanim, e_ms)
                else:
                    kalan_dk = max(1.0, 15.0 - gecen)
                    _ayar_yaz(con, f"spor_alarm_macsonu_{f_id}", (simdi + timedelta(minutes=kalan_dk)).isoformat())
                    con.commit()
                    log.info("Maç sonu 15 dk bekleme penceresinde (geçen: %.1f dk): %s", gecen, mac_tanim)
                    rapor["beklemede"].append(f"{mac_tanim} - {gecen:.1f}/15 dk")
            continue

        # B) MAÇ ÖNÜ KADRO KONTROLÜ (NS / TBD veya ilk yarı başlangıcı 1H <= 15 dk)
        ilk_yari_yeni_basladi = (status == "1H" and elapsed <= 15)
        if status in ("NS", "TBD") or ilk_yari_yeni_basladi:
            anahtar_kadro = f"spor_kadro_{f_id}"
            zaten_kadro = con.execute("SELECT deger FROM ayarlar WHERE anahtar = ?", (anahtar_kadro,)).fetchone()
            if not zaten_kadro:
                # Başlama saatine bak (maça 45 dakika veya daha az kalmışsa sorgula)
                mac_dt_str = f.get("fixture", {}).get("date", "")
                zaman_uygun = False
                if ilk_yari_yeni_basladi:
                    zaman_uygun = True
                elif mac_dt_str:
                    try:
                        dt = datetime.fromisoformat(mac_dt_str.replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        fark_dk = (dt - simdi).total_seconds() / 60.0
                        # Maça 45 dakika veya daha az kalmışsa (hedef 40 dk) kadro sorgula
                        if fark_dk <= 45:
                            zaman_uygun = True
                        else:
                            log.info("Maça %.1f dakika var (40 dk alarmı bekleniyor): %s", fark_dk, mac_tanim)
                    except Exception:
                        zaman_uygun = True

                if zaman_uygun:
                    try:
                        res = kadro_haberi_hazirla_ve_sun(
                            f_id,
                            con,
                            ayarlar,
                            telegrama_gonder=telegrama_gonder,
                            otomatik_yayin=oto_yayin,
                        )
                        if res:
                            rapor["kadro_hazirlanan"].append(mac_tanim)
                    except Exception as e_kd:
                        log.warning("Kadro hazırlama denemesi (%s): %s", mac_tanim, e_kd)

    return rapor


def spor_durumu_raporu(con: sqlite3.Connection, ayarlar: dict) -> str:
    """Telegram /spor komutu için canlı 4 Büyükler maç durum özeti metnini üretir."""
    fetch_kadro.son_hatayi_temizle()
    maclar = gunun_dort_buyuk_maclari()
    api_hata = fetch_kadro.son_hata()
    if not maclar:
        if api_hata:
            return _api_hata_mesaji_kur(api_hata)
        return "⚽ <b>BUGÜN 4 BÜYÜKLERİN MAÇI YOK</b>\n\nBugün Galatasaray, Fenerbahçe, Beşiktaş veya Trabzonspor'un planlanmış resmi bir karşılaşması bulunmuyor."

    satirlar = [f"⚽ <b>GÜNÜN 4 BÜYÜKLER KARŞILAŞMALARI ({len(maclar)} Maç)</b>\n"]
    for idx, f in enumerate(maclar, 1):
        f_id = f.get("fixture", {}).get("id")
        h_name = f.get("teams", {}).get("home", {}).get("name", "")
        a_name = f.get("teams", {}).get("away", {}).get("name", "")
        status = f.get("fixture", {}).get("status", {}).get("short", "NS")
        league = f.get("league", {}).get("name", "Lig")

        # Saat
        dt_str = f.get("fixture", {}).get("date", "")
        saat_tr = "20:00"
        if dt_str:
            try:
                dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
                saat_tr = dt.astimezone(timezone(timedelta(hours=3))).strftime("%H:%M")
            except Exception:
                pass

        kadro_var = bool(con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_kadro_{f_id}",)).fetchone())
        mac_sonu_var = bool(con.execute("SELECT 1 FROM ayarlar WHERE anahtar = ?", (f"spor_mac_sonu_{f_id}",)).fetchone())

        if status in ("FT", "AET", "PEN"):
            gh = f.get("goals", {}).get("home", 0)
            ga = f.get("goals", {}).get("away", 0)
            durum_str = f"✅ Bitti ({gh}-{ga})"
            bulten_str = "🎙️ Sesli Reels Yayınlandı" if mac_sonu_var else "⏳ 15 Dk Bekleme / Hazırlıkta"
        elif status in ("1H", "HT", "2H", "ET", "P"):
            gh = f.get("goals", {}).get("home", 0)
            ga = f.get("goals", {}).get("away", 0)
            durum_str = f"🟢 Canlı Oynanıyor ({gh}-{ga})"
            bulten_str = "Maç Devam Ediyor"
        else:
            durum_str = f"⏳ Saat {saat_tr}"
            bulten_str = "📋 Kadro Carousel Yayında" if kadro_var else "⏳ Kadro Bekleniyor"

        satirlar.append(
            f"<b>{idx}. {h_name} vs {a_name}</b>\n"
            f"   🏆 {league}  ·  {durum_str}\n"
            f"   📊 Durum: {bulten_str} (ID: <code>{f_id}</code>)\n"
        )

    satirlar.append("<i>Kadro maçtan 40 dk önce Carousel; maç sonu haberi ise bitimden 15 dk sonra sesli Reels + Carousel olarak otomatik hazırlanıp yayınlanır.</i>")
    return "\n".join(satirlar)
