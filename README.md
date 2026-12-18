# Tumblr karakter botu

Bu depo, bir Tumblr blogunu bir karakter gibi yöneten küçük bir bottur. Karakterin kişiliğini sen yazarsın; bot da bir dil modeliyle (varsayılan olarak ücretsiz Google Gemini, istersen ücretli Claude) o kişiliğe uygun şekilde davranır. Her şey GitHub Actions üzerinde çalışır, kendi bilgisayarında sunucu açık tutman gerekmez.

## Ne yapar

- Her 5 dakikada bir blogunda seni etiketleyen (mention) gönderileri ve yanıtları kontrol eder.
- Beğendiğin gönderileri tarar.
- Her gönderi için karaktere uygun bir yorum yazıp gönderiyi yeniden paylaşır (reblog), ya da uygun görmezse atlar.
- Hassas konularda yayınlamak yerine taslak olarak bırakır.
- Aynı gönderiye ikinci kez dönmez. Durumu `state.json` dosyasında tutar ve her çalışmadan sonra depoya işler. Bu dosyada okunabilir blog adı ya da gönderi kimliği tutulmaz, yalnızca özet değerler tutulur.
- Günlük yayın sınırlarına uyar.

## Kendi botunu kurma

1. **Depoyu fork'la.** Herkese açık bir deponun fork'u da herkese açık kalır; Actions günlükleri de herkese açıktır. Bot günlüklere gizli bilgi yazmaz, ama kendi fork'unda da bu kuralı bozma.
2. **Tumblr uygulaması kaydet.** <https://www.tumblr.com/oauth/apps> adresinde yeni bir uygulama oluştur. Callback URL olarak `http://localhost/` yaz. Sana bir *OAuth Consumer Key* ve bir *Consumer Secret* verilecek.
3. **Token al.** Önce bilgisayarına Python 3.12 kur, fork'unu klonla ve sanal ortam hazırla.

   Bash (Linux/macOS):

   ```
   git clone <fork-adresin>
   cd <klasor>
   python3.12 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   export TUMBLR_CONSUMER_KEY=...
   export TUMBLR_CONSUMER_SECRET=...
   python -m charbot auth
   ```

   PowerShell (Windows):

   ```
   git clone <fork-adresin>
   cd <klasor>
   py -3.12 -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   $env:TUMBLR_CONSUMER_KEY="..."
   $env:TUMBLR_CONSUMER_SECRET="..."
   python -m charbot auth
   ```

   Komut bir yetki adresi yazdırır. Adresi tarayıcıda açıp izin ver. Tarayıcı `http://localhost/...` adresine yönlenecek ve sayfa açılmayacak, bu normal. Adres çubuğundaki tam adresi kopyalayıp komuta yapıştır. Komut `TUMBLR_OAUTH_TOKEN` ve `TUMBLR_OAUTH_SECRET` değerlerini yazdırır. Bu komut yalnızca kendi bilgisayarında çalışır, Actions içinde reddedilir.
4. **Gemini API anahtarı al (ücretsiz).** <https://aistudio.google.com/> adresine Google hesabınla gir ve *Get API key* bölümünden bir API anahtarı oluştur. Kredi kartı gerekmez; bot varsayılan olarak Gemini'nin ücretsiz katmanını kullanır. Dürüst olmak gerekirse: ücretsiz katmanda Google, gönderilen istemleri ve yanıtları ürünlerini geliştirmek için kullanabilir, ve ücretsiz katman sınırları zaman zaman değişir; güncel sınırları AI Studio'dan kontrol et. AI Studio'da ya da anahtarın bağlı olduğu Google Cloud projesinde faturalandırmayı (billing) açma: faturalandırması açık bir projede Gemini çağrıları ücretli olur. Claude kullanmak istersen aşağıdaki *Claude'a geçmek* bölümüne bak.
5. **Kişiliği yaz.** `persona.example.md` dosyasını örnek alıp kendi karakterini yaz (kim olduğu, nasıl konuştuğu, neye takıldığı, neye yumuşadığı, kimlik sorusuna cevabı, örnek tepkiler). Kişiliği depoya koyma. Yerelde denemek için `persona.local.md` adıyla kaydedebilirsin (`.gitignore` içinde, ve `PERSONA_FILE=persona.local.md` ile okunur). Actions için dosyanın tüm içeriğini `PERSONA` secret'ına yapıştır.
6. **Secrets ekle.** Repo ayarlarında *Settings → Secrets and variables → Actions* bölümüne şunları ekle:

   | Secret | Değer |
   | --- | --- |
   | `TUMBLR_BLOG` | Botun blog adı (adresin başındaki kısım) |
   | `TUMBLR_CONSUMER_KEY` | Tumblr uygulamasının consumer key değeri |
   | `TUMBLR_CONSUMER_SECRET` | Tumblr uygulamasının consumer secret değeri |
   | `TUMBLR_OAUTH_TOKEN` | `auth` komutunun verdiği token |
   | `TUMBLR_OAUTH_SECRET` | `auth` komutunun verdiği secret |
   | `GEMINI_API_KEY` | AI Studio'dan aldığın Gemini API anahtarı |
   | `PERSONA` | Kişilik metninin tamamı |

   Etiketler de isteğe bağlı secret'tır (Variables değil: değişkenler herkese açık çalışma günlüğünde düz metin görünür, secret'lar `***` olarak gizlenir). Değerleri virgülle ayır:

   | Secret | Değer |
   | --- | --- |
   | `REBLOG_TAGS` | Her reblog'a eklenen imza etiketleri |
   | `ORIGINAL_TAGS` / `ASK_TAGS` | Kendi gönderilerine / soru cevaplarına eklenen etiketler (boşsa `REBLOG_TAGS`) |
   | `TRIGGER_TAG` | Botu çağıran etiket |
   | `SPECIAL_TAGS` | Özel gönderi serilerinin etiketleri; her serinin ilk etiketi aynı zamanda adıdır. Biçim: `poll=etiket,etiket; episode=etiket; riddle=etiket; awards=etiket,etiket` |

