// Copyright (C) 2026 chenshaorong0118
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// iHIDCore-Hub All-in-One ESP32-S3 BLE HID Firmware
// Combines real-device verified capabilities on a SINGLE ESP32-S3 (Wi-Fi OFF, BLE exclusive):
//   Report ID 1 (31 B): 5-Contact Multi-Touch Digitizer (Usage Page 0x0D, 0..10000)
//   Report ID 2 ( 2 B): Consumer Control (Usage Page 0x0C, Menu 0x0040 = Home Screen)
//   Report ID 3 ( 8 B): Standard Keyboard (Usage Page 0x07, Enter/Backspace/Shortcuts)
//   Report ID 4 ( 2 B): Unicode 1-Slot 16-bit Array (Usage Page 0x10, UTF-16LE + Emoji)
//
// Total BLE GATT Report Map <= 512 bytes (verified by static_assert at compile time).
//
// Prerequisites on iPhone / iPad:
//   1. Settings > Accessibility > Zoom = ON (keep at 1x magnification; AssistiveTouch OFF)
//   2. Settings > Bluetooth > Pair "iHIDCore-Hub"
//   3. Plug ESP32-S3 into Linux host USB CDC serial (115200 baud, UTF-8)

#include <Arduino.h>
#include <math.h>
#include <NimBLEDevice.h>
#include <NimBLEHIDDevice.h>
#include "nimble/nimble/host/include/host/ble_hs.h"
#include <esp_mac.h>
#include "USB.h"
#include "tusb.h"

static constexpr int MAX_CONTACTS = 5;
static constexpr int COORD_MAX = 10000;
static constexpr size_t TOUCH_REPORT_LEN = MAX_CONTACTS * 6 + 1;  // 31 bytes

enum Orientation : uint8_t {
  ORIENT_PORTRAIT = 0,
  ORIENT_LANDSCAPE_RIGHT = 1,
  ORIENT_LANDSCAPE_LEFT = 2,
  ORIENT_PORTRAIT_UPSIDE_DOWN = 3,
};

struct Contact {
  uint8_t id;
  uint16_t x;
  uint16_t y;
  bool tip;
};

// One 6-byte finger slot (Tip Switch 1b + 7b pad, Contact ID 8b, X 16b, Y 16b)
#define HID_TOUCH_FINGER_SLOT_DESC \
  0x05, 0x0D,       /* Usage Page (Digitizer) */ \
  0x09, 0x22,       /* Usage (Finger) */ \
  0xA1, 0x02,       /* Collection (Logical) */ \
  0x09, 0x42,       /*   Usage (Tip Switch) */ \
  0x15, 0x00,       /*   Logical Minimum (0) */ \
  0x25, 0x01,       /*   Logical Maximum (1) */ \
  0x75, 0x01,       /*   Report Size (1) */ \
  0x95, 0x01,       /*   Report Count (1) */ \
  0x81, 0x02,       /*   Input (Data, Var, Abs) */ \
  0x75, 0x07,       /*   Report Size (7) */ \
  0x95, 0x01,       /*   Report Count (1) */ \
  0x81, 0x03,       /*   Input (Const) - padding */ \
  0x09, 0x51,       /*   Usage (Contact Identifier) */ \
  0x75, 0x08,       /*   Report Size (8) */ \
  0x95, 0x01,       /*   Report Count (1) */ \
  0x15, 0x00,       /*   Logical Minimum (0) */ \
  0x26, 0xFF, 0x00, /*   Logical Maximum (255) */ \
  0x81, 0x02,       /*   Input (Data, Var, Abs) */ \
  0x05, 0x01,       /*   Usage Page (Generic Desktop) */ \
  0x09, 0x30,       /*   Usage (X) */ \
  0x15, 0x00,       /*   Logical Minimum (0) */ \
  0x26, 0x10, 0x27, /*   Logical Maximum (10000) */ \
  0x75, 0x10,       /*   Report Size (16) */ \
  0x95, 0x01,       /*   Report Count (1) */ \
  0x81, 0x02,       /*   Input (Data, Var, Abs) */ \
  0x09, 0x31,       /*   Usage (Y) */ \
  0x81, 0x02,       /*   Input (Data, Var, Abs) */ \
  0xC0              /* End Collection */

