# Denetim 2026-12: açık kalan bulgular

15 Aralık 2026 denetiminden kalan işler (son bakış: 16 Aralık 2026). Düzeltilenler burada yok; onlar git geçmişinde ve
`HANDOFF.md` §6'da. Her madde tek oturumluk iştir: yalnız üzerinde çalıştığın maddeyi oku.

Satır numaraları denetim anındaki koda göredir ve kaymış olabilir; işlev adını `grep` ile bul.
**Durum** sütunu: *açık* = dokunulmadı, *kısmen* = bir bölümü düzeltildi (ne kaldığı yazıyor).

## arayuz-ve-vaatler-S5: Belgelerin söz verdiği revizyon ajanı, Claude sağlayıcısı, sohbetle revize ve "Swap by Tag" kodda yok

- **Önem:** Orta · **Alan:** Arayüz ve vaatler · **Durum:** kısmen
- **Yer:** `settings.json:5`
- **Ne oluyor:** Belgelerde anlatılan "kısa bir cümle yazarak videoyu düzelt", "etikete göre klip değiştir" ve Claude desteği programda hiç bulunmuyor; Claude seçilirse program çöker.
- **Neden bekliyor:** Kısa cümleyle düzeltme kutusu ve etikete göre görüntü değiştirme yazıldı. Claude desteği hâlâ yok (yonetmen-12 ile aynı konu).
- **Önerilen en küçük düzeltme:** settings.json'dan revision_ai_provider satırını sil. README:11 ve AGENTS.md §3/§4.2/§5'teki Claude, revision_agent, Swap by Tag ve doğal dil revize ifadelerini 'planlanan' olarak işaretle ya da kaldır.

## arayuz-ve-vaatler-S6: Git geçmişinde kişisel yollar ve not dosyaları duruyor; depo public olursa görünür

- **Önem:** Orta · **Alan:** Arayüz ve vaatler · **Durum:** açık
- **Yer:** `.gitignore:74`
- **Ne oluyor:** Dosyalar şimdi gizlenmiş olsa da eski kayıtlarda bilgisayar kullanıcı adın, harici disk yolun ve kişisel notların duruyor; depo açılınca herkes görebilir.
- **Neden bekliyor:** Eski kayıtları temizlemek geçmişi yeniden yazmak demek; geri alınamaz ve depo sahibinin kararı. Depo herkese açılmadan önce yapılmalı.
- **Önerilen en küçük düzeltme:** Public sürüm için orphan dalda tek temiz ilk commit aç. Yazar adresi olarak GitHub noreply kullan. Eski geçmiş yalnız private depoda kalsın.

## boru-hatti-3: Önbellek anahtarı yalnız dosya yolu: değişen klip bayat kalıyor, taşınan klip baştan işleniyor

- **Önem:** Orta · **Alan:** Analiz hattı · **Durum:** kısmen
- **Yer:** `blocks/proxy_maker.py:134`
- **Ne oluyor:** Program bir klibi sadece dosya adı ve yeriyle tanıyor; aynı adla yeni bir video koyarsanız eski küçük kopyayı ve etiketleri kullanmaya devam ediyor, diski başka harfle takarsanız her şeyi baştan ve parayla yeniden etiketliyor.
- **Neden bekliyor:** Aynı adla yeni dosya konunca artık yeniden analiz ediliyor (dosya boyutu karşılaştırması). Disk başka harfle takılınca yeniden etiketleme sürüyor; bunu çözmek her dosyanın içeriğinden parmak izi almak demek, 4K dosyalarda yavaş.
- **Önerilen en küçük düzeltme:** blocks/proxy_maker.py run(): st=src.stat(); sig=f"{st.st_size}:{int(st.st_mtime)}". entry.get('src_sig') sig'den farklıysa (ve alan varsa) proxy'yi silip duration/width/height/tags/visual_summary/transcript*/has_speech/luma alanlarını temizle, sonra entry['src_sig']=sig yaz. Taşınmayı yakalamak için ek adım isteğe bağlı: cache+index'te aynı (ad, sig) girdisini arayıp alanları kopyala.

