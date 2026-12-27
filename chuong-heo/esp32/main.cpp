// Smart pig barn — ESP32-S3 (YoloUNO) firmware
// ENG 318 Embedded Systems, Final Project
//
// Eight FreeRTOS tasks. They share data only through three queues (ctrlQ, aiQ, txQ),
// one binary semaphore (dataReady) and three mutexes (stateMutex, i2cMutex, bufMutex).
// Timing counters use a short critical section (statMux).
// Only the Control task writes to the servos, fan and barn lamp; only Input drives the feed lamp.
//
//   Task     Prio  Period   Stack  Core
//   Control   5    event    4096    1    gate FSM, outputs, safe state
//   CommRx    4    10 ms    6144    0    frame parser, ACK, duplicate filter, link watchdog
//   Input     4    20 ms    2560    1    button debounce (40 ms), feed lamp blink
//   AI        3    event    4096    1    on-device inference (model.h)
//   Sensor    3    500 ms   5120    1    DHT20, rain, LDR, filtering, I2C recovery
//   CommTx    2    event    4096    0    frame builder, writes to Serial
//   Display   1    event    3072    0    LCD
//   Stats     1    5000 ms  5120    0    run-time statistics of all tasks
//
// Frame (both directions, USB serial 115200 baud):
//   0xAA | len (2 bytes, low first) | seq (1) | JSON payload (1..900) | CRC-16/CCITT-FALSE (2, low first)
//   CRC covers len, seq and payload.

#include <Arduino.h>
#include <Wire.h>
#include <DHT20.h>
#include <ESP32Servo.h>
#include <LiquidCrystal_I2C.h>
#include <ArduinoJson.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/timers.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_heap_caps.h"
#include "model.h"

// ---------------- Pins (YoloUNO / ESP32-S3) ----------------
constexpr uint8_t SDA_PIN      = 11;
constexpr uint8_t SCL_PIN      = 12;
constexpr uint8_t LCD_ADDR     = 0x21;
constexpr int RAIN_AO_PIN      = 1;   // A0
constexpr int LDR_AO_PIN       = 2;   // A1
constexpr int RAIN_DO_PIN      = 5;   // D2
constexpr int ROOF_PIN         = 6;   // D3  servo 1, continuous rotation: rain roof
constexpr int GROW_GATE_PIN    = 7;   // D4  servo 2, 0-180 deg: growing-pen gate
constexpr int FAN_PIN          = 8;   // D5  fan relay
constexpr int LAMP_PIN         = 9;   // D6  barn lamp
constexpr int FEED_LAMP_PIN    = 10;  // D7  feed lamp (stands in for a feeder)
constexpr int MARKET_GATE_PIN  = 17;  // D8  servo 3, 0-180 deg: market-pen gate
constexpr int BUTTON_PIN       = 0;   // BOOT button, active low

// ---------------- Constants ----------------
constexpr int      ROOF_STOP_US     = 1500;
constexpr int      ROOF_STEP_US     = 150;    // speed -3..3 -> +/-450 us around stop
constexpr uint32_t LINK_TIMEOUT_MS  = 5000;   // no frame from the Pi for 5 s -> safe state
constexpr uint32_t FRAME_GAP_MS     = 100;    // a frame cut off for 100 ms is discarded
constexpr uint32_t AI_TIMEOUT_MS    = 500;
constexpr uint32_t SWING_MS         = 1000;   // time for a gate servo to reach its angle
constexpr uint32_t FEED_MS          = 10000;  // feed lamp blinks 10 s after a button press
constexpr uint32_t DHT_GAP_MS       = 1100;   // DHT20 library refuses reads < 1 s apart
constexpr uint32_t DEBOUNCE_MS      = 40;
constexpr size_t   MAX_PAYLOAD      = 900;
constexpr size_t   TX_MAX           = 640;
constexpr float    EMA_NEW          = 0.4f;

// ---------------- Task bookkeeping ----------------
enum TaskId : uint8_t { T_CONTROL, T_COMMRX, T_INPUT, T_AI, T_SENSOR, T_COMMTX, T_DISPLAY, T_STATS, T_COUNT };
struct TaskInfo { const char *name; uint8_t prio; uint32_t periodMs; uint32_t stack; uint8_t core; };
const TaskInfo TASKS[T_COUNT] = {
  {"Control", 5, 0,    4096, 1}, {"CommRx", 4, 10,   6144, 0}, {"Input",   4, 20,   2560, 1},
  {"AI",      3, 0,    4096, 1}, {"Sensor", 3, 500,  5120, 1}, {"CommTx",  2, 0,    4096, 0},
  {"Display", 1, 0,    3072, 0}, {"Stats",  1, 5000, 5120, 0},
};
struct TaskStat { uint32_t runs; uint64_t sumUs; uint32_t maxUs; };
static TaskStat stats[T_COUNT];
static TaskHandle_t handles[T_COUNT];
static portMUX_TYPE statMux = portMUX_INITIALIZER_UNLOCKED;

