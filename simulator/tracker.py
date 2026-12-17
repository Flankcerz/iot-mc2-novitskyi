#!/usr/bin/env python3
"""Симулятор GPS-трекера авто власника. Маршрут: двір -> поїздка -> повернення."""
import json
import os
import time
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parent.parent
BASE = "home/vehicle/car"
HOME = (50.45010, 30.52340)          # умовна точка будинку (центр Києва), не реальна адреса
# опорні точки маршруту; перша й остання - двір
ROUTE = [HOME, (50.45100, 30.52340), (50.45280, 30.52600),
         (50.45500, 30.53000), (50.45280, 30.52600), (50.45100, 30.52340), HOME]
STEPS = 8            # проміжних точок між опорними
PERIOD_S = 2
PAUSE = 8            # скільки кроків авто стоїть вдома


def route_points():
    """Нескінченний маршрут з лінійною інтерполяцією між опорними точками."""
    while True:
        for _ in range(PAUSE):
            yield HOME
        for (lat1, lon1), (lat2, lon2) in zip(ROUTE, ROUTE[1:]):
            for i in range(1, STEPS + 1):
                k = i / STEPS
                yield lat1 + (lat2 - lat1) * k, lon1 + (lon2 - lon1) * k


def load_env(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def main():
    env = load_env(ROOT / ".env")
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sim-tracker")
    client.username_pw_set("tracker", env["MQTT_PASS_TRACKER"])
    client.tls_set(ca_certs=str(ROOT / "certs" / "ca.crt"))
    # Last Will: при обриві зв'язку брокер сам опублікує offline
    client.will_set(f"{BASE}/status", "offline", qos=1, retain=True)
    client.on_connect = lambda c, *a: c.publish(f"{BASE}/status", "online", qos=1, retain=True)
    client.connect(os.environ.get("MQTT_HOST", "localhost"), 8883, keepalive=30)
    client.loop_start()
    try:
        for lat, lon in route_points():
            payload = {"lat": round(lat, 6), "lon": round(lon, 6),
                       "position": f"{lat:.6f},{lon:.6f}", "ts": int(time.time())}
            client.publish(f"{BASE}/gps", json.dumps(payload), qos=1)
            print(payload["position"])
            time.sleep(PERIOD_S)
    except KeyboardInterrupt:
        print("Обрив зв'язку без DISCONNECT, очікуємо Last Will")
        os._exit(0)


if __name__ == "__main__":
    main()
