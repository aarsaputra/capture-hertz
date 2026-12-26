[English](README.md) | [Bahasa Indonesia](README_ID.md)

# Capture Hertz

A lightweight CLI/TUI low-frequency signal detector, real-time dual-window FFT spectrum monitor, active lock-in prober, and JSONL logger for **3.5 mm audio jack** hardware probes. Designed for `20 Hz – 24 kHz` physical signal experimentation: **50/60 Hz AC electric fields**, **near-field electronic EMI**, **cable-to-cable DTMF & CTCSS tones**, **Morse (CW)**, **IR remote pulses**, **tachometer RPM**, and **TRRS lock-in stimulus–response testing**.

- **Primary tested platform:** Linux (PipeWire / PulseAudio / ALSA, verified on Kali Linux with Realtek ALC257 hardware).
- **PortAudio fallback:** macOS and Windows are supported via `sounddevice` / PortAudio with automatic sample-rate fallback (port-switch metadata on macOS/Windows uses device-name heuristics and has not yet been hardware-tested on those OSes).

> **SAFETY WARNING:**
> **NEVER** touch bare copper probe wires directly to AC mains outlets or high voltage (`110V / 220V`)! Computer mic/line ports are only safe for low-voltage signals (`< 1–2 V RMS`). Always use finger touch, non-contact near-field induction, or a resistor voltage divider when connecting external audio/radio outputs.

---

## Key Features

1. **3.5 mm Jack & Input Hardware Check (`check`):**
   - Lists all audio input devices and probes supported sample rates (`44100`, `48000`, `88200`, `96000`, `192000 Hz`).
   - On Linux (PipeWire/PulseAudio), reads `pactl get-default-source` and `pactl list sources` to distinguish **External Mic / Jack** (`analog-input-mic`, `front-mic`, `rear-mic`, `headset-mic`) vs. **Internal Mic**, and warns if noise suppression / echo cancellation is enabled on the active source.
2. **Dual-Window Real-Time FFT Monitor (`monitor`):**
   - **Bilingual UI (`--lang en` / `--lang id`):** Full English and Indonesian interface across every subcommand and interactive menu.
   - **Dual-Window DSP Architecture:**
     - **Short block (`4096` samples = `85.3 ms` @ `48 kHz`):** Drives the fast RMS/Peak level meter, `>= 300 Hz` peaks, DTMF decoding (with ITU-T Q.24 twist check), and spectrum bars (`11.72 Hz` bin spacing, Hann `-3 dB` width `~16.9 Hz` / null-to-null `46.9 Hz`, zero-padded to `32768` points = `1.46 Hz` bin spacing).
     - **Rolling low-frequency window (`--lf-window 1.0`, `>= 1.0 s`):** Drives `< 300 Hz` analysis (Hann `-3 dB` width `~1.4 Hz`, zero-padded to `262144` points = `0.183 Hz` bin spacing; unpadded 3-bin log-dB parabolic interpolation for sub-0.1 Hz CTCSS peak estimation).
   - **Automatic Signal Interpreter & Race-Free Live Session Notes:**
     - `PLN_HUM` — AC Electric Field / Mains Hum (`50 Hz` or `60 Hz` via `--mains-freq 50|60`, plus 2nd/3rd harmonics)
     - `EMI_LEAKAGE` — Near-field Electronic Electromagnetic Interference (`20 Hz – 24 kHz`)
     - `DTMF_SIGNAL` — Decodes keypad digits `0–9, *, #, A–D` with live history and twist/harmonic guards
     - `CTCSS_TONE` — Decodes **39 CTCSS sub-audible tones** (`67.0 – 254.1 Hz`: the 38 EIA/TIA-603 tones plus `254.1 Hz`) even alongside louder `300–3000 Hz` speech, using `2f/3f` vocal harmonic-family rejection and multi-block persistence
     - `AUDIO_TONE` — Stable single-tone / CW / Morse audio
     - `IDLE` — Quiet / background noise
   - **Ambient Baseline / Differential EMI (`--baseline [SECONDS]`):** Calibrates room background spectrum (`2.0 s` default) and highlights `+Δ dB` spikes above baseline (`>= 300 Hz`)—automatically surfacing new electronic EMI spikes even in rooms dominated by static `50/60 Hz` hum.
   - **Live & Offline Time-Domain Decoders (`--decode-pulses` & `analyze`):**
     - **Morse Code (CW):** Auto-detects carrier (`280–4000 Hz`), runs $O(N)$ `cumsum` chunked quadrature demodulation, and decodes the **ITU-R M.1677-1** subset (letters, digits, common punctuation).
     - **Infrared (IR) Remotes:** Decodes **NEC (32-bit + repeat)** and **Sony SIRC (12/15/20-bit)** frames with **Schmitt-trigger derivative edge reconstruction** (compensating for AC-coupling RC droop on `20–160 Hz` audio inputs) in bounded-memory 4-second windows.
   - **Opt-In Tachometer RPM (`--rpm PULSES_PER_REV`):** Converts dominant frequency to RPM (`Hz × 60 / PPR`) only when explicitly enabled.