// Link counters (written by CommRx/CommTx, read by Stats) live in the same critical section.
struct LinkStat { uint32_t rxFrames, badCrc, badLen, cutOff, dup, txFrames, txDrop, linkLost; };
static LinkStat linkStat;

static inline void record(TaskId t, int64_t t0) {
  uint32_t us = (uint32_t)(esp_timer_get_time() - t0);
  taskENTER_CRITICAL(&statMux);
  stats[t].runs++;
  stats[t].sumUs += us;
  if (us > stats[t].maxUs) stats[t].maxUs = us;
  taskEXIT_CRITICAL(&statMux);
}
#define LINK_INC(field) do { taskENTER_CRITICAL(&statMux); linkStat.field++; taskEXIT_CRITICAL(&statMux); } while (0)

// ---------------- Shared state (stateMutex) ----------------
enum FsmState : uint8_t { S_IDLE, S_INFER, S_PREP, S_OPEN, S_HOLD, S_CLOSE };
const char *const FSM_NAME[] = {"idle", "infer", "prep", "open", "hold", "close"};

struct Shared {
  float temp = NAN, hum = NAN;
  int rainAo = 0, rainDo = 1, ldr = 0;
  uint32_t i2cErr = 0;
  int s1 = 0, s2 = 0, s3 = 0;       // roof speed -3..3, gate angles
  bool fan = false, light = false, alarm = false;
  bool linkUp = false;
  FsmState fsm = S_IDLE;
};
static Shared shared;

// ---------------- RTOS objects ----------------
enum EvType : uint8_t { EV_WEIGH, EV_SET, EV_KEY, EV_CFG, EV_AI_DONE, EV_TIMER, EV_LINK_LOST, EV_LINK_UP, EV_SENSOR };
enum SetMask : uint8_t { M_S1 = 1, M_S2 = 2, M_S3 = 4, M_FAN = 8, M_LIGHT = 16, M_ALARM = 32 };

struct CtrlEvent {
  EvType type;
  uint8_t mask;         // EV_SET: which outputs; EV_CFG: unused
  uint32_t timerSeq;    // EV_TIMER
  int32_t id;           // pig id
  float kg, age, goal, adg, p, temp;
  bool hasAdg;
  int8_t gate;          // EV_WEIGH: 2 or 3 if the Pi names the gate, else 0
  int16_t v[6];         // EV_SET values: s1, s2, s3, fan, light, alarm; EV_CFG: c2, o2, c3, o3, hold s, fanTh x10
  uint32_t us;          // EV_AI_DONE: inference time
  char key;             // EV_KEY: one-character manual keyboard command
};
struct AiJob { int32_t id; float kg, age, goal, adg; bool hasAdg; };
struct TxItem { uint16_t len; char data[TX_MAX]; };

static QueueHandle_t ctrlQ, aiQ, txQ;
static SemaphoreHandle_t dataReady, stateMutex, i2cMutex, bufMutex;
static TimerHandle_t fsmTimer;
static TxItem scratch;  // shared message buffer, protected by bufMutex

// ---------------- Devices ----------------
DHT20 dht20;
LiquidCrystal_I2C lcd(LCD_ADDR, 16, 2);
Servo roofServo, growGate, marketGate;