#define HID_UNICODE_1SLOT_DESC(rid) \
  0x05, 0x01,                    /* Usage Page (Generic Desktop) */ \
  0x09, 0x06,                    /* Usage (Keyboard) */ \
  0xA1, 0x01,                    /* Collection (Application) */ \
  0x85, (rid),                   /*   Report ID */ \
  0x05, 0x10,                    /*   Usage Page (Unicode) */ \
  0x15, 0x00,                    /*   Logical Minimum (0) */ \
  0x27, 0xFF, 0xFF, 0x00, 0x00,  /*   Logical Maximum (65535, signed-safe 32-bit) */ \
  0x19, 0x00,                    /*   Usage Minimum (0x0000) */ \
  0x2A, 0xFF, 0xFF,              /*   Usage Maximum (0xFFFF) */ \
  0x75, 0x10,                    /*   Report Size (16) */ \
  0x95, 0x01,                    /*   Report Count (1) */ \
  0x81, 0x00,                    /*   Input (Data, Array, Abs) */ \
  0xC0                           /* End Collection */

static uint8_t hubReportMap[] = {
  // Report ID 1: 5-Contact Multi-Touch Digitizer (0x0D)
  0x05, 0x0D,               // Usage Page (Digitizer)
  0x09, 0x04,               // Usage (Touch Screen)
  0xA1, 0x01,               // Collection (Application)
  0x85, 0x01,               //   Report ID (1)
  HID_TOUCH_FINGER_SLOT_DESC,
  HID_TOUCH_FINGER_SLOT_DESC,
  HID_TOUCH_FINGER_SLOT_DESC,
  HID_TOUCH_FINGER_SLOT_DESC,
  HID_TOUCH_FINGER_SLOT_DESC,
  0x05, 0x0D,               //   Usage Page (Digitizer)
  0x09, 0x54,               //   Usage (Contact Count)
  0x15, 0x00,               //   Logical Minimum (0)
  0x25, MAX_CONTACTS,       //   Logical Maximum (5)
  0x75, 0x08,               //   Report Size (8)
  0x95, 0x01,               //   Report Count (1)
  0x81, 0x02,               //   Input (Data, Var, Abs)
  0xC0,                     // End Collection

  // Report ID 2: Consumer Control (0x0C, e.g. Menu 0x0040 = Home Screen)
  TUD_HID_REPORT_DESC_CONSUMER(HID_REPORT_ID(2)),

  // Report ID 3: Standard Keyboard (0x07, shortcuts & navigation)
  TUD_HID_REPORT_DESC_KEYBOARD(HID_REPORT_ID(3)),

  // Report ID 4: Unicode 1-Slot 16-bit Array (0x10, UTF-16LE + Surrogate Pairs)
  HID_UNICODE_1SLOT_DESC(4),
};

static_assert(sizeof(hubReportMap) <= 512, "BLE HID report map exceeds 512-byte GATT limit");

// ---------------- BLE State ----------------

static NimBLEServer *bleServer = nullptr;
static NimBLEHIDDevice *bleHid = nullptr;
static NimBLECharacteristic *inTouch = nullptr;
static NimBLECharacteristic *inConsumer = nullptr;
static NimBLECharacteristic *inKbd = nullptr;
static NimBLECharacteristic *inUni = nullptr;

static volatile int bleConnHandle = -1;
static volatile bool bleEncrypted = false;
static volatile uint32_t txSent = 0, txFail = 0;

static Orientation currentOrient = ORIENT_PORTRAIT;
static Contact activeDown[MAX_CONTACTS];
static int activeDownCount = 0;

static uint16_t clampCoord(long v) {
  if (v < 0) return 0;
  if (v > COORD_MAX) return COORD_MAX;
  return (uint16_t)v;
}

