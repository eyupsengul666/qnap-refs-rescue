# qnap-refs-rescue

ReFS ile biçimlendirilmiş bir QNAP iSCSI LUN'unu Windows açmıyorsa, içindeki dosyaları
kurtarmak için yazıldı.

[English](README.md)

Tipik senaryo: QNAP bir blok LUN sunar, Windows bunu ReFS ile biçimlendirir, Veeam de
yedek deposu olarak kullanır. Bir gün birim RAW görünür ve Windows olay günlüğünde şuna
benzer kayıtlar çıkar:

    ReFS  133  Dosya sistemi bir sağlama toplamı hatası algıladı ve bunu düzeltemedi.
               Dosyanın veya klasörün adı: "Schema Table".
    ReFS  135  E: birimi ReFS olarak biçimlendirildi, ancak ReFS birimi bağlayamadı

Bu aracın yazılmasına neden olan olayda yaklaşık 232.000 meta veri sayfasından yalnızca
6'sı bozuktu. Hiçbiri dosyaları okumak için gerekli değildi, ama Windows ilkinde
vazgeçiyor. Bu araç gerekmeyeni atlar, gerisini okur.

Linux'ta, doğrudan NAS diski üzerinde çalışır:

    disk bölümü > md RAID1 > LVM > QNAP thin pool > LUN > GPT > ReFS > dosyalar

QNAP kendine özgü segment türleri kullandığı için standart LVM bu birim grubunu açamaz. Bu
yüzden katmanları da bu araç çözer. NAS cihazı ya da ek çekirdek modülü gerekmez.

## Nasıl davranır

- Diski salt okunur açar, diske hiçbir şey yazmaz.
- ReFS meta verisini yalnızca CRC64'ü tutuyorsa kullanır. Tanımadığı düzenleri reddeder.
- Tam okunamayan dosya ve klasörleri `map`, `verify`, bağlanan klasör ve kopyalama betiği
  bildirir.
- Bütünlük akışı (integrity stream) açık dosyalarda her 16 KiB'lık blok Windows'un kaydettiği
  checksum ile karşılaştırılır. Veeam bunu `.vbk` ve `.vib` için açar. Checksum tutmazsa okuma
  hatası döner. `.vbm` gibi dosyalarda karşılaştıracak checksum yoktur.

## Durum

**Windows'un açamadığı bir birimden 193 yedek dosyasının 193'ü, toplam 14,18 TB (12,90 TiB),
kurtarıldı.** Dosyaların listesi (adları gizlenmiş hâliyle), neyin denetlenip neyin
denetlenmediği: [docs/recovered-files.md](docs/recovered-files.md) (İngilizce).

Bu 20 TB'lık tek bir diskti (ReFS 3.14, 64K küme) ve araç başka gerçek diskte denenmedi.
Dosyaların tamamı bu kodun prototipiyle, hiç checksum hatası olmadan kopyalandı. Bu kod
dosyaların her kümesini diskte aynı yerde buluyor. Bu kodla, dosyalar için gereken meta
verinin tamamı ve her `.vbk` ve `.vib` dosyasından örnekler doğrulandı. 18 GiB ve 54 GiB'lık
iki tam yedek de baştan sona hatasız okundu.

Geri yükleme testi, Aralık 2026: 54 GiB'lık bir tam yedek (`.vbk` ve `.vbm`) diskten
kopyalandı ve bayt bayt karşılaştırıldı. Veeam yedeği geri yükledi, sanal makine açıldı ve
sorunsuz çalıştı. Bu kopya prototiple alındı; bu kod aynı dosyayı bayt bayt aynı
veriyor. Bir yedeğin açılması diğerlerini kanıtlamaz, kendi yedeklerinizi ayrıca deneyin.

Sizin diskiniz farklıysa aracın hata verip durması gerekir. O durumda `scan` çıktısıyla
birlikte bir issue açın.

Desteklenmeyenler:

- 64K dışındaki küme boyutları ve 3.x dışındaki ReFS sürümleri (yalnızca 3.14 denendi)
- birden fazla RAID grubuna yayılan havuzlar, birden fazla etkin katmanı olan Qtier havuzları
- dosya tabanlı LUN'lar, şifreli birim veya LUN'lar, 4K sektörlü LUN'lar
- seyrek (sparse) dosyalar, extent listesi dosya kaydının içinde duran checksum'lı dosyalar
- alternatif veri akışları; bunlar uyarı verilmeden atlanır
- sembolik bağlantılar ve junction'lar; elimizde örnek yoktu, boş dosya gibi görünebilirler
- silinmiş dosyaları geri getirme