// ---------------- Helpers ----------------
static uint16_t crc16(const uint8_t *d, size_t n, uint16_t crc = 0xFFFF) {
  while (n--) {
    crc ^= (uint16_t)(*d++) << 8;
    for (int i = 0; i < 8; i++) crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}

// Formats a JSON message into the shared buffer and queues it for CommTx.
// A full queue drops the message and counts it; it never blocks the caller.
static void sendf(const char *fmt, ...) {
  if (xSemaphoreTake(bufMutex, pdMS_TO_TICKS(50)) != pdTRUE) { LINK_INC(txDrop); return; }
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(scratch.data, TX_MAX, fmt, ap);
  va_end(ap);
  if (n > 0 && n < (int)TX_MAX) {
    scratch.len = n;
    if (xQueueSend(txQ, &scratch, 0) != pdTRUE) LINK_INC(txDrop);
  }
  xSemaphoreGive(bufMutex);
}

static Shared snapshot() {
  xSemaphoreTake(stateMutex, portMAX_DELAY);
  Shared s = shared;
  xSemaphoreGive(stateMutex);
  return s;
}

// =====================================================================
// Control task: the only writer of servos, fan and barn lamp; runs the gate FSM.
// =====================================================================
struct GateCfg { int closed[4] = {0, 0, 0, 0}, opened[4] = {0, 0, 180, 180}; uint32_t holdMs = 5000; float fanTh = 30.0f; };

struct Control {
  GateCfg cfg;
  FsmState st = S_IDLE;
  uint32_t timerSeq = 0;
  int chosen = 0;            // 2 or 3
  AiJob job{};
  float p = -1;
  uint32_t aiUs = 0;
  bool localFan = false;     // fan controlled locally while the link is down

  void outputs(const Shared &s) {
    roofServo.writeMicroseconds(constrain(ROOF_STOP_US + constrain(s.s1, -3, 3) * ROOF_STEP_US, 500, 2500));
    growGate.write(constrain(s.s2, 0, 180));
    marketGate.write(constrain(s.s3, 0, 180));
    digitalWrite(FAN_PIN, s.fan ? HIGH : LOW);
    digitalWrite(LAMP_PIN, s.light ? HIGH : LOW);
  }

  // Changes shared outputs under the mutex, drives the pins and reports the new state.
  template <typename F> void change(F f) {
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    f(shared);
    shared.fsm = st;
    Shared s = shared;
    xSemaphoreGive(stateMutex);
    outputs(s);
    sendf("{\"type\":\"out\",\"s1\":%d,\"s2\":%d,\"s3\":%d,\"fan\":%d,\"light\":%d,\"alarm\":%d}",
          s.s1, s.s2, s.s3, s.fan, s.light, s.alarm);
  }

  void setGate(int g, bool open) {
    int a = open ? cfg.opened[g] : cfg.closed[g];
    change([&](Shared &s) { (g == 2 ? s.s2 : s.s3) = a; });
  }

  int gateAngle(int g) {
    Shared s = snapshot();
    return g == 2 ? s.s2 : s.s3;
  }

  void startTimer(uint32_t ms) {
    timerSeq++;
    vTimerSetTimerID(fsmTimer, (void *)(uintptr_t)timerSeq);
    xTimerChangePeriod(fsmTimer, pdMS_TO_TICKS(ms), pdMS_TO_TICKS(10));  // also starts it
  }

  void report(const char *why = nullptr) {
    sendf("{\"type\":\"fsm\",\"st\":\"%s\",\"id\":%ld,\"k\":\"%s\",\"p\":%.4f,\"us\":%lu%s%s%s}",
          FSM_NAME[st], (long)job.id, chosen == 3 ? "s3" : chosen == 2 ? "s2" : "", p, (unsigned long)aiUs,
          why ? ",\"why\":\"" : "", why ? why : "", why ? "\"" : "");
  }

  void enter(FsmState next, const char *why = nullptr) {
    st = next;
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    shared.fsm = st;
    xSemaphoreGive(stateMutex);
    switch (st) {
      case S_IDLE:
        timerSeq++;  // invalidates any pending timer event
        xTimerStop(fsmTimer, 0);
        break;
      case S_INFER: {
        AiJob j = job;
        if (xQueueSend(aiQ, &j, 0) != pdTRUE) { report("ai_busy"); enter(S_IDLE); return; }
        startTimer(AI_TIMEOUT_MS);
        break;
      }
      case S_PREP: {
        int other = chosen == 2 ? 3 : 2;
        if (gateAngle(other) == cfg.closed[other]) {  // other gate already closed: skip the wait
          report();
          enter(S_OPEN);
          return;
        }
        setGate(other, false);
        startTimer(SWING_MS);
        break;
      }
      case S_OPEN:  setGate(chosen, true);  startTimer(SWING_MS); break;
      case S_HOLD:  startTimer(cfg.holdMs); break;
      case S_CLOSE: setGate(chosen, false); startTimer(SWING_MS); break;
    }
    report(why);
  }

  void onTimer() {
    switch (st) {
      case S_INFER: enter(S_IDLE, "ai_timeout"); break;
      case S_PREP:  enter(S_OPEN);  break;
      case S_OPEN:  enter(S_HOLD);  break;
      case S_HOLD:  enter(S_CLOSE); break;
      case S_CLOSE: enter(S_IDLE);  break;
      default: break;
    }
  }


  void safeState() {
    change([](Shared &s) { s.s1 = 0; s.alarm = false; s.linkUp = false; });
    if (st == S_OPEN || st == S_HOLD) enter(S_CLOSE, "link_lost");
    else if (st == S_INFER || st == S_PREP) enter(S_IDLE, "link_lost");
    // close any gate still open, including one opened by hand
    for (int g = 2; g <= 3; g++)
      if (gateAngle(g) != cfg.closed[g]) setGate(g, false);
    localFan = true;
  }

  void handle(const CtrlEvent &e) {
    switch (e.type) {
      case EV_WEIGH:
        if (st != S_IDLE) {
          sendf("{\"type\":\"fsm\",\"st\":\"%s\",\"id\":%ld,\"err\":\"busy\"}", FSM_NAME[st], (long)e.id);
          return;
        }
        job = {e.id, e.kg, e.age, e.goal, e.adg, e.hasAdg};
        p = -1; aiUs = 0; chosen = 0;
        if (e.gate == 2 || e.gate == 3) { chosen = e.gate; enter(S_PREP, "pi"); }
        else if (e.kg >= e.goal) { chosen = 3; enter(S_PREP, "at_goal"); }
        else enter(S_INFER);
        break;
      case EV_AI_DONE:
        if (st != S_INFER || e.id != job.id) return;
        p = e.p; aiUs = e.us;
        chosen = p >= 0.5f ? 3 : 2;
        enter(S_PREP);
        break;
      case EV_TIMER:
        if (e.timerSeq == timerSeq) onTimer();  // events from a state already left are ignored
        break;
      case EV_SET:
        if ((e.mask & (M_S2 | M_S3)) && st != S_IDLE) enter(S_IDLE, "manual");  // manual gate command cancels sorting
        change([&](Shared &s) {
          if (e.mask & M_S1) s.s1 = constrain(e.v[0], -3, 3);
          if (e.mask & M_S2) s.s2 = constrain(e.v[1], 0, 180);
          if (e.mask & M_S3) s.s3 = constrain(e.v[2], 0, 180);
          if (e.mask & M_FAN) s.fan = e.v[3];
          if (e.mask & M_LIGHT) s.light = e.v[4];
          if (e.mask & M_ALARM) s.alarm = e.v[5];
        });
        break;
      case EV_KEY: {
        // Preserve File 2's keyboard controls, but route every output change
        // through the Control task so it remains the only actuator writer.
        const char k = e.key;
        if ((k == 'e' || k == 'r' || k == 't' || k == 'g' || k == 's') && st != S_IDLE)
          enter(S_IDLE, "manual");
        change([&](Shared &s) {
          switch (k) {
            case 'q': s.s1 = max(-3, s.s1 - 1); break;
            case 'w': s.s1 = min( 3, s.s1 + 1); break;
            case 'e': s.s2 = max(0, s.s2 - 15); break;
            case 'r': s.s2 = min(180, s.s2 + 15); break;
            case 't': s.s3 = max(0, s.s3 - 15); break;
            case 'g': s.s3 = min(180, s.s3 + 15); break;
            case 'f': s.fan = !s.fan; break;
            case 'l': s.light = !s.light; break;
            case 'k': s.alarm = !s.alarm; break;
            case 's':
              s.s1 = 0; s.s2 = 0; s.s3 = 0;
              s.fan = false; s.light = false; s.alarm = false;
              break;
          }
        });
        Shared s = snapshot();
        sendf("{\"type\":\"ack\",\"key\":\"%c\",\"s1\":%d,\"s2\":%d,\"s3\":%d,\"fan\":%d,\"light\":%d,\"alarm\":%d}",
              k, s.s1, s.s2, s.s3, s.fan, s.light, s.alarm);
        break;
      }
      case EV_CFG:
        cfg.closed[2] = e.v[0]; cfg.opened[2] = e.v[1];
        cfg.closed[3] = e.v[2]; cfg.opened[3] = e.v[3];
        cfg.holdMs = (uint32_t)e.v[4] * 1000;
        cfg.fanTh = e.v[5] / 10.0f;
        break;
      case EV_LINK_LOST: safeState(); break;
      case EV_LINK_UP:
        localFan = false;
        xSemaphoreTake(stateMutex, portMAX_DELAY);
        shared.linkUp = true;
        xSemaphoreGive(stateMutex);
        break;
      case EV_SENSOR:  // local fan control with a 1 degree dead band while the Pi is away
        if (localFan && !isnan(e.temp)) {
          Shared s = snapshot();
          if (!s.fan && e.temp > cfg.fanTh) change([](Shared &x) { x.fan = true; });
          else if (s.fan && e.temp < cfg.fanTh - 1.0f) change([](Shared &x) { x.fan = false; });
        }
        break;
    }
  }
};
static Control control;

static void fsmTimerCb(TimerHandle_t t) {
  CtrlEvent e{};
  e.type = EV_TIMER;
  e.timerSeq = (uint32_t)(uintptr_t)pvTimerGetTimerID(t);
  xQueueSend(ctrlQ, &e, 0);
}

void taskControl(void *) {
  CtrlEvent e;
  for (;;) {
    if (xQueueReceive(ctrlQ, &e, portMAX_DELAY) != pdTRUE) continue;
    int64_t t0 = esp_timer_get_time();
    control.handle(e);
    record(T_CONTROL, t0);
  }
}

// =====================================================================
// AI task: inference with the model exported by train.py.
// =====================================================================
void taskAI(void *) {
  AiJob j;
  for (;;) {
    if (xQueueReceive(aiQ, &j, portMAX_DELAY) != pdTRUE) continue;
    int64_t t0 = esp_timer_get_time();
    float p = model::sellProb(j.kg, j.age, j.goal, j.hasAdg, j.adg);
    float g = model::growth(j.kg, j.age);
    uint32_t us = (uint32_t)(esp_timer_get_time() - t0);
    record(T_AI, t0);
    CtrlEvent e{};
    e.type = EV_AI_DONE; e.id = j.id; e.p = p; e.us = us;
    xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(10));
    sendf("{\"type\":\"ai\",\"id\":%ld,\"p\":%.6f,\"g\":%.4f,\"us\":%lu}", (long)j.id, p, g, (unsigned long)us);
  }
}

