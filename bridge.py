#!/usr/bin/env python3
"""Мост MQTT → долговечная очередь SQLite → webhook n8n с подтверждением записи."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import urllib.request
import urllib.error


def init_queue(path):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")


def enqueue(path, packet):
    with closing(sqlite3.connect(path, timeout=10)) as con, con:
        con.execute("INSERT INTO outbox(body) VALUES (?)", (json.dumps(packet, ensure_ascii=False),))


def oldest(path):
    with closing(sqlite3.connect(path)) as con:
        return con.execute("SELECT id,body FROM outbox ORDER BY id LIMIT 1").fetchone()


def remove(path, row_id):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("DELETE FROM outbox WHERE id=?", (row_id,))


def send(url, token, body):
    req = urllib.request.Request(url, data=body.encode("utf-8"), headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=25) as response:
        result = json.load(response)
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    # Успешный HTTP сам по себе недостаточен: должен быть ответ API о приёме или отклонении.
    if not isinstance(result, dict) or type(result.get("accepted")) is not bool:
        raise ValueError("unexpected webhook response")
    return result


def main():
    import paho.mqtt.client as mqtt
    path = Path(os.getenv("OUTBOX_PATH", "/outbox/pending.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    init_queue(path)
    url = os.getenv("N8N_WEBHOOK_URL", "http://n8n:5678/webhook/mqtt-power")
    token = os.environ["AUDIT_API_TOKEN"]
    failed = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="night-audit-bridge", clean_session=False, manual_ack=True)
    client.username_pw_set("bridge", os.environ["MQTT_BRIDGE_PASSWORD"])

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code == 0:
            c.subscribe("home/+/power", qos=1)
            print("MQTT connected", flush=True)

    def on_message(c, userdata, msg):
        try:
            # Retained — снимок прошлого состояния. Он не свидетельствует о свежей связи.
            if not msg.retain and len(msg.payload) <= 8192:
                try:
                    payload = json.loads(msg.payload)
                except (ValueError, UnicodeError):
                    payload = None
                if isinstance(payload, dict):
                    enqueue(path, {"topic": msg.topic, "payload": payload, "retained": False,
                                   "received_at": datetime.now(timezone.utc).isoformat()})
            if msg.qos:
                c.ack(msg.mid, msg.qos)
        except sqlite3.Error:
            # Пакет QoS 1 не подтверждаем. После рестарта брокер сможет доставить его повторно.
            print("outbox unavailable", flush=True)
            failed.set()
            c.disconnect()

    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(os.getenv("MQTT_HOST", "broker"), 1883, keepalive=60)
    client.loop_start()
    delay = 1
    try:
        while not failed.is_set():
            row = oldest(path)
            if row is None:
                time.sleep(.5)
                continue
            try:
                send(url, token, row[1])
                remove(path, row[0])
                delay = 1
            except (urllib.error.URLError, TimeoutError, ValueError):
                print("n8n/API unavailable; retry queued packet", flush=True)
                failed.wait(delay)
                delay = min(30, delay * 2)
    finally:
        client.disconnect()
        client.loop_stop()
    if failed.is_set():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