static void mapOrientation(uint16_t x, uint16_t y, uint16_t &hx, uint16_t &hy) {
  switch (currentOrient) {
    case ORIENT_LANDSCAPE_RIGHT:
      hx = (uint16_t)(COORD_MAX - y);
      hy = x;
      break;
    case ORIENT_LANDSCAPE_LEFT:
      hx = y;
      hy = (uint16_t)(COORD_MAX - x);
      break;
    case ORIENT_PORTRAIT_UPSIDE_DOWN:
      hx = (uint16_t)(COORD_MAX - x);
      hy = (uint16_t)(COORD_MAX - y);
      break;
    case ORIENT_PORTRAIT:
    default:
      hx = x;
      hy = y;
      break;
  }
}

static bool bleNotify(NimBLECharacteristic *chr, const void *data, size_t len) {
  if (bleConnHandle < 0 || !chr) return false;
  uint32_t t0 = millis();
  for (;;) {
    os_mbuf *mb = ble_hs_mbuf_from_flat(data, len);
    int rc = mb ? ble_gatts_notify_custom(bleConnHandle, chr->getHandle(), mb) : BLE_HS_ENOMEM;
    if (rc == 0) {
      txSent++;
      return true;
    }
    if (rc != BLE_HS_ENOMEM || millis() - t0 >= 100) {
      txFail++;
      Serial.printf("[BLE] notify failed rc=%d\n", rc);
      return false;
    }
    vTaskDelay(1);
  }
}

// ---------------- Touch (0x0D) ----------------

static bool sendRawContacts(const Contact *list, int count) {
  uint8_t report[TOUCH_REPORT_LEN] = {};
  if (count > MAX_CONTACTS) count = MAX_CONTACTS;
  for (int i = 0; i < count; i++) {
    uint16_t hx = 0, hy = 0;
    mapOrientation(clampCoord(list[i].x), clampCoord(list[i].y), hx, hy);
    uint8_t *slot = &report[i * 6];
    slot[0] = list[i].tip ? 0x01 : 0x00;
    slot[1] = list[i].id;
    slot[2] = (uint8_t)(hx & 0xFF);
    slot[3] = (uint8_t)(hx >> 8);
    slot[4] = (uint8_t)(hy & 0xFF);
    slot[5] = (uint8_t)(hy >> 8);
  }
  report[MAX_CONTACTS * 6] = (uint8_t)count;
  return bleNotify(inTouch, report, sizeof(report));
}

static void sendTouchFrame(const Contact *list, int count) {
  if (!list || count <= 0) {
    activeDownCount = 0;
    sendRawContacts(nullptr, 0);
    return;
  }
  if (count > MAX_CONTACTS) count = MAX_CONTACTS;
  int down = 0;
  for (int i = 0; i < count; i++) {
    if (list[i].tip) activeDown[down++] = list[i];
  }
  activeDownCount = down;
  sendRawContacts(list, count);
}

static void liftAll() {
  if (activeDownCount > 0) {
    Contact lifted[MAX_CONTACTS];
    for (int i = 0; i < activeDownCount; i++) {
      lifted[i] = activeDown[i];
      lifted[i].tip = false;
    }
    sendRawContacts(lifted, activeDownCount);
    delay(12);
    activeDownCount = 0;
  }
  sendRawContacts(nullptr, 0);
}

static void gestureTap(int x, int y, int holdMs = 45) {
  Contact c = {0, clampCoord(x), clampCoord(y), true};
  sendTouchFrame(&c, 1);
  delay(holdMs);
  liftAll();
}

static void gestureSwipe(int x1, int y1, int x2, int y2, int ms = 260, int steps = 20) {
  if (steps < 2) steps = 2;
  bool settle = ms >= 350;
  int dt = max(8, ms / steps);
  for (int i = 0; i <= steps; i++) {
    float t = (float)i / (float)steps;
    float p = settle ? (1.0f - (1.0f - t) * (1.0f - t)) : t;
    Contact c = {0, clampCoord(lroundf(x1 + (x2 - x1) * p)), clampCoord(lroundf(y1 + (y2 - y1) * p)), true};
    sendTouchFrame(&c, 1);
    delay(dt);
  }
  if (settle) {
    // Hold briefly at the endpoint so iOS UIScrollView zeroes release velocity (prevents fling overshoot).
    Contact end = {0, clampCoord(x2), clampCoord(y2), true};
    for (int k = 0; k < 3; k++) {
      sendTouchFrame(&end, 1);
      delay(40);
    }
  }
  liftAll();
}