// =====================================================================
// CommRx task: frame parser, ACK, duplicate filter, link watchdog.
// =====================================================================
struct RxParser {
  enum { WAIT, LEN0, LEN1, SEQ, DATA, CRC0, CRC1 } st = WAIT;
  uint8_t buf[MAX_PAYLOAD + 4];
  uint16_t len = 0, pos = 0, crc = 0;
  uint32_t lastByte = 0;
};
static RxParser rx;
static uint8_t recentSeq[16];
static uint8_t recentPos = 0;
static uint32_t corruptEvery = 0;  // test mode for T7: corrupt 1 of N outgoing frames

static void ack(uint8_t seq) { sendf("{\"type\":\"ack\",\"ack\":%u}", seq); }

static void dispatch(uint8_t seq, char *json, size_t n) {
  JsonDocument doc;
  if (deserializeJson(doc, json, n)) return;
  if (!doc["hb"].isNull()) return;  // heartbeat: only refreshes the link timer

  for (uint8_t s : recentSeq)
    if (s == seq) { LINK_INC(dup); ack(seq); return; }  // resent command: confirm again, do not run twice
  recentSeq[recentPos] = seq;
  recentPos = (recentPos + 1) % 16;
  ack(seq);

  CtrlEvent e{};
  JsonObject w = doc["weigh"];
  if (!w.isNull()) {
    e.type = EV_WEIGH;
    e.id = w["id"] | 0; e.kg = w["kg"] | 0.0f; e.age = w["age"] | 0.0f; e.goal = w["goal"] | 100.0f;
    e.hasAdg = !w["adg"].isNull(); e.adg = w["adg"] | 0.0f;
    e.gate = w["gate"] | 0;
    xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20));
    return;
  }
  JsonObject c = doc["cfg"];
  if (!c.isNull()) {
    e.type = EV_CFG;
    e.v[0] = c["c2"] | 0; e.v[1] = c["o2"] | 180; e.v[2] = c["c3"] | 0; e.v[3] = c["o3"] | 180;
    e.v[4] = c["hold"] | 5; e.v[5] = (int16_t)((c["fanTh"] | 30.0f) * 10);
    xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20));
    return;
  }
  if (!doc["stats_reset"].isNull()) {
    taskENTER_CRITICAL(&statMux);
    memset(stats, 0, sizeof(stats));
    memset(&linkStat, 0, sizeof(linkStat));
    taskEXIT_CRITICAL(&statMux);
    return;
  }
  if (!doc["corrupt"].isNull()) { corruptEvery = doc["corrupt"] | 0; return; }

  const char *keys[6] = {"s1", "s2", "s3", "fan", "light", "alarm"};
  e.type = EV_SET;
  for (int i = 0; i < 6; i++)
    if (!doc[keys[i]].isNull()) { e.mask |= 1 << i; e.v[i] = doc[keys[i]].as<int>(); }
  if (e.mask) xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20));
}

