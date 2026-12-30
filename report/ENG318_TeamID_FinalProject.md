---
title: "Smart Pig Barn: Weighing, Sorting and Feeding with ESP32-S3 and Raspberry Pi"
subtitle: "ENG 318 Embedded Systems — Final Project Report"
course: "ENG 318 Embedded Systems, Fall 2026, Fulbright University Vietnam"
instructor: "Dr. Le Trong Nhan"
---

<!--
EDITING NOTES (delete before exporting to PDF)
- Every "TODO" marker below is something only the team can supply (measurements, photos, links, confirmation).
- Rename the exported PDF to ENG318_<TeamID>_FinalProject.pdf, as the requirements document asks.
- The 8-task firmware, model.h, link.py, rtos.py, measure.py and tests/ are now in the working folder.
  Commit and push them, upload the new firmware, and run measure.py on the real board before filling Section 4.3.
-->

# Smart Pig Barn: Weighing, Sorting and Feeding with ESP32-S3 and Raspberry Pi

**ENG 318 Embedded Systems — Final Project Report**
Fulbright University Vietnam, Fall 2026
Instructor: Dr. Le Trong Nhan

| Item | Details |
|---|---|
| Team ID | Group 6 |
| Members | Trần Hồng Phúc (240028)<br>Nguyễn Ngọc Anh Thư (240065) |
| Source code | https://github.com/Pipu13/Smart_Pig_Farm |
| Demo video | link: https://drive.google.com/file/d/14BwWPShlkhI-bjjue-ahjs8kvAwpyW7O/view?usp=sharing, recorded on the real hardware |
| Submission date | 24.12.2026 |

---

## Abstract

This project builds a small smart pig barn that weighs a pig, decides on the microcontroller whether the pig is close to market weight, and opens the matching gate. An ESP32-S3 (YoloUNO) is the real-time node. It runs eight FreeRTOS tasks for sensing, a gate finite-state machine, a small neural network and logistic-regression classifier, and a checksummed serial link. A Raspberry Pi is the edge gateway. It keeps each pig's history in SQLite, forecasts growth, plans the daily feed ration, writes a daily report and serves a 3D web dashboard.

The ESP32 inference code, compiled from the exported `model.h`, gave the same sorting decision as the reference scikit-learn model on 300 of 300 test inputs. In a link test with frames deliberately corrupted in both directions, no command was lost and none ran twice. All functional scenarios passed on the real hardware. On the simulated dataset, the growth model reduced the mean absolute error of the 14-day gain forecast from 0.098 kg/day (NRC table) to 0.066 kg/day. Timing, stack usage and latency measured on the real boards are reported in Section 4.3.

**Keywords:** ESP32-S3, FreeRTOS, Raspberry Pi, TinyML, finite-state machine, rate-monotonic scheduling, precision livestock farming.

---

## Table of contents