static void gesturePinch(int cx, int cy, int r1, int r2, int ms = 360, int steps = 24) {
  if (steps < 2) steps = 2;
  int dt = max(8, ms / steps);
  for (int i = 0; i <= steps; i++) {
    float t = (float)i / (float)steps;
    float r = r1 + (r2 - r1) * t;
    Contact c[2] = {
      {0, clampCoord(lroundf(cx - r)), clampCoord(cy), true},
      {1, clampCoord(lroundf(cx + r)), clampCoord(cy), true},
    };
    sendTouchFrame(c, 2);
    delay(dt);
  }
  liftAll();
}

static void gestureRotate(int cx, int cy, int radius, float deg1, float deg2, int ms = 420, int steps = 26) {
  if (steps < 2) steps = 2;
  int dt = max(8, ms / steps);
  for (int i = 0; i <= steps; i++) {
    float t = (float)i / (float)steps;
    float rad = (deg1 + (deg2 - deg1) * t) * (float)M_PI / 180.0f;
    float dx = cosf(rad) * radius;
    float dy = sinf(rad) * radius;
    Contact c[2] = {
      {0, clampCoord(lroundf(cx - dx)), clampCoord(lroundf(cy - dy)), true},
      {1, clampCoord(lroundf(cx + dx)), clampCoord(lroundf(cy + dy)), true},
    };
    sendTouchFrame(c, 2);
    delay(dt);
  }
  liftAll();
}

// ---------------- Consumer (0x0C), Keyboard (0x07), Unicode (0x10) ----------------

static void tapConsumer(uint16_t usage) {
  uint8_t down[2] = {(uint8_t)(usage & 0xFF), (uint8_t)(usage >> 8)};
  uint8_t up[2] = {0, 0};
  bleNotify(inConsumer, down, 2);
  delay(40);
  bleNotify(inConsumer, up, 2);
}

static void tapKbd(uint8_t mod, uint8_t kc, int downMs = 20, int upMs = 20) {
  uint8_t down[8] = {mod, 0, kc, 0, 0, 0, 0, 0};
  uint8_t up[8] = {};
  bleNotify(inKbd, down, 8);
  delay(downMs);
  bleNotify(inKbd, up, 8);
  delay(upMs);
}

static void sendUniRaw(uint16_t u) {
  uint8_t r[2] = {(uint8_t)(u & 0xFF), (uint8_t)(u >> 8)};
  bleNotify(inUni, r, 2);
}

static uint32_t sendUtf8Fast(const char *s, int downMs = 10, int upMs = 10, bool mapNewlineToEnter = true) {
  uint32_t t0 = millis();
  uint16_t prev = 0;
  const uint8_t *p = (const uint8_t *)s;

  auto emitUnit = [&](uint16_t u) {
    if (mapNewlineToEnter && u == 0x000A) {
      if (prev != 0) { sendUniRaw(0); delay(upMs); prev = 0; }
      tapKbd(0, 0x28, 15, 15);
      return;
    }
    if (prev == u) {
      sendUniRaw(0);
      delay(upMs);
    }
    sendUniRaw(u);
    delay(downMs);
    prev = u;
  };

  while (*p) {
    uint32_t cp = 0;
    if (*p < 0x80) {
      cp = *p++;
    } else if ((*p & 0xE0) == 0xC0 && p[1]) {
      cp = ((*p & 0x1F) << 6) | (p[1] & 0x3F);
      p += 2;
    } else if ((*p & 0xF0) == 0xE0 && p[1] && p[2]) {
      cp = ((*p & 0x0F) << 12) | ((p[1] & 0x3F) << 6) | (p[2] & 0x3F);
      p += 3;
    } else if ((*p & 0xF8) == 0xF0 && p[1] && p[2] && p[3]) {
      cp = ((*p & 0x07) << 18) | ((p[1] & 0x3F) << 12) | ((p[2] & 0x3F) << 6) | (p[3] & 0x3F);
      p += 4;
    } else {
      p++;
      continue;
    }
    if (cp <= 0xFFFF) {
      emitUnit((uint16_t)cp);
    } else {
      cp -= 0x10000;
      emitUnit((uint16_t)(0xD800 | (cp >> 10)));
      emitUnit((uint16_t)(0xDC00 | (cp & 0x3FF)));
    }
  }
  if (prev != 0) {
    sendUniRaw(0);
    delay(upMs);
  }
  return millis() - t0;
}

