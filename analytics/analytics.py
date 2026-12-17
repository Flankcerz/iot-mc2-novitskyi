#!/usr/bin/env python3
"""Аналітика охоронної системи (МК2, варіант 3).

Читає сирі дані з MQTT, відкидає некоректні значення, рахує частоту спрацювань,
агрегати за останню годину та шукає аномалії за z-score. Результати публікує
в home/analytics/..., звідки їх бере openHAB.
"""
import json
import math
import os
import statistics
import threading
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

import paho.mqtt.client as mqtt

TICK_S = 10            # крок обчислень
RATE_WINDOW_S = 60     # частота = кількість спрацювань за останні 60 с
HOUR_S = 3600          # вікно агрегатів
BASELINE_N = 30        # z-score рахується відносно 30 попередніх точок (5 хв)
WARMUP_N = 6           # мінімум точок, перш ніж робити висновки (1 хв)
Z_LIMIT = 3.0
STD_FLOOR = 1.0        # щоб у "тихому" будинку (std = 0) одна подія не давала тривогу
MIN_EVENTS_NIGHT = 4   # менше подій за хвилину аномалією не вважаємо
MIN_EVENTS_DAY = 8
SMOKE_RANGE = (0.0, 100.0)   # фізичний діапазон, %/м
SMOKE_GAP_S = 15             # датчик шле кожні 2 с; 15 с тиші = пропуск даних
TZ = ZoneInfo("Europe/Kyiv")

# топік сенсора -> (неактивний стан, активний стан)
CONTACTS = {
    "home/entrance/door/telemetry": ("CLOSED", "OPEN"),
    "home/livingroom/window1/telemetry": ("CLOSED", "OPEN"),
    "home/bedroom/window2/telemetry": ("CLOSED", "OPEN"),
    "home/yard/motion/telemetry": ("OFF", "ON"),
}
SMOKE_TOPIC = "home/hall/smoke/telemetry"
NIGHT_TOPIC = "home/analytics/night/set"


def parse_value(payload):
    """Поле value з JSON або None, якщо повідомлення зіпсоване."""
    try:
        return json.loads(payload)["value"]
    except (ValueError, KeyError, TypeError):
        return None


def valid_smoke(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and SMOKE_RANGE[0] <= value <= SMOKE_RANGE[1]


def z_score(value, baseline):
    mean = statistics.fmean(baseline)
    std = max(statistics.pstdev(baseline), STD_FLOOR)
    return (value - mean) / std


def is_night(now, demo):
    return demo or now.hour >= 22 or now.hour < 6


class Analyzer:
    """Уся логіка без MQTT: на вхід повідомлення й час, на вихід словник значень."""

    def __init__(self):
        self.state = {}                      # останній стан кожного контакту
        self.events = deque()                # час кожного спрацювання
        self.rates = deque()                 # (час, частота)
        self.smoke = deque()                 # (час, значення)
        self.baseline = deque(maxlen=BASELINE_N)
        self.rejected = 0
        self.last_smoke = None
        self.night_demo = False

    def on_message(self, topic, payload, now):
        if topic == NIGHT_TOPIC:
            self.night_demo = payload.strip() == "ON"
            return
        value = parse_value(payload)
        if topic == SMOKE_TOPIC:
            if valid_smoke(value):
                self.smoke.append((now, float(value)))
                self.last_smoke = now
            else:
                self.rejected += 1
        elif topic in CONTACTS:
            idle, active = CONTACTS[topic]
            if value not in (idle, active):
                self.rejected += 1
                return
            # рахуємо лише перехід у активний стан, а не heartbeat
            if value == active and self.state.get(topic, idle) == idle:
                self.events.append(now)
            self.state[topic] = value

    def tick(self, now, night):
        while self.events and now - self.events[0] > RATE_WINDOW_S:
            self.events.popleft()
        rate = len(self.events)
        self.rates.append((now, rate))
        for series in (self.rates, self.smoke):
            while series and now - series[0][0] > HOUR_S:
                series.popleft()

        z, anomaly = 0.0, False
        if len(self.baseline) >= WARMUP_N:
            z = z_score(rate, self.baseline)
            minimum = MIN_EVENTS_NIGHT if night else MIN_EVENTS_DAY
            anomaly = z > Z_LIMIT and rate >= minimum
        if not anomaly:                      # викид не повинен псувати "норму"
            self.baseline.append(rate)

        out = {"rate": rate, "z": round(z, 2), "rejected": self.rejected}
        for name, series in (("rate", self.rates), ("smoke", self.smoke)):
            values = [v for _, v in series]
            if values:
                out[f"{name}_min"] = round(min(values), 2)
                out[f"{name}_max"] = round(max(values), 2)
                out[f"{name}_avg"] = round(statistics.fmean(values), 2)
        gap = self.last_smoke is None or now - self.last_smoke > SMOKE_GAP_S
        out["data_quality"] = "Пропуск даних датчика диму" if gap else "OK"
        if anomaly:
            when = "вночі" if night else "вдень"
            out["anomaly_text"] = (f"Нетипова активність {when}: {rate} спрацювань "
                                   f"за хвилину (z = {z:.1f})")
        else:
            out["anomaly_text"] = "Аномалій немає"
        out["anomaly"] = "ON" if anomaly else "OFF"   # останнім: текст уже доставлено
        return out


def main():
    analyzer, lock = Analyzer(), threading.Lock()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="analytics")
    client.username_pw_set("analytics", os.environ["MQTT_PASS_ANALYTICS"])
    client.tls_set(ca_certs=os.environ.get("MQTT_CA", "/certs/ca.crt"))
    client.will_set("home/analytics/status", "offline", qos=1, retain=True)

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"помилка підключення: {reason_code}")
            return
        for topic in [*CONTACTS, SMOKE_TOPIC, NIGHT_TOPIC]:
            c.subscribe(topic, qos=1)
        c.publish("home/analytics/status", "online", qos=1, retain=True)
        print("аналітика підключена")

    def on_message(c, userdata, msg):
        with lock:
            analyzer.on_message(msg.topic, msg.payload.decode(errors="replace"), time.time())

    client.on_connect, client.on_message = on_connect, on_message
    client.connect(os.environ.get("MQTT_HOST", "mosquitto"), 8883, keepalive=30)
    client.loop_start()
    previous = "OFF"
    while True:
        time.sleep(TICK_S)
        with lock:
            night = is_night(datetime.now(TZ), analyzer.night_demo)
            out = analyzer.tick(time.time(), night)
        for key, value in out.items():
            client.publish(f"home/analytics/{key}", str(value), qos=1, retain=True)
        if out["anomaly"] != previous:
            print(out["anomaly_text"])
            previous = out["anomaly"]


if __name__ == "__main__":
    main()
