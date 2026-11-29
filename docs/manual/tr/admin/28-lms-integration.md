# 28. LMS entegrasyonu

Menü: yönetim panelinde **LMS entegrasyonu > LMS platformları**, **Ders bağlantıları**, **Eşitleme günlükleri** (`LMS platformlarını, bağlantıları ve eşitlemeyi yönetme` yetkisi; varsayılan: Sistem Yöneticisi, Akademik İşler). Öğretim elemanları portaldaki **Verdiğim dersler** altındaki ve şube ayrıntısındaki LMS bağlantılarını ve not girişi ekranındaki **Puanları LMS üzerinden yükle** düğmesini kullanır. Yükleme, not girişiyle aynı koşullara tabidir (atanmış öğretim elemanı, not girişi aralığı içinde).

Geliştirici ayrıntıları (bağlayıcı yazma, API) [LMS entegrasyon kılavuzunda](../../../lms-integration-guide.md) yer alır.

## Ne nereye gider

| SIS → LMS | Ne zaman |
|---|---|
| Şube (ders oluşturma) + öğretim elemanları | Şube **yayımlandığında** ve `lms_sync` ile |
| Onaylanmış ders kaydı → derse kayıt | Ders kaydında, bekleme listesinden kayda almada veya personel ders kaydında hemen |
| Bırakma veya dersten çekilme → kayıt silme | Hemen |
| Tam mutabakat | Her gün 02:30'da (`lms_reconcile`, zamanlanmış görev `lms.reconcile`) |

| LMS → SIS | Ne zaman |
|---|---|
| Son puanlar (taslak) | Öğretim elemanı not girişi ekranında **Puanları LMS üzerinden yükle** düğmesine tıkladığında. Kaydetme ve gönderme öğretim elemanı tarafından yapılır |

Kesinleşmiş notlar LMS'e gönderilmez. Ders materyalleri, ödevler ve kısa sınavlar LMS'te bulunur.

## Platformlar

**LMS platformları** şu alanlara sahiptir: kod, ad (dil başına), sürücü, temel URL, kimlik bilgileri, seçenekler, etkin, sınıf listelerini eşitle, son puanları çek.

| Sürücü | Kimlik bilgileri | Zorunlu seçenekler |
|---|---|---|
| **Yok (yalnızca kayıt)** | Yok | Yok |
| **Moodle** | `token` (web hizmeti belirteci) | Yok (`category_id` ve diğerleri isteğe bağlı) |
| **Open edX** | `client_id`, `client_secret` | `org`, `studio_url` |
| **D2L Brightspace** | `client_id`, `private_key` (RSA özel anahtarı, PEM), isteğe bağlı `key_id` | `course_template_id`, `user_role_id`, `role_instructor`, `role_student` |
| **Blackboard Learn** | `key`, `secret` | Yok (`data_source_id` önerilir) |
| **Canvas LMS** | `token` (yönetici erişim belirteci) | Yok (`account_id` önerilir) |

- **Yok (yalnızca kayıt)** sürücüsü: hiçbir şey çağırmaz ve gönderilecek olanı kaydeder. Entegrasyondan önce akışı kontrol etmek veya tanıtım için kullanın. Demo verilerindeki `DEMO` platformu bunu kullanır.
- Diğer sürücüler ilgili LMS'in REST API'sini doğrudan çağırır. Dersler `{dönem}-{ders}-{şube}` koduyla oluşturulur. Kullanıcılar önce kurum e-postasıyla mevcut hesaplar arasında aranır ve yalnızca bulunamazsa oluşturulur.
- Her LMS'te yapılacak hazırlıklar (hizmet hesabı, yetkiler, belirteç verilmesi) ve seçeneklerin tam listesi [LMS entegrasyon kılavuzunun](../../../lms-integration-guide.md#5-내장-커넥터와-플랫폼별-설정) 5. bölümündedir.
- **D2L Brightspace** özel anahtarla imzalayarak kimlik doğrular. Uygulamayı Brightspace'e kaydederken JWKS URL olarak `https://{bu sistemin adresi}/lms/{platform kodu}/jwks.json` girin. Bu adres ancak platform kaydedildikten sonra açılır.
- **Kimlik bilgileri** her satıra bir `key=value` olacak şekilde yazılır (örn. `token=...`). Şifrelenmiş olarak saklanır ve hiçbir zaman geri gösterilmez. Düzenlemede alanı boş bırakmak saklanan değerleri korur. Veri değişikliği geçmişi de değerleri tutmaz.
  - D2L'nin `private_key` (PEM) değeri gibi çok satırlı değerleri tek satır olarak yapıştırın (`private_key=-----BEGIN PRIVATE KEY----- MIIE... -----END PRIVATE KEY-----`). Satır sonlarını sistem geri getirir.
- **Seçenekler** de her satıra bir `key=value` olacak şekilde yazılır (örn. `role_student=110`). Gizli olmadıkları için düzenleme ekranında yeniden gösterilir. Evet/hayır değerleri `true`/`false` olarak yazılır.
- **Etkin** açıldığında bundan sonra şube yayımlamaları ve ders kaydı değişiklikleri hemen aktarılır ve platform gece mutabakatına dahil edilir. Açmadan önce bir test ortamında tek bir şubeyle **Yeniden eşitle** işlemini denemeniz önerilir.

## Ders bağlantıları ve eşitleme günlükleri