static void parseByte(uint8_t b, uint32_t now) {
  switch (rx.st) {
    case RxParser::WAIT: if (b == 0xAA) rx.st = RxParser::LEN0; break;
    case RxParser::LEN0: rx.buf[0] = b; rx.len = b; rx.st = RxParser::LEN1; break;
    case RxParser::LEN1:
      rx.buf[1] = b; rx.len |= (uint16_t)b << 8;
      if (rx.len == 0 || rx.len > MAX_PAYLOAD) { LINK_INC(badLen); rx.st = RxParser::WAIT; }
      else rx.st = RxParser::SEQ;
      break;
    case RxParser::SEQ: rx.buf[2] = b; rx.pos = 0; rx.st = RxParser::DATA; break;
    case RxParser::DATA: rx.buf[3 + rx.pos++] = b; if (rx.pos == rx.len) rx.st = RxParser::CRC0; break;
    case RxParser::CRC0: rx.crc = b; rx.st = RxParser::CRC1; break;
    case RxParser::CRC1: {
      rx.crc |= (uint16_t)b << 8;
      rx.st = RxParser::WAIT;
      if (crc16(rx.buf, 3 + rx.len) != rx.crc) { LINK_INC(badCrc); break; }
      LINK_INC(rxFrames);
      bool wasUp;
      xSemaphoreTake(stateMutex, portMAX_DELAY);
      wasUp = shared.linkUp;
      xSemaphoreGive(stateMutex);
      if (!wasUp) { CtrlEvent e{}; e.type = EV_LINK_UP; xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20)); }
      dispatch(rx.buf[2], (char *)rx.buf + 3, rx.len);
      break;
    }
  }
}

