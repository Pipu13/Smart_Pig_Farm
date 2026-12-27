# Smart Pig Barn — ESP32-S3 + Raspberry Pi

**ENG 318 Embedded Systems — Final Project, Fall 2026, Fulbright University Vietnam**
Instructor: Dr. Le Trong Nhan

| Member | Student ID |
|---|---|
| Trần Hồng Phúc | 240028 |
| Nguyễn Ngọc Anh Thư | 240065 |

- Report: [`report/ENG318_TeamID_FinalProject.md`](report/ENG318_TeamID_FinalProject.md) (PDF submitted on the LMS)
- Demo video: https://drive.google.com/file/d/14BwWPShlkhI-bjjue-ahjs8kvAwpyW7O/view?usp=sharing

A small smart pig barn that weighs a pig, decides **on the microcontroller** whether it is close to market weight, and opens the matching gate. The ESP32-S3 handles everything that must happen on time; the Raspberry Pi handles everything that needs history.

```
 DHT20, rain, LDR, button                     2 gates, roof, fan, lamps, LCD
            │                                              ▲
            ▼                                              │
 ┌───────────────────────────────────────────────────────────────┐
 │ ESP32-S3 (YoloUNO) — FreeRTOS, 8 tasks on 2 cores             │
 │ sensing · gate FSM · on-device AI · safe state                │
 └───────────────────────────────────────────────────────────────┘
            ▲  USB serial 115,200 baud: framed JSON, CRC-16, ACK + resend
            ▼
 ┌───────────────────────────────────────────────────────────────┐
 │ Raspberry Pi — Python, 7 scheduled tasks                      │
 │ SQLite records · growth forecast · ration · daily report      │
 └───────────────────────────────────────────────────────────────┘
            ▲  WebSocket / HTTP over Wi-Fi
            ▼
   3D dashboard (phone or laptop), terminal tools
```

## Features

| No. | Feature | Board |
|---|---|---|
| F1 | Weigh and sort: AI picks the growing or market pen, the gate opens, holds and closes | ESP32-S3 |
| F2 | Climate control: fan, barn lamp and rain roof by thresholds (with hysteresis) | Both |
| F3 | Feeding on schedule, from the web page or the board button | Both |
| F4 | Record per pig: weighings, treatments, status, sale date | Pi |
| F5 | Growth forecast mixing the model with measured gain | Pi |
| F6 | Daily ration per pig (NRC 2012), adjusted to a target sale date, with FCR | Pi |
| F7 | Health flags and vaccine reminders (no diagnosis, no doses) | Pi |
| F8 | Daily report in Markdown, CSV and JSON | Pi |
| F9 | 3D dashboard with live task status of both boards | Pi |
| F10 | Safe state when the link or a sensor fails | ESP32-S3 |

Technology elements claimed: E01–E07, E10, E12–E14, E16, bonus A02. See Section 7 of the report.

## Repository layout

```
chuong-heo/                 Final version (described in the report)
├── esp32/                  PlatformIO project for the YoloUNO
│   ├── main.cpp            Firmware: 8 FreeRTOS tasks, gate FSM, framed link, inference, statistics
│   ├── model.h             Model weights in C, exported by train.py
│   ├── platformio.ini      Board and libraries
│   └── boards/             YoloUNO board definition
├── tests/                  Model equivalence (C vs scikit-learn) and link-layer tests
└── pi/
    ├── server.py           Hub: serial link, WebSocket, HTTP API, automation rules
    ├── link.py             Framed link with CRC, ACK and resend
    ├── rtos.py             Priority scheduler, queues, semaphores, task timing
    ├── db.py               SQLite: pigs, weighings, treatments, feed, climate, events
    ├── analytics.py        Growth, ration, FCR, health flags
    ├── report.py           Daily report (md / csv / json)
    ├── train.py            Trains the models and writes esp32/model.h
    ├── measure.py          Hardware measurements for report Section 4
    ├── demo_can.py         Weigh pigs from a terminal
    ├── thu_model.py        Try the model in a terminal
    ├── install.sh          Install + systemd service
    ├── web/                3D dashboard (three.js)
    └── heo_so_ky_mo_phong.csv   Simulated weighing data (1,500 virtual pigs)
report/                     Report source (Markdown) and figures
```

## Hardware

| Part | YoloUNO pin | Interface |
|---|---|---|
| DHT20 temperature/humidity | SDA 11, SCL 12 | I2C |
| LCD 16×2 (0x21) | SDA 11, SCL 12 | I2C |
| Rain sensor | A0 (GPIO1), D2 (GPIO5) | ADC, digital |
| LDR | A1 (GPIO2) | ADC |
| Roof servo, continuous | D3 (GPIO6) | PWM 50 Hz |
| Growing-pen gate servo | D4 (GPIO7) | PWM 50 Hz |
| Market-pen gate servo | D8 (GPIO17) | PWM 50 Hz |
| Fan relay, barn lamp, feed lamp | D5, D6, D7 (GPIO8, 9, 10) | Digital out |
| Feed button | BOOT (GPIO0) | Digital in |

The ESP32-S3 is connected to the Raspberry Pi with a USB cable.

## Getting started

`esp32/model.h` is committed, so the two boards can be set up in any order.

### 1. Raspberry Pi

Requirements: Raspberry Pi OS, Python 3, network access. The path must not contain spaces.