RAID5/6 diskleri önce birleştirilmelidir, örneğin
`sudo mdadm --assemble --readonly /dev/md/rescue /dev/sdA3 /dev/sdB3 /dev/sdC3`. Sonra
araca md aygıtı verilir. Asıl disklerde `--force` veya `--create` kullanmayın. Bu yol
gerçek donanımda denenmedi.

## Başlamadan önce

- Diski NAS'a geri takmayın.
- Diski bilgisayara takmadan **önce** yazma korumasını hazırlayın. Adımlar kurtarma
  rehberinde.
- RAID1'de iki diski karşılaştırın:
  `sudo mdadm --examine /dev/sdX3 | grep -E 'Update Time|Events'`. Events değeri yüksek
  olanı kullanın. Diziden aylar önce düşmüş bir disk sağlam görünür ama son yedekler onda
  yoktur.
- Windows'un "başlat", "biçimlendir" veya "onar" önerilerini kabul etmeyin.
- Yeriniz varsa önce diskin kopyasını alın, kopya üzerinde çalışın.

Ayrıntılar: [docs/recovery-guide.md](docs/recovery-guide.md) (İngilizce).

## Kurulum

Debian veya Ubuntu, Python 3.9 ya da üstü:

    sudo apt install git build-essential pkg-config libfuse3-dev fuse3 rsync
    git clone https://github.com/eyupsengul666/qnap-refs-rescue.git
    cd qnap-refs-rescue
    make
    make test

Aşağıdaki komutlar bu klasörde çalıştırılır. `mdadm` yalnızca RAID1 disklerini karşılaştırmak
veya RAID5/6 birleştirmek için gerekir. Güvenli kurulumu kurtarma rehberinde anlatılıyor.

## Kullanım

Kurtarma rehberi diskin takılmadan önce nasıl korunacağını anlatır. En azından şimdi
yazmaya kapatın. Bu kilit yeniden başlatınca veya diski söküp takınca kalkar:

    lsblk -o NAME,SIZE,RO,MODEL,SERIAL
    sudo blockdev --setro /dev/sdX /dev/sdX?

İçinde ne olduğuna bakın. Diskin tamamını ya da büyük veri bölümünü (genelde 3 numara)
verebilirsiniz:

    sudo python3 -m qnaprefs scan /dev/sdX

Dosyaların haritasını çıkarın. 13 TiB yedek için iki dakika sürdü:

    sudo python3 -m qnaprefs map /dev/sdX -o ~/lunmap

`scan` ReFS içeren birden fazla LUN gösteriyorsa `--lun AD` ile seçin. Dosyaları bağlayın:

    sudo mkdir -p /mnt/lun
    sudo build/refsmapfs /dev/sdX ~/lunmap /mnt/lun -o allow_other

`refsmapfs` ve `verify` komutlarına, `map` komutuna verdiğiniz aygıtın aynısını verin.
`allow_other` ile bu makinedeki her kullanıcı yedekleri okuyabilir.

Kopyalayın. Önce hedef yazılır ve hedef klasör var olmalıdır:

    bash tools/verified-copy.sh /media/hedef /mnt/lun/Backups/BirJob

Betik sonunda kopyayı kaynakla bayt bayt karşılaştırır. O ana kadar dosyanın adı
`AD.unverified` olur. Zaten var olan dosyalar karşılaştırılır, asla değiştirilmez.
Kesilirse aynı komutu yeniden çalıştırın. Önce var olan dosyaları karşılaştırır, bu da
büyük yedeklerde zaman alır. Yalnızca sondaki `ALL OK` başarı demektir. Günlük dosyası
`verified-copy.log` hedef klasöre yazılır.

Terabaytlarca veriyi kopyalamadan önce en küçük tam yedeği kopyalayıp geri yüklemeyi
deneyin.

İş bitince: `sudo fusermount3 -u /mnt/lun`

### Diğer komutlar

    sudo python3 -m qnaprefs verify AYGIT HARITA [--sample N] [--match KALIP]

Dosya verisini bağlamadan denetler ve checksum'ı olmayan dosyaları listeler. `--sample`
verilmezse her şeyi okur. Kalıp yolun tamamıyla karşılaştırılır, örneğin
`--match '*/ad.vbk'`.

    sudo python3 -m qnaprefs dmtable /dev/sdX3 LV | sudo dmsetup create --readonly lun
    sudo losetup --read-only --partscan --show --find /dev/mapper/lun

Başka yazılımlarla denemek için LUN'u ve bölümlerini blok aygıtı olarak sunar. LUN'da NTFS
veya başka bir şey olsa da çalışır. `-o ro` ile bağlayın. `dmtable` diskin tamamını veya
imaj dosyasını değil, veri bölümünü ya da md aygıtını ister. `LV`, `scan` çıktısındaki addır.
Aygıtları kaldırmak için `losetup` komutunun yazdığı adı kullanın:

    sudo losetup -d /dev/loopN
    sudo dmsetup remove lun

