#include <Arduino.h>
#include <Wire.h>
#include <DHT20.h>
#include <ESP32Servo.h>
#include <LiquidCrystal_I2C.h>
#include <ArduinoJson.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

// ---------------- Pins (Yolo Uno / ESP32-S3) ----------------
constexpr uint8_t SDA_PIN       = 11;
constexpr uint8_t SCL_PIN       = 12;
constexpr uint8_t LCD_ADDR      = 0x21; // 33 decimal
constexpr int     RAIN_AO_PIN   = 1;  // A0
constexpr int     LDR_AO_PIN    = 2;  // A1
constexpr int     RAIN_DO_PIN   = 5;  // D2
constexpr int     SERVO1_PIN    = 6;  // D3  - quay liên tục (s1): mái che mưa
constexpr int     SERVO2_PIN    = 7;  // D4  - góc 0–180° (s2): cổng chuồng nuôi lớn
constexpr int     FAN_PIN       = 8;  // D5  - 12V fan relay
constexpr int     LED_LIGHT_PIN = 9;  // D6  - Light LED
constexpr int     LED_ALARM_PIN = 10; // D7  - Alarm LED
constexpr int     SERVO3_PIN    = 17; // D8  - góc 0–180° (s3, MG90S): cổng chuồng xuất bán

// ---------------- Servo Tuning ----------------
// s1: continuous rotation
constexpr int SERVO1_STOP_US  = 1500;
constexpr int SERVO_STEP_US   = 150;   // ±3 → ±450 µs around stop

// s2, s3: positional (step)
constexpr int SERVO2_MIN_DEG  = 0;
constexpr int SERVO2_MAX_DEG  = 180;
constexpr int SERVO2_STEP_DEG = 15;

constexpr int SERVO3_MIN_DEG  = 0;
constexpr int SERVO3_MAX_DEG  = 180;
constexpr int SERVO3_STEP_DEG = 15;

struct FarmContext {
  float temperature = 0.0f;
  float humidity    = 0.0f;
  int   rainAo      = 0;
  int   rainDo      = 0;
  int   ldrAo       = 0;
  int   i2cErrs     = 0;

  int   s1Speed     = 0;   // -3..+3  continuous
  int   s2Angle     = 0;   // 0..180° step
  int   s3Angle     = 0;   // 0..180° step

  bool  fanOn       = false;
  bool  lightOn     = false;
  bool  alarmOn     = false;

  SemaphoreHandle_t dataReadySem = nullptr;
  SemaphoreHandle_t i2cMutex     = nullptr;
  SemaphoreHandle_t stateMutex   = nullptr;
};

struct I2cGuard {
  SemaphoreHandle_t mutex;
  bool locked = false;
  explicit I2cGuard(SemaphoreHandle_t m, TickType_t wait = pdMS_TO_TICKS(500)) : mutex(m) {
    if (mutex && xSemaphoreTake(mutex, wait) == pdTRUE) locked = true;
  }
  ~I2cGuard() { if (locked && mutex) xSemaphoreGive(mutex); }
  I2cGuard(const I2cGuard &) = delete;
  I2cGuard &operator=(const I2cGuard &) = delete;
};

DHT20 dht20;
LiquidCrystal_I2C lcd(LCD_ADDR, 16, 2);
Servo servo1, servo2, servo3;

static int speedToUs(int s, int stopUs) {
  return constrain(stopUs + constrain(s, -3, 3) * SERVO_STEP_US, 500, 2500);
}

static void applyActuators(FarmContext *ctx) {
  // Chờ tới khi lấy được mutex: nếu bỏ qua thì mọi thiết bị sẽ nhận giá trị 0
  xSemaphoreTake(ctx->stateMutex, portMAX_DELAY);
  const int  s1 = ctx->s1Speed, s2 = ctx->s2Angle, s3 = ctx->s3Angle;
  const bool fan = ctx->fanOn, light = ctx->lightOn;
  xSemaphoreGive(ctx->stateMutex);

  // s1 continuous
  servo1.writeMicroseconds(speedToUs(s1, SERVO1_STOP_US));
  // s2, s3 positional
  servo2.write(constrain(s2, SERVO2_MIN_DEG, SERVO2_MAX_DEG));
  servo3.write(constrain(s3, SERVO3_MIN_DEG, SERVO3_MAX_DEG));
  digitalWrite(FAN_PIN, fan ? HIGH : LOW);
  digitalWrite(LED_LIGHT_PIN, light ? HIGH : LOW);
}

static void recoverI2c(SemaphoreHandle_t mutex) {
  I2cGuard lock(mutex, pdMS_TO_TICKS(1000));
  if (!lock.locked) return;
  Wire.end();
  vTaskDelay(pdMS_TO_TICKS(50));
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(100000);
  Wire.setTimeOut(50);
  vTaskDelay(pdMS_TO_TICKS(50));
  dht20.begin();
}

