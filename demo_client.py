#!/usr/bin/env python3
"""Безопасный предварительный просмотр отчета, без отправки в Telegram."""
import argparse
import json
import os
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--date", help="локальная дата окончания ночи YYYY-MM-DD")
args = parser.parse_args()
request = urllib.request.Request("http://127.0.0.1:8080/preview",
    data=json.dumps({"date": args.date} if args.date else {}).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["AUDIT_API_TOKEN"]})
with urllib.request.urlopen(request, timeout=20) as response:
    print(json.load(response)["text"])