// ---------------- BLE Server Setup ----------------

class HubServerCb : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer *, NimBLEConnInfo &info) override {
    bleConnHandle = info.getConnHandle();
    bleEncrypted = info.isEncrypted();
    Serial.printf("[BLE] connected handle=%d enc=%d\n", bleConnHandle, bleEncrypted);
  }
  void onAuthenticationComplete(NimBLEConnInfo &info) override {
    bleConnHandle = info.getConnHandle();
    bleEncrypted = info.isEncrypted();
    Serial.printf("[BLE] auth complete handle=%d enc=%d bonded=%d\n",
                  bleConnHandle, bleEncrypted, info.isBonded());
  }
  void onDisconnect(NimBLEServer *, NimBLEConnInfo &, int reason) override {
    Serial.printf("[BLE] disconnected reason=%d\n", reason);
    bleConnHandle = -1;
    bleEncrypted = false;
    activeDownCount = 0;
    NimBLEDevice::startAdvertising();
  }
};

static HubServerCb serverCb;

static void setupBle() {
  NimBLEDevice::init("iHIDCore-Hub");
  NimBLEDevice::setMTU(517);
  NimBLEDevice::setPower(9);
  NimBLEDevice::setSecurityAuth(true, false, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_NO_INPUT_OUTPUT);
  NimBLEDevice::setSecurityInitKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);
  NimBLEDevice::setSecurityRespKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);

  // Fresh random static address so iOS does not reuse cached GATT Report Maps from other sketches
  uint8_t mac[6], addr[6];
  esp_read_mac(mac, ESP_MAC_BT);
  for (int i = 0; i < 6; i++) addr[i] = mac[5 - i] ^ 0x7E;
  addr[5] |= 0xC0;
  NimBLEDevice::setOwnAddr(addr);
  NimBLEDevice::setOwnAddrType(BLE_OWN_ADDR_RANDOM);

  bleServer = NimBLEDevice::createServer();
  bleServer->setCallbacks(&serverCb);

  bleHid = new NimBLEHIDDevice(bleServer);
  bleHid->setReportMap(hubReportMap, sizeof(hubReportMap));
  bleHid->setManufacturer("iHIDCore");
  bleHid->setPnp(0x02, 0x1209, 0x0001, 0x0100);
  bleHid->setHidInfo(0, 3);

  inTouch = bleHid->getInputReport(1);
  inConsumer = bleHid->getInputReport(2);
  inKbd = bleHid->getInputReport(3);
  inUni = bleHid->getInputReport(4);
  bleHid->getOutputReport(3)->setValue(uint8_t(0));
  bleHid->setBatteryLevel(100);

  uint8_t zTouch[TOUCH_REPORT_LEN] = {};
  uint8_t z8[8] = {};
  inTouch->setValue(zTouch, sizeof(zTouch));
  inConsumer->setValue(z8, 2);
  inKbd->setValue(z8, 8);
  inUni->setValue(z8, 2);

  bleHid->startServices();

  NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
  NimBLEAdvertisementData advData, scanData;
  advData.setFlags(BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP);
  advData.setAppearance(0x03C1);  // Keyboard / HID composite
  advData.addServiceUUID(NimBLEUUID(uint16_t(0x1812)));
  advData.addServiceUUID(NimBLEUUID(uint16_t(0x180F)));
  scanData.setName("iHIDCore-Hub");
  adv->setAdvertisementData(advData);
  adv->setScanResponseData(scanData);
  adv->start();
  Serial.printf("[BLE] Advertising as iHIDCore-Hub (map=%u bytes)\n", (unsigned)sizeof(hubReportMap));
}