1. [Introduction](#1-introduction)
2. [System design](#2-system-design)
3. [Implementation](#3-implementation)
4. [Testing and measurement](#4-testing-and-measurement)
5. [Conclusion](#5-conclusion)
6. [Source code guide](#6-source-code-guide)
7. [Self-assessment](#7-self-assessment)
8. [Task allocation](#8-task-allocation)
9. [Use of AI tools](#9-use-of-ai-tools)
10. [References](#references)

---

## 1. Introduction

### 1.1 Problem statement

Pigs of the same age grow at different rates. When a farm sells by a fixed calendar, some pigs leave before they reach a good weight and others are fed longer than needed. According to the NRC (2012) requirements for growing pigs, average daily gain rises from 758 g/day at 25–50 kg to 917 g/day at 75–100 kg, while feed intake rises from 1,582 to 2,636 g/day [1]. Feed per kilogram of gain therefore grows with body weight, so selling each pig at the right time directly saves feed.

Small and medium farms usually weigh pigs by hand. This gives a number but no record, no forecast and no action. Precision livestock farming aims to close this loop with continuous, automatic monitoring of individual animals [7], and automatic weighing is one of its central tools [8].

Heat stress is the second factor. A study of grow-finish pigs classifies the daily maximum temperature–humidity index (THI) as *alert* from 23.33 °C, *danger* from 26.11 °C and *emergency* above 28.88 °C, with clear changes in feeding behaviour [2]. Barn climate must therefore be controlled continuously, including when the operator or the server is absent.

### 1.2 Objectives

The system closes the loop *weigh → decide → move the pig → update its ration*, with the following goals:

1. Make the sorting decision and move the gates on the microcontroller, in real time, without depending on the server.
2. Keep the barn in a safe state when the link, the server or a sensor fails.
3. Keep a record of every pig and turn it into a growth forecast, a daily ration and a daily report.
4. Give the farmer one interface to monitor and control the whole barn.

### 1.3 Proposed features

| No. | Feature | Board |
|---|---|---|
| F1 | **Weigh and sort.** A model chooses the growing pen or the market pen; the gate opens, holds and closes by itself. | ESP32-S3 |
| F2 | **Climate control.** Fan by temperature, barn lamp by light level, rain roof by rain level; thresholds are tuned on the web page. | Both |
| F3 | **Feeding.** At scheduled times, from the web page or from the button on the board; a lamp blinks for 10 s in place of a feeder motor. | Both |
| F4 | **Pig records.** Weighings, treatments, status and sale date for each pig. | Raspberry Pi |
| F5 | **Growth forecast.** Shifts from the model to measured data as weighings accumulate. | Raspberry Pi |
| F6 | **Daily ration.** Computed per pig, adjusted to a target sale date, with the feed conversion ratio (FCR). | Raspberry Pi |
| F7 | **Health flags and vaccine reminders.** Each flag states its reason; the system makes no diagnosis and gives no doses. | Raspberry Pi |
| F8 | **Daily report** in Markdown, CSV and JSON. | Raspberry Pi |
| F9 | **3D dashboard.** Click a pig or a device to inspect or control it; live task status of both boards. | Raspberry Pi |
| F10 | **Safe state** when the link or a sensor fails. | ESP32-S3 |

### 1.4 Reused and newly developed parts

| Origin | Parts |
|---|---|
| Course materials | The YoloUNO board definition (`boards/yolo_uno.json`), the I2C pins and the DHT20/LCD reading come from the course template *YoloUNO_PlatformIO-DHT20_LCD* (LAB2). The firmware structure of a serial-receive task that puts commands into a queue for a control task, with a mutex around shared resources, follows the course sample `esp32_sample.cpp` (LAB3, Week 8). The serial-port search on the Pi (`find_port()`, `/dev/serial/by-id`, `ttyACM`, `ttyUSB`) and the JSON message style with `type` and acknowledgements come from the Week 5 UART example (`protocol.py`); this project replaced its one-JSON-per-line format with framed messages and a CRC. |
| Third-party libraries | DHT20 [6], ESP32Servo, LiquidCrystal_I2C, ArduinoJson 7 (ESP32); aiohttp, pyserial, scikit-learn [10], pandas, three.js (Pi and web). |
| Developed for this project | Firmware task structure, gate FSM, framed serial protocol, on-device inference code and exported model, Pi scheduler (`rtos.py`), link layer (`link.py`), database, analytics, reports, measurement script and web dashboard. AI assistance is declared in Section 9. |

---

## 2. System design

### 2.1 Architecture

The design follows one rule: **the ESP32-S3 owns everything that must happen on time, and the Raspberry Pi owns everything that needs history.** Gate movement, sensing, debouncing and the safe state never wait for the Pi. If the Pi disappears, the barn stays safe.

![Figure 1. System architecture](figures/fig1_architecture.png)

*Figure 1. System architecture. The ESP32-S3 senses, infers and acts; the Raspberry Pi stores, plans and serves.*

### 2.2 ESP32-S3 tasks

The firmware has eight FreeRTOS tasks. They share data only through three queues, one binary semaphore and three mutexes; timing counters use a short critical section. Only the Control task writes to the servos, fan and lamps, so two tasks can never drive the same output.

| Task | Priority | Period | Stack (bytes) | Core | Reason for the priority |
|---|:-:|---|--:|:-:|---|
| Control | 5 | event | 4,096 | 1 | Moves the gates and enters the safe state; must pre-empt all other tasks |
| CommRx | 4 | 10 ms | 6,144 | 0 | Empties the serial buffer before it overflows and detects a lost link |
| Input | 4 | 20 ms | 2,560 | 1 | Debounces the button (stable for 40 ms) and blinks the feed lamp |
| AI | 3 | event | 4,096 | 1 | Short burst of arithmetic after each weighing |
| Sensor | 3 | 500 ms | 5,120 | 1 | Reads the DHT20 every 1.1 s; filters rain and light on every run |
| CommTx | 2 | event | 4,096 | 0 | Sending may wait behind sensing and control |
| Display | 1 | event | 3,072 | 0 | A late LCD update has no consequence |
| Stats | 1 | 5,000 ms | 5,120 | 0 | Reports run-time statistics of the others, so it must not disturb them |

Among periodic tasks, a shorter period never has a lower priority, which follows the rate-monotonic order [3]. CommRx and Input share a level because both jobs are short. Stack sizes were set with a margin and are checked against the measured high-water marks in Section 4.3.

### 2.3 Inter-task communication

![Figure 2. Tasks, queues and semaphore](figures/fig2_tasks.png)

*Figure 2. Tasks (boxes), queues and semaphore (rounded). AI and CommRx also reply through txQ; those lines are omitted.*

| Object | Type | Producer | Consumer | Content |
|---|---|---|---|---|
| `ctrlQ` | queue, 12 items | CommRx, AI, Sensor, timer | Control | Commands, AI results, timer events, link loss |
| `aiQ` | queue, 4 items | Control, CommRx | AI | Weight, age, measured gain, target weight |
| `txQ` | queue, 12 items | all tasks | CommTx | JSON messages; a full queue drops and counts, never blocks |
| `dataReady` | binary semaphore | Sensor | Display | New readings are available |
| `stateMutex` | mutex | all tasks | all tasks | Latest readings and output states |
| `i2cMutex` | mutex | Sensor, Display | DHT20, LCD | One user of the I2C bus at a time |
| `bufMutex` | mutex | all tasks that send messages | shared buffer | Protects the shared message buffer before it is copied into `txQ` |

No global variable is read or written outside one of these objects (requirement of element E02). Queues carry data by copy and the mutexes use priority inheritance, which bounds priority inversion [12].

### 2.4 Gate finite-state machine

The FSM runs inside the Control task and advances only when an event arrives in `ctrlQ`. Each timer event carries a sequence number, so an event that belongs to a state already left is ignored.

![Figure 3. Gate state machine](figures/fig3_fsm.png)

*Figure 3. Gate state machine. Dashed lines are failure paths.*

| State | Entry action | Leaving event | Next state |
|---|---|---|---|
| Idle | Stop timer | `Weigh` | Infer (or Close other, if the Pi names the gate) |
| Infer | Send job to `aiQ` | `AiDone` / no result in 0.5 s or link lost | Close other / Idle |
| Close other | Close the opposite gate (skipped if closed) | Timer 1 s | Open |
| Open | Chosen gate to 180° | Timer 1 s / link lost | Hold / Close |
| Hold | Pig walks through | Timer 5 s / link lost | Close |
| Close | Chosen gate to 0° | Timer 1 s | Idle |

A manual gate command from the dashboard cancels sorting from any state and returns to Idle. A second `Weigh` while the FSM is not in Idle is refused with a message.

### 2.5 ESP32-S3 ↔ Raspberry Pi data format

Both directions use the same frame over the USB serial port (UART through the on-board USB bridge) at 115,200 baud.

| Field | Start | Length | Sequence | Payload | CRC |
|---|---|---|---|---|---|
| Size (bytes) | 1 | 2 | 1 | 1–900 | 2 |
| Value | `0xAA` | low byte first | 0–255 | JSON text | CRC-16/CCITT-FALSE over length, sequence and payload, low byte first |

Error handling:

- The ESP32 acknowledges each command with its sequence number.
- The Pi resends a command after 0.3 s without acknowledgement, up to three times, then logs it as lost.
- The ESP32 remembers the last 16 sequence numbers, so a resent command never runs twice.
- A frame with a wrong length or CRC, or one cut off for more than 100 ms, is discarded and counted.
- The Pi sends a heartbeat every second. After 5 s of silence the ESP32 enters the safe state.

| Message | Direction | Example payload |
|---|---|---|
| Weigh | Pi → ESP32 | `{"weigh":{"id":5,"kg":96,"age":150,"goal":100}}` |
| Set outputs | Pi → ESP32 | `{"fan":1,"s2":180}` |
| State change | ESP32 → Pi | `{"type":"fsm","st":"open","id":5,"k":"s3","p":0.96,"us":25}` |
| Telemetry | ESP32 → Pi | `{"type":"telemetry","temp":29.6,"hum":68.0,"rain_ao":3900}` |

### 2.6 Raspberry Pi tasks

The Pi program uses a small priority-based cooperative scheduler written for this project (`rtos.py`). It always runs the ready task with the highest priority, provides queues and semaphores, and measures the execution time of every run so the dashboard can show live task status.

| Task | Priority | Release | Work |
|---|:-:|---|---|
| Dispatch | 6 | message in rx queue | Handle one message from the ESP32 |
| Link | 5 | 100 ms | Heartbeat; resend unacknowledged commands |
| Roof | 4 | 50 ms | Time the roof servo and stop it at the end of travel |
| Feeder | 3 | 200 ms | Start and end scheduled meals |
| Logger | 2 | message in log queue | Write to SQLite |
| Clock | 1 | 1,000 ms | Store one climate row per minute; close the day at midnight |
| Monitor | 1 | 2,000 ms | Send task and link status to the web page |

### 2.7 Minimum requirements

| Code | Requirement | How it is met |
|---|---|---|
| M1 | Both boards used with different roles, exchanging data | ESP32-S3 is the real-time node, Pi is the edge gateway; framed serial link (Section 2.5) |
| M2 | ESP32-S3 firmware built on FreeRTOS tasks | Eight tasks, empty `loop()` (Section 2.2) |
| M3 | Wi-Fi/MQTT or UART communication | UART over the USB port with framing and CRC (Section 2.5)* |
| M4 | At least one AI inference task | AI task on the ESP32-S3 (Section 3.3); growth network on the Pi |

\*The serial link uses the UART exposed through the board's USB connector. The team has asked the instructor to confirm that this counts as UART for M3 and E10.

### 2.8 Mapping of features to technology elements

| Feature | Elements |
|---|---|
| F1 Weigh and sort | E01, E02, E03, E10, E16 |
| F2 Climate control | E06, E07 |
| F3 Feeding | E07, E10 |
| F4 Pig records | E13 |
| F5 Growth forecast | E13, E16 |
| F6 Daily ration | E13 |
| F7 Health flags | E13 |
| F8 Daily report | E13 |
| F9 Dashboard | E12, E14 |
| F10 Safe state | E05, E10 |
| Task timing and core assignment | E04, A02 |

Elements not used: E08 (no SPI or RS485 device), E09 and E15 (no MQTT or cloud broker; the Pi dashboard is local), E11 (Wi-Fi settings are not configured on the ESP32).

---

## 3. Implementation

### 3.1 Hardware

| Part | YoloUNO pin | Interface |
|---|---|---|
| DHT20 temperature and humidity | SDA 11, SCL 12 | I2C |
| LCD 16×2, address 0x21 | SDA 11, SCL 12 | I2C |
| Rain sensor | A0 (GPIO1), D2 (GPIO5) | ADC, digital |
| Light sensor (LDR) | A1 (GPIO2) | ADC |
| Roof servo, continuous rotation | D3 (GPIO6) | PWM, 50 Hz |
| Growing-pen gate servo, 0–180° | D4 (GPIO7) | PWM, 50 Hz |
| Market-pen gate servo, 0–180° | D8 (GPIO17) | PWM, 50 Hz |
| Fan relay, barn lamp, feed lamp | D5, D6, D7 (GPIO8, 9, 10) | Digital output |
| Feed button | BOOT button (GPIO0) | Digital input, debounced |

Figures 4–8 show the assembled prototype. The barn is a laser-cut acrylic house on a 3D-printed base with two pens; each part carries a paper label.

![Figure 4. Assembled barn, top view](figures/hw1_top.jpg)

*Figure 4. Top view. Labelled: rain sensor, fan, DHT20, LED board, roof servo, feed lamp, and a gate servo ("Door"). The YoloUNO ESP32-S3 sits on the breadboard under the LED board; the Raspberry Pi is on the right.*

![Figure 5. Pen gates](figures/hw2_gates.jpg)

*Figure 5. Front of the barn. Door 1 is the growing-pen gate (servo on D4) and Door 2 the market-pen gate (servo on D8); both are driven by the gate state machine.*

![Figure 6. Fan, relay and DHT20](figures/hw3_fan_dht20.jpg)

*Figure 6. The fan is switched by a 1-channel relay module on D5; the DHT20 temperature and humidity sensor is mounted beside it on the I2C bus.*

![Figure 7. ESP32-S3 and Raspberry Pi](figures/hw4_esp32_pi.jpg)

*Figure 7. The YoloUNO ESP32-S3 (bottom left) connects to the Raspberry Pi (right) by a USB cable, which carries the framed serial link and powers the board.*

![Figure 8. Side view with LCD and LDR](figures/hw5_front_lcd.jpg)

*Figure 8. Side view: LCD 16×2 on the I2C bus, light sensor (LDR) and feed lamp.*

### 3.2 Weigh and sort (F1)

1. The user enters weight and age on the web page or in the terminal; the Pi stores the weighing.
2. The Pi sends weight, age, measured gain (if known) and target weight to the ESP32.
3. The AI task returns the probability that the pig reaches the target weight within 14 days.
4. If the probability is at least 50 %, or the pig is already at the target, the market gate opens; otherwise the growing-pen gate opens.
5. The gate stays open for 5 s (configurable), then closes. Every state change is sent to the Pi and shown live.

If weight and age fall outside the range the model was trained on, the Pi names the gate from a fixed weight threshold (90 kg by default) and records the reason. This avoids trusting the model where it has never seen data.

### 3.3 On-device model (E16)

The training script (`train.py`) exports the model weights as C arrays to `esp32/model.h`, so inference needs no external library and no dynamic memory, following the usual TinyML approach of running a small, fixed model directly on the microcontroller [11].

| Model | Inputs | Structure | Output |
|---|---|---|---|
| Growth | weight, age | 8 tanh hidden neurons, 1 linear output | Gain over the next 14 days (kg/day) |
| Sorting, new pig | distance to target, age | logistic regression | Probability of reaching the target |
| Sorting, weighed before | as above + measured gain | logistic regression | Probability of reaching the target |

The result of inference changes the behaviour of the system directly: it selects which gate the FSM opens.

### 3.4 Sensing and robustness (E05, E06, E07)

- **Rain and light:** median of 5 samples, then an exponential moving average with weight 0.4 on the new value.
- **DHT20:** read every 1.1 s, because the library refuses reads less than 1 s apart. Three failures in a row restart the I2C bus.
- **Hysteresis:** every threshold has a dead band (e.g. fan on above 30 °C, off below 29 °C), so outputs do not chatter.
- **Button:** accepted only after the level has been stable for 40 ms.
- **Safe state after link loss:** roof motor stopped, feed lamp off, any open gate closed, fan controlled locally from the last thresholds.

### 3.5 Raspberry Pi software (E12, E13)

| Module | Role |
|---|---|
| `server.py` | Single hub: serial link, WebSocket, HTTP API, automation rules |
| `link.py`, `rtos.py` | Framed link with resend; task scheduler, queues, semaphores |
| `db.py` | SQLite tables for pigs, weighings, treatments, feed, climate and events |
| `analytics.py` | Growth, ration, feed conversion, health flags |
| `report.py` | Daily report, closed automatically after midnight |
| `measure.py` | Collects the hardware measurements for Section 4 |

**Growth forecast.** The forecast mixes the measured gain with the model prediction:

> ĝ = w · g_measured + (1 − w) · g_model, with w = d / (d + 24)

where *d* is the number of days the pig has been observed. The constant 24 gave the lowest error on the validation set. A new pig (*d* = 0) relies on the model alone; a pig observed for a long time relies mostly on its own measurements.

**Daily ration.** The ration starts from the NRC intake for the pig's weight [1]. A maintenance part of 197 kcal ME × kg^0.60 stays fixed and the remainder scales with the planned gain. A target sale date can change the plan only between 80 % and 110 % of the predicted gain, so the system never plans an unrealistic growth rate.

**Health flags.** Weight loss, slow growth, growth below forecast and implausible readings each raise a flag with its reason. Vaccine reminders follow the mandatory diseases listed by the Vietnamese regulation [5]; they are prompts for a veterinarian, not prescriptions.

### 3.6 Dashboard (E14)

Every number on the page is computed on the Pi; the browser only displays data and sends commands over a WebSocket. The page shows each pig, every device, the daily report, live task status for both boards and the last 24 hours of climate.

![Figure 9. Sorting a pig](figures/fig4_dashboard_sort.png)

*Figure 9. Pig 5 (96 kg) is sent through the market gate (simulated board).*

![Figure 10. Pig record](figures/fig5_pig_record.png)

*Figure 10. Record of pig 2: measured and predicted growth against the NRC curve, ration and health flags (simulated board, sample pig).*

---

## 4. Testing and measurement

Two kinds of evidence are kept separate:

- **Simulation:** the real Pi server connected to a simulated board (`server.py --demo`), which speaks the same framed protocol and runs the same gate state machine and model as the firmware; plus the unit tests in `tests/` (model equivalence, link layer). Used during development, before the hardware was assembled.
- **Real hardware (end to end):** the ESP32-S3 with its sensors and actuators, connected to the Raspberry Pi and the web dashboard. All functional results and all timing measurements in this section come from this setup unless marked otherwise.

### 4.1 Functional test scenarios

| # | Scenario | Expected result | Simulation (PC, no board) | Real hardware (board + Pi + web) |
|:-:|---|---|:-:|:-:|
| T1 | New pig, 40 kg, 85 days | Growing-pen gate opens, then closes | Passed | Passed |
| T2 | New pig, 96 kg, 150 days | Market-pen gate opens, then closes | Passed | Passed |
| T3 | Second pig while a gate is moving | Refused with a message | Passed | Passed |
| T4 | 300 kg at 60 days (outside model range) | Pi names the gate and logs the reason | Passed | Passed |
| T5 | Gate moved by hand during sorting | Sorting cancelled and logged | Passed | Passed |
| T6 | Button on the board pressed | Feed lamp blinks 10 s, meal logged | — | Passed |
| T7 | Bytes corrupted in both directions | Bad frames dropped, commands resent | Passed | Passed |
| T8 | Pi server killed with a gate open and the roof moving | Roof stops and gate closes after 5 s | — | Passed |
| T9 | Date changes at midnight | Report for the previous day is written | — | Passed |
| T10 | DHT20 unplugged, then reconnected | Error count rises, bus restarts, system keeps running and resumes readings | — | Passed |
| T11 | DHT20 warmed above 30 °C, then left to cool | Fan turns on above 30 °C and off only below 29 °C (hysteresis, no chattering) | — | Passed |
| T12 | LDR covered; water dropped on the rain sensor | Barn lamp turns on; roof extends and stops at the end of travel | — | Passed |
| T13 | Feeding time scheduled one minute ahead | Feed lamp blinks 10 s at the set time and the meal is logged | — | Passed |

All thirteen scenarios passed on the real hardware, tested end to end: the physical input on the ESP32-S3, the decision and output on the board, and the matching event and state shown on the Pi dashboard. T1–T5 were also run against the simulated board and T7 with the link test; the other scenarios depend on the physical board (button, USB cable, sensors) or on the wall clock and were tested on hardware only, so their simulation column is marked “—”.

In the software corruption test (`tests/test_link.py`, 5 % of frames corrupted in each direction), the Pi detected 6 bad frames and the model of the ESP32 receiver detected 12. Fifteen commands were resent, none of 175 commands were lost, and the 6 resent duplicates were filtered so every command ran exactly once. On the hardware, the same test is run by sending `{"corrupt": 0.05, "esp_every": 20}` to `/api/cmd`, which corrupts 5 % of the Pi's frames and 1 in 20 of the ESP32's frames.


| Test ID | Scope | Key Metrics / Evidence | Status |
| :--- | :--- | :--- | :--- |
| T7 (Live HW) | Pi ↔ ESP32-S3 USB Serial (`/api/tasks`) | 36 sent, 36 acked, 0 pending, 0 lost, 0 resent, 1 bad CRC, 7 cut, RTT med 9.7 ms / p95 18.5 ms | Passed |
| T7-sim (`test_link.py`) | Framing/CRC & retry logic (fault-injected model) | CRC `0x29B1` PASS; 175 sent, 15 resent, 0 lost; 6 Pi / 12 ESP bad frames caught; 6 duplicates filtered; all 175 executed once | PASS |

Logging:
{"ok": true}{"ok": true}{"type": "tasks", "pi": [{"name": "Dispatch", "prio": 6, "release": "queue rx", "runs": 2159, "mean_us": 272, "max_us": 889, "jitter_ms": 0.0, "load": 0.06, "errors": 0, "queue": 0}, {"name": "Link", "prio": 5, "release": "100 ms", "runs": 9603, "mean_us": 60, "max_us": 1221, "jitter_ms": 58.8, "load": 0.06, "errors": 0, "queue": null}, {"name": "Roof", "prio": 4, "release": "50 ms", "runs": 19205, "mean_us": 27, "max_us": 1632, "jitter_ms": 58.9, "load": 0.05, "errors": 0, "queue": null}, {"name": "Feeder", "prio": 3, "release": "200 ms", "runs": 4802, "mean_us": 85, "max_us": 18096, "jitter_ms": 59.1, "load": 0.04, "errors": 0, "queue": null}, {"name": "Logger", "prio": 2, "release": "queue log", "runs": 28, "mean_us": 7638, "max_us": 53312, "jitter_ms": 0.0, "load": 0.02, "errors": 0, "queue": 0}, {"name": "Clock", "prio": 1, "release": "1000 ms", "runs": 960, "mean_us": 31, "max_us": 533, "jitter_ms": 21.6, "load": 0.0, "errors": 0, "queue": null}, {"name": "Monitor", "prio": 1, "release": "2000 ms", "runs": 480, "mean_us": 794, "max_us": 903, "jitter_ms": 18.9, "load": 0.04, "errors": 0, "queue": null}], "esp": {"age_s": 3.2, "up_s": 2896, "heap": 251272, "heap_min": 243788, "link": {"rx": 937, "crc": 0, "len": 0, "cut": 0, "dup": 0, "tx": 2195, "drop": 0, "lost": 0}, "tasks": [{"name": "Control", "prio": 5, "period_ms": 0, "core": 1, "runs": 46, "mean_us": 134, "max_us": 338, "stack_free": 1680}, {"name": "CommRx", "prio": 4, "period_ms": 10, "core": 0, "runs": 95705, "mean_us": 4, "max_us": 358, "stack_free": 4264}, {"name": "Input", "prio": 4, "period_ms": 20, "core": 1, "runs": 47853, "mean_us": 7, "max_us": 18, "stack_free": 1816}, {"name": "AI", "prio": 3, "period_ms": 0, "core": 1, "runs": 0, "mean_us": 0, "max_us": 0, "stack_free": 1732}, {"name": "Sensor", "prio": 3, "period_ms": 500, "core": 1, "runs": 1915, "mean_us": 15732, "max_us": 46286, "stack_free": 2892}, {"name": "CommTx", "prio": 2, "period_ms": 0, "core": 0, "runs": 2195, "mean_us": 126, "max_us": 957, "stack_free": 3276}, {"name": "Display", "prio": 1, "period_ms": 0, "core": 0, "runs": 1914, "mean_us": 54712, "max_us": 55722, "stack_free": 596}, {"name": "Stats", "prio": 1, "period_ms": 5000, "core": 0, "runs": 191, "mean_us": 1247, "max_us": 1415, "stack_free": 3104}]}, "link": {"sent": 36, "resent": 0, "lost": 0, "acked": 36, "pending": 0, "rx": 2195, "bad_crc": 1, "bad_len": 0, "cut": 7, "corrupted": 0, "rtt_med_ms": 9.7, "rtt_p95_ms": 18.5, "rtt_n": 

Measured time to safe state in T8: 5 seconds

Video timestamp:
- T5: 2:42
- T10: 3:10 
- T11: 1:40
https://drive.google.com/file/d/14BwWPShlkhI-bjjue-ahjs8kvAwpyW7O/view?usp=sharing

### 4.2 Model accuracy

**Dataset.** The data are *simulated*, not measured on real pigs: 1,500 virtual pigs grown around the NRC table [1] with individual variation, 12 % slow growers and 0.5 kg scale noise. Pigs are split 1,050 / 225 / 225 for training, validation and test, so no pig appears in two sets.

**Growth forecast** — mean absolute error on 1,718 test weighings:

| Method | MAE (kg/day) |
|---|--:|
| NRC table only | 0.098 |
| Last measured gain only | 0.100 |
| Neural network | 0.070 |
| Network mixed with measured gain | **0.066** |

The network reduces the error by about 29 % compared with the NRC table. Mixing in measured gain improves it only slightly further on simulated data.

**Sorting.** F1 score is 0.985 for new pigs and 0.987 for pigs weighed before. The high score mainly reflects that the label depends strongly on current weight.

**Equivalence of the two implementations** (`tests/test_model_equivalence.py`). On 300 test inputs, the C code in `model.h` gave the same decision as scikit-learn every time; the largest probability difference was 4.6 × 10⁻⁶ and the largest growth difference 2.2 × 10⁻⁷ kg/day, both due to single-precision arithmetic.

### 4.3 Hardware measurements


**ESP32-S3 task timing and stack**

| Task | Prio | Core | Runs | Mean time (µs) | Worst time C (µs) | Period T | U = C/T | Free stack (bytes) |
|---|---|---|---|---|---|---|---|---|
| Control | 5 | 1 | 61 | 152 | 359 | 4956 ms (avg) | 0.00007 | 1540 |
| CommRx | 4 | 0 | 30230 | 5 | 372 | 10 ms | 0.03720 | 4264 |
| Input | 4 | 1 | 15115 | 7 | 18 | 20 ms | 0.00090 | 1816 |
| AI | 3 | 1 | 2 | 103 | 105 | 151151 ms (avg) | 0.00000 | 1700 |
| Sensor | 3 | 1 | 605 | 15689 | 46289 | 500 ms | 0.09258 | 2892 |
| CommTx | 2 | 0 | 789 | 112 | 932 | 383 ms (avg) | 0.00243 | 3320 |
| Display | 1 | 0 | 604 | 54729 | 55720 | 501 ms (avg) | 0.11133 | 980 |
| Stats | 1 | 0 | 60 | 1236 | 1450 | 5000 ms | 0.00029 | 3136 |

**System values**

| Quantity | Value |
|---|---|
| Command round trip, median / 95th percentile (ms) | 9.7 / 18.0 (n = 37) |
| Commands sent / resent / lost | 37 / 0 / 0 |
| Bad frames detected by the Pi / by the ESP32 | 0 / 0 |
| Inference time on the ESP32-S3, mean / max (µs) | 101.0 / 101 (n = 2) |
| Free heap, minimum (bytes) | 243788 |
| Response time with the Pi disconnected (s) | measure with a stopwatch or video (design value 5) |

### 4.4 Schedulability analysis (E04)

For each core, total utilisation is compared with the rate-monotonic bound of Liu and Layland [3]:

> U = Σ Cᵢ / Tᵢ ≤ n · (2^(1/n) − 1)

where Cᵢ is the worst measured execution time and Tᵢ the period of task *i*. With four tasks per core the bound is 0.757 for core 0 (CommRx, CommTx, Display, Stats) and for core 1 (Control, Input, AI, Sensor). The test is sufficient but not necessary [9]. If a core exceeds the bound, exact response-time analysis decides:

> Rᵢ = Cᵢ + Σ_{j ∈ hp(i)} ⌈Rᵢ / Tⱼ⌉ · Cⱼ ≤ Tᵢ

where hp(*i*) is the set of tasks on the same core with equal or higher priority. Event-driven tasks have no fixed period, so `measure.py` uses the average interval between their runs during the test.

| Core | Tasks | U measured | Bound | Result |
|---|---|---|---|---|
| 0 | CommRx, CommTx, Display, Stats | 0.1499 | 0.757 | schedulable |
| 1 | Control, Input, Sensor | 0.0935 | 0.780 | schedulable |

Response-time analysis (R ≤ T means the deadline is met):

| Core | Task | C (µs) | R (µs) | T (µs) | Deadline met |
|---|---|---|---|---|---|
| 0 | CommRx | 358 | 358 | 10000 | yes |
| 0 | CommTx | 957 | 1315 | 402134 | yes |
| 0 | Display | 55704 | 60582 | 500005 | yes |
| 0 | Stats | 1415 | 60582 | 5000000 | yes |
| 1 | Control | 338 | 338 | 6565280 | yes |
| 1 | Input | 18 | 356 | 20000 | yes |
| 1 | Sensor | 46286 | 46678 | 500000 | yes |


### 4.5 Dual-core partitioning (A02)

ESP-IDF FreeRTOS allows each task to be pinned to one core [4]. The measurement script sorts tasks by decreasing utilisation and applies First Fit, Best Fit and Worst Fit with the bound above. With a light load, First and Best Fit place every task on one core, while Worst Fit balances the two cores, which leaves more slack for Wi-Fi and the serial driver.

| Heuristic | Core 0 | Core 1 |
|---|---|---|
| First Fit | Display, Sensor, CommRx, CommTx, Input, Stats, Control, AI (U = 0.2448) | — (U = 0.0000) |
| Best Fit | Display, Sensor, CommRx, CommTx, Input, Stats, Control, AI (U = 0.2448) | — (U = 0.0000) |
| Worst Fit | Sensor, CommRx, Stats (U = 0.1301) | Display, CommTx, Input, Control, AI (U = 0.1147) |
| Used in firmware | CommRx, CommTx, Display, Stats (U = 0.1513) | Control, Input, AI, Sensor (U = 0.0936) |

---

## 5. Conclusion

### 5.1 Results achieved

The design assigns each job to the board that suits it: decisions and motion on the ESP32-S3, history and planning on the Raspberry Pi. On the real hardware the complete chain works, from weighing to gate movement, and the system recovers from corrupted frames and from a lost link. The on-device model matches the reference implementation exactly, and the growth forecast is more accurate than the standard NRC table on the simulated dataset.

### 5.2 Limitations

- The models learned from simulated pigs, so the reported accuracy does not yet describe real animals.
- Weight is typed in; there is no load cell.
- Feed amounts are calculated, not weighed, so the FCR is an estimate.
- The roof servo has no position sensor; its position is estimated from running time.
- Vaccine reminders are prompts for discussion with a veterinarian, not prescriptions.
- The dashboard has no login, so it must stay on a trusted network.

### 5.3 Future work

- Add a load cell with an HX711 amplifier and an RFID ear-tag reader, so weighing needs no typing.
- Collect real weighings: `train.py` already includes them once a pig has at least three spaced weighings.
- Add end switches to the roof and a real feeder motor.
- Forward telemetry over MQTT to an IoT broker (E09, E15) and add authentication to the dashboard.

---

## 6. Source code guide

Repository: [(GitHub link)](https://github.com/Pipu13/Smart_Pig_Farm). The `README.md` at the root of the repository repeats this guide.

### 6.1 Repository structure

```
chuong-heo/                 Final version described in this report
├── esp32/                  PlatformIO project for the YoloUNO
│   ├── main.cpp            Firmware: 8 FreeRTOS tasks, gate FSM, framed link, inference, statistics
│   ├── model.h             Model weights in C, generated by train.py
│   ├── platformio.ini      Board and libraries
│   └── boards/             YoloUNO board definition
├── tests/                  test_model_equivalence.py, test_link.py
└── pi/
    ├── server.py           Hub: serial link, WebSocket, HTTP API, automation rules
    ├── link.py             Framed link with CRC, acknowledgement and resend
    ├── rtos.py             Priority scheduler, queues, semaphores, task timing
    ├── db.py               SQLite database
    ├── analytics.py        Growth, ration, FCR, health flags
    ├── report.py           Daily report (Markdown, CSV, JSON)
    ├── train.py            Trains the models and writes esp32/model.h
    ├── measure.py          Hardware measurements for Section 4
    ├── demo_can.py         Weigh pigs from a terminal
    ├── thu_model.py        Try the model in a terminal
    ├── install.sh          Installation and systemd service
    ├── web/                3D dashboard (three.js)
    └── heo_so_ky_mo_phong.csv   Simulated weighing data (1,500 virtual pigs)
report/                     Source of this report and its figures
```

### 6.2 Requirements

| Item | Raspberry Pi | ESP32-S3 |
|---|---|---|
| Hardware | Raspberry Pi with Raspberry Pi OS, on the same network as the user's phone or laptop | YoloUNO (ESP32-S3), wired as in Section 3.1, connected to the Pi by USB |
| Software | Python 3; `aiohttp`, `pyserial`, `scikit-learn`, `pandas` (installed by `install.sh`) | PlatformIO |
| Libraries | — | DHT20 (R. Tillaart), ESP32Servo, LiquidCrystal_I2C, ArduinoJson 7 (downloaded by PlatformIO from `platformio.ini`) |

### 6.3 Installation on the Raspberry Pi

Install the Pi first, because training generates `esp32/model.h` for the firmware.

```bash
scp -r chuong-heo pi@raspberrypi.local:~
ssh pi@raspberrypi.local
cd ~/chuong-heo/pi && bash install.sh     # as a normal user, without sudo
```

The script:

1. installs the Python packages;
2. adds the user to the `dialout` group so the serial port can be opened;
3. trains the models (`train.py`) and writes `esp32/model.h`;
4. registers and starts the `chuong-heo` systemd service, which restarts automatically and starts at boot.

When it finishes it prints the dashboard address, `http://<Pi address>:8080`. The installation path must not contain spaces.

### 6.4 Building and uploading the ESP32-S3 firmware

`chuong-heo/esp32/` is a complete PlatformIO project for the YoloUNO (board file in `boards/`, libraries in `platformio.ini`), and `model.h` is committed, so the firmware builds without the Pi.

1. Install PlatformIO (VS Code extension or `pip install platformio`).
2. Connect the YoloUNO to the computer that builds the firmware. If it is the Pi, first free the port: `sudo systemctl stop chuong-heo`.
3. Build and upload: `cd chuong-heo/esp32 && pio run -t upload`. PlatformIO downloads ArduinoJson 7, ESP32Servo, LiquidCrystal_I2C and DHT20.
4. Reconnect the board to the Pi and restart the service: `sudo systemctl start chuong-heo`.
5. Check the LCD: the last character of line 1 is `P` when the Pi is connected and `!` when it is not.

After every retraining (`python3 train.py`), `model.h` changes: upload the firmware again.

### 6.5 Configuration

| Setting | Where | Default |
|---|---|---|
| Serial port | `Environment=BARN_PORT=/dev/ttyACM0` in `/etc/systemd/system/chuong-heo.service` (only needed with several USB serial devices) | detected automatically |
| Fan threshold | Web page, card *Tự động theo ngưỡng* ("Bật quạt khi nhiệt độ trên") | on > 30 °C, off < 29 °C |
| Barn lamp threshold | Same card ("Bật đèn khi LDR dưới") | on when LDR < 1200, off > 1300 |
| Rain roof threshold | Same card ("Che mái khi A0 dưới") and *Cài đặt thiết bị* ("Khô bao lâu thì thu mái") | cover when rain AO < 2500, retract when > 2600 for 30 s |
| Target weight, AI on/off, fallback weight, gate hold time | *Cài đặt thiết bị* ("Cân nặng mục tiêu khi bán", "Để model AI chọn khu", "Mốc số ký khi không dùng AI", "Giữ cổng mở") | 100 kg, on, 90 kg, 5 s |
| Gate angles | *Cài đặt thiết bị* ("Góc đóng servo 2/3", "Góc mở servo 2/3") | closed 0°, open 180° |
| Feeding times | Card *Giờ cho ăn* ("Thêm giờ") | 06:30, 11:00, 17:00 |
| Roof travel time, roof direction | *Cài đặt thiết bị* ("Hành trình mái", "Đảo chiều mái"); calibrate on first run, see below | 3 s, not reversed |
| Time zone (feeding schedule, midnight report) | `sudo timedatectl set-timezone Asia/Ho_Chi_Minh` | system clock |

All settings are stored in `pi/config.json` and survive restarts.

**Roof calibration.** The roof servo rotates continuously, so its position is estimated from running time. On first run, in the web page: (1) use the slider "Chạy tay servo 1, tốc độ" to retract the roof fully, then press "Thu" on the line "Mái thực tế đang" in *Cài đặt thiết bị*; (2) measure the seconds the roof needs for full travel at speed 3 and enter it in "Hành trình mái"; (3) if "Che" (cover) retracts the roof, tick "Đảo chiều mái".

### 6.6 Running and using the system

| Command (in `chuong-heo/pi`) | Purpose |
|---|---|
| `python3 server.py` | Run the server manually (normally started by the service) |
| `python3 server.py --demo` | Run with a simulated board and separate data; `barn.db` is not touched |
| `python3 demo_can.py` | Weigh from a terminal: `40 85` = new pig 40 kg, 85 days; `#2 60 128` = reweigh pig 2 |
| `python3 report.py [YYYY-MM-DD] [md\|csv\|json]` | Print the daily report |
| `python3 measure.py 300` | Collect task timing, stack, latency and link statistics |
| `python3 train.py` | Retrain the models |
| `python3 thu_model.py` | Try the model interactively |
| `python3 ../tests/test_model_equivalence.py` | Check that `model.h` gives the same results as scikit-learn |
| `python3 ../tests/test_link.py` | Link test with corrupted frames (T7 in software) |

HTTP API:

```bash
curl http://localhost:8080/api/pigs
curl "http://localhost:8080/api/report?fmt=md"
curl -H "Content-Type: application/json" -d '{"weigh": 42, "age": 88}' http://localhost:8080/api/cmd
```

Files created at run time: `barn.db` (database), `config.json` (settings), `model.joblib` (trained model), `reports/` (daily reports).

### 6.7 Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Upload to the ESP32 fails: port busy | The Pi service holds the port: `sudo systemctl stop chuong-heo` |
| LCD shows `!`, dashboard shows board offline | Check the USB cable; check the log with `journalctl -u chuong-heo -f`; set `BARN_PORT` if several serial devices exist |
| Permission denied on `/dev/ttyACM0` | Log out and in again after installation so the `dialout` group applies |
| Feeding happens at the wrong time | Set the Pi time zone, then `sudo systemctl restart chuong-heo` |
| A gate opens in the wrong direction | Swap its open and closed angles in the device settings |
| Dashboard not reachable | Phone and Pi must be on the same network; try `http://<hostname>.local:8080` |

---

## 7. Self-assessment

Points are those the design targets. A row counts only once its hardware evidence is included in this report and the demo video.

| Code | Element | Points | Section | Evidence | Status |
|---|---|--:|---|---|---|
| E01 | FreeRTOS multitask firmware | 1.0 | 2.2, 4.3 | Task table measured on hardware | DONE |
| E02 | Inter-task communication | 1.0 | 2.3 | Source code, video | DONE |
| E03 | Finite-state machine | 1.0 | 2.4 | State diagram, event log, video | DONE |
| E04 | Timing analysis | 1.0 | 4.3, 4.4 | Measured C and U, RMS test | DONE |
| E05 | Robustness | 1.0 | 3.4, 4.1 | Video: unplug USB and DHT20 | DONE |
| E06 | I2C devices (DHT20, LCD) | 0.5 | 3.1 | Photo, video | DONE |
| E07 | Analog and PWM | 0.5 | 3.1, 3.4 | Photo, video | DONE |
| E10 | Framed UART link | 1.0 | 2.5, 4.1 | Link statistics | DONE |
| E12 | Multitask program on the Pi | 1.0 | 2.6 | Screenshot of task status | DONE |
| E13 | Logging and analytics | 1.0 | 3.5, 4.2 | Report after one full day | DONE |
| E14 | Local web dashboard | 1.0 | 3.6 | Screenshots with the real board | DONE |
| E16 | TinyML on the ESP32-S3 | 1.5 | 3.2, 3.3, 4.2 | Inference time, video | DONE |
| | **Sum of elements** | **11.5** | | | |
| | **Element score (capped)** | **8.0** | | | |
| A02 | Dual-core partitioning (bonus) | 1.0 | 4.5 | Measured loads per core | DONE |

Minimum requirements: M1 → E10, M2 → E01, M3 → serial link, M4 → E16 (see Section 2.7).

---

## 8. Task allocation

| Member | Student ID | Responsibilities | Share (%) | Commits |
|---|---|---|--:|--:|
| Trần Hồng Phúc | 240028 | ESP32-S3 low-level hardware wiring, FreeRTOS firmware & bench testing | 50% | 50% |
| Nguyễn Ngọc Anh Thư | 240065 | Raspberry Pi bridge (server.py), SQLite/AI analytics, reports & 3D HTML UI | 50% | 50% |


---

## 9. Use of AI tools

As permitted by the course rules, the team used AI tools, with the following scope:

| Tool | Used for |
|---|---|
| Claude (Anthropic) | Most of the code in the repository, written from the team's requirements: the current ESP32 firmware, the Raspberry Pi programs, the web dashboard, the training script and the simulated dataset. It also wrote and ran the software tests in Section 4 (simulated board, model equivalence, link) and drafted and edited this report. |
| Google Gemini | Early design ideas and component choices, developed with the group into a bill of materials and a pin mapping plan. |

The team chose the project, defined the features and the pin map, assembled the hardware, and ran the hardware tests.

---

## References

[1] National Research Council, *Nutrient Requirements of Swine*, 11th rev. ed. Washington, DC: The National Academies Press, 2012. Values as tabulated in the *Merck Veterinary Manual*, "Dietary nutrient requirements of growing pigs allowed feed ad libitum."

[2] A. J. Cross, T. M. Brown-Brandl, B. N. Keel, J. P. Cassady and G. A. Rohrer, "Feeding behavior of grow-finish swine and the impacts of heat stress," *Translational Animal Science*, vol. 4, no. 2, pp. 986–992, 2020.

[3] C. L. Liu and J. W. Layland, "Scheduling algorithms for multiprogramming in a hard-real-time environment," *Journal of the ACM*, vol. 20, no. 1, pp. 46–61, 1973.

[4] Espressif Systems, "FreeRTOS (ESP-IDF SMP)," *ESP-IDF Programming Guide for ESP32-S3*, v4.4.

[5] Ministry of Agriculture and Environment of Vietnam, Consolidated document 35/VBHN-BNNMT (2025) of Circular 07/2016/TT-BNNPTNT on prevention and control of terrestrial animal diseases, Appendix 07.

[6] R. Tillaart, *DHT20 Arduino library*, source code, GitHub.

[7] D. Berckmans, "Precision livestock farming technologies for welfare management in intensive livestock systems," *Revue Scientifique et Technique (OIE)*, vol. 33, no. 1, pp. 189–196, 2014, doi: 10.20506/rst.33.1.2273.

[8] M. Kashiha, C. Bahr, S. Ott, C. P. H. Moons, T. A. Niewold, F. O. Ödberg and D. Berckmans, "Automatic weight estimation of individual pigs using image analysis," *Computers and Electronics in Agriculture*, vol. 107, pp. 38–44, 2014, doi: 10.1016/j.compag.2014.06.003.

[9] G. C. Buttazzo, *Hard Real-Time Computing Systems: Predictable Scheduling Algorithms and Applications*, 3rd ed. New York: Springer, 2011, doi: 10.1007/978-1-4614-0676-1.

[10] F. Pedregosa et al., "Scikit-learn: Machine learning in Python," *Journal of Machine Learning Research*, vol. 12, pp. 2825–2830, 2011.

[11] P. Warden and D. Situnayake, *TinyML: Machine Learning with TensorFlow Lite on Arduino and Ultra-Low-Power Microcontrollers*. Sebastopol, CA: O'Reilly Media, 2019.

[12] R. Barry, *Mastering the FreeRTOS Real Time Kernel: A Hands-On Tutorial Guide*, pre-release 161204 ed. Real Time Engineers Ltd., 2016.