3. **Active TRRS Lock-In Stimulus–Response Probe (`probe`):**
   - Inspired by smartphone 3.5 mm acoustic sensing (`PMC9203539`), plays a stimulus tone or sweep (default `226 Hz`, or `--sweep 100,226,500,1000,2000,4000`) on Headphone Left/Right (`Tip/Ring 1`) while measuring quadrature lock-in RX level, **gain/attenuation (`dB`), phase (`°`), and signed SNR (`dB`)** on mono `Mic` (`Sleeve`), supporting separate `--in-device` / `--out-device`.
   - *Phase Note:* Absolute phase includes uncalibrated OS/ADC/DAC round-trip group delay (`10–100 ms`); compare `Δphase` across frequencies or against a loopback reference.
4. **Offline WAV Analyzer (`analyze <file.wav>`):**
   - Inspects any recorded `.wav` file offline across FFT categories, DTMF, CTCSS, Morse CW text, and NEC/SIRC IR frames (with optional `--log-file` JSONL export).
5. **Structured JSONL Logging & Resilient Bilingual Audit (`--log` & `audit`):**
   - Streams self-describing per-block records (`version`, `sample_rate`, `device`, `block_index`, `mains_freq`, `dtmf_char`, `ctcss_hz`) to `logs/capture_YYYYMMDD_HHMMSS.jsonl` with batched flushing and skips truncated/malformed lines cleanly during `audit`.
6. **Quick WAV Recorder (`record`):**
   - Captures 16-bit PCM `.wav` samples to `recordings/` for waveform inspection in Audacity or `capture-hertz analyze`.

---

## Screenshots

*(Captured directly from live hardware and real capture logs on Kali Linux — `HDA Intel PCH: ALC257 Analog`.)*

### Hardware & 3.5 mm Jack Check (`capture-hertz --lang en check`)
![Hardware Check](docs/screenshots/01_hardware_check.png)

### Real-Time Signal Monitor (`capture-hertz --lang en monitor`)
![Real-Time Monitor](docs/screenshots/02_realtime_monitor.png)

### Capture Log Audit Report (`capture-hertz --lang en audit`)
![Audit Report](docs/screenshots/03_audit_report.png)

---

## Tools & Materials Required

- Cut **3.5 mm TRRS (4-pole) or TRS (3-pole) audio cable** with exposed copper wires.
- **Multimeter** (continuity mode) to map Tip, Ring 1, Ring 2, and Sleeve.
- **Sandpaper or lighter** to remove thin enamel lacquer from headset copper strands.
- **2.2 kΩ resistor** (`1 kΩ – 4.7 kΩ`, 1/4 W) — required on modern laptop **TRRS combo jacks** so the codec detects an external microphone DC load instead of staying on the internal mic.
- **10 µF – 47 µF capacitor** (film/ceramic or electrolytic) — needed for low-cutoff DC blocking on coils and external audio lines.
- Optional: soldering iron, heat-shrink tubing / tape, breadboard, alligator clips.

### 3.5 mm TRRS Pinout Reference (CTIA — Standard on Modern Laptops)
```
 [ Tip ] [ Ring 1 ] [ Ring 2 ] [ Sleeve ]
  Left     Right      Ground      Mic
```
*(Older OMTP cables swap Ground and Mic on Ring 2 / Sleeve. Always verify continuity with a multimeter before wiring.)*