```bash
scp -r chuong-heo pi@raspberrypi.local:~
ssh pi@raspberrypi.local
cd ~/chuong-heo/pi && bash install.sh      # run as a normal user, not with sudo
```

`install.sh` installs `aiohttp`, `pyserial`, `scikit-learn` and `pandas`, adds the user to the `dialout` group, trains the models and registers the `chuong-heo` systemd service, which starts at boot.

Then open `http://<Pi address>:8080` on a phone or laptop on the same network.

If the Pi has several USB serial devices, set the port in the service file: `Environment=BARN_PORT=/dev/ttyACM0`.

### 2. ESP32-S3 (YoloUNO)

`chuong-heo/esp32/` is a ready PlatformIO project; the libraries (ArduinoJson 7, ESP32Servo, LiquidCrystal_I2C, DHT20) are downloaded automatically.

```bash
cd chuong-heo/esp32
pio run -t upload            # build and upload (or the PlatformIO "Upload" button in VS Code)
```

1. If the board is plugged into the Pi, free the port first: `sudo systemctl stop chuong-heo`, then `sudo systemctl start chuong-heo` after uploading.
2. Check the LCD: the last character of line 1 is `P` when the Pi is connected and `!` when it is not.
3. After every retraining (`python3 train.py`), upload again because `model.h` changes.

### 3. Run without the board

```bash
cd chuong-heo/pi
python3 server.py --demo        # simulated board, separate data, does not touch barn.db
```

## Usage

| Command (in `chuong-heo/pi`) | Purpose |
|---|---|
| `python3 demo_can.py` | Weigh pigs from a terminal: `40 85` = new pig 40 kg, 85 days; `#2 60 128` = reweigh pig 2 |
| `python3 report.py [YYYY-MM-DD] [md\|csv\|json]` | Print the daily report |
| `python3 measure.py 300` | Collect task timing, stack, latency and link statistics |
| `python3 train.py` | Retrain the models; upload the firmware again because `model.h` changes |
| `python3 thu_model.py` | Try the model interactively |
| `python3 ../tests/test_model_equivalence.py` | Check that `model.h` on the ESP32 matches scikit-learn (300 test pigs) |
| `python3 ../tests/test_link.py` | Link test with corrupted frames: nothing lost, nothing run twice |

Link test on the real hardware (T7): `curl -H "Content-Type: application/json" -d '{"corrupt": 0.05, "esp_every": 20}' http://localhost:8080/api/cmd` corrupts 5 % of the Pi's frames and 1 in 20 of the ESP32's frames; send `{"corrupt": 0, "esp_every": 0}` to stop.

Service management:

```bash
journalctl -u chuong-heo -f           # follow the log
sudo systemctl restart chuong-heo     # restart
sudo systemctl stop chuong-heo        # stop before uploading firmware
```

HTTP API examples:

```bash
curl http://localhost:8080/api/pigs
curl http://localhost:8080/api/tasks          # live task status of both boards and link statistics
curl "http://localhost:8080/api/report?fmt=md"
curl -H "Content-Type: application/json" -d '{"weigh": 42, "age": 88}' http://localhost:8080/api/cmd
```

Files created at run time: `barn.db`, `config.json` (thresholds and settings), `model.joblib`, `reports/`.

### Roof calibration (first run)

The roof servo rotates continuously, so its position is estimated from running time.

The web page is in Vietnamese; the labels below are the ones shown on screen.

1. Use the slider "Chạy tay servo 1, tốc độ" to fully retract the roof, then in *Cài đặt thiết bị* (device settings) press "Thu" on the line "Mái thực tế đang".
2. Measure how many seconds the roof takes for full travel at speed 3 and enter it in "Hành trình mái" (roof travel).
3. If "Che" (cover) retracts the roof instead, tick "Đảo chiều mái" (reverse roof).

## Testing

All 13 functional scenarios (sorting, refusal while busy, out-of-range input, manual override, button feeding, corrupted frames, link loss, midnight report, DHT20 unplugged, fan hysteresis, lamp and rain roof, scheduled feeding) passed on the real hardware, end to end from sensor to dashboard. Details, model accuracy and timing analysis are in Section 4 of the report.

## Limitations

- The models are trained on **simulated** data around the NRC 2012 growth curve, not on real pigs.
- Weight is entered by hand; there is no load cell.
- Feed amounts are calculated, not weighed, so FCR is an estimate.
- Roof position is estimated from servo running time.
- Health output is reminders only; it does not diagnose or prescribe.
- The dashboard has **no login**: keep it on a trusted network and do not expose port 8080 to the internet.


## References

- NRC (2012), *Nutrient Requirements of Swine*, as tabulated in the [Merck Veterinary Manual](https://www.merckvetmanual.com/multimedia/table/dietary-nutrient-requirements-of-growing-pigs-allowed-ad-lib-feed-90-dry-matter)
- Cross et al. (2020), [Feeding behavior of grow-finish swine and the impacts of heat stress](https://pmc.ncbi.nlm.nih.gov/articles/PMC7201167)
- [35/VBHN-BNNMT (2025), Appendix 07](https://datafiles.chinhphu.vn/cpp/files/vbpq/2025/8/35-vbhn-bnnmt.pdf): mandatory vaccinations
- Liu & Layland (1973), rate-monotonic scheduling; Espressif, ESP-IDF FreeRTOS (SMP) guide

Full reference list: report, References section.