static void lcdWrite(SemaphoreHandle_t mutex, const char *r0, const char *r1) {
  char b0[17], b1[17];
  snprintf(b0, sizeof(b0), "%-16s", r0);
  snprintf(b1, sizeof(b1), "%-16s", r1);
  I2cGuard lock(mutex, pdMS_TO_TICKS(300));
  if (!lock.locked) return;
  lcd.setCursor(0, 0); lcd.print(b0);
  lcd.setCursor(0, 1); lcd.print(b1);
}

static bool applyKey(FarmContext *ctx, char c) {
  if      (c == 'q') { ctx->s1Speed = max(-3, ctx->s1Speed - 1); return true; }
  else if (c == 'w') { ctx->s1Speed = min( 3, ctx->s1Speed + 1); return true; }
  else if (c == 'e') { ctx->s2Angle = max(SERVO2_MIN_DEG, ctx->s2Angle - SERVO2_STEP_DEG); return true; }
  else if (c == 'r') { ctx->s2Angle = min(SERVO2_MAX_DEG, ctx->s2Angle + SERVO2_STEP_DEG); return true; }
  else if (c == 't') { ctx->s3Angle = max(SERVO3_MIN_DEG, ctx->s3Angle - SERVO3_STEP_DEG); return true; }
  else if (c == 'g') { ctx->s3Angle = min(SERVO3_MAX_DEG, ctx->s3Angle + SERVO3_STEP_DEG); return true; }
  else if (c == 'f') { ctx->fanOn = !ctx->fanOn; return true; }
  else if (c == 'l') { ctx->lightOn = !ctx->lightOn; return true; }
  else if (c == 'k') { ctx->alarmOn = !ctx->alarmOn; return true; }
  else if (c == 's') {
    ctx->s1Speed = 0;
    ctx->s2Angle = SERVO2_MIN_DEG;
    ctx->s3Angle = SERVO3_MIN_DEG;
    ctx->fanOn = false;
    ctx->lightOn = false;
    ctx->alarmOn = false;
    return true;
  }
  return false;
}