static bool isManualKey(char c) {
  return c == 'q' || c == 'w' || c == 'e' || c == 'r' ||
         c == 't' || c == 'g' || c == 'f' || c == 'l' ||
         c == 'k' || c == 's';
}

void taskCommRx(void *) {
  TickType_t wake = xTaskGetTickCount();
  char keyLine[8] = {0};
  size_t keyLen = 0;
  uint32_t lastFrameMs = millis(), lastCount = 0;
  bool up = false;
  for (;;) {
    vTaskDelayUntil(&wake, pdMS_TO_TICKS(10));
    int64_t t0 = esp_timer_get_time();
    uint32_t now = millis();
    if (rx.st != RxParser::WAIT && now - rx.lastByte > FRAME_GAP_MS) { LINK_INC(cutOff); rx.st = RxParser::WAIT; }
    int budget = 512;  // bounded work per period
    while (Serial.available() > 0 && budget-- > 0) {
      uint8_t b = (uint8_t)Serial.read();
      rx.lastByte = now;

      // In WAIT state, accept File 2's plain one-key-per-line USB commands.
      // Bytes inside an 0xAA framed packet are never interpreted as keys.
      if (rx.st == RxParser::WAIT && b != 0xAA) {
        if (b == '\r') continue;
        if (b == '\n') {
          if (keyLen == 1 && isManualKey(keyLine[0])) {
            CtrlEvent e{};
            e.type = EV_KEY;
            e.key = keyLine[0];
            xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20));
          }
          keyLen = 0;
          continue;
        }
        if (keyLen < sizeof(keyLine) - 1) keyLine[keyLen++] = (char)b;
        else keyLen = 0;  // discard overlong/non-key input until the next newline
        continue;
      }

      // A binary frame start takes priority over any unfinished text line.
      if (rx.st == RxParser::WAIT && b == 0xAA) keyLen = 0;
      parseByte(b, now);
    }
    uint32_t frames;
    taskENTER_CRITICAL(&statMux);
    frames = linkStat.rxFrames;
    taskEXIT_CRITICAL(&statMux);
    if (frames != lastCount) { lastCount = frames; lastFrameMs = now; up = true; }
    if (up && now - lastFrameMs > LINK_TIMEOUT_MS) {
      up = false;
      LINK_INC(linkLost);
      CtrlEvent e{}; e.type = EV_LINK_LOST;
      xQueueSend(ctrlQ, &e, pdMS_TO_TICKS(20));
    }
    record(T_COMMRX, t0);
  }
}

// =====================================================================
// CommTx task: builds frames and writes them to the serial port.
// =====================================================================
void taskCommTx(void *) {
  static TxItem item;
  static uint8_t frame[TX_MAX + 6];
  uint8_t seq = 0;
  uint32_t count = 0;
  for (;;) {
    if (xQueueReceive(txQ, &item, portMAX_DELAY) != pdTRUE) continue;
    int64_t t0 = esp_timer_get_time();
    size_t n = item.len;
    frame[0] = 0xAA; frame[1] = n & 0xFF; frame[2] = n >> 8; frame[3] = seq++;
    memcpy(frame + 4, item.data, n);
    uint16_t c = crc16(frame + 1, 3 + n);
    frame[4 + n] = c & 0xFF; frame[5 + n] = c >> 8;
    count++;
    if (corruptEvery && count % corruptEvery == 0) frame[4 + (count % n)] ^= 0x5A;  // T7 test mode only
    Serial.write(frame, n + 6);
    LINK_INC(txFrames);
    record(T_COMMTX, t0);
  }
}

