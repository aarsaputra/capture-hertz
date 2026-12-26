[English](README.md) | [Bahasa Indonesia](README_ID.md)

# Capture Hertz

Aplikasi CLI/TUI ringan untuk mendeteksi sinyal frekuensi rendah, memantau spektrum FFT *dual-window* secara *real-time*, uji aktif *lock-in*, dan mencatat log JSONL melalui probe **jack audio 3,5 mm**. Dirancang untuk eksperimen sinyal fisik di rentang `20 Hz – 24 kHz`: **medan listrik AC 50/60 Hz**, **kebocoran EMI perangkat elektronik jarak dekat**, **sinyal audio/radio DTMF & CTCSS**, **Kode Morse (CW)**, **pulsa remote IR**, **putaran RPM tachometer**, serta **uji stimulus–respons TRRS**.

- **Platform utama yang telah diuji:** Linux (PipeWire / PulseAudio / ALSA, teruji langsung di Kali Linux pada hardware Realtek ALC257).
- **Dukungan PortAudio lintas platform:** macOS dan Windows didukung melalui `sounddevice` / PortAudio dengan *fallback sample rate* otomatis (deteksi perpindahan port jack di macOS/Windows memakai heuristik nama perangkat dan belum diuji langsung pada perangkat fisik macOS/Windows).

> **PERINGATAN KEAMANAN:**
> **JANGAN PERNAH** menyentuhkan ujung kawat tembaga langsung ke stopkontak listrik atau tegangan tinggi (`110V / 220V`)! Port mic/line komputer hanya aman untuk sinyal tegangan rendah (`< 1–2 V RMS`). Selalu gunakan sentuhan jari, induksi jarak dekat tanpa kontak listrik, atau rangkaian resistor pembagi tegangan saat menghubungkan output audio/radio luar.

---

## Fitur Utama

1. **Deteksi Jack 3,5 mm & Perangkat Input (`check`):**
   - Menampilkan semua perangkat input audio beserta *sample rate* yang didukung (`44100`, `48000`, `88200`, `96000`, `192000 Hz`).
   - Di Linux (PipeWire/PulseAudio), membaca `pactl get-default-source` dan `pactl list sources` untuk membedakan **External Mic / Jack** (`analog-input-mic`, `front-mic`, `rear-mic`, `headset-mic`) vs **Internal Mic**, serta memberi peringatan bila filter *noise suppression* / *echo cancellation* aktif pada source utama.