- **Ders bağlantıları**: hangi şubenin hangi platform dersine (kimlik, URL) bağlı olduğu, durum (Beklemede/Bağlandı/Başarısız), son eşitleme ve hata. Platform, durum ve döneme göre süzgeçler; ders koduna göre arama. Satır işlemi **Yeniden eşitle** (bir onay sayfasıyla) şubeyi, öğretim elemanlarını ve sınıf listesini yeniden gönderir.
- **Eşitleme günlükleri**: adım başına sonuç ve mesaj (ders, üye ekleme ve çıkarma, puanları çekme, teslim edilen puanlar, mutabakat). Bir hatanın nedenini burada arayın. Bir satırı açmak başlangıç ve bitiş zamanlarını ve içeriği (payload) gösterir.
- Komutlar: `uv run manage.py lms_sync {platform} --term={term}` (tam gönderim, `--dry-run`), `uv run manage.py lms_reconcile` (mutabakat). Bkz. [işletim komutları](../operations/commands.md#lms-entegrasyonu-aşama-12).

## Portal

- Platform ders bağlantısı, öğrenciler ve öğretim elemanları için ders ayrıntısında ve öğretim elemanının **Verdiğim dersler** listesinde gösterilir (**LMS** sütunu; yalnızca bağlı şubeler).
- Not girişi: platformda **Son puanları çek** açık ve şube bağlıysa **Puanları LMS üzerinden yükle** düğmesi görünür. Yalnızca puan sütununu doldurur ve kaydetmez.

## Entegrasyon API'si

Bir API (`/api/v1/lms/platforms/...`), sonuçları sonradan bildiren veya puanlarını kendileri gönderen platformlara hizmet eder. Yalnızca `LMS platformlarını, bağlantıları ve eşitlemeyi yönetme` yetkisine sahip ayrı bir entegrasyon hesabı oluşturun; bir operatör onun belirtecini `uv run manage.py api_issue_token {email} --days=365` ile düzenler ve platformun yöneticisine iletir. Belirteç yalnızca bir kez, düzenlendiğinde gösterilir. `api_revoke_tokens` onu iptal eder. Düzenleme ve iptal denetim günlüğüne kaydedilir.

- Puan teslimi (`.../scores/`) ile alınan puanlar da kaydedilmez. Öğretim elemanı **Puanları LMS üzerinden yükle** düğmesine tıkladığında alınan en son puanlar formu taslak olarak doldurur.
- Eşitleme sonuçları (`.../sync-results/`) **Eşitleme günlükleri** içinde saklanır ve ders sonuçları **Ders bağlantıları** içindeki durumu değiştirir.

## Sık sorulan sorular

- **Bir öğrenci LMS'te eksik.** Eşitlenebilmesi için öğrencinin bir hesabı (kullanıcı) olması gerekir. Hesabı yoksa davet edin ([bölüm 14](14-merge-and-invitations.md)); bir sonraki mutabakat onu ekler.
- **Bir eşitleme başarısız durumda kalıyor.** Eşitleme günlüğündeki mesajı okuyun.
  - `Credential [...] is missing` veya `Option [...] is missing` ise o kimlik bilgisini veya seçeneği girin.
  - `HTTP 401` veya `403` ise belirtecin süresi dolmuştur ya da yetki yetersizdir.
  - Değerleri düzelttikten sonra **Yeniden eşitle** işlemini yapın.
- **Öğrencinin ders kaydı iptal edildi ama Canvas'ta hâlâ duruyor.** Canvas varsayılan olarak kaydı "sonlandırır" (conclude) ve puanları saklar. Kaydı sonlandırılan öğrenciler ders listesinden çıkar. Kaydı tamamen silmek için `unenroll_task=delete` seçeneğini kullanın.
- **Platform değiştirdik.** Yeni platformu oluşturun ve eskisinin Etkin ayarını kapatın. Bağlantılar her platform için ayrı oluşturulur.

## Bu kurulumdaki ekranlar

Ekranlar ve özellikler özgün sistemdekilerle (Filament, Livewire) aynıdır; bazı etkileşimler farklıdır.

- Kimlik bilgileri, özgün sistemdeki anahtar/değer tablosu yerine bir metin alanına `key=value` satırları olarak girilir. Hatalı satırlar satır numaralarıyla reddedilir.
- Seçenekler de özgün sistemdeki anahtar/değer tablosu yerine bir metin alanına `key=value` satırları olarak girilir.
- **Yeniden eşitle** bir onay sayfasından geçer. Bağlayıcı hataları (eksik ayarlar, bir platform kesintisi) "Eşitleme başarısız: ..." mesajı olarak görünür ve ders bağlantısı Başarısız olur (özgün sistem bir hata sayfası gösteriyordu).
- Eşitleme günlükleri salt okunurdur. Bir satırı açmak içeriği JSON olarak gösterir.
- Not girişi ekranındaki **Puanları LMS üzerinden yükle**, tablonun altındaki düğme satırındadır. Sayfayı yalnızca puan alanları değiştirilmiş olarak, zaten yazılmış olanları koruyarak yeniden gösterir. **Taslağı kaydet** düğmesine basılana kadar hiçbir şey kaydedilmez.
- Entegrasyon API'si ve belirteç komutları (`api_issue_token`, `api_revoke_tokens`) bu kurulumda yenidir (özgün sistemde API yoktu).

[Yönetici kılavuzu içindekiler](README.md)
