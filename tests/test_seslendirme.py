"""
tests/test_seslendirme.py — "🎙️ Sesli Yayınla" sözleşmesi (2026-09-26, postedm'den).

  * Okunan metin slayttakiyle AYNI: içerik filtresinden geçmiş başlık + özet.
  * Yalnızca kapak okunur (detay_okunsun: false); kapanış çağrısı tek haberde
    1. slaytın hemen ardına, "basliklar" kipinde ise her haber kendi slaytında
    olduğu için son slaytın sonuna yaslanır. Ekonomi turunun ısı haritası/tablo
    slaytında haber metni okunmaz.
  * Ses config.yaml › seslendirme'den; kütüphaneden kalkarsa yedeğe düşülür.
  * Çıktı her zaman "_sesli": youtube_icin_sesli_video_hazirla adında "_yt" olmayan
    videonun sesini fon müziğiyle DEĞİŞTİRİYORDU — anlatım silinirdi.
  * Kapanış çağrısı son slaytın sonuna yaslanır; bu projede video sonu = süre toplamı.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))

import yaml  # noqa: E402

from src import ses, video, youtube  # noqa: E402

AYARLAR = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))


def _haber(i, **ek):
    h = {"id": i, "ig_baslik": f"Başlık {i}", "baslik_orj": f"Orijinal {i}", "slayt_ozet": f"Özet cümlesi {i}",
         "kategori": "turkiye", "tur": "sabah", "detay_metni": ""}
    h.update(ek)
    return h


def _ayar(**seslendirme):
    a = dict(AYARLAR)
    a["seslendirme"] = {**AYARLAR["seslendirme"], **seslendirme}
    return a


class TestNeOkunur(unittest.TestCase):
    def test_tek_haberde_kapak_baslik_ve_ozet_detay_sessiz(self):
        """Son dakika: 1 haber + detay sayfaları; tur_kipi ne olursa olsun kapak okunur."""
        for kip in ("basliklar", "kapak"):
            self.assertEqual(ses.slayt_metinleri([_haber(1)], _ayar(tur_kipi=kip), 3),
                             ["Başlık 1. Özet cümlesi 1.", None, None])

    def test_turda_yalniz_basliklar(self):
        """Kullanıcı kararı 2026-09-26: elle tetiklenen turda yalnızca başlıklar okunur."""
        self.assertEqual(AYARLAR["seslendirme"]["tur_kipi"], "basliklar")
        self.assertEqual(ses.slayt_metinleri([_haber(1), _haber(2), _haber(3)], AYARLAR, 3),
                         ["Başlık 1.", "Başlık 2.", "Başlık 3."])

    def test_tur_kapak_kipi_yalniz_ilk_slayt(self):
        self.assertEqual(ses.slayt_metinleri([_haber(1), _haber(2), _haber(3)], _ayar(tur_kipi="kapak"), 3),
                         ["Başlık 1. Özet cümlesi 1.", None, None])

    def test_ekonomi_turunda_okunmaz(self):
        self.assertEqual(ses.slayt_metinleri([_haber(1, tur="ekonomi")], AYARLAR, 3), [None, None, None])

    def test_slayttaki_filtrelenmis_metin_okunur(self):
        """İçerik filtresinin yumuşattığı kelime seste ham okunmamalı."""
        with patch("src.slaytlar._slayt_metni", side_effect=lambda h, alan, a: f"filtreli-{alan}") as f:
            metin = ses.slayt_metinleri([_haber(1)], AYARLAR, 1)[0]
        self.assertEqual(metin, "filtreli-ig_baslik. filtreli-slayt_ozet.")
        self.assertTrue(f.called)

    def test_ozet_basligi_tekrarlarsa_bir_kez(self):
        self.assertEqual(ses.slayt_metinleri([_haber(1, slayt_ozet="Başlık 1")], AYARLAR, 1), ["Başlık 1."])

    def test_kapanis_cagrisi_kapali(self):
        self.assertIsNone(ses.kapanis_cagrisi(AYARLAR))
        ozel = {"seslendirme": {"kapanis_cagrisi": "Takipte kalın."}}
        self.assertEqual(ses.kapanis_cagrisi(ozel), "Takipte kalın.")


class TestSesSecimi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cikti = Path(self.tmp.name) / "s.mp3"

    def tearDown(self):
        self.tmp.cleanup()

    def _yanit(self, kod, icerik=b"x" * 600, metin=""):
        r = MagicMock()
        r.status_code, r.content, r.text = kod, icerik, metin
        return r

    def _el_ayar(self):
        return {**AYARLAR, "seslendirme": {**AYARLAR["seslendirme"], "motor": "elevenlabs", "elevenlabs_aktif": True}}

    @patch.dict("os.environ", {"ELEVENLABS_API_KEY": "sahte", "ELEVENLABS_VOICE_ID": "ESKI"})
    @patch("src.ses.requests.post")
    def test_config_sesi_ayarlari_ve_okunus(self, post):
        post.return_value = self._yanit(200)
        self.assertEqual(ses.metin_seslendir("Hz. Ali 1/5000 ölçekli planı açıkladı.", self._el_ayar(), self.cikti), self.cikti)
        self.assertIn(AYARLAR["seslendirme"]["ses_id"], post.call_args[0][0])
        self.assertNotIn("ESKI", post.call_args[0][0])
        self.assertIn("Hazreti Ali beş binde bir ölçekli planı açıkladı.", post.call_args.kwargs["json"]["text"])
        self.assertIn("[serious, news anchor]", post.call_args.kwargs["json"]["text"])

    @patch.dict("os.environ", {"ELEVENLABS_API_KEY": "sahte", "FISH_AUDIO_API_KEY": ""})
    @patch("src.ses.time.sleep")
    @patch("src.ses.requests.post")
    def test_ses_kalkinca_yedege_kota_bitince_hemen_vazgecer(self, post, _):
        post.side_effect = [self._yanit(404, b"", '{"detail":{"status":"voice_not_found"}}'), self._yanit(200)]
        self.assertEqual(ses.metin_seslendir("Deneme.", self._el_ayar(), self.cikti), self.cikti)
        self.assertIn(AYARLAR["seslendirme"]["yedek_ses_id"], post.call_args_list[1][0][0])
        post.reset_mock(side_effect=True)
        post.return_value = self._yanit(402, b"", "quota")
        self.assertIsNone(ses.metin_seslendir("Deneme.", self._el_ayar(), self.cikti))
        self.assertEqual(post.call_count, 1)

    @patch.dict("os.environ", {"GEMINI_API_KEY": "", "ELEVENLABS_API_KEY": "", "FISH_AUDIO_API_KEY": ""})
    def test_anahtar_yoksa_sessiz(self):
        self.assertIsNone(ses.metin_seslendir("Deneme.", AYARLAR, self.cikti))

    @patch.dict("os.environ", {"ELEVENLABS_API_KEY": "sahte", "FISH_AUDIO_API_KEY": "fake_fish"})
    @patch("src.ses.time.sleep")
    @patch("src.ses.requests.post")
    def test_elevenlabs_kota_bitince_fish_audio_devreye_girer(self, post, _):
        # 1. çağrı ElevenLabs 401/402, 2. çağrı Fish Audio 200
        post.side_effect = [
            self._yanit(401, b"", "payment_required"),
            self._yanit(200, b"f" * 600, ""),
        ]
        sonuc = ses.metin_seslendir("Deneme metni.", self._el_ayar(), self.cikti)
        self.assertEqual(sonuc, self.cikti)
        self.assertEqual(ses.son_kullanilan_motor(), "Fish Audio")
        self.assertIn("api.fish.audio", post.call_args_list[1][0][0])

    @patch.dict("os.environ", {"ELEVENLABS_API_KEY": "sahte"})
    @patch("src.ses.requests.post")
    def test_ozel_isim_kesme_isareti_kaynastirilir(self, post):
        post.return_value = self._yanit(200)
        ses.metin_seslendir("Ahmet Aksoy'un kararı Erdoğan'ın masasında.", self._el_ayar(), self.cikti)
        gonderilen = post.call_args.kwargs["json"]["text"]
        self.assertIn("Ahmet Aksoyun kararı Erdoğanın masasında.", gonderilen)
        self.assertNotIn("Aksoy'un", gonderilen)
        self.assertNotIn("Erdoğan'ın", gonderilen)

    @patch.dict("os.environ", {"GEMINI_API_KEY": "sahte_gemini", "ELEVENLABS_API_KEY": "kullanilmamali"})
    @patch("src.ses._wav_mp3_yap", side_effect=lambda w, m, hiz=1.0: m.write_bytes(b"m" * 600) or True)
    @patch("src.ses.requests.post")
    def test_gemini_tts_varsayilan_kategori_ve_cok_turlu_es(self, post, _wav):
        import base64
        r_ok = MagicMock()
        r_ok.status_code = 200
        r_ok.json.return_value = {
            "steps": [{"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(b"RIFF" + b"0" * 600).decode()}]}]
        }
        post.return_value = r_ok
        haber = {"kategori": "spor", "ig_baslik": "Derbide son dakika golü", "slayt_ozet": "Maç 2-1 bitti."}
        sonuc = ses.metin_seslendir(
            "Derbide son dakika golü. Maç 2-1 bitti.", AYARLAR, self.cikti,
            haber=haber, baslik="Derbide son dakika golü", ozet="Maç 2-1 bitti.",
        )
        self.assertEqual(sonuc, self.cikti)
        self.assertEqual(ses.son_kullanilan_motor(), "Gemini TTS")
        self.assertIn("generativelanguage.googleapis.com/v1beta/interactions", post.call_args[0][0])
        j = post.call_args.kwargs["json"]
        self.assertEqual(j["model"], "gemini-3.8-flash-tts")
        self.assertEqual(j["generation_config"]["speech_config"][0]["voice"], "Orus")
        parcalar = j["input"][0]["content"]
        self.assertEqual(len(parcalar), 2)
        self.assertIn("<short pause>", parcalar[1]["text"])
        self.assertEqual(parcalar[0]["annotations"][0]["type"], "speech_metadata")
        # Kategori bazlı ses seçimi (29 Ara 2026: Orus ana ses; Fenrir/Algenib çıkarıldı)
        self.assertEqual(ses.gemini_ses_sec({"kategori": "ekonomi"}, AYARLAR)[0], "Charon")
        self.assertEqual(ses.gemini_ses_sec({"kategori": "turkiye", "onem_puani": 9}, AYARLAR)[0], "Orus")
        self.assertEqual(ses.gemini_ses_sec({"kategori": "teknoloji"}, AYARLAR)[0], "Sadaltager")
        self.assertEqual(ses.gemini_ses_sec({"kategori": "yasam"}, AYARLAR)[0], "Kore")
        self.assertEqual(ses.gemini_ses_sec({"kategori": "kultur"}, AYARLAR)[0], "tr-tr-storyteller-1")


class TestKaristirma(unittest.TestCase):
    def _komut(self, konusma, muzik):
        with tempfile.TemporaryDirectory() as d, patch("src.ses.subprocess.run") as run:
            v = Path(d) / "reels_1.mp4"
            cikti = ses.sesli_video_hazirla(v, Path(d) / "k.wav" if konusma else None, muzik, AYARLAR)
        return cikti, " ".join(run.call_args[0][0])

    def test_kipler(self):
        cikti, k = self._komut(True, True)
        self.assertTrue(cikti.name.endswith("_sesli.mp4"))
        muzik_seviye = AYARLAR.get("seslendirme", {}).get("fon_muzik_seviyesi", 0.35)
        self.assertIn(f"volume={muzik_seviye}", k)
        self.assertIn("loudnorm=I=-14", k)
        _, k = self._komut(True, False)
        self.assertNotIn("haber_fon", k)
        self.assertIn("loudnorm", k)
        _, k = self._komut(False, True)
        self.assertIn("volume=0.20", k)  # seslendirme düştü: eskisi gibi fon müzikli
        cikti, k = self._komut(False, False)
        self.assertIn("-c copy", k)  # müziksiz ve sessiz: yükleyici müzik eklemesin diye yine "_sesli"
        self.assertTrue(cikti.name.endswith("_sesli.mp4"))

    @patch("subprocess.run")
    def test_youtube_seslendirmeyi_silmez(self, run):
        with tempfile.TemporaryDirectory() as d:
            v = Path(d) / "reels_1_sesli.mp4"
            v.write_bytes(b"v")
            self.assertEqual(youtube.youtube_icin_sesli_video_hazirla(v), v)
        run.assert_not_called()


class TestZamanlama(unittest.TestCase):
    def _uret(self, kip="kapak", anahtar=True, detay_sureleri=None, haberler=None):
        yakalanan = {}
        sesler = {}

        def tts(metin, ayarlar=None, cikti_yolu=None, **kw):
            if not anahtar:
                return None
            sesler[metin] = Path(f"/tmp/{len(sesler)}.mp3")
            return sesler[metin]

        def reels(gorseller, **kw):
            yakalanan["sureler"] = kw["slayt_sureleri"]
            return Path("/tmp/reels_x.mp4")

        cagri = Path("/tmp/cagri.mp3")
        varsayilan_sureler = detay_sureleri or [4.2, 3.1, 3.1]
        h_listesi = haberler or [_haber(1), _haber(2), _haber(3)]
        ayar = _ayar(tur_kipi=kip)
        if hasattr(self, "_kapanis_zorla") and self._kapanis_zorla is not None:
            ayar = {**ayar, "seslendirme": {**ayar["seslendirme"], "kapanis_cagrisi": self._kapanis_zorla}}
        with patch.object(ses, "metin_seslendir", side_effect=tts), \
             patch.object(ses, "_onbellekli_seslendir", return_value=cagri), \
             patch.object(ses, "ses_suresi_ogren", side_effect=lambda y: 3.0 if y == cagri else (9.0 if str(y).endswith("0.mp3") else 2.0)), \
             patch.object(video, "slayt_surelerini_hesapla", return_value=varsayilan_sureler), \
             patch.object(video, "slaytlardan_reels_uret", side_effect=reels), \
             patch.object(ses, "_anlatim_izi", side_effect=lambda p, t, c: yakalanan.update(parcalar=p, toplam=t) or c), \
             patch.object(ses, "sesli_video_hazirla", side_effect=lambda v, k, m, a=None, **kw: yakalanan.update(konusma=k, muzik=m) or Path("/tmp/reels_x_sesli.mp4")):
            sonuc = {}
            ses.anlatimli_video_uret(["a.jpg", "b.jpg", "c.jpg"], h_listesi,
                                     ayar, muzik=True, sonuc=sonuc)
        self._kapanis_zorla = None
        yakalanan["sonuc"] = sonuc
        return yakalanan, cagri

    def test_kapak_ses_ve_cagri_birinci_slaytta_detay_hizli(self):
        self._kapanis_zorla = "Takipte kalın."
        y, cagri = self._uret(haberler=[_haber(1, detay_metni="Bir.\n\nİki.")])
        beklenen_kapak = round(
            ses.ANLATIM_ONCESI_SN + 9.0 + ses.CAGRI_ARASI_SN + 3.0 + ses.ANLATIM_SONRASI_SN + ses.GECIS_SN,
            2,
        )
        self.assertEqual(y["sureler"][0], beklenen_kapak)
        # Detay slaytları seslendirmesiz, temel süreleriyle (3.1 sn) kalır
        self.assertEqual(y["sureler"][1:], [3.1, 3.1])
        self.assertEqual(len(y["parcalar"]), 2)
        self.assertEqual(y["parcalar"][0][1], ses.ANLATIM_ONCESI_SN)
        cagri_bas = y["parcalar"][1][1]
        self.assertEqual(y["parcalar"][1][0], cagri)
        self.assertAlmostEqual(cagri_bas, ses.ANLATIM_ONCESI_SN + 9.0 + ses.CAGRI_ARASI_SN)
        self.assertLessEqual(cagri_bas + 3.0 + ses.ANLATIM_SONRASI_SN, y["sureler"][0])
        self.assertTrue(y["sonuc"]["anlatim"])

    def test_tek_haber_varsayilan_ayarla_yalniz_birinci_slayt_sesli(self):
        """Gerçek config.yaml (kapanis_cagrisi kapalı, detay_okunsun=false) tek haberde yalnızca kapak okur."""
        y, _ = self._uret(kip=AYARLAR["seslendirme"]["tur_kipi"],
                          haberler=[_haber(1, detay_metni="Detay 1.\n\nDetay 2.")])
        self.assertEqual(len(y["parcalar"]), 1)
        self.assertEqual(y["sureler"][1:], [3.1, 3.1])

    def test_basliklar_kipinde_her_ses_kendi_slaytinda_ve_cagri_sonda(self):
        self._kapanis_zorla = "Takipte kalın."
        y, cagri = self._uret(kip="basliklar")
        baslangiclar = [p[1] for p in y["parcalar"][:3]]
        self.assertEqual(baslangiclar, [ses.ANLATIM_ONCESI_SN + sum(y["sureler"][:i]) for i in range(3)])
        cagri_bas = y["parcalar"][-1][1]
        self.assertEqual(y["parcalar"][-1][0], cagri)
        self.assertGreaterEqual(cagri_bas, sum(y["sureler"][:-1]) + ses.ANLATIM_ONCESI_SN + 2.0 + ses.CAGRI_ARASI_SN - 1e-6)
        self.assertAlmostEqual(cagri_bas + 3.0 + ses.ANLATIM_SONRASI_SN, sum(y["sureler"]))

    def test_anahtar_yoksa_seslendirmesiz_ama_muzikli(self):
        y, _ = self._uret(anahtar=False)
        self.assertFalse(y["sonuc"]["anlatim"])
        self.assertIsNone(y["konusma"])
        self.assertTrue(y["muzik"])
        self.assertNotIn("parcalar", y)


class TestYayinBaglantisi(unittest.TestCase):
    def test_onay_isle_ses_kipini_okur_ve_kanal_notuna_karistirmaz(self):
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn('"ses_muzikli" in ses_kumesi', govde)
        self.assertIn("ses.anlatimli_video_uret(", govde)
        self.assertIn("{tt_notu}{ses_notu}", govde)
        self.assertNotIn("⚠️", govde[govde.index("ses_notu = ("):govde.index("elif dikey_gorseller:")])

    def test_youtube_ve_facebook_her_turlu_sesli_ve_muzikli(self):
        """Kullanıcı kuralı 2026-09-26: YouTube ve Facebook her türlü sesli ve fon müzikli yayınlamalı."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn('ses_modu == "muziksiz" and ses_sonucu.get("video_muzikli")', govde)
        self.assertIn('sesli = ses.anlatimli_video_uret(dikey_gorseller, haberler, ayarlar,', govde)
        self.assertIn('muzik=True, sonuc=ses_sonucu_yt)', govde)

    def test_ig_seciliyse_gonderi_gider_ses_modu_ezmez(self):
        """Kullanıcı kuralı 2026-09-26: IG seçiliyse gönderi (carousel) gitmeli; ses modu onu Reels'e zorlamamalı."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn('paylas_ig = "ig" in k_set', govde)
        self.assertIn("def _is_instagram():", govde)
        self.assertIn("def _is_instagram_reels():", govde)

    def test_tiktok_video_secenegi_ve_yukleme(self):
        """Kullanıcı kuralı 2026-09-26: TikTok için hem carousel hem video seçilebilmeli."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn("paylas_tt_video", govde)
        self.assertIn("tiktok.video_yukle(v_hedef,", govde)

    def test_her_durumda_telegrama_video_ve_aciklama_iletilir(self):
        """Kullanıcı kuralı 2026-09-26: seslendirilmiş video her türlü Telegram'a gitmeli; sessiz modda sessiz video da eklenmeli."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn("v_sesli", govde)
        self.assertIn("v_sessiz", govde)
        self.assertIn("telegram_bot.video_gonder(", govde)
        self.assertIn("Reels / Video Açıklama Metni (Kopyalamak için dokunun)", govde)

    def test_reels_instagram_api_ile_yayinlanir(self):
        """Reels yayını Instagram Graph API reels_yayinla üzerinden yapılır (ses_modu açıkken)."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def _is_instagram_reels():"):kaynak.index("def _is_story():")]
        self.assertIn("instagram.reels_yayinla(", govde)
        self.assertIn("instagram.post_baglantisi(", govde)

    def test_duz_yayinda_reels_apiden_atilmaz_telegrama_iletilir(self):
        """Düz yayında (ses_modu yok) Reels seçilirse Instagram API'den atılmaz; trend müzik için Telegram'a iletilir."""
        kaynak = (KOK / "scripts" / "onay_isle.py").read_text(encoding="utf-8")
        govde = kaynak[kaynak.index("def yayinla(con, ayarlar, haberler"):kaynak.index("\ndef kanal_telafi_et(")]
        self.assertIn("if paylas_reels and ses_modu:", govde)
        self.assertIn("elif paylas_reels and not ses_modu:", govde)
        self.assertIn("Reels videosu ve açıklama metni Telegram'a iletildi (trend müzik için)", govde)