void taskSensor(void *pv) {
  auto *ctx = static_cast<FarmContext *>(pv);
  vTaskDelay(pdMS_TO_TICKS(1000));
  int consecErr = 0;
  uint32_t lastDht = millis() - 2000;

  for (;;) {
    const bool due = millis() - lastDht >= 1100;  // DHT20 từ chối đọc nếu chưa đủ 1 giây
    int st = -1;
    float t = NAN, h = NAN;
    if (due) {
      lastDht = millis();
      I2cGuard lock(ctx->i2cMutex, pdMS_TO_TICKS(500));
      if (lock.locked) {
        st = dht20.read();
        t = dht20.getTemperature();
        h = dht20.getHumidity();
      }
    }
    int rAo = analogRead(RAIN_AO_PIN);
    int rDo = digitalRead(RAIN_DO_PIN);
    int lAo = analogRead(LDR_AO_PIN);

    bool ok = (st == DHT20_OK && !isnan(t) && !isnan(h));
    if (ok) {
      consecErr = 0;
    } else if (due) {
      consecErr++;
      if (consecErr >= 3) {
        recoverI2c(ctx->i2cMutex);
        consecErr = 0;
      }
    }

    xSemaphoreTake(ctx->stateMutex, portMAX_DELAY);
    if (ok) { ctx->temperature = t; ctx->humidity = h; }
    ctx->rainAo = rAo; ctx->rainDo = rDo; ctx->ldrAo = lAo;
    if (due && !ok) ctx->i2cErrs++;
    int s1 = ctx->s1Speed, s2 = ctx->s2Angle, s3 = ctx->s3Angle, errs = ctx->i2cErrs;
    bool fan = ctx->fanOn, light = ctx->lightOn, alarm = ctx->alarmOn;
    float outT = ctx->temperature, outH = ctx->humidity;
    xSemaphoreGive(ctx->stateMutex);

    // Protocol: s1 = speed, s2/s3 = angle degrees
    Serial.printf(
      "{\"type\":\"telemetry\",\"ms\":%lu,\"temp\":%.1f,\"hum\":%.1f,"
      "\"rain_ao\":%d,\"rain_do\":%d,\"ldr\":%d,\"i2c_err\":%d,"
      "\"s1\":%d,\"s2\":%d,\"s3\":%d,\"fan\":%d,\"light\":%d,\"alarm\":%d}\n",
      (unsigned long)millis(), outT, outH, rAo, rDo, lAo, errs,
      s1, s2, s3, fan ? 1 : 0, light ? 1 : 0, alarm ? 1 : 0
    );

    if (ok) {
      char r0[17], r1[17];
      snprintf(r0, sizeof(r0), "T:%.1f H:%.1f%%", outT, outH);
      snprintf(r1, sizeof(r1), "R:%4d L:%4d", rAo, lAo);
      lcdWrite(ctx->i2cMutex, r0, r1);
      xSemaphoreGive(ctx->dataReadySem);
    }
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}

void taskSerialCtrl(void *pv) {
  auto *ctx = static_cast<FarmContext *>(pv);
  bool blink = false;
  uint32_t lastBlink = 0;
  char lineBuf[128];
  size_t lineLen = 0;

  for (;;) {
    bool changed = false;
    char lastKey = 0;

    while (Serial.available() > 0) {
      char c = (char)Serial.read();
      if (c == '\r') continue;

      if (c == '\n') {
        lineBuf[lineLen] = '\0';
        if (lineLen > 0) {
          JsonDocument doc;
          DeserializationError err = deserializeJson(doc, lineBuf);

          xSemaphoreTake(ctx->stateMutex, portMAX_DELAY);
          if (!err) {
            const char *keyStr = doc["key"] | "";
            if (keyStr[0] != '\0' && applyKey(ctx, keyStr[0])) {
              lastKey = keyStr[0];
              changed = true;
            }
            // s1 continuous speed
            if (!doc["s1"].isNull()) {
              ctx->s1Speed = constrain((int)doc["s1"], -3, 3);
              changed = true;
            }
            // s2 positional angle
            if (!doc["s2"].isNull()) {
              ctx->s2Angle = constrain((int)doc["s2"], SERVO2_MIN_DEG, SERVO2_MAX_DEG);
              changed = true;
            }
            // s3 positional angle
            if (!doc["s3"].isNull()) {
              ctx->s3Angle = constrain((int)doc["s3"], SERVO3_MIN_DEG, SERVO3_MAX_DEG);
              changed = true;
            }
            if (!doc["fan"].isNull())   { ctx->fanOn   = (int)doc["fan"] != 0; changed = true; }
            if (!doc["light"].isNull()) { ctx->lightOn = (int)doc["light"] != 0; changed = true; }
            if (!doc["alarm"].isNull()) { ctx->alarmOn = (int)doc["alarm"] != 0; changed = true; }
          } else if (lineLen == 1 && applyKey(ctx, lineBuf[0])) {
            lastKey = lineBuf[0];
            changed = true;
          }
          xSemaphoreGive(ctx->stateMutex);
        }
        lineLen = 0;
      } else if (lineLen < sizeof(lineBuf) - 1) {
        lineBuf[lineLen++] = c;
      }
    }

    if (changed) {
      applyActuators(ctx);
      xSemaphoreTake(ctx->stateMutex, portMAX_DELAY);
      int s1 = ctx->s1Speed, s2 = ctx->s2Angle, s3 = ctx->s3Angle;
      int fan = ctx->fanOn ? 1 : 0, light = ctx->lightOn ? 1 : 0, alarm = ctx->alarmOn ? 1 : 0;
      xSemaphoreGive(ctx->stateMutex);

      Serial.printf(
        "{\"type\":\"ack\",\"key\":\"%c\",\"s1\":%d,\"s2\":%d,\"s3\":%d,\"fan\":%d,\"light\":%d,\"alarm\":%d}\n",
        lastKey ? lastKey : '*', s1, s2, s3, fan, light, alarm
      );
    }

    bool alarm = false;
    if (xSemaphoreTake(ctx->stateMutex, pdMS_TO_TICKS(20)) == pdTRUE) {
      alarm = ctx->alarmOn;
      xSemaphoreGive(ctx->stateMutex);
    }
    if (!alarm) {
      blink = false;
    } else if (millis() - lastBlink >= 250) {
      lastBlink = millis();
      blink = !blink;
    }
    digitalWrite(LED_ALARM_PIN, blink ? HIGH : LOW);
    vTaskDelay(pdMS_TO_TICKS(20));  // nhận lệnh nhanh để mái che dừng đúng chỗ
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);

  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(100000);
  Wire.setTimeOut(50);

  pinMode(RAIN_DO_PIN, INPUT);
  pinMode(FAN_PIN, OUTPUT);
  pinMode(LED_LIGHT_PIN, OUTPUT);
  pinMode(LED_ALARM_PIN, OUTPUT);

  servo1.setPeriodHertz(50);
  servo2.setPeriodHertz(50);
  servo3.setPeriodHertz(50);
  servo1.attach(SERVO1_PIN, 500, 2500);  // continuous
  servo2.attach(SERVO2_PIN, 500, 2500);  // step
  servo3.attach(SERVO3_PIN, 500, 2500);  // step

  static FarmContext ctx;
  ctx.dataReadySem = xSemaphoreCreateBinary();
  ctx.i2cMutex     = xSemaphoreCreateMutex();
  ctx.stateMutex   = xSemaphoreCreateMutex();

  {
    I2cGuard lock(ctx.i2cMutex, pdMS_TO_TICKS(1000));
    lcd.init();
    lcd.backlight();
    dht20.begin();
  }
  applyActuators(&ctx);

  xTaskCreate(taskSensor,     "Sensor", 4096, &ctx, 3, nullptr);
  xTaskCreate(taskSerialCtrl, "Ctrl",   4096, &ctx, 2, nullptr);
}

void loop() {}