// ---------------- Serial CLI ----------------

static void printHelp() {
  Serial.println("=== iHIDCore-Hub: 0x0D MultiTouch + 0x10 Unicode + 0x07 Kbd + 0x0C Home ===");
  Serial.println("  s                                    : status");
  Serial.println("  orient <0|1|2|3>                     : 0=Portrait 1=LandRight 2=LandLeft 3=UpsideDown");
  Serial.println("  tap <x> <y> [ms]                     : absolute tap (0..10000)");
  Serial.println("  hold <x> <y> [ms]                    : long press (default 800 ms)");
  Serial.println("  swipe <x1> <y1> <x2> <y2> [ms] [n]   : smooth swipe");
  Serial.println("  pinch <cx> <cy> <r1> <r2> [ms] [n]   : 2-finger pinch");
  Serial.println("  rotate <cx> <cy> <r> <d1> <d2> [ms]  : 2-finger rotate");
  Serial.println("  home                                 : Consumer Menu (0x0040)");
  Serial.println("  back                                 : left-edge back swipe");
  Serial.println("  key <mod_hex> <kc_hex>               : 0x07 key combo (e.g. key 00 28 = Enter, key 08 04 = Cmd+A)");
  Serial.println("  w:<utf8>                             : 0x10 UTF-16LE fast-switch text");
  Serial.println("  lift                                 : clean lift all contacts");
}

void setup() {
  Serial.begin(115200);
  USB.begin();
  delay(800);
  printHelp();
  setupBle();
}

// v2: CAN + '@' + 32 lower-case hex digits + space + command + LF.
// The tag is part of the same write as the result so BLE diagnostics never
// serve as acknowledgements. Untagged console commands remain usable.
static constexpr size_t TAG_LEN = 34;
static constexpr size_t CMD_LIMIT = 1024;
static String lineBuf;
static bool framed = false, invalidLine = false;