## yonetmen-7: Etiketlenemeyen klip her çalıştırmada yeniden Gemini'ye yükleniyor ("Bir kez etiketle" kuralı ihlali)

- **Önem:** Orta · **Alan:** Yapay zekâ yönetmeni · **Durum:** kısmen
- **Yer:** `blocks/media_tagger.py:45`
- **Ne oluyor:** Bir klip etiketlenemediğinde ya da yapay zekâ boş etiket döndürdüğünde video her taslakta baştan yükleniyor ve her seferinde kota harcanıyor.
- **Neden bekliyor:** Boş etiket dönen klip yeniden gönderilmiyor; AI Kurguyu Tekrar Dene yalnız eksik etiketleri tamamlıyor. Hata veren klip her taslakta yeniden deneniyor: geçici hatada doğrusu bu, kalıcı hatayı ayırt etmek için gerçek hata örneği gerekiyor.
- **Önerilen en küçük düzeltme:** blocks/media_tagger.py: 66'dan sonra clip['tagged'] = True ekle. 45'teki koşulu `not c.get('tags') and not c.get('tagged')` yap. İsteğe bağlı: gemini_provider.py:297'de resp.text boşsa anlamlı bir RuntimeError fırlat.

## arayuz-ve-vaatler-S8: Git'te izlenen settings.json çalışırken arayüz tarafından değiştiriliyor ve sahibin kişisel değerlerini taşıyor

- **Önem:** Düşük · **Alan:** Arayüz ve vaatler · **Durum:** açık
- **Yer:** `settings.json:57`
- **Ne oluyor:** Varsayılan ayar dosyası hem herkese gidecek şablon hem de senin kişisel ayarın; arayüzde bir düğmeye basınca değişiyor ve kişisel tercihlerin depoya karışıyor.
- **Neden bekliyor:** Şablon ile kişisel ayarı ayırmak Mac'teki mevcut kişisel ayarı da etkiler. Proje sahibi kendi makinesinde yapmalı.
- **Önerilen en küçük düzeltme:** settings.example.json'ı commit et, settings.json'u .gitignore'a ekle. Örnek dosya yoksa start.py ilk açılışta kopyalasın.

## arayuz-ve-vaatler-S9: "Ayarlar çekmecesi blok şemalarından kendini kurar" vaadi yanlış; birçok ayarı okuyan kod yok

- **Önem:** Düşük · **Alan:** Arayüz ve vaatler · **Durum:** açık
- **Yer:** `ui/index.html:1177`
- **Ne oluyor:** Belgeler ayarlar ekranının kendiliğinden oluştuğunu söylüyor ama ekranda elle yazılmış 5 ayar var; ayar dosyasındaki bazı satırları ise program hiç okumuyor.
- **Neden bekliyor:** Ayar ekranını bloklardan kendiliğinden üretmek yeni özellik. Belge mi düzeltilecek, özellik mi yazılacak: sahibin kararı.
- **Önerilen en küçük düzeltme:** Okunmayan anahtarları settings.json'dan sil. README:178 ve AGENTS §3/§5'i 'Hızlı Ayarlar elle tanımlı' diye düzelt.

## boru-hatti-11: Dil ya da Whisper modeli değişince eski transkriptler yenilenmiyor; genel dil ayarı etkisiz

- **Önem:** Düşük · **Alan:** Analiz hattı · **Durum:** açık
- **Yer:** `blocks/transcriber.py:74`
- **Ne oluyor:** Ayarlardan konuşma dilini ya da modelini değiştirmek, daha önce çözülmüş kliplerde hiçbir şey değiştirmiyor; genel 'dil' ayarı da settings.json'daki ikinci dil ayarı yüzünden hiç okunmuyor.
- **Neden bekliyor:** Dil ya da model değişince eski dökümleri geçersiz saymak saatlerce yeniden iş demek. Hangisinin doğru olduğu kullanım kararı, sahibine bırakıldı.
- **Önerilen en küçük düzeltme:** settings.json'dan transcriber.language'ı sil. blocks/transcriber.py: başarılı çözümde clip['transcript_lang']=cfg['language'] yaz; todo koşuluna 'or c.get("transcript_lang", cfg["language"]) != cfg["language"]' ekle.