2. **Monitor FFT *Dual-Window* Real-Time (`monitor`):**
   - **Antarmuka 2 Bahasa (`--lang en` / `--lang id`):** Bahasa Inggris & Indonesia penuh di seluruh subcommand dan menu interaktif.
   - **Arsitektur DSP *Dual-Window*:**
     - **Blok pendek (`4096` sampel = `85,3 ms` @ `48 kHz`):** Menggerakkan Level Meter RMS/Peak, puncak `>= 300 Hz`, dekoder DTMF (dengan cek *twist* ITU-T Q.24), dan bar spektrum (jarak bin `11,72 Hz`, lebar `-3 dB` Hann `~16,9 Hz` / *null-to-null* `46,9 Hz`, *zero-padding* `32768` titik = jarak bin `1,46 Hz`).
     - **Jendela bergulir frekuensi rendah (`--lf-window 1.0`, `>= 1,0 detik`):** Menggerakkan analisis `< 300 Hz` (lebar `-3 dB` Hann `~1,4 Hz`, *zero-padding* `262144` titik = jarak bin `0,183 Hz`; interpolasi parabolik 3-bin log-dB tanpa padding untuk estimasi CTCSS presisi `< 0,1 Hz`).
   - **Penerjemah Sinyal Otomatis & Catatan Sesi Bebas *Race Condition*:**
     - `PLN_HUM` — Medan Listrik AC / Dengungan PLN (`50 Hz` atau `60 Hz` via `--mains-freq 50|60`, beserta harmonik ke-2 & ke-3)
     - `EMI_LEAKAGE` — Kebocoran Elektromagnetik Perangkat (`20 Hz – 24 kHz`)
     - `DTMF_SIGNAL` — Dekoder tombol keypad `0–9, *, #, A–D` beserta riwayat digit dan penjaga *twist*/harmonik
     - `CTCSS_TONE` — Dekoder **39 nada sub-audio CTCSS** (`67,0 – 254,1 Hz`: 38 nada standar EIA/TIA-603 ditambah `254,1 Hz`) yang tetap bekerja walau ada suara bicara `300–3000 Hz` yang lebih keras, dilengkapi penolakan deret harmonik vokal (`2f/3f`) dan uji persistensi lintas blok
     - `AUDIO_TONE` — Nada tunggal stabil / CW / Morse
     - `IDLE` — Sunyi / noise latar
   - **Mode *Baseline / Differential EMI* (`--baseline [DETIK]`):** Mengkalibrasi spektrum latar ruangan (`2,0 detik` default) lalu menyorot lonjakan `+Δ dB` di atas baseline (`>= 300 Hz`)—otomatis menampakkan bocoran EMI perangkat baru meskipun ruangan didominasi dengungan statis `50/60 Hz`.
   - **Dekoder Domain Waktu *Live* & Offline (`--decode-pulses` & `analyze`):**
     - **Kode Morse (CW):** Mendeteksi frekuensi pembawa (`280–4000 Hz`), demodulasi kuadratur *chunked* $O(N)$ berbasis `cumsum`, dan menerjemahkan subset **ITU-R M.1677-1** (huruf, angka, tanda baca umum).
     - **Remote Inframerah (IR):** Mendekode protokol **NEC (32-bit + repeat)** dan **Sony SIRC (12/15/20-bit)** menggunakan **rekonstruksi tepi derivatif Schmitt-trigger** (mengatasi peluruhan tegangan/*RC droop* akibat *AC-coupling* `20–160 Hz` pada port audio 3,5 mm) dalam jendela terukur 4 detik.
   - **Tachometer RPM Opsional (`--rpm PULSA_PER_PUTARAN`):** Menampilkan konversi putaran (`Hz × 60 / PPR`) hanya saat diaktifkan.
3. **Uji Aktif Stimulus–Respons *Lock-In* TRRS (`probe`):**
   - Terinspirasi dari sensor akustik jack 3,5 mm pada jurnal `PMC9203539`, memancarkan nada uji atau sapuan frekuensi (default `226 Hz`, atau `--sweep 100,226,500,1000,2000,4000`) lewat Speaker Kiri/Kanan (`Tip/Ring 1`) sambil mengukur level RX, **redaman/gain (`dB`), fase (`°`), dan SNR bertanda (`dB`)** secara *quadrature lock-in* di jalur mono `Mic` (`Sleeve`), dengan opsi `--in-device` / `--out-device` terpisah.
   - *Catatan Fase:* Fase absolut memuat *group delay* pulang-pergi ADC/DAC sistem (`10–100 ms`) yang belum dikalibrasi; gunakan perbandingan `Δfase` antar-frekuensi atau terhadap referensi *loopback*.
4. **Penganalisis Offline File `.wav` (`analyze <file.wav>`):**
   - Membedah file rekaman `.wav` secara offline mencakup seluruh kategori FFT, DTMF, CTCSS, teks Kode Morse CW, serta frame IR NEC/SIRC (dengan opsi ekspor `--log-file` JSONL).
5. **Logging JSONL & Audit Bilingual Tahan Baris Rusak (`--log` & `audit`):**
   - Mencatat metrik lengkap (`version`, `sample_rate`, `device`, `block_index`, `mains_freq`, `dtmf_char`, `ctcss_hz`) ke `logs/capture_YYYYMMDD_HHMMSS.jsonl` dengan *batched flush*, dan otomatis melewati baris JSON terpotong/rusak saat `audit`.
6. **Rekam Cepat `.wav` (`record`):**
   - Menyimpan cuplikan 16-bit PCM `.wav` ke folder `recordings/` untuk dianalisis di Audacity atau `capture-hertz analyze`.

---

## Tangkapan Layar (Screenshots)

*(Diambil langsung dari tangkapan *live* perangkat keras dan file log nyata di Kali Linux — `HDA Intel PCH: ALC257 Analog`.)*

### Cek Hardware & Jack 3,5 mm (`capture-hertz --lang en check`)
![Hardware Check](docs/screenshots/01_hardware_check.png)

### Monitor Sinyal Real-Time (`capture-hertz --lang en monitor`)
![Real-Time Monitor](docs/screenshots/02_realtime_monitor.png)

### Laporan Audit Log Capture (`capture-hertz --lang en audit`)
![Audit Report](docs/screenshots/03_audit_report.png)

---

## Alat & Bahan yang Dibutuhkan

- Potongan kabel **jack audio 3,5 mm TRRS (4-pin) atau TRS (3-pin)** dengan kawat tembaga terbuka.
- **Multimeter** (mode *continuity* / buzzer) untuk memetakan jalur Tip, Ring 1, Ring 2, dan Sleeve.
- **Amplas halus atau korek api** untuk mengikis lapisan cat isolator (*enamel*) pada kawat tembaga headset.
- **Resistor 2,2 kΩ** (`1 kΩ – 4,7 kΩ`, 1/4 W) — wajib pada **port combo TRRS** laptop modern agar sistem mendeteksi beban DC *External Mic* dan berpindah dari *Internal Mic*.
- **Kapasitor 10 µF – 47 µF** (film/keramik atau elektrolit) — penting sebagai pemblokir DC (*DC-blocking*) dengan titik potong rendah pada kumparan dan jalur audio luar.
- Opsional: solder, timah, isolasi / *heat-shrink*, *breadboard*, kabel jepit buaya.

### Pinout Jack 3,5 mm TRRS (Standar CTIA — Mayoritas Laptop Modern)
```
 [ Tip ] [ Ring 1 ] [ Ring 2 ] [ Sleeve ]
  Kiri     Kanan     Ground       Mic
```
*(Kabel standar lama OMTP menukar Ground dan Mic di Ring 2 / Sleeve. Selalu pastikan dengan multimeter sebelum merakit.)*

---

## Panduan Pembuatan Probe Tambahan (Step-by-Step)

### Probe 1: Kawat Terbuka — Medan Listrik AC 50/60 Hz
1. Kupas ±2–3 cm selubung luar kabel jack 3,5 mm.
2. Bakar singkat atau amplas lapisan cat enamel pada serabut tembaga **Mic** dan **Ground** hingga tembaga berkilau.
3. Pasang **resistor 2,2 kΩ** (`1 kΩ – 4,7 kΩ`) **di antara jalur Mic dan Ground** agar port TRRS laptop berpindah ke `External Mic`.
4. Biarkan ±2–3 cm kawat **Mic** terbuka sebagai antena medan listrik non-kontak atau titik uji sentuh jari (isolasi sambungan Ground).

### Probe 2: Kumparan Magnetik (*Search Coil* — Side-Channel EMI)
> **Catatan Penting Port TRRS:** Kumparan kawat atau induktor `1–10 mH` memiliki hambatan DC hanya beberapa ohm. Jika disambung langsung antara **Mic** dan **Ground**, tegangan bias DC mic akan terhubung singkat ke Ground—cara kerja yang sama persis dengan **tombol play/pause headset TRRS**, sehingga bisa memicu tombol media palsu, mic ter-*mute*, atau jack gagal terdeteksi. **Wajib pasang kapasitor seri pemblokir DC!**

1. Siapkan kumparan sesuai target frekuensi:
   - **Untuk EMI switching (`>= 1–20 kHz` — charger, layar LCD, motor PWM):** Induktor radial `1 mH – 10 mH` atau `50–200` lilitan kawat tembaga enamel berinti udara (ø 1–2 cm) sudah cukup responsif.
   - **Untuk medan magnet frekuensi rendah (`50 Hz – 1 kHz`):** Lilitan 150 putaran inti udara hanya menghasilkan beberapa mikrovolt di medan lemah; gunakan **`500–2000` lilitan** atau lilit di atas **inti ferit / besi laminasi** agar sensitivitasnya jauh lebih kuat.
2. Pasang **resistor deteksi 2,2 kΩ** langsung di antara jalur **Mic** dan **Ground** kabel laptop.
3. Hubungkan satu kaki kumparan ke **Ground**, dan hubungkan kaki lainnya melalui **kapasitor 10 µF secara seri** menuju jalur **Mic**:
   ```
   Kaki Koil A ──► [ Kapasitor 10 µF ] ──┬──► Mic Laptop
                                         │
                                      [2,2 kΩ]
                                         │
   Kaki Koil B ──────────────────────────┴──► Ground Laptop
   ```

### Probe 3: Kabel Audio-ke-Audio / Radio yang Aman (DTMF & CTCSS)
Jangan pernah menghubungkan output speaker/earphone langsung ke port mic. Rakit pembagi tegangan + pemblokir DC berfrekuensi potong rendah + beban deteksi TRRS:
1. Pasang **resistor 10 kΩ** dari **Audio (+)** perangkat sumber ke titik cabang, dan **resistor 1 kΩ** dari titik cabang ke **Ground**.
2. Pasang **kapasitor 10 µF – 47 µF** secara seri dari titik cabang menuju jalur **Mic** laptop (nilai `10–47 µF` ke beban efektif mic `~1,05 kΩ` menjaga titik potong *high-pass* di **`f_c ≈ 3–15 Hz`** sehingga nada CTCSS `67 Hz` lolos utuh—*jangan* memakai `1 µF` karena `f_c ≈ 150 Hz` akan meredam CTCSS `67 Hz`!).
3. Tetap pasang **resistor 2,2 kΩ** antara jalur **Mic** laptop dan **Ground** (di sisi laptop setelah kapasitor) agar port combo TRRS tetap mengenali beban mikrofon eksternal:
   ```
   Audio Sumber (+) ──► [ 10 kΩ ] ──┬──► [ Kap 10–47 µF ] ──┬──► Mic Laptop
                                    │                       │
                                 [ 1 kΩ ]                [2,2 kΩ]
                                    │                       │
   Ground Sumber (-) ───────────────┴───────────────────────┴──► Ground Laptop
   ```
4. **Redaman Nyata Saat Terbebani:** Tanpa beban, rasio `10 kΩ + 1 kΩ` adalah `11:1` (`-20,8 dB`). Saat terhubung ke resistor deteksi `2,2 kΩ` paralel dengan impedansi bias mic codec laptop (`~2 kΩ`, total `Z_load ≈ 1,05 kΩ`), redaman nyata yang terukur oleh `capture-hertz probe` berada di kisaran **`-24 s/d -27 dB`** tergantung *sound card*.
5. **Catatan Realistis CTCSS pada Radio HT:** Mayoritas HT menyaring output speaker/earphone dengan *high-pass filter* `~300 Hz`, sehingga nada sub-audio CTCSS (`67–254,1 Hz`) ikut terbuang di jack speaker. Dekode **DTMF** (`697–1633 Hz`) bisa langsung dari jack speaker HT mana pun, sedangkan dekode **CTCSS** umumnya membutuhkan jalur *discriminator audio* sebelum filter, output audio SDR (GQRX/SDR++), atau jalur *baseband* mentah.

### Probe 4: Probe Kontak / Tumbukan Piezo (Transien Frekuensi Tinggi)
> **Batasan Impedansi Penting:** Keping piezo 27 mm bersifat kapasitif (`C ≈ 15–30 nF`). Saat disambungkan langsung ke port mic laptop (`2,2 kΩ` eksternal `|| ~2 kΩ` bias mic internal `≈ 1,1 kΩ`), terbentuk filter ***high-pass* dengan `f_c ≈ 3,6–7,2 kHz`** yang meredam getaran rendah `100 Hz` hingga `~30 dB`.
> - **Tanpa buffer:** Cocok untuk menangkap **ketukan tajam, klik relay, bunyi saklar, dan tumbukan akustik (`> 2–3 kHz`)**.
> - **Untuk getaran motor/mesin frekuensi rendah (`< 500 Hz`):** Wajib menambahkan **buffer *JFET source-follower* 1 transistor** (mis. J201 / MPF102 dengan resistor gate `1 MΩ`, ditenagai dari bias mic ~2,5 V) sebelum masuk ke jalur mic.

1. Solder **elemen keramik tengah** keping piezo 27 mm ke **Mic** dan **pinggiran kuningan luar** ke **Ground**, dengan **resistor 2,2 kΩ** paralel (berfungsi ganda sebagai beban deteksi TRRS dan pembuang lonjakan statis).
2. Tempelkan keping piezo rata ke meja, kotak relay, atau casing alat.

### Probe 5: Penerima Pulsa Inframerah (IR) & *Flicker* Cahaya
1. Pasang **photodiode IR 940 nm (2 kaki)** di antara **Mic** dan **Ground** (katoda ke **Mic**, anoda ke **Ground**, memanfaatkan bias mic ~2–2,5 V) secara paralel dengan resistor **2,2 kΩ – 4,7 kΩ**. *(Untuk mengukur frekuensi kedipan/PWM lampu LED atau layar, photodiode bisa diganti phototransistor atau LDR).*
2. **Sinyal yang Tertangkap:** Photodiode 2 kaki pada *sound card* `48 kHz` menangkap **selubung (*envelope*) pulsa IR baseband** (lolos di bawah filter analog `~20–24 kHz` dan direkonstruksi melewati *RC droop* oleh dekoder tepi Schmitt-trigger `capture-hertz`). Untuk benar-benar menangkap gelombang pembawa mentah **`38 kHz`**, diperlukan rangkaian *buffer*/TIA photodiode sekaligus *sound card* `>= 96 kHz` yang filter analognya tidak memotong di `22 kHz`.
3. Arahkan remote IR ke photodiode lalu jalankan `capture-hertz monitor` atau `capture-hertz record -t 5` dilanjutkan `capture-hertz analyze`.

---

## Instalasi

### Prasyarat
- **Python 3.10+**
- **Linux (Debian / Kali / Ubuntu):** `sudo apt update && sudo apt install -y libportaudio2`
- **macOS:** `brew install portaudio` (jika tidak memakai wheel bundel `sounddevice`)
- **Windows:** Wheel biner `sounddevice` sudah menyertakan PortAudio otomatis.

### Pemasangan
```bash
git clone https://github.com/aarsaputra/capture-hertz.git
cd capture-hertz
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

---

## Cara Penggunaan

```bash
# Menu interaktif (bisa ganti bahasa EN / ID langsung di dalam menu)
capture-hertz
capture-hertz --lang id

# Cek status jack 3,5 mm, perangkat input, dan sample rate yang didukung
capture-hertz --lang id check

# Monitor real-time (default: EN, listrik 50 Hz, 48 kHz, jendela LF 1,0 dtk)
capture-hertz --lang id monitor
capture-hertz --lang id monitor --mains-freq 60 --lf-window 1.5

# Mode Differential EMI: kalibrasi baseline ruangan 2 dtk lalu sorot lonjakan EMI baru (>= 300 Hz)
capture-hertz --lang id monitor --baseline
capture-hertz --lang id monitor --baseline 3.5

# Aktifkan pembacaan RPM tachometer (mis. 2 pulsa per putaran)
capture-hertz --lang id monitor --rpm 2

# Capture berdurasi otomatis + simpan log JSONL, lalu audit dalam Bahasa Indonesia
capture-hertz --lang id monitor --duration 10 --log
capture-hertz --lang id audit logs/capture_YYYYMMDD_HHMMSS.jsonl

# Uji aktif full-duplex lock-in TRRS (nada akustik 226 Hz atau kalibrasi pembagi tegangan)
capture-hertz --lang id probe --freq 226
capture-hertz --lang id probe --sweep 100,226,500,1000,2000,4000

# Rekam cuplikan sinyal 5 detik ke file WAV lalu analisis offline (FFT + DTMF/CTCSS/Morse/IR)
capture-hertz --lang id record --duration 5 --output sample.wav
capture-hertz --lang id analyze sample.wav
```

---

## Analisis Teori & Kajian Jurnal Ilmiah

Literatur *peer-reviewed* menjelaskan dengan tegas **apa yang benar-benar bisa dipraktikkan** menggunakan *sound card* komputer (`20 Hz – 24 kHz`) beserta **batas fisiknya**:

1. **Induksi Electric Network Frequency / ENF (`50/60 Hz`):**
   - **Cătălin Grigoras**, *"Digital audio recording analysis: the Electric Network Frequency (ENF) Criterion"*, *The International Journal of Speech, Language and the Law*, Vol. 12, No. 1, hlm. 63–76 (2005); serta *"Applications of ENF criterion in forensic audio, video, computer and telecommunication analysis"*, *Forensic Science International*, Vol. 167, No. 2–3, hlm. 136–145 (2007).
   - **Teori & Cakupan:** Jaringan listrik AC terkopling secara kapasitif dan induktif ke konduktor tak berperisai di sekitarnya. Dengan Probe 1, `capture-hertz` **mendeteksi keberadaan dan level** dengungan listrik `50/60 Hz` beserta harmonik ganjil (`150/250/350 Hz`). *(Catatan: Pelacakan ENF forensik sejati memerlukan presisi miliHertz selama beberapa menit, yang berada di luar cakupan monitor real-time ini.)*

2. ***Side-Channel* Akustik & Potensial Ground/Chassis:**
   - **Daniel Genkin, Adi Shamir, dan Eran Tromer**, *"RSA Key Extraction via Low-Bandwidth Acoustic Cryptanalysis"*, *CRYPTO 2014*, Lecture Notes in Computer Science, Vol. 8616, hlm. 444–461 (2014).
   - **Daniel Genkin, Itamar Pipman, dan Eran Tromer**, *"Get Your Hands Off My Laptop: Physical Side-Channel Key-Extraction Attacks on PCs"*, *CHES 2014*, Lecture Notes in Computer Science, Vol. 8731, hlm. 242–260 (2014).
   - **Teori & Batas Realistis:** Perubahan arus CPU memodulasi getaran akustik komponen regulator tegangan (`< 20 kHz` pada mikrofon biasa) serta potensial ground casing laptop (makalah CHES 2014 menggunakan sinyal frekuensi rendah hingga `~40 kHz` atau frekuensi menengah `~2 MHz` dengan skenario *chosen-ciphertext*). **Apa yang bisa dipraktikkan di sini:** *Sound card* `48 kHz` (`<= 24 kHz` batas Nyquist, filter analog `~20–24 kHz`) **tidak bisa** dipakai mengekstrak kunci kriptografi secara langsung, namun dengan Probe 2 (*search coil*) sangat efektif untuk mengamati transisi pola EMI `< 24 kHz` antara kondisi *idle*, beban switching berat, PWM, atau aktivasi relay.

3. **Emanasi Akustik Mekanis (`20 Hz – 20 kHz`):**
   - **Dmitri Asonov dan Rakesh Agrawal**, *"Keyboard Acoustic Emanations"*, *Proceedings of the 2004 IEEE Symposium on Security and Privacy (S&P)*, hlm. 3–11 (2004).
   - **Teori & Cakupan:** Tumbukan mekanis menghasilkan selubung transien yang khas. Dengan Probe 4 (keping piezo), `capture-hertz` menangkap dan merekam klik/ketukan frekuensi tinggi (`> 2–3 kHz` tanpa buffer); klasifikasi tombol berbasis *cepstral*/ML berada di luar cakupan alat ini.

4. **Sound Card sebagai Akuisisi Data (DAQ), Sensor Biomedis & Jalur Data *AC-Coupled*:**
   - **Umer Hassan, Saad Pervaiz, dan Muhammad Sabieh Anwar**, *"Inexpensive Data Acquisition with a Sound Card"*, *The Physics Teacher*, Vol. 49, No. 9, hlm. 537–539 (2011).
   - **Justin Chan, Ali Najafi, Mallory Baker, Julie Kinsman, Lisa R. Mancl, Susan Norton, Randall Bly, dan Shyamnath Gollakota**, *"Performing tympanometry using smartphones"*, *Communications Medicine* (Nature Portfolio), Vol. 2, Artikel 57, [PMC9203539](https://pmc.ncbi.nlm.nih.gov/articles/PMC9203539/) (2022) — mendemonstrasikan pemanfaatan **jack audio 3,5 mm** secara *full-duplex* (nada stimulus `226 Hz` keluar, pantulan akustik masuk), yang menjadi inspirasi langsung `capture-hertz probe`.
   - **Teori & Batas Fisik:** Port audio 3,5 mm bekerja sebagai ADC 16/24-bit **AC-coupled** (memblokir tegangan DC `0 Hz` maupun sinyal UART mentah tak termodulasi, sehingga pengiriman data digital lewat jack audio wajib memakai modulasi atau pengkodean seimbang seperti **OOK/Morse, DTMF, FSK, PPM/pulse-distance IR, atau Manchester coding**; lihat [EE StackExchange #260746](https://electronics.stackexchange.com/questions/260746/reading-data-from-3-5mm-audio-jack)). Lebar pita dibatasi oleh **Teorema Nyquist (`sample_rate / 2`)**, filter *low-pass* analog internal (`~20–24 kHz`), dan batas tegangan input aman (`~1–2 V RMS`). Karena itu, protokol nirkabel RF/LF seperti **keyless motor/mobil (`125 kHz`, `315 MHz`, `433,92 MHz`), NFC (`13,56 MHz`), Wi-Fi, dan Bluetooth** berada jauh di luar pita *sound card* dan wajib menggunakan perangkat SDR/RF USB khusus (RTL-SDR, HackRF, CC1101, Proxmark3).

---

## Standar, Atribusi & Proyek Open-Source Terkait

### Keaslian Kode & Spesifikasi Protokol Publik
Seluruh pemrosesan DSP, klasifikasi FFT *dual-window*, estimator *lock-in*, serta dekoder domain waktu di `capture_hertz/` **ditulis dari nol (*from scratch*)** khusus untuk proyek ini (tidak menyalin kode sumber dari dekoder pihak ketiga/GPL). Implementasi protokol mengacu langsung pada standar teknis terbuka:
- **DTMF:** Rekomendasi **ITU-T Q.23 / Q.24** (matriks frekuensi nada ganda keypad & batas *twist*).
- **CTCSS:** Tabel nada *squelch* sub-audio **EIA/TIA-603** (`67,0 – 254,1 Hz`, 39 nada).
- **Kode Morse (CW):** Subset rekomendasi **ITU-R M.1677-1** (huruf, angka, tanda baca umum; rasio titik/garis/jeda).
- **Remote Inframerah (IR):** Spesifikasi waktu protokol publik **NEC** (*leader burst* `9 ms` + *space* `4,5 ms`, *pulse-distance* 32-bit LSB-first) dan **Sony SIRC** (*leader* `2,4 ms` + *space* `600 µs`, *pulse-width* 12/15/20-bit LSB-first).

### Pustaka Open-Source (*Runtime Dependencies*) yang Digunakan
- [`python-sounddevice`](https://github.com/spatialaudio/python-sounddevice) (MIT) & [PortAudio](https://www.portaudio.com/) (MIT) — I/O stream audio lintas platform.
- [`NumPy`](https://github.com/numpy/numpy) (BSD-3-Clause) & [`SciPy`](https://github.com/scipy/scipy) (BSD-3-Clause) — komputasi FFT, *windowing*, deteksi puncak, dan I/O file WAV.
- [`Rich`](https://github.com/Textualize/rich) (MIT) & [`Click`](https://github.com/pallets/click) (BSD-3-Clause) — antarmuka TUI terminal dan parser CLI.

### Proyek Open-Source Terkait & Pelengkap di Ekosistem Soundcard
Untuk protokol khusus di luar cakupan `capture-hertz`, file `.wav` hasil `capture-hertz record` dapat dipadukan dengan proyek open-source berikut:
- [`EliasOenal/multimon-ng`](https://github.com/EliasOenal/multimon-ng) — dekoder transmisi radio digital (POCSAG, AFSK, EAS, DTMF).
- [`kamalmostafa/minimodem`](https://github.com/kamalmostafa/minimodem) — modem audio FSK berbasis CLI (Bell103, Bell202, RTTY, Caller-ID).
- [`wb2osz/direwolf`](https://github.com/wb2osz/direwolf) — modem paket radio AX.25 / APRS berbasis soundcard.
- [`tlecomte/friture`](https://github.com/tlecomte/friture) — penganalisis spektrogram 2D desktop berbasis Qt.
- [`deerajnagothu/pyenf_extraction`](https://github.com/deerajnagothu/pyenf_extraction) — ekstraksi forensik fluktuasi ENF 50/60 Hz dari rekaman audio.
- [`samuelcolvin/python-IR-demodulation`](https://github.com/samuelcolvin/python-IR-demodulation) & [`kdschlosser/pyIRDecoder`](https://github.com/kdschlosser/pyIRDecoder) — pustaka Python khusus dekoder protokol IR.

---

## Pengujian & Lisensi

```bash
pytest -v
```

Dirilis di bawah [Lisensi MIT](LICENSE).
