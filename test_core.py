#!/usr/bin/env python3
"""Офлайн-регрессии для свежести, интервалов и долговечной очереди."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from core import Sample, parse_packet, freshness, night_window, analyze, format_report
from bridge import init_queue, enqueue, oldest, remove, send

PROFILES = json.loads(Path(__file__).with_name("devices.json").read_text(encoding="utf-8"))
PROFILE = PROFILES["fridge"]
UTC = timezone.utc
T = datetime(2026, 12, 22, 1, 5, tzinfo=UTC)


def sample(minutes, watts=110, received=None, device="fridge", relay=None):
    ts = T + timedelta(minutes=minutes)
    return Sample(device, ts, received or ts, watts, relay)


def packet(**changes):
    value = {"topic":"home/fridge/power", "retained":False, "received_at":T.isoformat(),
             "payload":{"ts":T.isoformat(), "watts":110}}
    value.update(changes)
    return value


class PacketTests(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(parse_packet(packet(), PROFILES), sample(0))

    def test_unknown_topic(self):
        with self.assertRaises(ValueError): parse_packet(packet(topic="home/unknown/power"), PROFILES)

    def test_retained_zero(self):
        with self.assertRaises(ValueError): parse_packet(packet(retained=True, payload={"ts":T.isoformat(),"watts":0}), PROFILES)

    def test_missing_retain_metadata(self):
        p=packet(); del p["retained"]
        with self.assertRaises(ValueError): parse_packet(p, PROFILES)

    def test_stale_at_limit(self):
        with self.assertRaises(ValueError): parse_packet(packet(received_at=(T+timedelta(minutes=3)).isoformat()), PROFILES)

    def test_late_within_limit(self):
        self.assertEqual(parse_packet(packet(received_at=(T+timedelta(seconds=179)).isoformat()), PROFILES).watts,110)

    def test_future(self):
        with self.assertRaises(ValueError): parse_packet(packet(received_at=(T-timedelta(seconds=31)).isoformat()), PROFILES)

    def test_timestamp_requires_timezone(self):
        with self.assertRaises(ValueError): parse_packet(packet(payload={"ts":"2026-12-22T01:05:00", "watts":1}), PROFILES)

    def test_invalid_power_values(self):
        for value in (True,-1,float("nan"),float("inf"),1501,"0",None):
            with self.subTest(value=value), self.assertRaises(ValueError): parse_packet(packet(payload={"ts":T.isoformat(),"watts":value}), PROFILES)

    def test_valid_zero_and_relay(self):
        data=parse_packet(packet(payload={"ts":T.isoformat(),"watts":0,"relay_on":False}), PROFILES)
        self.assertEqual(data.watts,0); self.assertIs(data.relay_on,False)

    def test_invalid_relay(self):
        with self.assertRaises(ValueError): parse_packet(packet(payload={"ts":T.isoformat(),"watts":1,"relay_on":"off"}), PROFILES)


class FreshnessTests(unittest.TestCase):
    def test_no_packet(self): self.assertEqual(freshness(None,T,180),"NO_LINK")
    def test_fresh_zero(self): self.assertEqual(freshness(sample(0,0),T+timedelta(seconds=179),180),"FRESH_ZERO")
    def test_stale_zero(self): self.assertEqual(freshness(sample(0,0),T+timedelta(seconds=180),180),"NO_LINK")
    def test_old_timestamp_with_new_receive(self): self.assertEqual(freshness(sample(0,0,received=T+timedelta(minutes=5)),T+timedelta(minutes=5),180),"NO_LINK")
    def test_received_old(self): self.assertEqual(freshness(sample(0,0,received=T-timedelta(minutes=4)),T,180),"NO_LINK")
    def test_fresh_positive(self): self.assertEqual(freshness(sample(0),T,180),"FRESH_POWER")


class AnalysisTests(unittest.TestCase):
    def check_result(self, points, minutes=10):
        return analyze(points,T,T+timedelta(minutes=minutes),PROFILE)

    def test_empty(self):
        r=self.check_result([]); self.assertIsNone(r["energy_wh_known"]); self.assertEqual(r["unknown_seconds"],600)
        self.assertEqual(len(r["gaps"]),1)

    def test_single_sample_has_unknown_energy(self):
        r=self.check_result([sample(5)]);self.assertIsNone(r["energy_wh_known"]);self.assertEqual(r["unknown_seconds"],600)

    def test_known_zero(self):
        r=self.check_result([sample(i,0) for i in range(11)]);self.assertEqual(r["energy_wh_known"],0);self.assertEqual(r["unknown_seconds"],0)

    def test_energy_trapezoid(self):
        r=self.check_result([sample(0,60),sample(1,120)],1);self.assertEqual(r["energy_wh_known"],1.5);self.assertEqual(r["known_seconds"],60)

    def test_one_missing_sample_breaks_interval(self):
        r=self.check_result([sample(0),sample(1),sample(3),sample(4)],4)
        self.assertEqual(r["known_seconds"],120);self.assertEqual(r["unknown_seconds"],120);self.assertEqual(len(r["gaps"]),1)
        self.assertEqual(r["gaps"][0],((T+timedelta(minutes=1)).isoformat(),(T+timedelta(minutes=3)).isoformat()))

    def test_no_extrapolation(self):
        r=self.check_result([sample(1),sample(2)],5);self.assertEqual(r["known_seconds"],60);self.assertEqual(r["unknown_seconds"],240);self.assertEqual(len(r["gaps"]),2)

    def test_out_of_order_duplicates(self):
        r=self.check_result([sample(2),sample(0),sample(1),sample(1)],2);self.assertEqual(r["sample_count"],3);self.assertEqual(r["known_seconds"],120)

    def test_long_run_threshold(self):
        r=self.check_result([sample(i) for i in range(46)],45);self.assertTrue(r["prolonged"]);self.assertEqual(r["max_run_minutes"],45);self.assertTrue(r["above_profile"])

    def test_gap_breaks_run(self):
        r=self.check_result([sample(i) for i in range(61) if i not in (25,26)],60);self.assertFalse(r["prolonged"]);self.assertEqual(r["max_run_minutes"],33)

    def test_low_power_breaks_run(self):
        r=self.check_result([sample(i,0 if i==30 else 110) for i in range(61)],60);self.assertFalse(r["prolonged"])

    def test_peak_profile(self):
        r=self.check_result([sample(0,20),sample(1,90)],1); self.assertFalse(r["above_profile"])

    def test_outside_window_ignored(self):
        r=self.check_result([sample(-1,200),sample(0,20),sample(1,20),sample(2,200)],1);self.assertEqual(r["peak_watts"],20)

    def test_report_no_link_no_zero(self):
        r=self.check_result([]);r.update(label="Холодильник",status="NO_LINK",latest=sample(0,0))
        txt=format_report("2026-12-22",{"fridge":r},"Europe/Moscow")
        self.assertIn("НЕТ СВЯЗИ",txt);self.assertIn("Расход неизвестен",txt);self.assertNotIn("Сейчас: 0 Вт",txt)

    def test_report_zero_only_fresh(self):
        r=self.check_result([]);r.update(label="Холодильник",status="FRESH_ZERO",latest=sample(0,0))
        txt=format_report("2026-12-22",{"fridge":r},"Europe/Moscow")
        self.assertIn("Сейчас: 0 Вт (свежий замер)",txt);self.assertNotIn("ВЫКЛ",txt)

    def test_explicit_relay(self):
        r=self.check_result([]);r.update(label="Холодильник",status="FRESH_ZERO",latest=sample(0,0,relay=False))
        self.assertIn("Реле сообщило: ВЫКЛ",format_report("2026-12-22",{"fridge":r},"Europe/Moscow"))


class NightTests(unittest.TestCase):
    def test_moscow_after_six(self):
        a,b,day=night_window(T+timedelta(hours=3),"Europe/Moscow");self.assertEqual(day,"2026-12-22");self.assertEqual((b-a).total_seconds(),28800)
    def test_before_end_uses_previous(self):
        self.assertEqual(night_window(T,"Europe/Moscow")[2],"2026-12-21")
    def test_unfinished_requested(self):
        with self.assertRaises(ValueError): night_window(T,"Europe/Moscow",report_date="2026-12-22")
    def test_dst_spring(self):
        a,b,_=night_window(datetime(2026,3,29,10,tzinfo=UTC),"Europe/Berlin");self.assertEqual((b-a).total_seconds(),25200)


class QueueTests(unittest.TestCase):
    def test_queue_persistence_and_order(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"outbox.sqlite3";init_queue(p);enqueue(p,packet());enqueue(p,packet(topic="home/router/power"));init_queue(p)
            first=oldest(p);self.assertEqual(json.loads(first[1])["topic"],"home/fridge/power")
            remove(p,first[0]);second=oldest(p);self.assertEqual(json.loads(second[1])["topic"],"home/router/power")
            remove(p,second[0]);self.assertIsNone(oldest(p))

    def test_send_checks_response(self):
        with patch("bridge.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value=b'{"accepted":true,"inserted":false}'
            self.assertTrue(send("http://n8n:5678/webhook/mqtt-power","test",json.dumps(packet()))["accepted"])
            urlopen.return_value.__enter__.return_value.read.return_value=b'{"message":"workflow started"}'
            with self.assertRaises(ValueError):send("http://n8n:5678/webhook/mqtt-power","test",json.dumps(packet()))


if __name__ == "__main__": unittest.main()
