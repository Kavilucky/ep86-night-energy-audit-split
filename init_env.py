#!/usr/bin/env python3
"""Создает пользовательские локальные секреты; существующий .env не меняет."""
import os
from pathlib import Path
import secrets

path = Path(__file__).with_name(".env")
keys = ("POSTGRES_PASSWORD", "AUDIT_API_TOKEN", "N8N_ENCRYPTION_KEY", "MQTT_BRIDGE_PASSWORD", "MQTT_FRIDGE_PASSWORD", "MQTT_ROUTER_PASSWORD", "MQTT_CHARGER_PASSWORD")
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
    for key in keys:
        out.write(f"{key}={secrets.token_hex(24)}\n")
    out.write("MQTT_BIND_IP=127.0.0.1\nAUDIT_TIMEZONE=Europe/Moscow\nAUDIT_START_HOUR=22\nAUDIT_END_HOUR=6\nTELEGRAM_BOT_TOKEN=\nTELEGRAM_CHAT_ID=\n")
print(".env создан. Не добавляйте его в Git и архив.")
