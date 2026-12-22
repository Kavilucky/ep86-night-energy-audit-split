#!/usr/bin/env python3
"""Проверка MQTT-сообщений и расчет покрытия/расхода по отдельному прибору."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo

UTC = timezone.utc

@dataclass(frozen=True)
class Sample:
    device: str
    sampled_at: datetime
    received_at: datetime
    watts: float
    relay_on: bool | None = None


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError("timestamp_required")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("timezone_required")
    return stamp.astimezone(UTC)


def parse_packet(packet, profiles):
    """Принимаем отметку устройства и время приема мостом, не время обработки n8n."""
    if not isinstance(packet, dict) or packet.get("retained") is not False:
        raise ValueError("retained_or_unknown")
    topic = packet.get("topic")
    known = {p["topic"]: key for key, p in profiles.items()}
    if topic not in known:
        raise ValueError("unknown_topic")
    device = known[topic]
    payload = packet.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("invalid_payload")
    received = parse_time(packet.get("received_at"))
    sampled = parse_time(payload.get("ts"))
    age = (received - sampled).total_seconds()
    if age < -30 or age >= profiles[device]["stale_seconds"]:
        raise ValueError("stale_or_future_payload")
    watts = payload.get("watts")
    if isinstance(watts, bool) or not isinstance(watts, (int, float)) or not math.isfinite(watts) or not 0 <= watts <= profiles[device]["max_watts"]:
        raise ValueError("invalid_watts")
    relay = payload.get("relay_on")
    if relay is not None and type(relay) is not bool:
        raise ValueError("invalid_relay_state")
    return Sample(device, sampled, received, float(watts), relay)


def freshness(sample, now, stale_seconds):
    if sample is None:
        return "NO_LINK"
    ages = [(now - x).total_seconds() for x in (sample.sampled_at, sample.received_at)]
    if max(ages) >= stale_seconds or min(ages) < -30:
        return "NO_LINK"
    if sample.watts == 0:
        return "FRESH_ZERO"
    return "FRESH_POWER"


def night_window(now, tz_name, start_hour=22, end_hour=6, report_date=None):
    """Дата отчета — локальная дата окончания последней завершенной ночи."""
    if not 0 <= end_hour < start_hour <= 23:
        raise ValueError("night must cross midnight")
    tz = ZoneInfo(tz_name)
    local = now.astimezone(tz)
    end_date = date.fromisoformat(report_date) if report_date else local.date()
    end = datetime.combine(end_date, time(end_hour), tz)
    if not report_date and local < end:
        end_date -= timedelta(days=1)
        end = datetime.combine(end_date, time(end_hour), tz)
    if end.astimezone(UTC) > now:
        raise ValueError("night has not ended")
    start = datetime.combine(end_date - timedelta(days=1), time(start_hour), tz)
    return start.astimezone(UTC), end.astimezone(UTC), end_date.isoformat()


def analyze(samples, start, end, profile):
    # Только пары соседних точек с допустимым интервалом. В пропусках интеграл неизвестен.
    unique = {}
    for sample in samples:
        if start <= sample.sampled_at <= end:
            unique.setdefault(sample.sampled_at, sample)
    points = sorted(unique.values(), key=lambda s: s.sampled_at)
    gaps = []
    cursor = start
    covered = energy_wh = current_run = max_run = 0.0
    threshold = profile["run_threshold_watts"]
    for left, right in zip(points, points[1:]):
        dt = (right.sampled_at - left.sampled_at).total_seconds()
        if dt > profile["max_gap_seconds"]:
            current_run = 0.0
            continue
        if left.sampled_at > cursor:
            gaps.append((cursor, left.sampled_at))
        cursor = right.sampled_at
        covered += dt
        energy_wh += (left.watts + right.watts) / 2 * dt / 3600
        if left.watts >= threshold and right.watts >= threshold:
            current_run += dt
            max_run = max(max_run, current_run)
        else:
            current_run = 0.0
    if cursor < end:
        gaps.append((cursor, end))
    duration = (end - start).total_seconds()
    peak = max((sample.watts for sample in points), default=None)
    return {
        "baseline_min": profile["normal_min_watts"],
        "baseline_max": profile["normal_max_watts"],
        "peak_watts": peak,
        "above_profile": peak is not None and peak > profile["normal_max_watts"],
        "sample_count": len(points),
        "known_seconds": covered,
        "unknown_seconds": max(0.0, duration - covered),
        "energy_wh_known": round(energy_wh, 3) if covered else None,
        "max_run_minutes": round(max_run / 60, 2),
        "prolonged": max_run >= 60 * profile["max_run_minutes"],
        "gaps": [(a.isoformat(), b.isoformat()) for a, b in gaps],
    }


def format_report(day, results, tz_name):
    tz = ZoneInfo(tz_name)
    lines = [f"Ночная ревизия • {day}", "Расход приблизительный, только по покрытым данным."]
    for device, data in results.items():
        last = data["latest"]
        lines.append(f"\n{data['label']} ({device})")
        value = data["energy_wh_known"]
        lines.append("Расход неизвестен" if value is None else f"Учтено: {value / 1000:.3f} кВт·ч")
        lines.append(f"Покрытие {data['known_seconds'] / 60:.1f} мин; неизвестно {data['unknown_seconds'] / 60:.1f} мин")
        if data["peak_watts"] is not None:
            lines.append(f"Пик: {data['peak_watts']:g} Вт; обычный диапазон {data['baseline_min']:g}–{data['baseline_max']:g} Вт")
            if data["above_profile"]:
                lines.append("Выше границы профиля; проверьте причину.")
        if data["prolonged"]:
            lines.append(f"Длительная нагрузка ≥ порога: {data['max_run_minutes']:.1f} мин. Проверьте прибор.")
        if data["gaps"]:
            def stamp(s):
                return parse_time(s).astimezone(tz).strftime("%H:%M")
            lines.append("Пропуски: " + ", ".join(f"{stamp(a)}–{stamp(b)}" for a,b in data["gaps"][:3]))
            if len(data["gaps"]) > 3:
                lines.append(f"Еще пропусков: {len(data['gaps'])-3}")
        if data["status"] == "NO_LINK":
            lines.append("Сейчас: НЕТ СВЯЗИ" + (f"; последняя точка {last.sampled_at.astimezone(tz):%H:%M}" if last else ""))
        else:
            state = " (свежий замер)" if data["status"] == "FRESH_ZERO" else ""
            lines.append(f"Сейчас: {last.watts:g} Вт{state}")
            if last.watts == 0 and last.relay_on is False:
                lines.append("Реле сообщило: ВЫКЛ")
    return "\n".join(lines)
