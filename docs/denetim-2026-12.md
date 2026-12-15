# Denetim 2026-12: açık kalan bulgular

15 Aralık 2026 denetiminden kalan işler. Düzeltilenler burada yok; onlar git geçmişinde ve
`HANDOFF.md` §6'da. Her madde tek oturumluk iştir: yalnız üzerinde çalıştığın maddeyi oku.

Satır numaraları denetim anındaki koda göredir ve kaymış olabilir; işlev adını `grep` ile bul.
**Durum** sütunu: *açık* = dokunulmadı, *kısmen* = bir bölümü düzeltildi (ne kaldığı yazıyor).

## arayuz-ve-vaatler-S5: Belgelerin söz verdiği revizyon ajanı, Claude sağlayıcısı, sohbetle revize ve "Swap by Tag" kodda yok

- **Önem:** Orta · **Alan:** Arayüz ve vaatler · **Durum:** açık
- **Yer:** `settings.json:5`
- **Ne oluyor:** Belgelerde anlatılan "kısa bir cümle yazarak videoyu düzelt", "etikete göre klip değiştir" ve Claude desteği programda hiç bulunmuyor; Claude seçilirse program çöker.
- **Neden bekliyor:** Bu üç özellik hiç yazılmamış. Yazmak yeni özellik işi, düzeltme değil. Yeni kural dosyasına «henüz yok» diye not düşüldü; yazılıp yazılmayacağı proje sahibinin kararı.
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

## render-5: 4K render'dan sonraki tek bir taslak düzenlemesi bütün 4K bölüm dosyalarını ve önbelleği siliyor

- **Önem:** Orta · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:820`
- **Ne oluyor:** Saatlerce süren 4K çalışmanın parçaları, küçük bir sahne düzeltmesinden sonra siliniyor; bir sonraki 4K render her şeyi baştan yapıyor.
- **Neden bekliyor:** Bilerek böyle yapılmış ve kodda yazıyor. Taslak ve 4K önbelleğini ayırmak arayüzü de etkileyen orta boy bir iş; gerçek render ile denenmeli.
- **Önerilen en küçük düzeltme:** blocks/renderer.py: CACHE_MANIFEST, CACHE_DIR ve bölüm dosya adlarını moda göre ayırın (ör. taslakta 'chapter_XX.mp4', finalde '.final/chapter_XX.mp4' ve '.chapter_cache_final.json'). _load_manifest'te mod değişince dosya silmeyin. ui_server 1299'daki chapter_ dosyası listelemesi de yeni yola göre güncellenmeli.

## render-7: Bir bölüm/sahne silinince diğer bölümlerin müziği ve renk ayarı değişiyor, hepsi yeniden render ediliyor

- **Önem:** Orta · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:928`
- **Ne oluyor:** Bir bölümü silince sonraki bölümlerin şarkısı kendiliğinden değişiyor ve 'hızlı yeniden render' aslında her şeyi baştan yapıyor.
- **Neden bekliyor:** Müzik sırasını bölüm kimliğine bağlamak önbellek hesabını değiştirir. Gerçek render ile denenmeden yapılmamalı.
- **Önerilen en küçük düzeltme:** blocks/renderer.py 928: tracks[n % len(tracks)] yerine chapter_id'ye bağlı sabit bir seçim kullanın (ör. tracks[(ch['chapter_id']-1) % len(tracks)]). Bölüm silinince şarkılar yine kayar ama yalnız silinen bölümün etkisiyle sınırlı kalır; tam çözüm seçilen şarkıyı plana yazmak. Pozlama referansını outputs altına kaydedip yalnız belirgin değişimde yeniden hesaplamak ayrı ve daha büyük bir iş.

## render-8: Ara dosyalar render bitene kadar silinmiyor; 4K'da iç disk dolabilir