## boru-hatti-13: settings.json'da hiçbir kodun okumadığı ayarlar var

- **Önem:** Düşük · **Alan:** Analiz hattı · **Durum:** kısmen
- **Yer:** `settings.json:31`
- **Ne oluyor:** Ayarlar dosyasında renk filtresi, altyazı açık/kapalı ve 'düzeltme için Claude' gibi seçenekler duruyor ama program bunların hiçbirini kullanmıyor; değiştirmek hiçbir şeyi değiştirmiyor.
- **Neden bekliyor:** Renk görünümü (`visuals.lut_preset`) artık çalışıyor. `revision_ai_provider`, `subtitles_enabled` ve `subtitle_style` hâlâ okunmuyor; silmek ya da bağlamak sahibin kararı.
- **Önerilen en küçük düzeltme:** settings.json'dan bu beş anahtarı sil.

## render-12: 'final_4k.mp4' adı ve final_resolution ayarı yanıltıcı; belgeler kodla çelişiyor

- **Önem:** Düşük · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:145`
- **Ne oluyor:** Ayarlarda seçilen çözünürlük arayüzün 4K düğmesinde dikkate alınmıyor, dosya adı da gerçek çözünürlüğü söylemiyor.
- **Neden bekliyor:** Sunucu-10 ile aynı konu.
- **Önerilen en küçük düzeltme:** ui_server.py 413: final_resolution='2160p' kısmını kaldırın, yalnız draft_mode=False kalsın. HANDOFF.md:94'ü '.chapter_cache' olarak düzeltin. Dosya adını değiştirmek publish_kit, reels_maker ve ui_server'a dokunduğu için ayrı iş olarak bırakılmalı.

## sunucu-10: '4K Final' düğmesi ayarlardaki final çözünürlüğünü yok sayıyor

- **Önem:** Düşük · **Alan:** Sunucu · **Durum:** açık
- **Yer:** `ui_server.py:413`
- **Ne oluyor:** Ayarlardan final çözünürlüğü değiştirilse bile final düğmesi her zaman 4K üretiyor; ayar işe yaramıyor.
- **Neden bekliyor:** Düğmenin adı «4K Final». Ayarı bağlamak düğme metnini ve dosya adını da değiştirir; küçük ama görünür bir tasarım kararı.
- **Önerilen en küçük düzeltme:** RENDER_SNIPPET 413: `update(draft_mode=False)` + `setdefault('final_resolution','2160p')`. Düğme etiketini ayardan üret ya da olduğu gibi bırak.

## yayin-reels-13: Kişisel kanal içeriği ve Türkçe koda gömülü (AGENTS.md portföy kuralı ihlali)

- **Önem:** Düşük · **Alan:** Yayın ve Reels · **Durum:** açık
- **Yer:** `blocks/reels_maker.py:119`
- **Ne oluyor:** Program, sahibin Tayland gezisi videolarına ve Türkçeye göre ayarlanmış; başka dilde ya da konuda içerik üreten biri Türkçe etiketler ve alakasız örnekler alır.
- **Neden bekliyor:** Örnekleri ve etiketleri genelleştirmek içerik kararı, kanal sahibinin.
- **Önerilen en küçük düzeltme:** Prompt'taki örnek banner'ları dile bağlı yap ya da çıkar. 682'deki harf örneğini yalnız lang=='tr' iken ekle. VIBE_RULES/FILLER_WORDS'u dil başına bir sözlüğe taşı (ör. {'tr': ..., 'en': ...}) ve primary_language ile seç.

## yayin-reels-14: Alt klasördeki meme/ses efektleri hiç görülmüyor; 14 indirilmiş ses dosyası kullanılmıyor (lisans da belirsiz)

- **Önem:** Düşük · **Alan:** Yayın ve Reels · **Durum:** açık
- **Yer:** `blocks/meme_library.py:141`
- **Ne oluyor:** assets/memes içindeki bir alt klasöre konan 14 ses efekti programda hiç görünmüyor. Bu sesler ayrıca telifli kaynaklardan indirilmiş görünüyor.
- **Neden bekliyor:** Ses dosyalarının kullanım hakkı belirsiz; programa görünür kılmadan önce sahibinin karar vermesi gerekiyor. Dosyalar üst klasöre taşınırsa program görür.
- **Önerilen en küçük düzeltme:** blocks/meme_library.py _scan ve meme_catalog: folder.iterdir() yerine folder.rglob('*'). /api/memes/file alt yol kabul edecekse _safe_media'yı relative path için güvenli hale getir. assets/memes/README.txt'ye lisans uyarısı ekle.

## yonetmen-10: Dil ve kişisel kanal bilgisi koda gömülmüş ("Portföy standardı" ihlali)

- **Önem:** Düşük · **Alan:** Yapay zekâ yönetmeni · **Durum:** açık
- **Yer:** `providers/gemini_provider.py:27`
- **Ne oluyor:** Program başka dilde ya da başka bir kanal için kullanılsa bile yapay zekâya Türkçe özet, Tayland gezisine özgü kelimeler ve belirli bir YouTube kanalının adı gönderiliyor.
- **Neden bekliyor:** Yapay zekâya giden metinleri genelleştirmek kanalın sesini değiştirir. İçerik kararı, kanal sahibinin.
- **Önerilen en küçük düzeltme:** PROMPT'a {language} ekle; analyze_clip'e settings dili geçir (ya da İngilizce yap). TANGENT_RE'den bucket/bakıt/baket/kova/baht'ı çıkarıp cfg'deki bir listeye taşı. 2012'deki 'like Cinema Therapy' ifadesini sil.

## yonetmen-11: Giriş videosu açıkken "animasyon" etiketli tüm klipler sessizce kurgudan çıkarılıyor

- **Önem:** Düşük · **Alan:** Yapay zekâ yönetmeni · **Durum:** açık
- **Yer:** `blocks/ai_director.py:471`
- **Ne oluyor:** Ayarlarda giriş videosu açıksa, yapay zekânın "çizgi film" ya da "animasyon" diye etiketlediği kendi çekimleriniz uyarısız biçimde taslaktan atılıyor.
- **Neden bekliyor:** Tek satırlık öneri hazır, ama hangi kliplerin «giriş videosu» sayılacağı gerçek çekimle görülmeden değiştirilmemeli.
- **Önerilen en küçük düzeltme:** ai_director.py:1932: yıldızlı dalda olduğu gibi animated eşleşmesine de süre koşulu ekle: `_is_bumper_clip(cid,c,path) or (name=='intro' and dur and _is_bumper_clip(cid,c,path,animated=True) and abs(c.get('duration',0)-dur)<=BUMPER_DUR_TOL)`.

## yonetmen-12: Claude sağlayıcısı vaat edilmiş ama yok; ayardaki "revision_ai_provider" hiçbir yerde okunmuyor

- **Önem:** Düşük · **Alan:** Yapay zekâ yönetmeni · **Durum:** açık
- **Yer:** `providers/__init__.py:13`
- **Ne oluyor:** Belgeler ve ayarlar Claude desteği varmış gibi yazıyor ama kodda böyle bir seçenek yok, ayar boşuna duruyor.
- **Neden bekliyor:** Claude desteği yazılmamış. Yeni kural dosyasına «henüz yok» notu düşüldü.
- **Önerilen en küçük düzeltme:** settings.json'dan revision_ai_provider satırını sil. AGENTS.md §3'teki Claude iddiasını 'planlanan' diye işaretle.

# Düzeltmelerden kalan bilinen riskler

Bağımsız denetimin ve düzeltmeyi yapan ajanların bildirdiği, bilerek bırakılan konular.

- **Windows'ta dosya değiştirme.** `renderer._move` ve `reels_maker.render_reel`, çıktıyı geçici addan
  gerçek ada `replace` ile taşır. Windows'ta dosya oynatıcıda açıksa taşıma başarısız olur: yeni render
  atılır, eski dosya kalır, hata yazılır. Mac'te kısıt yok. Çözüm fikri: render başlamadan arayüzün
  videoyu bırakması ya da birkaç saniye yeniden deneme.
- **Reels adayları birikiyor.** `ui/index.html` her kaydetme ve render'da `custom_cues` ile `framing`
  gönderiyor; `suggest_reels` bunları "düzenlenmiş" sayıp koruyor. Gerçek bir "elle değiştirildi"
  işareti arayüz ve sunucu değişikliği ister. Şimdilik her adayda silme düğmesi var.
- **Kapak tasarımı seçici.** Yapay zekâ kapağı yeniden denenirken servis düşerse yedek
  `designed_<kare>_local.jpg` olarak yazılır. Arayüz (`source_frame === name` süzgecinin son öğesi)
  yerel yedeği gösterir; önceki tasarım diskte ve `publish_kit.json` içinde durur.
- **Sürekli bozuk efekt.** Uyarıyla çıkan bölüm önbelleğe girmez. Her seferinde bozulan bir efekt ya da
  şarkı varsa o bölüm ve final her render'da yeniden yapılır.
- **Kapak arşivi büyür.** Her paket yenilemesi eski kareleri `outputs/thumbnails/archive/<zaman>/`
  altına taşır; Ayarlar → Disk alanı bu klasörü saymaz.
- **4K videonun eskidiği dosya saatinden anlaşılır.** Taslak, `final_4k.mp4` dosyasından sonra
  yazıldıysa Reels ve yayın paketi taslağı kullanır ve bunu söyler. Dosya saatlerini korumayan bir
  kopyalamadan sonra sağlam bir 4K da eski sanılabilir; 4K Final Render'ı yeniden almak yeter.
- **ffprobe eksikse.** `meme_library._duration` ve `renderer._duration` hâlâ yanıltıcı hata verir;
  `publish_kit` ve `reels_maker` düzeltildi.
- **Eksik videonun işareti yazılamadan kapanma.** `renderer` eksik sahneyle yazdığı finali önbellek
  kaydında işaretler. Video yerine konduktan sonra, kayıt yazılmadan program kapatılırsa o eksik
  video sonraki render'da tam sayılıp korunur.
- **Başlatılamayan iş Geri Al yedeğini götürür.** Başka klasöre geçişte eski plan arşive kopyalanır
  ve Geri Al yedeği silinir; iş hiç başlayamazsa (500) yedek geri gelmez. Plan arşivde durur.
- **macOS'ta büyük-küçük harf.** Klasör karşılaştırması harf duyarlıdır; aynı klasör farklı yazımla
  seçilirse başka proje sayılır ve plan arşive bir kopya daha alınır. Veri kaybı yok.
- **Taşıma tam ortasında kapanırsa** (Yeni Proje ya da proje açma sırasında elektrik kesintisi) proje
  iki klasöre bölünmüş kalabilir: bir bölümü `workspace/`, bir bölümü `workspace/archive/<ad>/`
  içinde durur. Hiçbir dosya silinmez; elle birleştirmek gerekir.
- **Çok kısa sahnede ekran yazısı.** Yaklaşık 1,1 saniyeden kısa sahneye yazılan yazı çizilmez.
- **Zaman damgası sıfırdan başlamayan .mkv** dosyası için yanlışlıkla "yarım kopyalanmış olabilir"
  uyarısı çıkabilir; klip yine kullanılır.
- **Gemini isteği en çok 10 dakika bekler.** Süre `providers/gemini_provider.py` içindeki
  `REQUEST_TIMEOUT_S` değeridir; gerçek servisle denenmedi.
