#!/usr/bin/env python3
"""Внутренний API: получает MQTT-конверты из n8n, сохраняет и строит ночной отчет."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import urllib.request
import urllib.error
import psycopg
from psycopg.types.json import Jsonb
from core import Sample, parse_packet, freshness, night_window, analyze, format_report

ROOT = Path(__file__).resolve().parent
PROFILES = json.loads((ROOT / "devices.json").read_text(encoding="utf-8"))
TOKEN = os.environ["AUDIT_API_TOKEN"]
TZ_NAME = os.getenv("AUDIT_TIMEZONE", "Europe/Moscow")


def connect():
    return psycopg.connect(connect_timeout=5)


def sync_profiles():
    # Конфигурация задаёт эталон, PostgreSQL хранит используемую версию профиля.
    if not PROFILES or len({v["topic"] for v in PROFILES.values()}) != len(PROFILES):
        raise ValueError("profiles require unique topics")
    for profile in PROFILES.values():
        if not 0 <= profile["normal_min_watts"] <= profile["normal_max_watts"] <= profile["max_watts"]:
            raise ValueError("invalid baseline profile")
        if not 0 < profile["max_gap_seconds"] < profile["stale_seconds"] or profile["max_run_minutes"] <= 0:
            raise ValueError("invalid time thresholds")
    with connect() as con:
        with con.cursor() as cur:
            cur.execute("UPDATE device_profiles SET enabled=false")
            for device, profile in PROFILES.items():
                cur.execute("""INSERT INTO device_profiles(device_id,profile,enabled) VALUES (%s,%s,true)
                    ON CONFLICT (device_id) DO UPDATE SET profile=EXCLUDED.profile,enabled=true""", (device, Jsonb(profile)))


def get_profiles(cur):
    cur.execute("SELECT device_id,profile FROM device_profiles WHERE enabled ORDER BY device_id")
    return dict(cur.fetchall())


def insert_packet(packet):
    with connect() as con:
        with con.cursor() as cur:
            try:
                data = parse_packet(packet, get_profiles(cur))
            except (ValueError, TypeError, OverflowError):
                return {"accepted": False, "reason": "invalid_or_nonlive_packet"}
            cur.execute("""INSERT INTO power_samples(device_id,sampled_at,received_at,watts,relay_on)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (data.device, data.sampled_at, data.received_at, data.watts, data.relay_on))
            inserted = cur.rowcount == 1
    return {"accepted": True, "inserted": inserted}


def collect(cur, now, day=None):
    start, end, day = night_window(now, TZ_NAME, int(os.getenv("AUDIT_START_HOUR", "22")), int(os.getenv("AUDIT_END_HOUR", "6")), day)
    results = {}
    for device, profile in get_profiles(cur).items():
        cur.execute("""SELECT device_id,sampled_at,received_at,watts,relay_on FROM power_samples
            WHERE device_id=%s AND sampled_at BETWEEN %s AND %s ORDER BY sampled_at""", (device, start, end))
        report = analyze([Sample(*row) for row in cur.fetchall()], start, end, profile)
        cur.execute("""SELECT device_id,sampled_at,received_at,watts,relay_on FROM power_samples
            WHERE device_id=%s ORDER BY sampled_at DESC LIMIT 1""", (device,))
        row = cur.fetchone()
        latest = Sample(*row) if row else None
        report.update(label=profile["label"], status=freshness(latest, now, profile["stale_seconds"]), latest=latest)
        results[device] = report
    return day, format_report(day, results, TZ_NAME)


def send_telegram(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    if len(text) > 4000:
        raise ValueError("report exceeds Telegram length; reduce device count")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text}).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            result = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise RuntimeError("Telegram delivery failed") from None
    if not result.get("ok"):
        raise RuntimeError("Telegram delivery failed")
    return True


def report_now(body, deliver=False):
    now = datetime.now(timezone.utc)
    with connect() as con:
        with con.cursor() as cur:
            day, text = collect(cur, now, body.get("date"))
            if not deliver:
                return {"date": day, "text": text}
            # Исключаем параллельные отправки одной и той же даты.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"night-audit:{day}",))
            cur.execute("SELECT 1 FROM daily_reports WHERE night_date=%s", (day,))
            if cur.fetchone():
                return {"status": "already_sent", "date": day}
            if not send_telegram(text):
                return {"status": "telegram_disabled", "date": day, "text": text}
            cur.execute("INSERT INTO daily_reports(night_date) VALUES (%s)", (day,))
            return {"status": "sent", "date": day}


class Api(BaseHTTPRequestHandler):
    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
            return self.reply(401, {"error": "unauthorized"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 65536:
                return self.reply(413, {"error": "body_too_large"})
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                return self.reply(400, {"error": "object_required"})
            if self.path == "/ingest":
                result = insert_packet(body)
            elif self.path in ("/preview", "/report"):
                result = report_now(body, self.path == "/report")
            else:
                return self.reply(404, {"error": "not_found"})
            return self.reply(200, result)
        except (ValueError, TypeError, OverflowError):
            return self.reply(400, {"error": "invalid_request"})
        except (psycopg.Error, RuntimeError):
            return self.reply(503, {"error": "temporary_failure"})

    def reply(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    sync_profiles()
    ThreadingHTTPServer(("0.0.0.0", 8080), Api).serve_forever()