- **Önem:** Orta · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:1091`
- **Ne oluyor:** 4K render sırasında bilgisayarın diskine videonun birkaç katı büyüklüğünde geçici dosya yazılıyor ve iş bitene kadar silinmiyor.
- **Neden bekliyor:** Geçici dosyaları erken silmek doğru, ama hangi dosyanın hangi adımda hâlâ gerektiği gerçek FFmpeg ile görülmeli.
- **Önerilen en küçük düzeltme:** blocks/renderer.py: 1060-1068 sonrasında (başarı ya da hata fark etmeksizin) o bölümün parts listesini ve seg_dir/{stem}*.mov dosyalarını silin. meme_part dosyaları da parts listesinde olduğu için onlarla birlikte silinir.

## yayin-reels-6: Elle yakalanan kareler mutlak dosya yoluyla korunuyor; klasör taşınınca kayboluyorlar

- **Önem:** Orta · **Alan:** Yayın ve Reels · **Durum:** açık
- **Yer:** `blocks/publish_kit.py:1094`
- **Ne oluyor:** Proje klasörü başka bir yere ya da bilgisayara taşınırsa, paket yeniden oluşturulduğunda elle seçilmiş kapak kareleri ve tasarımları listeden düşer.
- **Neden bekliyor:** Proje klasörünü başka bilgisayara taşıma senaryosu. Yolları göreli saklamak paket dosyasının biçimini değiştirir; ayrı bir iş.
- **Önerilen en küçük düzeltme:** blocks/publish_kit.py _preserved_thumbs: keep = lambda d: (out_dir/'thumbnails'/Path(str(d.get('path',''))).name).is_file(). Korunan kayıtların path alanını yeni mutlak yolla güncelle.

## yonetmen-7: Etiketlenemeyen klip her çalıştırmada yeniden Gemini'ye yükleniyor ("Bir kez etiketle" kuralı ihlali)

- **Önem:** Orta · **Alan:** Yapay zekâ yönetmeni · **Durum:** kısmen
- **Yer:** `blocks/media_tagger.py:45`
- **Ne oluyor:** Bir klip etiketlenemediğinde ya da yapay zekâ boş etiket döndürdüğünde video her taslakta baştan yükleniyor ve her seferinde kota harcanıyor.
- **Neden bekliyor:** Boş etiket dönen klip artık yeniden gönderilmiyor. Hata veren klip her taslakta yeniden deneniyor; geçici hatada doğrusu bu, kalıcı hatayı ayırt etmek için gerçek hata örnekleri gerekiyor.
- **Önerilen en küçük düzeltme:** blocks/media_tagger.py: 66'dan sonra clip['tagged'] = True ekle. 45'teki koşulu `not c.get('tags') and not c.get('tagged')` yap. İsteğe bağlı: gemini_provider.py:297'de resp.text boşsa anlamlı bir RuntimeError fırlat.

## yonetmen-8: Yedek plan hedef süreyi ve çekim sırasını yok sayıyor

- **Önem:** Orta · **Alan:** Yapay zekâ yönetmeni · **Durum:** açık
- **Yer:** `blocks/ai_director.py:323`
- **Ne oluyor:** Yapay zekâ kotası dolduğunda devreye giren yedek taslak hikâyeyi karışık sırayla dizebiliyor ve "kısa" istenen videoyu saatlerce uzatabiliyor.
- **Neden bekliyor:** Yardımcı ajan düzeltti, şef geri aldı. Yedek planın sırasını ve uzunluğunu gerçek görüntü olmadan değiştirmek riskli: yalnız ilk çekimler kullanılıyordu. Mac'te gerçek çekimle denenmeli.
- **Önerilen en küçük düzeltme:** ai_director.py:323'te `clips = summary` yap (sıralamayı kaldır). push içinde toplam süreyi tut; prof['total'][1]*60'ı geçince dur. Bunun için _fallback'e bir limit parametresi ekle ve 2071 ile 2079'da prof['total'][1]*60 ver.

## arayuz-ve-vaatler-S11: Arayüz dili settings.general.language'i okumuyor; Türkçe sabit varsayılan, karışık dilli metinler

- **Önem:** Düşük · **Alan:** Arayüz ve vaatler · **Durum:** açık
- **Yer:** `ui/index.html:1065`
- **Ne oluyor:** Ayar dosyasında dili İngilizce yapsan bile ekran ilk açılışta Türkçe geliyor; bazı mesajlar iki dili karışık gösteriyor.
- **Neden bekliyor:** Düşük önemli görünüm işi. Ekrana bakarak yapılmalı, Mac'te denenmeli.
- **Önerilen en küçük düzeltme:** ui/index.html init: localStorage boşsa LANG'ı /api/settings yanıtındaki general.language'den al. job_cancelled'ı tek dile indir, confirm_4k'dan cihaz adını çıkar.

## arayuz-ve-vaatler-S12: Devre dışı düğmelerde neden yazmıyor, bazı tıklamalar sessiz kalıyor (AGENTS §6)

- **Önem:** Düşük · **Alan:** Arayüz ve vaatler · **Durum:** kısmen
- **Yer:** `ui/index.html:1356`
- **Ne oluyor:** Bazı düğmeler gri olduğunda üzerine gelince neden basılamadığını söylemiyor; bazıları da basınca hiçbir şey olmuyor.
- **Neden bekliyor:** 4K Final iptal edilince artık bildirim çıkıyor. Gri düğmelerin «neden basılamıyor» ipuçları kaldı; hepsi tek tek ekranda görülerek eklenmeli.
- **Önerilen en küçük düzeltme:** ui/index.html: running iken bu düğmelere title=t('busy') ata. 4K confirm iptalinde toast(t('np_cancel'),'info') göster. clip_id yoksa toast(t('clip_fail')) göster.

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

- **Önem:** Düşük · **Alan:** Analiz hattı · **Durum:** açık
- **Yer:** `settings.json:31`
- **Ne oluyor:** Ayarlar dosyasında renk filtresi, altyazı açık/kapalı ve 'düzeltme için Claude' gibi seçenekler duruyor ama program bunların hiçbirini kullanmıyor; değiştirmek hiçbir şeyi değiştirmiyor.
- **Neden bekliyor:** Hiçbir yere bağlı olmayan ayarlar. Silinsin mi, gerçekten çalışır mı hale getirilsin: sahibin kararı.
- **Önerilen en küçük düzeltme:** settings.json'dan bu beş anahtarı sil.

## boru-hatti-15: Retry AI / yeniden render yolunda renderer'ın parlaklık önbelleği hiç kaydedilmiyor

- **Önem:** Düşük · **Alan:** Analiz hattı · **Durum:** açık
- **Yer:** `orchestrator.py:149`
- **Ne oluyor:** 'Yapay zekâ kurgusunu yeniden dene' ve yeniden render her seferinde tüm kliplerin parlaklığını baştan ölçüyor, çünkü ölçümler hiç kaydedilmiyor.
- **Neden bekliyor:** Küçük hız kazancı. Render koduna dokunuyor; gerçek FFmpeg ile denenebilen makinede yapılmalı.
- **Önerilen en küçük düzeltme:** orchestrator.run_only sonunda diskteki index'i yeniden yükle; bellekteki her klibin 'luma' alanını ona kopyala ve save_index ile yaz. Yalnız luma alanı birleştirildiği için başka veri ezilmez.

## render-11: Müzik yatağı 'bir kez çöz' önbelleği her render'da silinen klasöre yazılıyor

- **Önem:** Düşük · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:1034`
- **Ne oluyor:** Şarkılar her render'da baştan çözülüyor; kodda yazan 'bir kez' önbelleği aslında çalışmıyor.
- **Neden bekliyor:** Hız iyileştirmesi; gerçek render ile ölçülmeli.
- **Önerilen en küçük düzeltme:** blocks/renderer.py 1034: _music_bed(track, cache_dir, trim) olarak çağırın. Mod değişiminde _load_manifest cache_dir'i zaten sildiği için ek temizlik gerekmez, ama kullanılmayan bed_*.wav dosyalarının birikmesine dikkat edin (çok kısa bir glob temizliği yeterli).