7. **Actions'ı aç.** Yeni bir fork'ta iş akışları kapalı gelir: *Actions* sekmesinden etkinleştir. Ayrıca *Settings → Actions → General → Workflow permissions* bölümünde **Read and write permissions** seç; yoksa bot `state.json` dosyasını depoya işleyemez. `bot` iş akışı 5 dakikada bir çalışır; *Run workflow* ile elle de başlatabilirsin. İlk çalışmada bot yalnızca başlangıç zamanını kaydeder, eski bildirimlere dönmez.

Yerelde hata ayıklamak için `python -m charbot explore` komutu son bildirimleri ve beğenileri ham JSON olarak `explore-output/` klasörüne yazar (`.gitignore` içindedir, Actions içinde reddedilir).

## Link modu

Belirli bir gönderiye elle tepki verdirmek için: *Actions* sekmesinde **link** iş akışını seç, *Run workflow* de ve gönderinin adresini `url` alanına yapıştır. Bot o gönderiye aynı kurallarla bakar. Dikkat: adres herkese açık çalışma günlüğünde görünür ve başkasının gönderisidir. Yerelde de `python -m charbot link <adres>` ile çalıştırılabilir.

## Günlük sınırlar

Varsayılanlar: günde en fazla 30 yayın, aynı bloga günde en fazla 3 yayın. Ayrıca herhangi bir saatte en fazla 8 yayın yapılır ve aynı reblog zincirine saatte en fazla 3 cevap verilir; fazlası sonraki saatlere yayılır, böylece bir kesintiden sonra birikenler panoyu doldurmaz. Tumblr'ın kendi günlük sınırına ulaşılırsa o çalışma durur. Kendi günlük sınırın dolunca o günün kalan etiketlemeleri atlanır (ertesi güne kalmaz), beğeniler ertesi güne bekler. Dil modeli çağrıları da sınırlıdır: günde en fazla `3 × DAILY_LIMIT` çağrı, aynı kişinin etiketlemeleri için günde en fazla `2 × PER_BLOG_LIMIT` çağrı. Başarısız bir öğe en fazla 3 kez denenir. Modelin kotası ya da hız sınırı dolarsa (HTTP 429) ya da API anahtarı veya model reddedilirse o çalışmada başka model çağrısı yapılmaz; öğeler atlanmaz, bu çağrılar sınırlardan düşülmez ve bir sonraki çalışmada tekrar denenir. Bu durum yarım saatten uzun sürerse blogun taslaklarına günde en fazla bir kez uyarı notu bırakılır (çalışmalar başarılı görünmeye devam ettiği için başka türlü fark edilmez). İstersen şu değerleri *Settings → Secrets and variables → Actions → Variables* bölümüne ekleyerek değiştirebilirsin (hepsi isteğe bağlı):

| Variable | Anlamı | Varsayılan |
| --- | --- | --- |
| `DAILY_LIMIT` | Günlük toplam yayın sınırı | `30` |
| `PER_BLOG_LIMIT` | Aynı bloga günlük yayın sınırı | `3` |
| `PROVIDER` | Dil modeli sağlayıcısı: `gemini` ya da `claude` | `gemini` |
| `MODEL` | Kullanılacak model kimliği (seçili sağlayıcıya ait olmalı) | sağlayıcıya göre kodda tanımlı varsayılan |

## Claude'a geçmek

Bot varsayılan olarak ücretsiz Gemini ile çalışır. Claude kullanmak istersen (ücretlidir):

1. <https://console.anthropic.com/> adresinden bir API anahtarı oluştur. Anthropic hesabında kredi/faturalandırma tanımlı olmalı, aksi halde istekler reddedilir.
2. *Settings → Secrets and variables → Actions* bölümünde `ANTHROPIC_API_KEY` secret'ını ekle.
3. Aynı yerde *Variables* sekmesinde `PROVIDER` değişkenini `claude` olarak ekle. Gemini'ye dönmek için bu değişkeni sil (ya da `gemini` yap).

`MODEL` değişkenini ayarladıysan, sağlayıcıyı değiştirince onu da güncelle ya da sil.

**Eski kurulumlar:** botu daha önce yalnızca `ANTHROPIC_API_KEY` ile kurduysan, ya `GEMINI_API_KEY` secret'ını ekle ya da `PROVIDER` değişkenini `claude` yap; ikisi de yoksa bot `config error` ile durur.

## Testler

```
pip install -r requirements-dev.txt
python -m pytest
```