class TestMuzikBankasiVeYonlendirme(unittest.TestCase):
    def test_configdeki_tum_ses_dosyalari_diskte_mevcut(self):
        ayarlar = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))
        harita = (ayarlar.get("seslendirme") or {}).get("muzik_haritasi") or {}
        self.assertGreaterEqual(len(harita), 7)
        for anahtar, kayit in harita.items():
            yol = ses.SES_KLASORU / kayit["dosya"]
            self.assertTrue(yol.exists(), f"{anahtar} ses dosyası eksik: {yol}")
            # Seçenek 10 (techno_fights) eklenmemiş olmalı
            self.assertNotIn("techno_fights", str(yol))

    def test_kategori_ve_heyecana_gore_dogru_muzik_secimi(self):
        ayarlar = yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))
        kriz = ses.fon_muzigi_sec([{"kategori": "turkiye", "ig_baslik": "Büyük deprem sonrası acil uyarı"}], ayarlar)
        self.assertEqual(kriz["yol"].name, "epical_drums_05.mp3")
        self.assertEqual(kriz["atif"], "")

        savunma = ses.fon_muzigi_sec([{"kategori": "teknoloji", "ig_baslik": "KAAN ilk uçuşunu başarıyla tamamladı"}], ayarlar)
        self.assertEqual(savunma["yol"].name, "driving_ambition.mp3")

        spor = ses.fon_muzigi_sec([{"kategori": "spor", "ig_baslik": "Derbi heyecanı nefes kesti"}], ayarlar)
        self.assertEqual(spor["yol"].name, "i_wont_surrender.mp3")

        oto = ses.fon_muzigi_sec([{"kategori": "ekonomi", "ig_baslik": "Yeni Dacia Striker elektrikli araç tanıtıldı"}], ayarlar)
        self.assertEqual(oto["yol"].name, "uplifting_bass.mp3")

        piyasa = ses.fon_muzigi_sec([{"kategori": "ekonomi", "ig_baslik": "Borsa İstanbul güne rekorla başladı"}], ayarlar)
        self.assertEqual(piyasa["yol"].name, "breaking_news_5.mp3")
        self.assertIn("CC BY 4.0", piyasa["atif"])

        dosya = ses.fon_muzigi_sec([{"kategori": "ekonomi", "tur": "dosya", "ig_baslik": "Merkez Bankası faiz kararı analizi"}], ayarlar)
        self.assertEqual(dosya["yol"].name, "shark_thank.mp3")

        son_dk = ses.fon_muzigi_sec([{"kategori": "turkiye", "onem_puani": 9, "ig_baslik": "Son dakika gelişmesi açıklandı"}], ayarlar)
        self.assertEqual(son_dk["yol"].name, "breaking_news_1.mp3")
        self.assertIn("CC BY 4.0", son_dk["atif"])

        # Alt-dize tuzakları: "kazandı" -> kriz değil, "cihaz" -> basari/iha değil
        spor_kazandi = ses.fon_muzigi_sec([{"kategori": "spor", "ig_baslik": "Milli takım maçı kazandı"}], ayarlar)
        self.assertEqual(spor_kazandi["yol"].name, "i_wont_surrender.mp3")
        cihaz = ses.fon_muzigi_sec([{"kategori": "teknoloji", "ig_baslik": "Yeni akıllı cihaz duyuruldu"}], ayarlar)
        self.assertEqual(cihaz["yol"].name, "uplifting_bass.mp3")

    def test_caption_ek_atif_ve_etiket_duzeni(self):
        from src import caption
        haberler = [{"ig_hashtag": "dacia otomobil lansman fiyat"}]
        temiz = caption.aciklamayi_kur("Ana metin.\n\n#eski", haberler, kanal="youtube")
        self.assertNotIn("CC BY", temiz)

        atifli = caption.aciklamayi_kur(
            "Ana metin.\n\n#eski", haberler, kanal="youtube",
            ek_atif="Müzik: Breaking News 5 - Sascha Ende (CC BY 4.0)",
        )
        self.assertIn("Müzik: Breaking News 5 - Sascha Ende (CC BY 4.0)\n\n#", atifli)


if __name__ == "__main__":
    unittest.main()