## render-12: 'final_4k.mp4' adı ve final_resolution ayarı yanıltıcı; belgeler kodla çelişiyor

- **Önem:** Düşük · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:145`
- **Ne oluyor:** Ayarlarda seçilen çözünürlük arayüzün 4K düğmesinde dikkate alınmıyor, dosya adı da gerçek çözünürlüğü söylemiyor.
- **Neden bekliyor:** Sunucu-10 ile aynı konu.
- **Önerilen en küçük düzeltme:** ui_server.py 413: final_resolution='2160p' kısmını kaldırın, yalnız draft_mode=False kalsın. HANDOFF.md:94'ü '.chapter_cache' olarak düzeltin. Dosya adını değiştirmek publish_kit, reels_maker ve ui_server'a dokunduğu için ayrı iş olarak bırakılmalı.

## render-9: Parlaklık ölçümü 'bir kez ölç' denmesine rağmen arayüzden her render'da yeniden yapılıyor

- **Önem:** Düşük · **Alan:** Render · **Durum:** açık
- **Yer:** `blocks/renderer.py:290`
- **Ne oluyor:** Her kliple ilgili parlaklık ölçümü kaydedilmediği için arayüzden yapılan her yeniden render'da tekrar tekrar ölçülüyor.
- **Neden bekliyor:** Boru hattı-15 ile aynı konu.
- **Önerilen en küçük düzeltme:** ui_server.py RENDER_SNIPPET: renderer.run'ın döndürdüğü index'i media_index.json'a atomik olarak yazın (tmp dosya + os.replace, encoding='utf-8'). Ya da renderer luma değerlerini outputs/.luma_cache.json'a _track_silence'daki yöntemle kaydetsin.

## sunucu-10: '4K Final' düğmesi ayarlardaki final çözünürlüğünü yok sayıyor

- **Önem:** Düşük · **Alan:** Sunucu · **Durum:** açık
- **Yer:** `ui_server.py:413`
- **Ne oluyor:** Ayarlardan final çözünürlüğü değiştirilse bile final düğmesi her zaman 4K üretiyor; ayar işe yaramıyor.
- **Neden bekliyor:** Düğmenin adı «4K Final». Ayarı bağlamak düğme metnini ve dosya adını da değiştirir; küçük ama görünür bir tasarım kararı.
- **Önerilen en küçük düzeltme:** RENDER_SNIPPET 413: `update(draft_mode=False)` + `setdefault('final_resolution','2160p')`. Düğme etiketini ayardan üret ya da olduğu gibi bırak.

## sunucu-11: scene-context'teki 'window' parametresi hemen eziliyor (ölü parametre)

- **Önem:** Düşük · **Alan:** Sunucu · **Durum:** açık
- **Yer:** `ui_server.py:664`
- **Ne oluyor:** Sahne çevresinde gösterilecek konuşma aralığı dışarıdan ayarlanabilir gibi görünüyor, ama değer bir satır sonra sabit 15 saniyeye çevrildiği için ayar hiç çalışmıyor.
- **Neden bekliyor:** Çalışmayan bir parametre, zararı yok. Temizlik işi.
- **Önerilen en küçük düzeltme:** ui_server.py: 664. satırı sil, imzadaki varsayılanı 15.0 yap.

## sunucu-12: İndirme adı tahmini, nokta içeren klasör adlarında yanlış klasörü seçiyor

- **Önem:** Düşük · **Alan:** Sunucu · **Durum:** kısmen
- **Yer:** `ui_server.py:1369`
- **Ne oluyor:** Klasör adında nokta varsa ('Kapadokya.2026' gibi), indirilen videonun adı proje adı yerine üst klasörün adıyla çıkıyor.
- **Neden bekliyor:** Adında nokta olan klasör artık doğru bulunuyor. Yeniden render ve Geri Al işleri seçili klasörü hâlâ unutturuyor; sonrasında klasör kayıtlı kliplerden tahmin ediliyor. Düzeltmesi tek satır, ama Yeni Proje akışıyla birlikte denenmeli.
- **Önerilen en küçük düzeltme:** ui_server.py _start_process: `if folder is not None: RUN.input_folder = folder`. _project_folder: `return common.parent if common and common.is_file() else common`.

## sunucu-13: Ölü alanlar ve kopyalanıp kaymış mantık: RUN.pipeline okunmuyor, sahne-id üretimi iki yerde farklı

- **Önem:** Düşük · **Alan:** Sunucu · **Durum:** açık
- **Yer:** `ui_server.py:396`
- **Ne oluyor:** Kodda hiç kullanılmayan değerler ve iki yerde birbirinden farklılaşmış aynı işlem var; ileride biri düzeltilip diğeri unutulursa hata çıkar.
- **Neden bekliyor:** Kod temizliği; davranışı değiştirmiyor.
- **Önerilen en küçük düzeltme:** ui_server.py: 396-397'yi ve RunState.pipeline'ı sil. scene_edit 862-865'i scene_split'teki döngüyle aynı yap (ya da ortak bir _next_scene_id fonksiyonu yaz).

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
- **Eski 4K dosyası.** `publish_kit.kit_video` yalnız süreyi karşılaştırır; aynı uzunlukta eski bir
  `final_4k.mp4` yine seçilir.
- **Giriş ve çıkış videosu zaman kayması.** `renderer` eksik `enabled` alanını açık sayar,
  `publish_kit.build_timeline` kapalı sayar. Ayar dosyasında alan eksikse bölüm zamanları kayar.
- **ffprobe eksikse.** `meme_library._duration` ve `renderer._duration` hâlâ yanıltıcı hata verir;
  `publish_kit` ve `reels_maker` düzeltildi.
- **Eksik videonun işareti yazılamadan kapanma.** `renderer` eksik sahneyle yazdığı finali önbellek
  kaydında işaretler. Video yerine konduktan sonra, kayıt yazılmadan program kapatılırsa o eksik
  video sonraki render'da tam sayılıp korunur.
- **Başlatılamayan iş Geri Al yedeğini götürür.** Başka klasöre geçişte eski plan arşive kopyalanır
  ve Geri Al yedeği silinir; iş hiç başlayamazsa (500) yedek geri gelmez. Plan arşivde durur.
- **macOS'ta büyük-küçük harf.** Klasör karşılaştırması harf duyarlıdır; aynı klasör farklı yazımla
  seçilirse başka proje sayılır ve plan arşive bir kopya daha alınır. Veri kaybı yok.