// =====================================================================
// Sensor task: DHT20, rain and light with filtering, I2C recovery.
// =====================================================================
static int median5(int pin) {
  int v[5];
  for (int i = 0; i < 5; i++) v[i] = analogRead(pin);
  for (int i = 1; i < 5; i++)
    for (int j = i; j > 0 && v[j] < v[j - 1]; j--) { int t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[2];
}

static void recoverI2c() {
  if (xSemaphoreTake(i2cMutex, pdMS_TO_TICKS(1000)) != pdTRUE) return;
  Wire.end();
  vTaskDelay(pdMS_TO_TICKS(50));
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(100000);
  Wire.setTimeOut(50);
  vTaskDelay(pdMS_TO_TICKS(50));
  dht20.begin();
  xSemaphoreGive(i2cMutex);
}

void taskSensor(void *) {
  TickType_t wake = xTaskGetTickCount();
  uint32_t lastDht = 0;
  int fails = 0;
  float rainF = median5(RAIN_AO_PIN), ldrF = median5(LDR_AO_PIN);
  for (;;) {
    vTaskDelayUntil(&wake, pdMS_TO_TICKS(500));
    int64_t t0 = esp_timer_get_time();
    bool due = millis() - lastDht >= DHT_GAP_MS, ok = false;
    float t = NAN, h = NAN;
    if (due) {
      lastDht = millis();
      if (xSemaphoreTake(i2cMutex, pdMS_TO_TICKS(200)) == pdTRUE) {
        ok = dht20.read() == DHT20_OK;
        t = dht20.getTemperature();
        h = dht20.getHumidity();
        xSemaphoreGive(i2cMutex);
      }
      ok = ok && !isnan(t) && !isnan(h);
    }
    rainF += EMA_NEW * (median5(RAIN_AO_PIN) - rainF);
    ldrF  += EMA_NEW * (median5(LDR_AO_PIN) - ldrF);
    int rainDo = digitalRead(RAIN_DO_PIN);

    xSemaphoreTake(stateMutex, portMAX_DELAY);
    if (ok) { shared.temp = t; shared.hum = h; }
    else if (due) shared.i2cErr++;
    shared.rainAo = (int)rainF; shared.ldr = (int)ldrF; shared.rainDo = rainDo;
    Shared s = shared;
    xSemaphoreGive(stateMutex);

    if (due) {
      fails = ok ? 0 : fails + 1;
      if (fails >= 3) { recoverI2c(); fails = 0; }
    }
    record(T_SENSOR, t0);

    xSemaphoreGive(dataReady);
    if (!s.linkUp) {
      CtrlEvent e{}; e.type = EV_SENSOR; e.temp = s.temp;
      xQueueSend(ctrlQ, &e, 0);
    }
    sendf("{\"type\":\"telemetry\",\"ms\":%lu,\"temp\":%.1f,\"hum\":%.1f,\"rain_ao\":%d,\"rain_do\":%d,\"ldr\":%d,"
          "\"i2c_err\":%lu,\"s1\":%d,\"s2\":%d,\"s3\":%d,\"fan\":%d,\"light\":%d,\"alarm\":%d,\"fsm\":\"%s\",\"link\":%d}",
          (unsigned long)millis(), isnan(s.temp) ? 0.0f : s.temp, isnan(s.hum) ? 0.0f : s.hum, s.rainAo, s.rainDo, s.ldr,
          (unsigned long)s.i2cErr, s.s1, s.s2, s.s3, s.fan, s.light, s.alarm, FSM_NAME[s.fsm], s.linkUp);
  }
}

// =====================================================================
// Input task: debounced button and feed lamp blinking.
// =====================================================================
void taskInput(void *) {
  TickType_t wake = xTaskGetTickCount();
  bool stable = true, last = true, lamp = false;
  uint32_t changedAt = 0, feedUntil = 0, lastBlink = 0;
  for (;;) {
    vTaskDelayUntil(&wake, pdMS_TO_TICKS(20));
    int64_t t0 = esp_timer_get_time();
    uint32_t now = millis();
    bool raw = digitalRead(BUTTON_PIN);  // HIGH = released
    if (raw != last) { last = raw; changedAt = now; }
    bool pressed = false;
    if (raw != stable && now - changedAt >= DEBOUNCE_MS) { stable = raw; pressed = !stable; }

    xSemaphoreTake(stateMutex, portMAX_DELAY);
    if (pressed) { shared.alarm = true; feedUntil = now + FEED_MS; }
    if (feedUntil && (int32_t)(now - feedUntil) >= 0) { shared.alarm = false; feedUntil = 0; }
    bool alarm = shared.alarm;
    xSemaphoreGive(stateMutex);

    if (!alarm) lamp = false;
    else if (now - lastBlink >= 250) { lastBlink = now; lamp = !lamp; }
    digitalWrite(FEED_LAMP_PIN, lamp ? HIGH : LOW);
    record(T_INPUT, t0);
    if (pressed) sendf("{\"type\":\"btn\",\"feed\":1}");
  }
}

// =====================================================================
// Display task: LCD update after each new reading.
// =====================================================================
void taskDisplay(void *) {
  for (;;) {
    if (xSemaphoreTake(dataReady, portMAX_DELAY) != pdTRUE) continue;
    int64_t t0 = esp_timer_get_time();
    Shared s = snapshot();
    char r0[17], r1[17], b0[17], b1[17];
    if (isnan(s.temp)) snprintf(r0, sizeof(r0), "T:--.- H:--%%");
    else snprintf(r0, sizeof(r0), "T:%.1f H:%.0f%%", s.temp, s.hum);
    snprintf(b0, sizeof(b0), "%-15.15s%c", r0, s.linkUp ? 'P' : '!');
    if (s.fsm != S_IDLE) snprintf(r1, sizeof(r1), "Gate: %s", FSM_NAME[s.fsm]);
    else snprintf(r1, sizeof(r1), "R:%4d L:%4d", s.rainAo, s.ldr);
    snprintf(b1, sizeof(b1), "%-16s", r1);
    if (xSemaphoreTake(i2cMutex, pdMS_TO_TICKS(300)) == pdTRUE) {
      lcd.setCursor(0, 0); lcd.print(b0);
      lcd.setCursor(0, 1); lcd.print(b1);
      xSemaphoreGive(i2cMutex);
    }
    record(T_DISPLAY, t0);
  }
}

// =====================================================================
// Stats task: reports execution times, stack margins, heap and link counters.
// =====================================================================
void taskStats(void *) {
  TickType_t wake = xTaskGetTickCount();
  static char body[TX_MAX];
  for (;;) {
    vTaskDelayUntil(&wake, pdMS_TO_TICKS(5000));
    int64_t t0 = esp_timer_get_time();
    TaskStat copy[T_COUNT];
    LinkStat l;
    taskENTER_CRITICAL(&statMux);
    memcpy(copy, stats, sizeof(copy));
    l = linkStat;
    taskEXIT_CRITICAL(&statMux);

    int n = snprintf(body, sizeof(body), "{\"type\":\"stats\",\"up\":%lu,\"heap\":%lu,\"heap_min\":%lu,"
                     "\"rx\":%lu,\"crc\":%lu,\"len\":%lu,\"cut\":%lu,\"dup\":%lu,\"tx\":%lu,\"drop\":%lu,\"lost\":%lu,\"t\":[",
                     (unsigned long)millis(), (unsigned long)esp_get_free_heap_size(), (unsigned long)esp_get_minimum_free_heap_size(),
                     (unsigned long)l.rxFrames, (unsigned long)l.badCrc, (unsigned long)l.badLen, (unsigned long)l.cutOff,
                     (unsigned long)l.dup, (unsigned long)l.txFrames, (unsigned long)l.txDrop, (unsigned long)l.linkLost);
    for (int i = 0; i < T_COUNT && n < (int)sizeof(body); i++) {
      const TaskStat &s = copy[i];
      // [runs, mean us, max us, free stack bytes]; name, priority, period and core are fixed in TASKS
      n += snprintf(body + n, sizeof(body) - n, "%s[%lu,%lu,%lu,%lu]", i ? "," : "",
                    (unsigned long)s.runs, (unsigned long)(s.runs ? s.sumUs / s.runs : 0), (unsigned long)s.maxUs,
                    (unsigned long)uxTaskGetStackHighWaterMark(handles[i]));
    }
    if (n < (int)sizeof(body) - 3) {
      body[n++] = ']'; body[n++] = '}'; body[n] = 0;
      sendf("%s", body);
    }
    record(T_STATS, t0);
  }
}

// =====================================================================
void setup() {
  Serial.setRxBufferSize(2048);
  Serial.begin(115200);
  delay(300);

  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(100000);
  Wire.setTimeOut(50);

  pinMode(RAIN_DO_PIN, INPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(FAN_PIN, OUTPUT);
  pinMode(LAMP_PIN, OUTPUT);
  pinMode(FEED_LAMP_PIN, OUTPUT);
  analogReadResolution(12);

  roofServo.setPeriodHertz(50);
  growGate.setPeriodHertz(50);
  marketGate.setPeriodHertz(50);
  roofServo.attach(ROOF_PIN, 500, 2500);
  growGate.attach(GROW_GATE_PIN, 500, 2500);
  marketGate.attach(MARKET_GATE_PIN, 500, 2500);

  ctrlQ = xQueueCreate(12, sizeof(CtrlEvent));
  aiQ = xQueueCreate(4, sizeof(AiJob));
  txQ = xQueueCreate(12, sizeof(TxItem));
  dataReady = xSemaphoreCreateBinary();
  stateMutex = xSemaphoreCreateMutex();
  i2cMutex = xSemaphoreCreateMutex();
  bufMutex = xSemaphoreCreateMutex();
  fsmTimer = xTimerCreate("fsm", pdMS_TO_TICKS(1000), pdFALSE, (void *)0, fsmTimerCb);

  lcd.init();
  lcd.backlight();
  dht20.begin();
  control.outputs(shared);  // safe start: roof stopped, gates closed, fan and lamps off

  TaskFunction_t fn[T_COUNT] = {taskControl, taskCommRx, taskInput, taskAI, taskSensor, taskCommTx, taskDisplay, taskStats};
  for (int i = 0; i < T_COUNT; i++)
    xTaskCreatePinnedToCore(fn[i], TASKS[i].name, TASKS[i].stack, nullptr, TASKS[i].prio, &handles[i], TASKS[i].core);
}

void loop() { vTaskDelete(nullptr); }  // all work runs in the tasks above