---

## Step-by-Step Probe Assembly Guides

### Probe 1: Bare Wire AC Electric Field Probe (50/60 Hz)
1. Strip ~2–3 cm of outer jacket from the cut 3.5 mm cable.
2. Briefly burn or sand off the colored enamel coating on the **Mic** and **Ground** strands until shiny copper appears.
3. Connect a **2.2 kΩ resistor** (`1 kΩ – 4.7 kΩ`) **between Mic and Ground** so the laptop's TRRS jack switches to `External Mic`.
4. Leave ~2–3 cm of the **Mic** wire exposed as a non-contact E-field antenna or finger-touch test point (insulate the Ground joint).

### Probe 2: Magnetic Search Coil (Near-Field EMI Probe)
> **Important TRRS Wiring Note:** A bare wire coil or `1–10 mH` inductor has a DC resistance of only a few ohms. Connecting it directly across **Mic** and **Ground** shorts the DC mic bias to ground—which TRRS headsets use to signal a **play/pause button press**, causing false media-key events, mic muting, or failed jack detection. Always include a **series DC-blocking capacitor**!

1. Prepare your search coil:
   - **For switching EMI (`>= 1–20 kHz` — chargers, LCDs, PWM motors):** A `1 mH – 10 mH` radial inductor or `50–200` air-core turns of enameled wire on a 1–2 cm tube works well.
   - **For low-frequency magnetic fields (`50 Hz – 1 kHz`):** An air-core coil of 150 turns produces only microvolts in weak fields; use **`500–2000` turns** or wind around a **ferrite/laminated iron core** for strong low-frequency pickup.
2. Connect the **2.2 kΩ detection resistor** directly between the laptop's **Mic** and **Ground** wires.
3. Connect one coil lead to **Ground**, and the other lead through a **10 µF capacitor in series** to **Mic**:
   ```
   Coil Lead A ──► [ 10 µF Capacitor ] ──┬──► Laptop Mic
                                         │
                                      [2.2 kΩ]
                                         │
   Coil Lead B ──────────────────────────┴──► Laptop Ground
   ```

### Probe 3: Safe Cable-to-Cable Audio / Radio Probe (DTMF & CTCSS)
Never wire speaker/earphone outputs straight into a mic port. Build an attenuated voltage divider + low-cutoff DC blocker + TRRS load:
1. Connect a **10 kΩ resistor** from the source's **Audio (+)** to a junction node, and a **1 kΩ resistor** from that node to **Ground**.
2. Connect a **10 µF – 47 µF capacitor** in series from the junction node to the laptop's **Mic** wire (using `10–47 µF` against the `~1.05 kΩ` effective mic load keeps the high-pass cutoff at **`f_c ≈ 3–15 Hz`**, passing `67 Hz` CTCSS flat—do *not* use `1 µF`, which puts `f_c ≈ 150 Hz` and attenuates `67 Hz` CTCSS!).
3. Keep a **2.2 kΩ resistor** between the laptop's **Mic** wire and **Ground** (on the laptop side of the capacitor) so TRRS combo jacks keep external-mic detection active:
   ```
   Source Audio (+) ──► [ 10 kΩ ] ──┬──► [ 10–47 µF Cap ] ──┬──► Laptop Mic
                                    │                       │
                                 [ 1 kΩ ]                [2.2 kΩ]
                                    │                       │
   Source Ground (-) ───────────────┴───────────────────────┴──► Laptop Ground
   ```
4. **Real-World Loaded Attenuation:** Unloaded, `10 kΩ + 1 kΩ` is `11:1` (`-20.8 dB`). Once loaded by the parallel `2.2 kΩ` detection resistor and the laptop codec's internal `~2 kΩ` mic bias impedance (`Z_load ≈ 1.05 kΩ`), real attenuation measured by `capture-hertz probe` is typically **`-24 to -27 dB`** depending on your sound card.
5. **CTCSS Caveat on Handheld Radios (HTs):** Most consumer HTs apply a `~300 Hz` high-pass filter to speaker/earphone jacks, stripping sub-audible CTCSS tones (`67–254.1 Hz`). DTMF (`697–1633 Hz`) works from any speaker jack, whereas CTCSS decoding usually requires unfiltered discriminator audio, an SDR audio feed (GQRX/SDR++), or raw baseband output.