`qnaprefs` çıkış kodları: sorun yoksa 0, hata varsa 1, hasar bulunduysa 2.
Yanlış kullanım da 2 verir.

**Yer hesabı:** Veeam, ReFS'te blokları dosyalar arasında paylaştırır. NTFS veya ext4'e
kopyalanan dosyalar tam boyutları kadar yer kaplar. Toplamı `map` komutu yazar.

Diskteki yapılar: [docs/format-notes.md](docs/format-notes.md) (İngilizce).

## Kaynaklar: neyi nereden aldık

Bu proje, Erik Larsson'ın [openrefs](https://github.com/unsound/openrefs) projesine çok
şey borçlu. openrefs'in fork'u değil, ama openrefs olmadan yazılamazdı.

| proje | ondan alınan |
|-------|--------------|
| openrefs (GPL-2.0 veya sonrası) | ReFS bilgisi. Kaynak kodunu, özellikle `librefs/node.c` dosyasını okuduk ve ilk denemeleri onunla yaptık. Birime nasıl girileceğini (superblock, checkpoint, container tablosu, btree düğümleri) oradan öğrendik. |
| Linux dm-thin (GPL-2.0) | Thin pool meta verisinin biçimi: btree yapısı, eşleme değerleri, checksum sabitleri. |
| LVM2, mdadm | LVM etiketinin, metin meta verisinin ve RAID superblock'unun diskteki düzeni. |
| [libfuse](https://github.com/libfuse/libfuse) (kütüphane: LGPL-2.1) | `refsmapfs` bunu kütüphane olarak kullanır. |

Derlemek için bir C derleyicisi gerekir. `verified-copy.sh` da rsync ve cmp kullanır.

Kendi diskimizde çözüp diskteki checksum'larla doğruladıklarımız:

- QNAP thin meta verisinin dm-thin'den farkları
- biçim notlarında anlatılan container adres kuralı
- extent kayıtlarındaki 16 KiB'lık checksum'ların düzeni ve kısaltılan extent'lerin eski
  kayıt boyutunu koruması

openrefs'ten kaynak kod kopyalanmadı. `d04c86b` sürümüyle satır satır karşılaştırmada ortak
çıkanlar yalnızca `#include` satırları, `int main(int argc, char **argv)` ve `return 0;` ya da
`struct stat st;` gibi her C programında geçen kısa satırlar oldu. Böyle bir karşılaştırma
alınan fikirleri gösteremez. Onlar yukarıdaki tabloda yazıyor.

### Neden fork değil

İşe openrefs ile başladık ve yerel bir kopyasını yamaladık:

1. `d04c86b` sürümü bu birimi açamadı. Diskteki checkpoint düzeninden daha yenisini
   bekliyordu.
2. Bunu yamalayınca dosyalar listelendi, ama birçoğunun verisi yanlış ya da eksikti. Adres
   çevirisini birkaç kez yamaladık. Bu yamaların bir kısmı tahmindi ve yanlış çıktı. Bu
   yolla kopyalanan yedeklerin adı ve boyutu doğru, içeriği bozuktu.
3. Bize gereken, bir dosya sistemi sürücüsünden daha dar bir şeydi: her sayfayı ve bloğu
   checksum'ıyla karşılaştırmak, şüpheli veri vermek yerine hata döndürmek. Küçük ve ayrı
   bir okuyucuyu doğrulamak, büyük bir kod tabanını değiştirmeyi sürdürmekten daha kolaydı.
   openrefs QNAP katmanlarıyla da ilgilenmez, zaten onun işi değil.

İkinci madde, tek bir hasarlı diskte bizim yamaladığımız kopyayı anlatıyor. openrefs
hakkında bir hüküm değildir. Yamalar openrefs'e gönderilmedi.

## Alternatifler

- [openrefs](https://github.com/unsound/openrefs), genel bir ReFS sürücüsüdür ve ReFS'in
  çok daha büyük bir bölümünü destekler.
- Ticari kurtarma yazılımları ReFS ve QNAP destekler. Bazıları ödeme yapmadan dosyaları
  listelemenize izin verir.

## Lisans

Copyright (C) 2026 qnap-refs-rescue contributors

GPL-2.0 veya sonrası, openrefs ile aynı. Metni: [LICENSE](LICENSE).

Hiçbir garanti verilmez. Veri yeri doldurulamaz ve tek kopyaysa önce profesyonel
bir veri kurtarma hizmetini düşünün.

QNAP, Microsoft veya Veeam ile bir bağlantısı yoktur.