static void handleLine(String cmd) {
  String tag;
  if (framed) {
    if (cmd.length() <= TAG_LEN || cmd[0] != '@' || cmd[TAG_LEN - 1] != ' ') return;
    for (size_t i = 1; i < TAG_LEN - 1; ++i) {
      char c = cmd[i];
      if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return;
    }
    tag = cmd.substring(0, TAG_LEN);
    if (tag.length() != TAG_LEN) return;
    cmd.remove(0, TAG_LEN);
  }
  const char *prefix = framed ? tag.c_str() : "";
  if (invalidLine) {
    Serial.printf("%s[ERR] invalid or oversized serial command\n", prefix);
    return;
  }

  if (cmd == "s") {
    Serial.printf("%s[STATUS] conn=%d enc=%d orient=%u map=%u sent=%lu fail=%lu\n", prefix,
                  bleConnHandle, bleEncrypted, (unsigned)currentOrient,
                  (unsigned)sizeof(hubReportMap),
                  (unsigned long)txSent, (unsigned long)txFail);
    return;
  }
  if (cmd == "h" || cmd == "?") { printHelp(); return; }
  if (cmd.startsWith("orient ")) {
    int o = 0;
    if (sscanf(cmd.c_str(), "orient %d", &o) == 1 && o >= 0 && o <= 3) {
      currentOrient = (Orientation)o;
      Serial.printf("%s[OK] orient=%d\n", prefix, o);
    } else {
      Serial.printf("%s[ERR] bad orient\n", prefix);
    }
    return;
  }
  if (bleConnHandle < 0) {
    Serial.printf("%s[ERR] BLE not connected\n", prefix);
    return;
  }

  if (cmd.startsWith("w:")) {
    String txt = cmd.substring(2);
    uint32_t ms = sendUtf8Fast(txt.c_str(), 10, 10, true);
    Serial.printf("%s[OK] type ms=%lu\n", prefix, (unsigned long)ms);
  } else if (cmd == "home") {
    tapConsumer(0x0040);
    Serial.printf("%s[OK] home\n", prefix);
  } else if (cmd == "back") {
    gestureSwipe(180, 5000, 6800, 5000, 220, 18);
    Serial.printf("%s[OK] back\n", prefix);
  } else if (cmd == "lift") {
    liftAll();
    Serial.printf("%s[OK] lifted\n", prefix);
  } else if (cmd.startsWith("tap ")) {
    int x = 5000, y = 5000, ms = 45;
    if (sscanf(cmd.c_str(), "tap %d %d %d", &x, &y, &ms) >= 2) {
      gestureTap(x, y, ms);
      Serial.printf("%s[OK] tap %d %d\n", prefix, x, y);
    } else {
      Serial.printf("%s[ERR] bad tap\n", prefix);
    }
  } else if (cmd.startsWith("hold ")) {
    int x = 5000, y = 5000, ms = 800;
    if (sscanf(cmd.c_str(), "hold %d %d %d", &x, &y, &ms) >= 2) {
      gestureTap(x, y, ms);
      Serial.printf("%s[OK] hold %d %d %d\n", prefix, x, y, ms);
    } else {
      Serial.printf("%s[ERR] bad hold\n", prefix);
    }
  } else if (cmd.startsWith("swipe ")) {
    int x1 = 0, y1 = 0, x2 = 0, y2 = 0, ms = 260, n = 20;
    if (sscanf(cmd.c_str(), "swipe %d %d %d %d %d %d", &x1, &y1, &x2, &y2, &ms, &n) >= 4) {
      gestureSwipe(x1, y1, x2, y2, ms, n);
      Serial.printf("%s[OK] swipe\n", prefix);
    } else {
      Serial.printf("%s[ERR] bad swipe\n", prefix);
    }
  } else if (cmd.startsWith("pinch ")) {
    int cx = 5000, cy = 5000, r1 = 900, r2 = 2800, ms = 360, n = 24;
    if (sscanf(cmd.c_str(), "pinch %d %d %d %d %d %d", &cx, &cy, &r1, &r2, &ms, &n) >= 4) {
      gesturePinch(cx, cy, r1, r2, ms, n);
      Serial.printf("%s[OK] pinch\n", prefix);
    } else {
      Serial.printf("%s[ERR] bad pinch\n", prefix);
    }
  } else if (cmd.startsWith("rotate ")) {
    int cx = 5000, cy = 5000, r = 2000, ms = 420;
    float d1 = 0, d2 = 90;
    if (sscanf(cmd.c_str(), "rotate %d %d %d %f %f %d", &cx, &cy, &r, &d1, &d2, &ms) >= 5) {
      gestureRotate(cx, cy, r, d1, d2, ms);
      Serial.printf("%s[OK] rotate\n", prefix);
    } else {
      Serial.printf("%s[ERR] bad rotate\n", prefix);
    }
  } else if (cmd.startsWith("key ")) {
    unsigned int mod = 0, kc = 0;
    if (sscanf(cmd.c_str(), "key %x %x", &mod, &kc) == 2) {
      tapKbd((uint8_t)mod, (uint8_t)kc);
      Serial.printf("%s[OK] key %02x %02x\n", prefix, mod, kc);
    } else {
      Serial.printf("%s[ERR] bad key\n", prefix);
    }
  } else {
    Serial.printf("%s[ERR] unknown command\n", prefix);
  }
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\x18') {  // CAN: drop any incomplete frame, never execute its prefix.
      lineBuf = "";
      invalidLine = false;
      framed = true;
    } else if (c == '\n') {
      if (lineBuf.length()) handleLine(lineBuf);
      lineBuf = "";
      invalidLine = framed = false;
    } else if (c != '\r') {
      if (c == '\0' || lineBuf.length() >= CMD_LIMIT + (framed ? TAG_LEN : 0) || !lineBuf.concat(c)) {
        invalidLine = true;  // Reject the entire line instead of executing a truncated command.
      }
    }
  }
  delay(2);
}