### Probe 4: Piezo Contact / Impact Probe (High-Frequency Transients)
> **Important Impedance Limitation:** A standard 27 mm piezo disc is a capacitive source (`C ≈ 15–30 nF`). Driven directly into a laptop mic input (`2.2 kΩ` external `|| ~2 kΩ` internal mic bias `≈ 1.1 kΩ`), the piezo forms a **high-pass filter at `f_c ≈ 3.6–7.2 kHz`**, attenuating `100 Hz` mechanical rumble by `~30 dB`.
> - **Without a buffer:** Great for sharp **taps, relay clicks, switch bounces, and acoustic impacts (`> 2–3 kHz`)**.
> - **For `< 500 Hz` low-frequency motor/structural vibrations:** Add a simple **1-transistor JFET source-follower buffer** (e.g., J201 / MPF102 with a `1 MΩ` gate resistor, powered from the laptop's ~2.5 V mic bias) before feeding the mic pin.

1. Solder the **center ceramic element** of a 27 mm piezo disc to **Mic** and the **outer brass rim** to **Ground**, with the **2.2 kΩ** TRRS detection resistor in parallel (which also bleeds static voltage spikes).
2. Tape the disc flat against a desk, relay box, or enclosure.

### Probe 5: Infrared (IR) Pulse & Optical Flicker Probe
1. Connect a **2-pin 940 nm IR photodiode** across **Mic** and **Ground** (cathode to **Mic**, anode to **Ground**, biased by the laptop's ~2–2.5 V mic bias) in parallel with a **2.2 kΩ – 4.7 kΩ** load/detection resistor. *(For visible-light LED/screen PWM flicker, substitute a phototransistor or LDR).*
2. **What Gets Captured:** A bare 2-pin photodiode into a `48 kHz` sound card captures the **baseband IR pulse envelope** (passed below the sound card's `~20–24 kHz` analog anti-aliasing filter and restored across AC-coupling droop by `capture-hertz`'s Schmitt-trigger edge decoder). Capturing the raw **`38 kHz` carrier** itself requires both a buffered TIA/photodiode front-end and a `>= 96 kHz` sound card whose analog anti-aliasing filter does not roll off at `22 kHz`.
3. Point an IR remote at the photodiode and run `capture-hertz monitor` or `capture-hertz record -t 5` followed by `capture-hertz analyze`.

---

## Installation

### Prerequisites
- **Python 3.10+**
- **Linux (Debian / Kali / Ubuntu):** `sudo apt update && sudo apt install -y libportaudio2`
- **macOS:** `brew install portaudio` (if not using bundled `sounddevice` wheels)
- **Windows:** `sounddevice` binary wheels bundle PortAudio automatically.

### Setup
```bash
git clone https://github.com/aarsaputra/capture-hertz.git
cd capture-hertz
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

---

## Usage

```bash
# Interactive menu (supports switching EN / ID inside the menu)
capture-hertz
capture-hertz --lang id

# Check 3.5mm jack status, input devices, and supported sample rates
capture-hertz check

# Real-time monitor (default: EN, 50 Hz mains, 48 kHz, 1.0s LF window)
capture-hertz monitor
capture-hertz --lang id monitor --mains-freq 60 --lf-window 1.5

# Differential EMI mode: calibrate 2s room baseline first, then highlight new EMI jumps (>= 300 Hz)
capture-hertz monitor --baseline
capture-hertz monitor --baseline 3.5

# Enable tachometer RPM readout (e.g. 2 pulses per revolution)
capture-hertz monitor --rpm 2

# Timed capture with JSONL logging, followed by bilingual audit
capture-hertz monitor --duration 10 --log
capture-hertz --lang id audit logs/capture_YYYYMMDD_HHMMSS.jsonl

# Active full-duplex lock-in probe (226 Hz acoustic test or multi-tone divider calibration)
capture-hertz probe --freq 226
capture-hertz probe --sweep 100,226,500,1000,2000,4000

# Record a 5-second 16-bit PCM WAV sample and analyze it offline (FFT + DTMF/CTCSS/Morse/IR)
capture-hertz record --duration 5 --output sample.wav
capture-hertz analyze sample.wav
```

---

## Scientific Theory & Literature Analysis

Peer-reviewed literature clarifies both **what can be reproduced** with a computer sound card (`20 Hz – 24 kHz`) and **where strict physical limits apply**:

1. **Electric Network Frequency (ENF) Coupling (`50/60 Hz`):**
   - **Cătălin Grigoras**, *"Digital audio recording analysis: the Electric Network Frequency (ENF) Criterion"*, *The International Journal of Speech, Language and the Law*, Vol. 12, No. 1, pp. 63–76 (2005); and *"Applications of ENF criterion in forensic audio, video, computer and telecommunication analysis"*, *Forensic Science International*, Vol. 167, No. 2–3, pp. 136–145 (2007).
   - **Theory & Scope:** AC power grids couple capacitively and inductively into nearby unshielded conductors. With Probe 1, `capture-hertz` **detects the presence and level** of `50/60 Hz` mains hum and odd harmonics (`150/250/350 Hz`). *(Note: True forensic ENF timestamping requires millihertz-precision narrowband tracking over multi-minute recordings, which is outside this tool's real-time scope.)*

2. **Acoustic & Chassis/Ground-Potential Side-Channels:**
   - **Daniel Genkin, Adi Shamir, and Eran Tromer**, *"RSA Key Extraction via Low-Bandwidth Acoustic Cryptanalysis"*, *CRYPTO 2014*, Lecture Notes in Computer Science, Vol. 8616, pp. 444–461 (2014).
   - **Daniel Genkin, Itamar Pipman, and Eran Tromer**, *"Get Your Hands Off My Laptop: Physical Side-Channel Key-Extraction Attacks on PCs"*, *CHES 2014*, Lecture Notes in Computer Science, Vol. 8731, pp. 242–260 (2014).
   - **Theory & Realistic Limits:** Computation-dependent CPU current draw modulates voltage-regulator acoustics (`< 20 kHz` with ordinary mics, higher with ultrasonic sensors) and chassis ground potential (the CHES 2014 low-bandwidth chassis/ground attacks used chosen-ciphertext inputs and signals up to `~40 kHz`, or `~2 MHz` for faster attacks). **What can be practiced here:** A `48 kHz` sound card (`<= 24 kHz` Nyquist, `~20–24 kHz` analog anti-aliasing filter) **cannot** perform cryptographic key extraction out of the box, but with Probe 2 (search coil) it **can** observe coarse `< 24 kHz` EMI state transitions (idle vs. heavy switching load, relay activation, PWM switching).

3. **Mechanical & Keyboard Acoustic Emanations (`20 Hz – 20 kHz`):**
   - **Dmitri Asonov and Rakesh Agrawal**, *"Keyboard Acoustic Emanations"*, *Proceedings of the 2004 IEEE Symposium on Security and Privacy (S&P)*, pp. 3–11 (2004).
   - **Theory & Scope:** Distinct mechanical impacts produce repeatable spectral transients. With Probe 4 (piezo contact disc), `capture-hertz` captures and records high-frequency clicks and impacts (`> 2–3 kHz` unbuffered); cepstral/ML keystroke classification is outside the tool's scope.

4. **Sound Card Data Acquisition (DAQ), Biomedical Sensing & AC-Coupled Data Links:**
   - **Umer Hassan, Saad Pervaiz, and Muhammad Sabieh Anwar**, *"Inexpensive Data Acquisition with a Sound Card"*, *The Physics Teacher*, Vol. 49, No. 9, pp. 537–539 (2011).
   - **Justin Chan, Ali Najafi, Mallory Baker, Julie Kinsman, Lisa R. Mancl, Susan Norton, Randall Bly, and Shyamnath Gollakota**, *"Performing tympanometry using smartphones"*, *Communications Medicine* (Nature Portfolio), Vol. 2, Article 57, [PMC9203539](https://pmc.ncbi.nlm.nih.gov/articles/PMC9203539/) (2022) — demonstrates using a **3.5 mm audio jack** in full-duplex mode (`226 Hz` stimulus out, acoustic reflection in), which directly inspired `capture-hertz probe`.
   - **Theory & Hardware Boundaries:** Consumer 3.5 mm audio jacks act as **AC-coupled** 16/24-bit ADCs (blocking `0 Hz` DC and unmodulated UART levels, which is why digital transfer over audio jacks requires modulated or DC-balanced schemes such as **OOK/Morse, DTMF, FSK, PPM/pulse-distance IR, or Manchester coding**; see [EE StackExchange #260746](https://electronics.stackexchange.com/questions/260746/reading-data-from-3-5mm-audio-jack)). Bandwidth is bounded by the **Nyquist limit (`sample_rate / 2`)**, internal analog low-pass filters (`~20–24 kHz`), and safe input limits (`~1–2 V RMS`). Consequently, **RF/LF wireless protocols**—including **125 kHz / 315 MHz / 433.92 MHz vehicle keyless entry, 13.56 MHz NFC, Wi-Fi, and Bluetooth**—lie far outside sound-card bandwidth and require dedicated USB SDR/RF hardware (RTL-SDR, HackRF, CC1101, Proxmark3).

---

## Standards, Attribution & Related Open-Source Projects

### Code Provenance & Public Protocol Specifications
All DSP pipelines, dual-window FFT classifiers, lock-in estimators, and time-domain decoders in `capture_hertz/` were **written from scratch** for this project (no source code was copied from third-party GPL/external decoders). Protocol implementations follow published public standards:
- **DTMF:** Recommendation **ITU-T Q.23 / Q.24** (dual-tone keypad frequency matrix & twist limit).
- **CTCSS:** **EIA/TIA-603** sub-audible continuous tone-coded squelch table (`67.0 – 254.1 Hz`, 39 tones).
- **Morse Code (CW):** Recommendation **ITU-R M.1677-1** subset (letters, digits, common punctuation; dot/dash/gap ratios).
- **Infrared Remote Control:** Public **NEC** (`9 ms` AGC burst + `4.5 ms` space, 32-bit pulse-distance LSB-first) and **Sony SIRC** (`2.4 ms` leader + `600 µs` space, 12/15/20-bit pulse-width LSB-first) timing specifications.

### Open-Source Runtime Libraries Used
- [`python-sounddevice`](https://github.com/spatialaudio/python-sounddevice) (MIT) & [PortAudio](https://www.portaudio.com/) (MIT) — cross-platform audio stream I/O.
- [`NumPy`](https://github.com/numpy/numpy) (BSD-3-Clause) & [`SciPy`](https://github.com/scipy/scipy) (BSD-3-Clause) — FFT, windowing, peak finding, and WAV I/O.
- [`Rich`](https://github.com/Textualize/rich) (MIT) & [`Click`](https://github.com/pallets/click) (BSD-3-Clause) — terminal TUI rendering and CLI parsing.

### Related & Complementary Open-Source Tools
For specialized protocols beyond `capture-hertz`'s scope, `.wav` recordings from `capture-hertz record` pair well with these established open-source projects:
- [`EliasOenal/multimon-ng`](https://github.com/EliasOenal/multimon-ng) — digital radio transmission decoder (POCSAG, AFSK, EAS, DTMF).
- [`kamalmostafa/minimodem`](https://github.com/kamalmostafa/minimodem) — general-purpose software audio FSK modem (Bell103, Bell202, RTTY, Caller-ID).
- [`wb2osz/direwolf`](https://github.com/wb2osz/direwolf) — soundcard AX.25 / APRS packet modem & TNC.
- [`tlecomte/friture`](https://github.com/tlecomte/friture) — Qt desktop real-time 2D spectrogram & octave analyzer.
- [`deerajnagothu/pyenf_extraction`](https://github.com/deerajnagothu/pyenf_extraction) — forensic 50/60 Hz ENF trace extraction from audio files.
- [`samuelcolvin/python-IR-demodulation`](https://github.com/samuelcolvin/python-IR-demodulation) & [`kdschlosser/pyIRDecoder`](https://github.com/kdschlosser/pyIRDecoder) — dedicated Python IR protocol decoders.

---

## Testing & License

```bash
pytest -v
```

Released under the [MIT License](LICENSE).
