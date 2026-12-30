#!/usr/bin/env python3
"""T4.2 Single-Trip Automated Quality Check & Underground Signal Diagnostics.

Strictly aligned with poc/schema/LOG_SCHEMA_V1.md and docs/02-tech-architecture.md (v0.6 §2.2/3.1/3.2).
Zero third-party dependencies for core diagnostics (runs on stock macOS Python 3.9+);
optional numpy/matplotlib support for exporting PNG timeline diagnostic plots.

Usage:
  python3 poc/offline-eval/inspect_trip.py poc/data/raw/<trip>.jsonl
  python3 poc/offline-eval/inspect_trip.py poc/data/raw/<trip>.jsonl --line L1 --plot out.png --json-out report.json
"""

from __future__ import annotations

import argparse
import cmath
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from geo_topology import MetroTopology, ProjectionResult, haversine_m

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore
    HAS_NUMPY = False

try:
    import matplotlib  # type: ignore

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # type: ignore

    HAS_MATPLOTLIB = True
except ImportError:
    plt = None  # type: ignore
    HAS_MATPLOTLIB = False


# ---------------------------------------------------------------------------
# Math & Signal Processing Primitives (zero-dependency pure Python + numpy opt)
# ---------------------------------------------------------------------------

def percentile(values: Sequence[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    pos = (q / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return float(s[lo] * (1.0 - frac) + s[hi] * frac)


def quantiles_summary(values: Sequence[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"count": 0, "min": None, "p50": None, "p90": None, "p95": None, "max": None, "mean": None}
    return {
        "count": len(values),
        "min": round(min(values), 4),
        "p50": round(percentile(values, 50.0) or 0.0, 4),
        "p90": round(percentile(values, 90.0) or 0.0, 4),
        "p95": round(percentile(values, 95.0) or 0.0, 4),
        "max": round(max(values), 4),
        "mean": round(sum(values) / len(values), 4),
    }


def _fft_radix2(x: List[complex]) -> List[complex]:
    """Iterative Cooley-Tukey radix-2 FFT for power-of-2 length lists."""
    n = len(x)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            x[i], x[j] = x[j], x[i]

    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        half = length >> 1
        for i in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = x[i + k]
                v = x[i + k + half] * w
                x[i + k] = u + v
                x[i + k + half] = u - v
                w *= wlen
        length <<= 1
    return x


def _biquad_lowpass(samples: Sequence[float], fs: float, cutoff_hz: float) -> List[float]:
    """2nd-order Butterworth low-pass filter (Direct Form II transposed)."""
    if not samples or cutoff_hz >= 0.49 * fs:
        return list(samples)
    w0 = 2.0 * math.pi * cutoff_hz / fs
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / math.sqrt(2.0)
    b0 = (1.0 - cos_w0) * 0.5
    b1 = 1.0 - cos_w0
    b2 = (1.0 - cos_w0) * 0.5
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    b0 /= a0
    b1 /= a0
    b2 /= a0
    a1 /= a0
    a2 /= a0

    out: List[float] = [0.0] * len(samples)
    # Initialize steady-state with first sample to eliminate startup transient
    x0 = samples[0]
    z1 = x0 * (b1 - a1) + x0 * (b2 - a2)
    z2 = x0 * (b2 - a2)
    for i, x in enumerate(samples):
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        out[i] = y
    return out


def _biquad_highpass(samples: Sequence[float], fs: float, cutoff_hz: float) -> List[float]:
    """2nd-order Butterworth high-pass filter (Direct Form II transposed)."""
    if not samples or cutoff_hz <= 0.0 or cutoff_hz >= 0.49 * fs:
        return list(samples)
    w0 = 2.0 * math.pi * cutoff_hz / fs
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / math.sqrt(2.0)
    b0 = (1.0 + cos_w0) * 0.5
    b1 = -(1.0 + cos_w0)
    b2 = (1.0 + cos_w0) * 0.5
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    b0 /= a0
    b1 /= a0
    b2 /= a0
    a1 /= a0
    a2 /= a0

    out: List[float] = [0.0] * len(samples)
    x0 = samples[0]
    z1 = -x0 * (b0)  # approximate zero-output steady state for DC
    z2 = x0 * b2
    for i, x in enumerate(samples):
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        out[i] = y
    return out


# ---------------------------------------------------------------------------
# Log Loading, Merging & Undo Resolution
# ---------------------------------------------------------------------------

def discover_external_gt_path(main_log: Path) -> Optional[Path]:
    """Auto-discover standalone *_gt.jsonl companion file if present."""
    direct = main_log.with_name(f"{main_log.stem}_gt.jsonl")
    if direct.exists():
        return direct
    # Also check matching trip prefix (YYYYMMDD_HHMM) with another platform tagger
    parts = main_log.stem.split("_")
    if len(parts) >= 3 and parts[0] == "trip":
        prefix = "_".join(parts[:3])  # trip_YYYYMMDD_HHMM
        candidates = sorted(main_log.parent.glob(f"{prefix}_*_gt.jsonl"))
        if candidates:
            return candidates[0]
    return None


def parse_jsonl_events(path: Path) -> Tuple[Dict[str, List[dict]], int]:
    """Stream JSONL file and bucket records by event type."""
    by_type: Dict[str, List[dict]] = defaultdict(list)
    bad_lines = 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                bad_lines += 1
                continue
            etype = obj.get("type", "unknown")
            by_type[etype].append(obj)
    return by_type, bad_lines


def resolve_gt_stream(
    in_file_gt: List[dict],
    ext_gt: List[dict],
    t0_mono_ns: int,
    t0_epoch_ms: int,
) -> Dict[str, Any]:
    """Merge same-file and external GT streams, process undo chains, and split amap_alert."""
    combined: List[dict] = []
    for rec in in_file_gt:
        item = dict(rec)
        item["_origin"] = "same_file"
        item["_rel_s"] = (int(rec["monotonic_ns"]) - t0_mono_ns) / 1e9
        combined.append(item)
    for rec in ext_gt:
        item = dict(rec)
        item["_origin"] = "external_gt"
        item["_rel_s"] = (int(rec["epoch_ms"]) - t0_epoch_ms) / 1000.0
        combined.append(item)

    combined.sort(key=lambda x: (x["_rel_s"], int(x.get("eventId", 0))))

    active_by_key: Dict[Tuple[str, int], dict] = {}
    ordered_active: List[dict] = []
    undone_events: List[dict] = []
    undo_records: List[dict] = []

    for rec in combined:
        gte = rec.get("gtEvent", "")
        origin = rec["_origin"]
        if gte == "undo":
            undo_records.append(rec)
            target_id = rec.get("undoTargetId")
            removed: Optional[dict] = None
            if target_id is not None:
                key = (origin, int(target_id))
                if key in active_by_key:
                    removed = active_by_key.pop(key)
                    ordered_active = [x for x in ordered_active if x is not removed]
            elif ordered_active:
                # Fallback: undo most recent active record from same origin
                for idx in range(len(ordered_active) - 1, -1, -1):
                    if ordered_active[idx]["_origin"] == origin:
                        removed = ordered_active.pop(idx)
                        active_by_key.pop((origin, int(removed.get("eventId", -1))), None)
                        break
            if removed is not None:
                undone_events.append(removed)
        else:
            key = (origin, int(rec.get("eventId", len(ordered_active) + 1)))
            active_by_key[key] = rec
            ordered_active.append(rec)

    amap_alerts = [r for r in ordered_active if r.get("gtEvent") == "amap_alert"]
    state_gt = [r for r in ordered_active if r.get("gtEvent") != "amap_alert"]

    return {
        "raw_count": len(combined),
        "in_file_count": len(in_file_gt),
        "external_count": len(ext_gt),
        "undo_count": len(undo_records),
        "undone_count": len(undone_events),
        "effective_gt": state_gt,
        "amap_alerts": amap_alerts,
    }


def extract_gt_intervals(effective_gt: List[dict]) -> Dict[str, List[dict]]:
    """Build station dwell, running segment, and tunnel stop intervals from GT events."""
    dwells: List[dict] = []
    runs: List[dict] = []
    tunnel_stops: List[dict] = []
    terminal_stops: List[dict] = []

    open_stop: Optional[dict] = None
    last_depart: Optional[dict] = None
    open_tunnel: Optional[dict] = None

    for ev in effective_gt:
        t = ev["_rel_s"]
        kind = ev.get("gtEvent")
        st_name = ev.get("stationName", "")
        st_idx = ev.get("stationIndex")

        if kind == "station_stop":
            if last_depart is not None:
                runs.append(
                    {
                        "from_station": last_depart.get("stationName", ""),
                        "to_station": st_name,
                        "start_s": last_depart["_rel_s"],
                        "end_s": t,
                        "duration_s": t - last_depart["_rel_s"],
                    }
                )
                last_depart = None
            open_stop = ev
        elif kind == "station_depart":
            if open_stop is not None:
                dwells.append(
                    {
                        "station": open_stop.get("stationName", st_name),
                        "stationIndex": open_stop.get("stationIndex", st_idx),
                        "start_s": open_stop["_rel_s"],
                        "end_s": t,
                        "duration_s": t - open_stop["_rel_s"],
                        "source": open_stop.get("source", ""),
                    }
                )
                open_stop = None
            last_depart = ev
        elif kind == "tunnel_stop_start":
            open_tunnel = ev
        elif kind == "tunnel_stop_end":
            if open_tunnel is not None:
                tunnel_stops.append(
                    {
                        "near_station": open_tunnel.get("stationName", st_name),
                        "start_s": open_tunnel["_rel_s"],
                        "end_s": t,
                        "duration_s": t - open_tunnel["_rel_s"],
                    }
                )
                open_tunnel = None

    if open_stop is not None:
        terminal_stops.append(
            {
                "station": open_stop.get("stationName", ""),
                "stationIndex": open_stop.get("stationIndex"),
                "start_s": open_stop["_rel_s"],
                "source": open_stop.get("source", ""),
            }
        )

    return {
        "station_dwells": dwells,
        "running_segments": runs,
        "tunnel_stops": tunnel_stops,
        "terminal_stops": terminal_stops,
    }


# ---------------------------------------------------------------------------
# Pillar 1: Collection Health Diagnostics
# ---------------------------------------------------------------------------

def analyze_health(
    by_type: Dict[str, List[dict]],
    meta_start: dict,
    meta_end: Optional[dict],
    t0_mono_ns: int,
    t1_mono_ns: int,
    bad_lines: int,
) -> Dict[str, Any]:
    duration_s = max(0.0, (t1_mono_ns - t0_mono_ns) / 1e9)
    imu_events = by_type.get("imu", [])
    hb_events = by_type.get("hb", [])
    sys_events = by_type.get("sys", [])
    baro_events = by_type.get("baro", [])
    motion_events = by_type.get("motion", [])

    target_hz = int(meta_start.get("imuTargetHz") or 100)
    actual_imu_hz = len(imu_events) / duration_s if duration_s > 0 else 0.0

    # Sensor timestamp jitter & drop analysis
    sensor_dt_ms: List[float] = []
    drop_threshold_ms = max(25.0, (1000.0 / max(1, target_hz)) * 1.8)
    imu_drop_count = 0
    if len(imu_events) >= 2:
        prev_ts = int(imu_events[0].get("sensorTs_ns", imu_events[0]["monotonic_ns"]))
        for rec in imu_events[1:]:
            cur_ts = int(rec.get("sensorTs_ns", rec["monotonic_ns"]))
            dt_ms = (cur_ts - prev_ts) / 1e6
            if dt_ms >= 0:
                sensor_dt_ms.append(dt_ms)
                if dt_ms > drop_threshold_ms:
                    imu_drop_count += 1
            prev_ts = cur_ts

    # Heartbeat gap analysis
    hb_gaps_field: List[float] = []
    hb_gaps_mono: List[float] = []
    hb_imu_win: List[int] = []
    locked_hb = 0
    for idx, hb in enumerate(hb_events):
        if "gap_ms" in hb and hb["gap_ms"] is not None:
            hb_gaps_field.append(float(hb["gap_ms"]))
        if idx > 0:
            hb_gaps_mono.append((int(hb["monotonic_ns"]) - int(hb_events[idx - 1]["monotonic_ns"])) / 1e6)
        if "imuWindowCount" in hb and hb["imuWindowCount"] is not None:
            hb_imu_win.append(int(hb["imuWindowCount"]))
        if hb.get("screenLocked"):
            locked_hb += 1

    all_hb_gaps = hb_gaps_field if hb_gaps_field else hb_gaps_mono
    max_hb_gap_ms = max(all_hb_gaps) if all_hb_gaps else None
    hb_over_2s = sum(1 for g in all_hb_gaps if g > 2000.0)
    hb_over_30s = sum(1 for g in all_hb_gaps if g > 30000.0)

    # Sys events: deadman / AlarmKit, thermal, network, locError, watchdog, screenLocked
    deadman_ok = 0
    deadman_fail = 0
    deadman_fail_msgs: List[str] = []
    deadman_modes: Counter = Counter()
    thermal_counts: Counter = Counter()
    network_seq: List[str] = []
    loc_errors: Counter = Counter()
    watchdog_gaps: List[dict] = []
    low_power_seen = False

    for s in sys_events:
        ev = s.get("event")
        if ev == "deadmanRefreshed":
            deadman_modes[str(s.get("mode", "unknown"))] += 1
            if s.get("ok"):
                deadman_ok += 1
            else:
                deadman_fail += 1
                if s.get("message"):
                    deadman_fail_msgs.append(str(s["message"]))
        elif ev == "thermalState":
            thermal_counts[str(s.get("value", "unknown"))] += 1
        elif ev == "network":
            network_seq.append(str(s.get("value", "unknown")))
        elif ev == "locError":
            loc_errors[f"code={s.get('code')} ({s.get('message', '')})"] += 1
        elif ev == "watchdogGap":
            watchdog_gaps.append(
                {"rel_s": round((int(s["monotonic_ns"]) - t0_mono_ns) / 1e9, 1), "gap_ms": s.get("gap_ms")}
            )
        elif ev == "lowPowerMode" and s.get("value") is True:
            low_power_seen = True

    # Battery tracking
    batt_start = meta_start.get("batteryPct")
    batt_end = meta_end.get("batteryPct") if meta_end else None
    if batt_end is None:
        # Fallback to last hb or batterySample
        batt_samples = [s.get("batteryPct") for s in sys_events if s.get("event") == "batterySample" and s.get("batteryPct") is not None]
        if batt_samples:
            batt_end = batt_samples[-1]
        elif hb_events:
            batt_end = hb_events[-1].get("batteryPct")

    batt_delta = None
    batt_rate_per_hr = None
    if batt_start is not None and batt_end is not None and batt_start >= 0 and batt_end >= 0:
        batt_delta = float(batt_end) - float(batt_start)
        if duration_s >= 60.0:
            rate = (-batt_delta) / (duration_s / 3600.0)
            batt_rate_per_hr = 0.0 if abs(rate) < 1e-9 else rate

    # Barometer & Motion summary
    baro_summary: Dict[str, Any] = {"count": len(baro_events)}
    if baro_events:
        pressures = [float(b["pressure_kPa"]) for b in baro_events if b.get("pressure_kPa") is not None]
        rel_alts = [float(b["relAlt_m"]) for b in baro_events if b.get("relAlt_m") is not None]
        baro_summary.update(
            {
                "rate_hz": round(len(baro_events) / duration_s, 2) if duration_s > 0 else 0.0,
                "pressure_min_kPa": round(min(pressures), 4) if pressures else None,
                "pressure_max_kPa": round(max(pressures), 4) if pressures else None,
                "relAlt_min_m": round(min(rel_alts), 2) if rel_alts else None,
                "relAlt_max_m": round(max(rel_alts), 2) if rel_alts else None,
            }
        )

    motion_acts = Counter(str(m.get("activityType", "unknown")) for m in motion_events)
    step_total = max((int(m.get("stepTotal", 0)) for m in motion_events), default=0)

    return {
        "duration_s": round(duration_s, 2),
        "bad_json_lines": bad_lines,
        "event_counts": {k: len(v) for k, v in sorted(by_type.items())},
        "imu": {
            "target_hz": target_hz,
            "actual_hz": round(actual_imu_hz, 2),
            "sample_count": len(imu_events),
            "sensor_dt_ms": quantiles_summary(sensor_dt_ms),
            "drop_threshold_ms": round(drop_threshold_ms, 1),
            "drop_count": imu_drop_count,
            "hb_imu_window_min": min(hb_imu_win) if hb_imu_win else None,
            "hb_imu_window_med": round(statistics.median(hb_imu_win), 1) if hb_imu_win else None,
            "hb_imu_window_max": max(hb_imu_win) if hb_imu_win else None,
        },
        "heartbeat": {
            "count": len(hb_events),
            "max_gap_ms": round(max_hb_gap_ms, 1) if max_hb_gap_ms is not None else None,
            "p95_gap_ms": round(percentile(all_hb_gaps, 95.0) or 0.0, 1) if all_hb_gaps else None,
            "gaps_over_2000ms": hb_over_2s,
            "gaps_over_30000ms": hb_over_30s,
            "screen_locked_ratio": round(locked_hb / len(hb_events), 4) if hb_events else None,
            "p1_pass_max_gap_le_2000ms": (max_hb_gap_ms is not None and max_hb_gap_ms <= 2000.0),
        },
        "deadman": {
            "mode_counts": dict(deadman_modes),
            "ok_count": deadman_ok,
            "fail_count": deadman_fail,
            "fail_messages": deadman_fail_msgs[:5],
        },
        "battery": {
            "start_pct": batt_start,
            "end_pct": batt_end,
            "delta_pct": round(batt_delta, 1) if batt_delta is not None else None,
            "est_drain_pct_per_hr": round(batt_rate_per_hr, 2) if batt_rate_per_hr is not None else None,
            "is_charging_start": bool(meta_start.get("isCharging", False)),
            "note": "iOS UIDevice.batteryLevel has 5% step granularity; short trips may show 0% or 5% step jump.",
        },
        "system": {
            "thermal_states": dict(thermal_counts),
            "low_power_mode_seen": low_power_seen,
            "network_transitions": network_seq[:10],
            "loc_error_count": sum(loc_errors.values()),
            "loc_errors_top": dict(loc_errors.most_common(5)),
            "watchdog_gaps": watchdog_gaps,
        },
        "baro": baro_summary,
        "motion": {
            "count": len(motion_events),
            "activities": dict(motion_acts),
            "step_total": step_total,
        },
    }


# ---------------------------------------------------------------------------
# Pillar 2: Underground Location & Accuracy-Tier Diagnostics
# ---------------------------------------------------------------------------

def analyze_location(
    loc_events: List[dict],
    sys_events: List[dict],
    gt_intervals: Dict[str, List[dict]],
    topo: MetroTopology,
    meta_start: dict,
    t0_mono_ns: int,
    t1_mono_ns: int,
    line_override: Optional[str] = None,
    transition_exclude_s: float = 10.0,
) -> Tuple[Dict[str, Any], List[dict]]:
    coord_sys = meta_start.get("coord_sys", "UNKNOWN")
    duration_s = max(0.0, (t1_mono_ns - t0_mono_ns) / 1e9)

    # Resolve target line for 1D projection
    raw_line = line_override or meta_start.get("line")
    resolved_line = topo.resolve_line_id(raw_line)
    line_source = "explicit_override" if (line_override and resolved_line) else "meta_line"

    if resolved_line is None and loc_events:
        med_lat = statistics.median(float(x["lat"]) for x in loc_events)
        med_lon = statistics.median(float(x["lon"]) for x in loc_events)
        inferred = topo.infer_nearest_line(med_lat, med_lon)
        if inferred is not None:
            resolved_line = inferred.line_id
            line_source = f"auto_inferred_from_median_loc (nearest={inferred.nearest_station_name}, {inferred.nearest_station_dist_2d_m:.0f}m)"

    # Parse accuracySwitched timeline
    switches = [s for s in sys_events if s.get("event") == "accuracySwitched"]
    switches.sort(key=lambda s: int(s["monotonic_ns"]))
    switch_rel_times = [(int(s["monotonic_ns"]) - t0_mono_ns) / 1e9 for s in switches]

    # Compute active duration per accuracy tier (excluding transition_exclude_s after each switch)
    start_tier = str(meta_start.get("accuracyStartTier") or (loc_events[0].get("accuracyMode") if loc_events else "unknown"))
    tier_spans: List[Tuple[str, float, float, float]] = []  # (tier, start_s, end_s, effective_s)
    cur_tier = start_tier
    cur_start = 0.0
    for idx, sw in enumerate(switches):
        sw_t = switch_rel_times[idx]
        eff_start = cur_start if idx == 0 else min(sw_t, cur_start + transition_exclude_s)
        tier_spans.append((cur_tier, cur_start, sw_t, max(0.0, sw_t - eff_start)))
        cur_tier = str(sw.get("to", cur_tier))
        cur_start = sw_t
    eff_start_last = cur_start if not switches else min(duration_s, cur_start + transition_exclude_s)
    tier_spans.append((cur_tier, cur_start, duration_s, max(0.0, duration_s - eff_start_last)))

    tier_effective_dur: Dict[str, float] = defaultdict(float)
    tier_total_dur: Dict[str, float] = defaultdict(float)
    for tier, s0, s1, eff in tier_spans:
        tier_total_dur[tier] += max(0.0, s1 - s0)
        tier_effective_dur[tier] += eff

    # Enrich each loc fix with lag, transition flag, and 1D track projection
    enriched: List[dict] = []
    for loc in loc_events:
        rel_s = (int(loc["monotonic_ns"]) - t0_mono_ns) / 1e9
        lag_ms = float(int(loc["recvTs_ms"]) - int(loc["locTs_ms"]))
        hacc = float(loc["hAcc"])
        mode = str(loc.get("accuracyMode", "unknown"))

        in_transition = False
        for sw_t in switch_rel_times:
            if 0.0 <= (rel_s - sw_t) < transition_exclude_s:
                in_transition = True
                break

        proj: Optional[ProjectionResult] = None
        if resolved_line is not None:
            proj = topo.project_point(resolved_line, float(loc["lat"]), float(loc["lon"]))

        usable_anchor = (
            hacc <= 150.0
            and lag_ms <= 15000.0
            and (proj is None or proj.cross_track_m <= 150.0)
        )
        station_anchor_hit = (
            usable_anchor and proj is not None and proj.nearest_station_along_m < 150.0
        )

        enriched.append(
            {
                "rel_s": rel_s,
                "lat": float(loc["lat"]),
                "lon": float(loc["lon"]),
                "hAcc": hacc,
                "lag_ms": lag_ms,
                "accuracyMode": mode,
                "in_transition": in_transition,
                "chainage_m": proj.chainage_m if proj else None,
                "cross_track_m": proj.cross_track_m if proj else None,
                "nearest_station": proj.nearest_station_name if proj else None,
                "nearest_station_along_m": proj.nearest_station_along_m if proj else None,
                "nearest_station_2d_m": proj.nearest_station_dist_2d_m if proj else None,
                "segment_morphology": proj.segment_morphology if proj else None,
                "usable_anchor": usable_anchor,
                "station_anchor_hit": station_anchor_hit,
            }
        )

    eff_locs = [x for x in enriched if not x["in_transition"]]
    excluded_count = len(enriched) - len(eff_locs)

    def summarize_loc_subset(subset: List[dict], eff_dur_s: Optional[float] = None) -> Dict[str, Any]:
        n = len(subset)
        haccs = [x["hAcc"] for x in subset]
        lags = [x["lag_ms"] for x in subset]
        cross = [x["cross_track_m"] for x in subset if x["cross_track_m"] is not None]
        along = [x["nearest_station_along_m"] for x in subset if x["nearest_station_along_m"] is not None]
        d2d = [x["nearest_station_2d_m"] for x in subset if x["nearest_station_2d_m"] is not None]
        usable = sum(1 for x in subset if x["usable_anchor"])
        st_hit = sum(1 for x in subset if x["station_anchor_hit"])
        stale = sum(1 for x in subset if x["lag_ms"] > 15000.0)
        coarse = sum(1 for x in subset if x["hAcc"] > 150.0)
        off_track = sum(1 for x in subset if x["cross_track_m"] is not None and x["cross_track_m"] > 150.0)
        rate_per_min = (n / (eff_dur_s / 60.0)) if (eff_dur_s and eff_dur_s > 0) else None
        return {
            "count": n,
            "effective_duration_s": round(eff_dur_s, 1) if eff_dur_s is not None else None,
            "rate_per_min": round(rate_per_min, 2) if rate_per_min is not None else None,
            "hAcc_m": quantiles_summary(haccs),
            "lag_ms": quantiles_summary(lags),
            "cross_track_m": quantiles_summary(cross),
            "nearest_station_along_m": quantiles_summary(along),
            "nearest_station_2d_m": quantiles_summary(d2d),
            "usable_anchor_count": usable,
            "usable_anchor_rate": round(usable / n, 4) if n > 0 else None,
            "station_anchor_hit_count": st_hit,
            "station_anchor_hit_rate": round(st_hit / n, 4) if n > 0 else None,
            "stale_gt_15s_rate": round(stale / n, 4) if n > 0 else None,
            "coarse_hacc_gt_150m_rate": round(coarse / n, 4) if n > 0 else None,
            "off_track_gt_150m_rate": round(off_track / n, 4) if n > 0 else None,
        }

    # Group effective locs by accuracy tier
    by_tier: Dict[str, List[dict]] = defaultdict(list)
    for x in eff_locs:
        by_tier[x["accuracyMode"]].append(x)

    tier_order = ["best", "ten_m", "hundred_m"]
    all_tiers = [t for t in tier_order if t in by_tier or t in tier_total_dur] + [
        t for t in sorted(set(by_tier.keys()) | set(tier_total_dur.keys())) if t not in tier_order
    ]
    per_tier_stats = {
        t: summarize_loc_subset(by_tier.get(t, []), eff_dur_s=tier_effective_dur.get(t))
        for t in all_tiers
    }

    # Station-stop window anchor availability (per docs/02-tech-architecture.md §6.3)
    # Include both paired intermediate dwells and unclosed terminal station_stop windows.
    def active_tiers_in_window(w0: float, w1: float) -> List[str]:
        covered: List[str] = []
        for tier, s0, s1, _ in tier_spans:
            if s1 >= w0 and s0 <= w1 and tier not in covered:
                covered.append(tier)
        return covered or [start_tier]

    stop_specs: List[Tuple[str, str, float, float, Optional[float]]] = []
    for dwell in gt_intervals["station_dwells"]:
        stop_specs.append(
            ("dwell", dwell["station"], dwell["start_s"] - 5.0, dwell["end_s"] + 5.0, dwell["duration_s"])
        )
    for tstop in gt_intervals.get("terminal_stops", []):
        w0 = max(0.0, tstop["start_s"] - 5.0)
        w1 = min(duration_s, tstop["start_s"] + 30.0)
        stop_specs.append(("terminal_stop", tstop["station"], w0, w1, None))

    station_window_hits: List[dict] = []
    if resolved_line is not None and stop_specs:
        for wtype, st_name, w_start, w_end, dwell_dur in stop_specs:
            st_obj = topo.get_station(resolved_line, st_name)
            st_chainage = topo.get_station_chainage_m(resolved_line, st_name)
            in_win = [x for x in eff_locs if w_start <= x["rel_s"] <= w_end]
            fix_tiers = sorted(set(x["accuracyMode"] for x in in_win))
            active_tiers = active_tiers_in_window(w_start, w_end)
            if st_obj is not None and st_chainage is not None:
                valid_hits = []
                along_errs = []
                for x in in_win:
                    if x["chainage_m"] is None or x["cross_track_m"] is None:
                        continue
                    a_err = abs(x["chainage_m"] - st_chainage)
                    along_errs.append(a_err)
                    if x["hAcc"] <= 150.0 and x["lag_ms"] <= 15000.0 and a_err < 150.0 and x["cross_track_m"] <= 150.0:
                        valid_hits.append(x)
                station_window_hits.append(
                    {
                        "station": st_name,
                        "window_type": wtype,
                        "window_s": [round(w_start, 1), round(w_end, 1)],
                        "dwell_s": round(dwell_dur, 1) if dwell_dur is not None else None,
                        "fix_count": len(in_win),
                        "tiers": fix_tiers,
                        "active_tiers": active_tiers,
                        "hit": len(valid_hits) > 0,
                        "valid_hit_count": len(valid_hits),
                        "min_along_err_m": round(min(along_errs), 1) if along_errs else None,
                        "min_hAcc_m": round(min(x["hAcc"] for x in in_win), 1) if in_win else None,
                    }
                )
            else:
                station_window_hits.append(
                    {
                        "station": st_name,
                        "window_type": wtype,
                        "window_s": [round(w_start, 1), round(w_end, 1)],
                        "dwell_s": round(dwell_dur, 1) if dwell_dur is not None else None,
                        "fix_count": len(in_win),
                        "tiers": fix_tiers,
                        "active_tiers": active_tiers,
                        "hit": None,
                        "note": "station_not_in_topology",
                    }
                )

    evaluated_stops = [w for w in station_window_hits if w.get("hit") is not None]
    stop_hit_rate = (
        round(sum(1 for w in evaluated_stops if w["hit"]) / len(evaluated_stops), 4)
        if evaluated_stops
        else None
    )

    # Compute per-tier station-stop hit rate using true active_tiers (so 0-fix MISSes are attributed to their active tier)
    tier_stop_hits: Dict[str, Dict[str, Any]] = {}
    for w in evaluated_stops:
        tiers_for_stop = w.get("active_tiers") or w.get("tiers") or ["unknown"]
        for t in tiers_for_stop:
            entry = tier_stop_hits.setdefault(t, {"stops": 0, "hits": 0, "no_fix_stops": 0})
            entry["stops"] += 1
            if w["hit"]:
                entry["hits"] += 1
            if w["fix_count"] == 0:
                entry["no_fix_stops"] += 1
    for t, entry in tier_stop_hits.items():
        entry["hit_rate"] = round(entry["hits"] / entry["stops"], 4) if entry["stops"] > 0 else None

    loc_report = {
        "coord_sys": coord_sys,
        "coord_sys_valid": coord_sys == "WGS-84",
        "projection_line": resolved_line,
        "projection_line_source": line_source,
        "total_fixes": len(enriched),
        "accuracy_switches": [
            {
                "rel_s": round((int(s["monotonic_ns"]) - t0_mono_ns) / 1e9, 1),
                "from": s.get("from"),
                "to": s.get("to"),
                "reason": s.get("reason"),
            }
            for s in switches
        ],
        "transition_exclude_s": transition_exclude_s,
        "excluded_transition_fixes": excluded_count,
        "overall_effective": summarize_loc_subset(eff_locs, eff_dur_s=sum(tier_effective_dur.values())),
        "by_accuracy_tier": per_tier_stats,
        "station_stop_windows": {
            "evaluated_stops": len(evaluated_stops),
            "hit_stops": sum(1 for w in evaluated_stops if w["hit"]),
            "hit_rate": stop_hit_rate,
            "by_tier": tier_stop_hits,
            "per_stop": station_window_hits,
        },
    }
    return loc_report, enriched


# ---------------------------------------------------------------------------
# Pillar 3: 100 Hz IMU Physical Feature Diagnostics
# ---------------------------------------------------------------------------

def analyze_imu_features(
    imu_events: List[dict],
    motion_events: List[dict],
    gt_intervals: Dict[str, List[dict]],
    t0_mono_ns: int,
    target_hz: int,
) -> Tuple[Dict[str, Any], List[dict]]:
    """Compute 1-second aligned IMU physical features per 02-tech-architecture.md §3.2.

    Features per 1s frame:
      - horiz_env_lp: 3s moving-average horizontal projection magnitude (m/s^2)
      - horiz_band_01_08_rms: 0.1~0.8 Hz bandpassed horizontal projection RMS (m/s^2)
      - band_5_12_rms, band_12_18_rms, band_18_30_rms: rotation-invariant 3-axis wheel-rail RMS (m/s^2)
      - gyro_rms: 3-axis angular rate RMS (rad/s)
      - interference_high: bool (gyro_rms > 0.35 rad/s or walking step in window)
      - soft_imu_weight: continuous interference weight exp(-(gyro_rms / 0.50)^2)
    """
    if len(imu_events) < 32:
        return {"available": False, "reason": "insufficient_imu_samples"}, []

    # Estimate actual sample rate from monotonic_ns span
    t_first = (int(imu_events[0]["monotonic_ns"]) - t0_mono_ns) / 1e9
    t_last = (int(imu_events[-1]["monotonic_ns"]) - t0_mono_ns) / 1e9
    span_s = max(1e-6, t_last - t_first)
    fs = (len(imu_events) - 1) / span_s
    nyquist = fs * 0.5

    # Extract arrays & gravity-orthogonal horizontal projection
    n = len(imu_events)
    rel_t = [0.0] * n
    ax = [0.0] * n
    ay = [0.0] * n
    az = [0.0] * n
    hx_arr = [0.0] * n
    hy_arr = [0.0] * n
    hz_arr = [0.0] * n
    ah = [0.0] * n
    g_norm_sq = [0.0] * n  # gyro norm^2

    for i, rec in enumerate(imu_events):
        rel_t[i] = (int(rec["monotonic_ns"]) - t0_mono_ns) / 1e9
        x, y, z = float(rec["ax"]), float(rec["ay"]), float(rec["az"])
        gx, gy, gz = float(rec["gx"]), float(rec["gy"]), float(rec["gz"])
        rx, ry, rz = float(rec["rx"]), float(rec["ry"]), float(rec["rz"])
        ax[i], ay[i], az[i] = x, y, z
        gn = math.sqrt(gx * gx + gy * gy + gz * gz)
        if gn > 1e-3:
            ux, uy, uz = gx / gn, gy / gn, gz / gn
            av = x * ux + y * uy + z * uz
            hx, hy, hz = x - av * ux, y - av * uy, z - av * uz
            hx_arr[i], hy_arr[i], hz_arr[i] = hx, hy, hz
            ah[i] = math.sqrt(hx * hx + hy * hy + hz * hz)
        else:
            hx_arr[i], hy_arr[i], hz_arr[i] = x, y, z
            ah[i] = math.sqrt(x * x + y * y + z * z)
        g_norm_sq[i] = rx * rx + ry * ry + rz * rz

    # Decimate a_h to ~10 Hz for fast 0.1~0.8 Hz bandpass filtering
    decim = max(1, int(round(fs / 10.0)))
    fs_dec = fs / decim
    ah_dec: List[float] = []
    t_dec: List[float] = []
    for i in range(0, n, decim):
        end = min(n, i + decim)
        ah_dec.append(sum(ah[i:end]) / (end - i))
        t_dec.append(rel_t[(i + end - 1) // 2])

    ah_lp = _biquad_lowpass(ah_dec, fs_dec, 0.8)
    ah_bp = _biquad_highpass(ah_lp, fs_dec, 0.1)

    # 3-second moving average envelope of horizontal projection (architecture §3.2)
    win_3s = max(1, int(round(3.0 * fs_dec)))
    ah_env_3s: List[float] = [0.0] * len(ah_dec)
    running_sum = 0.0
    for i, v in enumerate(ah_dec):
        running_sum += v
        if i >= win_3s:
            running_sum -= ah_dec[i - win_3s]
            ah_env_3s[i] = running_sum / win_3s
        else:
            ah_env_3s[i] = running_sum / (i + 1)

    # Map walking step bursts by integer second
    step_seconds: set = set()
    for m in motion_events:
        if int(m.get("stepDelta", 0)) > 0:
            sec = int(math.floor((int(m["monotonic_ns"]) - t0_mono_ns) / 1e9))
            step_seconds.add(sec)

    # Power-of-2 FFT window for wheel-rail multi-band PSD (N=128 @ ~100Hz -> 1.28s, df~0.78Hz)
    fft_n = 128 if fs >= 60.0 else (64 if fs >= 30.0 else 32)
    step_samples = max(1, int(round(fs)))  # 1.0s hop
    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * k / (fft_n - 1))) for k in range(fft_n)]
    hann_power = sum(w * w for w in hann)
    df = fs / fft_n

    bands_def = [
        ("band_08_2_rms", 0.8, 2.0),
        ("band_2_5_rms", 2.0, 5.0),
        ("band_5_12_rms", 5.0, 12.0),
        ("band_12_18_rms", 12.0, 18.0),
        ("band_18_30_rms", 18.0, 30.0),
    ]
    band_bins: Dict[str, Optional[List[int]]] = {}
    for name, f_lo, f_hi in bands_def:
        if nyquist < f_hi * 0.95:
            band_bins[name] = None
        else:
            k_lo = max(1, int(math.ceil(f_lo / df)))
            k_hi = min(fft_n // 2, int(math.floor(f_hi / df)))
            band_bins[name] = list(range(k_lo, k_hi + 1)) if k_hi >= k_lo else None

    # Pre-index decimated stream by second for O(1) lookup
    dec_by_sec: Dict[int, List[int]] = defaultdict(list)
    for idx_d, td in enumerate(t_dec):
        dec_by_sec[int(math.floor(td))].append(idx_d)

    frames: List[dict] = []
    if HAS_NUMPY:
        ax_np = np.asarray(ax, dtype=np.float64)
        ay_np = np.asarray(ay, dtype=np.float64)
        az_np = np.asarray(az, dtype=np.float64)
        hann_np = np.asarray(hann, dtype=np.float64)

    for start in range(0, n - fft_n + 1, step_samples):
        end = start + fft_n
        t_center = 0.5 * (rel_t[start] + rel_t[end - 1])
        sec_key = int(math.floor(t_center))

        if HAS_NUMPY:
            wx = (ax_np[start:end] - ax_np[start:end].mean()) * hann_np
            wy = (ay_np[start:end] - ay_np[start:end].mean()) * hann_np
            wz = (az_np[start:end] - az_np[start:end].mean()) * hann_np
            fx = np.fft.rfft(wx)
            fy = np.fft.rfft(wy)
            fz = np.fft.rfft(wz)
            # Parseval two-sided->one-sided power per bin (m/s^2)^2
            scale = 2.0 / (fft_n * hann_power)
            psd = (np.abs(fx) ** 2 + np.abs(fy) ** 2 + np.abs(fz) ** 2) * scale
            band_vals: Dict[str, Optional[float]] = {}
            for bname, bins in band_bins.items():
                if bins is None:
                    band_vals[bname] = None
                else:
                    p_sum = float(psd[bins].sum())
                    band_vals[bname] = math.sqrt(max(0.0, p_sum))
        else:
            mx = sum(ax[start:end]) / fft_n
            my = sum(ay[start:end]) / fft_n
            mz = sum(az[start:end]) / fft_n
            cx = [complex((ax[start + k] - mx) * hann[k], 0.0) for k in range(fft_n)]
            cy = [complex((ay[start + k] - my) * hann[k], 0.0) for k in range(fft_n)]
            cz = [complex((az[start + k] - mz) * hann[k], 0.0) for k in range(fft_n)]
            _fft_radix2(cx)
            _fft_radix2(cy)
            _fft_radix2(cz)
            scale = 2.0 / (fft_n * hann_power)
            band_vals = {}
            for bname, bins in band_bins.items():
                if bins is None:
                    band_vals[bname] = None
                else:
                    p_sum = 0.0
                    for k in bins:
                        p_sum += (
                            (cx[k].real * cx[k].real + cx[k].imag * cx[k].imag)
                            + (cy[k].real * cy[k].real + cy[k].imag * cy[k].imag)
                            + (cz[k].real * cz[k].real + cz[k].imag * cz[k].imag)
                        ) * scale
                    band_vals[bname] = math.sqrt(max(0.0, p_sum))

        gyro_rms = math.sqrt(sum(g_norm_sq[start:end]) / fft_n)
        mhx = sum(hx_arr[start:end]) / fft_n
        mhy = sum(hy_arr[start:end]) / fft_n
        mhz = sum(hz_arr[start:end]) / fft_n
        horiz_vec_1s = math.sqrt(mhx * mhx + mhy * mhy + mhz * mhz)
        has_step = sec_key in step_seconds
        interf_high = (gyro_rms > 0.35) or has_step
        soft_weight = math.exp(-((gyro_rms / 0.50) ** 2)) * (0.25 if has_step else 1.0)

        d_idxs = dec_by_sec.get(sec_key) or dec_by_sec.get(sec_key - 1) or []
        if d_idxs:
            h_env = sum(ah_env_3s[j] for j in d_idxs) / len(d_idxs)
            h_bp_rms = math.sqrt(sum(ah_bp[j] * ah_bp[j] for j in d_idxs) / len(d_idxs))
        else:
            h_env = sum(ah[start:end]) / fft_n
            h_bp_rms = 0.0

        frames.append(
            {
                "t_s": round(t_center, 2),
                "horiz_env_lp": h_env,
                "horiz_vec_1s": horiz_vec_1s,
                "horiz_band_01_08_rms": h_bp_rms,
                "band_08_2_rms": band_vals["band_08_2_rms"],
                "band_2_5_rms": band_vals["band_2_5_rms"],
                "band_5_12_rms": band_vals["band_5_12_rms"],
                "band_12_18_rms": band_vals["band_12_18_rms"],
                "band_18_30_rms": band_vals["band_18_30_rms"],
                "gyro_rms": gyro_rms,
                "has_step": has_step,
                "interference_high": interf_high,
                "soft_imu_weight": soft_weight,
            }
        )

    def summarize_frames(subset: List[dict]) -> Dict[str, Any]:
        if not subset:
            return {"frame_count": 0}
        out: Dict[str, Any] = {
            "frame_count": len(subset),
            "horiz_env_lp_ms2": quantiles_summary([f["horiz_env_lp"] for f in subset]),
            "horiz_band_01_08_rms_ms2": quantiles_summary([f["horiz_band_01_08_rms"] for f in subset]),
            "gyro_rms_rads": quantiles_summary([f["gyro_rms"] for f in subset]),
            "high_interference_ratio": round(
                sum(1 for f in subset if f["interference_high"]) / len(subset), 4
            ),
            "mean_soft_imu_weight": round(
                sum(f["soft_imu_weight"] for f in subset) / len(subset), 4
            ),
        }
        for bname, _, _ in bands_def:
            vals = [f[bname] for f in subset if f[bname] is not None]
            out[bname] = quantiles_summary(vals) if vals else {"available": False, "reason": f"nyquist={nyquist:.1f}Hz"}
        return out

    # Align 1s IMU frames to GT intervals
    def in_any_interval(t_s: float, intervals: List[dict]) -> bool:
        return any(iv["start_s"] <= t_s <= iv["end_s"] for iv in intervals)

    dwell_frames = [f for f in frames if in_any_interval(f["t_s"], gt_intervals["station_dwells"])]
    tunnel_frames = [f for f in frames if in_any_interval(f["t_s"], gt_intervals["tunnel_stops"])]
    run_frames = [
        f
        for f in frames
        if in_any_interval(f["t_s"], gt_intervals["running_segments"])
        and not in_any_interval(f["t_s"], gt_intervals["tunnel_stops"])
    ]
    # Launch [t_depart, t_depart + 12s] & brake [t_stop - 12s, t_stop] windows
    launch_windows = [{"start_s": r["start_s"], "end_s": min(r["end_s"], r["start_s"] + 12.0)} for r in gt_intervals["running_segments"]]
    brake_windows = [{"start_s": max(r["start_s"], r["end_s"] - 12.0), "end_s": r["end_s"]} for r in gt_intervals["running_segments"]]
    launch_frames = [f for f in frames if in_any_interval(f["t_s"], launch_windows)]
    brake_frames = [f for f in frames if in_any_interval(f["t_s"], brake_windows)]

    by_gt_state = {
        "station_dwell": summarize_frames(dwell_frames),
        "running_segment": summarize_frames(run_frames),
        "tunnel_stop": summarize_frames(tunnel_frames),
        "launch_12s": summarize_frames(launch_frames),
        "brake_12s": summarize_frames(brake_frames),
    }

    # Separation ratio (running vs station_dwell) per band: both ALL frames and CLEAN (gyro<=0.25, no step, 3s boundary trim)
    def compute_sep(r_frames: List[dict], d_frames: List[dict]) -> Dict[str, Any]:
        sep: Dict[str, Any] = {}
        if not r_frames or not d_frames:
            return sep
        for bname, _, _ in bands_def:
            rv = [f[bname] for f in r_frames if f[bname] is not None]
            dv = [f[bname] for f in d_frames if f[bname] is not None]
            if rv and dv:
                r_med = percentile(rv, 50.0) or 0.0
                d_med = percentile(dv, 50.0) or 0.0
                if d_med > 1e-6:
                    ratio = r_med / d_med
                    sep[bname] = {
                        "running_p50": round(r_med, 4),
                        "dwell_p50": round(d_med, 4),
                        "ratio": round(ratio, 2),
                        "snr_db": round(20.0 * math.log10(max(ratio, 1e-6)), 1),
                    }
        return sep

    def in_trimmed_interval(t_s: float, intervals: List[dict], trim_s: float) -> bool:
        return any((iv["start_s"] + trim_s) <= t_s <= (iv["end_s"] - trim_s) for iv in intervals)

    clean_dwell_frames = [
        f
        for f in dwell_frames
        if in_trimmed_interval(f["t_s"], gt_intervals["station_dwells"], 3.0)
        and f["gyro_rms"] <= 0.25
        and not f["has_step"]
    ]
    clean_run_frames = [
        f
        for f in run_frames
        if in_trimmed_interval(f["t_s"], gt_intervals["running_segments"], 3.0)
        and f["gyro_rms"] <= 0.25
        and not f["has_step"]
    ]

    separation_ratios = compute_sep(run_frames, dwell_frames)
    separation_ratios_clean = compute_sep(clean_run_frames, clean_dwell_frames)

    imu_report = {
        "available": True,
        "estimated_fs_hz": round(fs, 2),
        "nyquist_hz": round(nyquist, 2),
        "fft_window_n": fft_n,
        "fft_df_hz": round(df, 3),
        "frame_count_1s": len(frames),
        "overall": summarize_frames(frames),
        "by_gt_state": by_gt_state,
        "running_vs_dwell_separation": separation_ratios,
        "running_vs_dwell_separation_clean": {
            "filter": "gyro_rms<=0.25 & no_step & 3s_boundary_trim",
            "clean_dwell_frames": len(clean_dwell_frames),
            "clean_run_frames": len(clean_run_frames),
            "bands": separation_ratios_clean,
        },
    }
    return imu_report, frames


# ---------------------------------------------------------------------------
# GT & Amap Baseline Comparison Summary
# ---------------------------------------------------------------------------

def summarize_gt_and_amap(
    gt_bundle: Dict[str, Any],
    gt_intervals: Dict[str, List[dict]],
    topo: MetroTopology,
    resolved_line: Optional[str],
    period: str,
) -> Dict[str, Any]:
    dwells_out: List[dict] = []
    for d in gt_intervals["station_dwells"]:
        entry = dict(d)
        entry["duration_s"] = round(d["duration_s"], 1)
        if resolved_line:
            st = topo.get_station(resolved_line, d["station"])
            if st:
                nom_key = "peak_nominal" if period == "peak" else "offpeak_nominal"
                entry["topo_nominal_s"] = st["dwell_s"][nom_key]
                entry["topo_max_s"] = st["dwell_s"]["max_s"]
                entry["over_max_cap"] = d["duration_s"] > st["dwell_s"]["max_s"]
        dwells_out.append(entry)

    runs_out: List[dict] = []
    for r in gt_intervals["running_segments"]:
        entry = dict(r)
        entry["duration_s"] = round(r["duration_s"], 1)
        if resolved_line:
            for seg in topo.lines[resolved_line]["segments"]:
                pair = {seg["from_station"], seg["to_station"]}
                if pair == {r["from_station"], r["to_station"]}:
                    nom_key = "peak_nominal" if period == "peak" else "offpeak_nominal"
                    entry["distance_m"] = seg["distance_m"]
                    entry["topo_nominal_s"] = seg["run_time_s"][nom_key]
                    entry["is_short_segment"] = seg["is_short_segment"]
                    entry["delta_vs_nominal_s"] = round(r["duration_s"] - seg["run_time_s"][nom_key], 1)
                    break
        runs_out.append(entry)

    # Match amap_alert to nearest upcoming station_stop & preceding station_depart
    stops = [e for e in gt_bundle["effective_gt"] if e.get("gtEvent") == "station_stop"]
    departs = [e for e in gt_bundle["effective_gt"] if e.get("gtEvent") == "station_depart"]
    amap_out: List[dict] = []
    for a in gt_bundle["amap_alerts"]:
        ta = a["_rel_s"]
        next_stops = [s for s in stops if s["_rel_s"] >= ta]
        prev_departs = [d for d in departs if d["_rel_s"] <= ta]
        next_stop = next_stops[0] if next_stops else None
        prev_dep = prev_departs[-1] if prev_departs else None
        amap_out.append(
            {
                "rel_s": round(ta, 1),
                "stationName": a.get("stationName"),
                "note": a.get("note", ""),
                "t_lead_to_next_stop_s": round(next_stop["_rel_s"] - ta, 1) if next_stop else None,
                "next_stop_station": next_stop.get("stationName") if next_stop else None,
                "delta_after_prev_depart_s": round(ta - prev_dep["_rel_s"], 1) if prev_dep else None,
            }
        )

    return {
        "raw_count": gt_bundle["raw_count"],
        "in_file_count": gt_bundle["in_file_count"],
        "external_count": gt_bundle["external_count"],
        "undo_count": gt_bundle["undo_count"],
        "undone_count": gt_bundle["undone_count"],
        "effective_state_events": len(gt_bundle["effective_gt"]),
        "amap_alert_count": len(gt_bundle["amap_alerts"]),
        "station_dwells": dwells_out,
        "running_segments": runs_out,
        "tunnel_stops": [
            {
                "near_station": x["near_station"],
                "start_s": round(x["start_s"], 1),
                "end_s": round(x["end_s"], 1),
                "duration_s": round(x["duration_s"], 1),
            }
            for x in gt_intervals["tunnel_stops"]
        ],
        "amap_alerts": amap_out,
    }


# ---------------------------------------------------------------------------
# Optional PNG Timeline Diagnostic Plot
# ---------------------------------------------------------------------------

def export_diagnostic_plot(
    plot_path: Path,
    meta_start: dict,
    imu_frames: List[dict],
    enriched_locs: List[dict],
    loc_report: Dict[str, Any],
    baro_events: List[dict],
    gt_bundle: Dict[str, Any],
    t0_mono_ns: int,
) -> bool:
    if not HAS_MATPLOTLIB:
        print(
            f"[Plot] matplotlib not installed in {sys.executable}; skipping PNG plot ({plot_path}). "
            "Core text/JSON diagnostics completed with zero dependencies."
        )
        return False

    fig, axes = plt.subplots(5, 1, figsize=(14, 13), sharex=True)
    title = (
        f"Trip Diagnostics: {meta_start.get('tripId', 'unknown')} | "
        f"line={meta_start.get('line')} posture={meta_start.get('posture')} "
        f"mode={meta_start.get('mode')}"
    )
    fig.suptitle(title, fontsize=12)

    # Panel 1: Wheel-rail multi-band RMS
    ax0 = axes[0]
    if imu_frames:
        ts = [f["t_s"] for f in imu_frames]
        for key, label, color in [
            ("band_5_12_rms", "5-12 Hz", "#1f77b4"),
            ("band_12_18_rms", "12-18 Hz", "#ff7f0e"),
            ("band_18_30_rms", "18-30 Hz", "#2ca02c"),
        ]:
            vals = [f[key] for f in imu_frames]
            if any(v is not None for v in vals):
                ax0.plot(ts, [v if v is not None else float("nan") for v in vals], label=label, color=color, linewidth=1.0)
    ax0.set_ylabel("Wheel-Rail RMS\n(m/s^2)")
    ax0.legend(loc="upper right", fontsize=8)
    ax0.grid(True, alpha=0.3)

    # Panel 2: Horizontal low-frequency envelope (0.1~0.8 Hz)
    ax1 = axes[1]
    if imu_frames:
        ts = [f["t_s"] for f in imu_frames]
        ax1.plot(ts, [f["horiz_env_lp"] for f in imu_frames], label="Horiz 3s LP Env", color="#9467bd", linewidth=1.1)
        ax1.plot(ts, [f["horiz_band_01_08_rms"] for f in imu_frames], label="Horiz 0.1-0.8Hz RMS", color="#8c564b", linewidth=0.9, alpha=0.8)
    ax1.set_ylabel("Horiz Envelope\n(m/s^2)")
    ax1.legend(loc="upper right", fontsize=8)
    ax1.grid(True, alpha=0.3)

    # Panel 3: Gyro RMS & Continuous Soft IMU Weight
    ax2 = axes[2]
    if imu_frames:
        ts = [f["t_s"] for f in imu_frames]
        ax2.plot(ts, [f["gyro_rms"] for f in imu_frames], label="Gyro RMS (rad/s)", color="#d62728", linewidth=1.0)
        ax2.axhline(0.35, color="#d62728", linestyle=":", linewidth=0.8, alpha=0.6)
        ax2_r = ax2.twinx()
        ax2_r.plot(ts, [f["soft_imu_weight"] for f in imu_frames], label="Soft Weight w_imu", color="#17becf", linewidth=0.9, alpha=0.75)
        ax2_r.set_ylim(-0.05, 1.1)
        ax2_r.set_ylabel("w_imu", color="#17becf")
    ax2.set_ylabel("Gyro RMS\n(rad/s)")
    ax2.legend(loc="upper left", fontsize=8)
    ax2.grid(True, alpha=0.3)

    # Panel 4: Location hAcc, Cross-Track & Nearest-Station 1D Error
    ax3 = axes[3]
    if enriched_locs:
        eff = [x for x in enriched_locs if not x["in_transition"]]
        ts_l = [x["rel_s"] for x in eff]
        ax3.scatter(ts_l, [x["hAcc"] for x in eff], s=12, label="hAcc (m)", color="#1f77b4", alpha=0.7)
        if any(x["cross_track_m"] is not None for x in eff):
            ax3.scatter(ts_l, [x["cross_track_m"] for x in eff], s=12, label="Cross-Track (m)", color="#ff7f0e", alpha=0.7)
            ax3.scatter(ts_l, [x["nearest_station_along_m"] for x in eff], s=12, label="1D Along-Station (m)", color="#2ca02c", alpha=0.7)
        ax3.axhline(150.0, color="gray", linestyle="--", linewidth=0.8)
    for sw in loc_report.get("accuracy_switches", []):
        ax3.axvline(sw["rel_s"], color="black", linestyle="-.", linewidth=0.9, alpha=0.6)
    ax3.set_ylabel("Location\n(m)")
    ax3.legend(loc="upper right", fontsize=8)
    ax3.grid(True, alpha=0.3)

    # Panel 5: Barometer relAlt_m
    ax4 = axes[4]
    if baro_events:
        bt = [(int(b["monotonic_ns"]) - t0_mono_ns) / 1e9 for b in baro_events]
        ba = [float(b.get("relAlt_m", 0.0)) for b in baro_events]
        ax4.plot(bt, ba, label="Baro relAlt (m)", color="#2b5c8f", linewidth=1.0)
    ax4.set_ylabel("Baro relAlt\n(m)")
    ax4.set_xlabel("Elapsed Time (s)")
    ax4.legend(loc="upper right", fontsize=8)
    ax4.grid(True, alpha=0.3)

    # Overlay GT vertical lines on all panels
    gt_styles = {
        "station_stop": ("#d62728", "--"),
        "station_depart": ("#2ca02c", "--"),
        "tunnel_stop_start": ("#ff7f0e", ":"),
        "tunnel_stop_end": ("#ff7f0e", "-."),
        "amap_alert": ("#9467bd", ":"),
    }
    for ev in gt_bundle["effective_gt"] + gt_bundle["amap_alerts"]:
        color, style = gt_styles.get(ev.get("gtEvent", ""), ("gray", ":"))
        for ax in axes:
            ax.axvline(ev["_rel_s"], color=color, linestyle=style, linewidth=0.9, alpha=0.75)

    plot_path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(rect=[0, 0, 1, 0.97])
    fig.savefig(plot_path, dpi=140)
    plt.close(fig)
    print(f"[Plot] Saved timeline diagnostic chart -> {plot_path}")
    return True


# ---------------------------------------------------------------------------
# Human-Readable Report Printer
# ---------------------------------------------------------------------------

def _fmt(val: Optional[float], unit: str = "", digits: int = 1) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{digits}f}{unit}"


def _pct(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    return f"{val * 100.0:.1f}%"


def print_report(report: Dict[str, Any]) -> None:
    meta = report["meta"]
    h = report["health"]
    loc = report["location"]
    imu = report["imu_features"]
    gt = report["ground_truth"]

    print("=" * 78)
    print(f"PHASE 0 TRIP DIAGNOSTIC REPORT :: {meta.get('tripId', 'unknown')}")
    print("=" * 78)
    print(
        f"  Line={meta.get('line')} ({meta.get('direction')}) | Mode={meta.get('mode')} | "
        f"Dataset={meta.get('dataset')} | Posture={meta.get('posture')} | Period={meta.get('period')} | Train={meta.get('trainType')}"
    )
    print(
        f"  Device={meta.get('deviceModel')} ({meta.get('osVersion')}) | CoordSys={meta.get('coord_sys')} | "
        f"AccPolicy={meta.get('accuracyPolicy')} (start={meta.get('accuracyStartTier')}) | Deadman={meta.get('deadmanMode')}"
    )
    if report["gt_external_file"]:
        print(f"  Merged External GT: {report['gt_external_file']}")

    # 1. Collection Health
    print("\n[1] 采集健康度 (Collection Health)")
    imu_h = h["imu"]
    hb_h = h["heartbeat"]
    dm_h = h["deadman"]
    bt_h = h["battery"]
    sys_h = h["system"]
    print(f"  总时长           : {h['duration_s']:.2f} s ({h['duration_s']/60.0:.2f} min) | 解析损坏行={h['bad_json_lines']}")
    print(f"  事件条数         : {h['event_counts']}")
    print(
        f"  IMU 实测帧率     : {imu_h['actual_hz']:.2f} Hz (目标 {imu_h['target_hz']} Hz, n={imu_h['sample_count']:,}) | "
        f"sensorDt p50/p95/max={_fmt(imu_h['sensor_dt_ms']['p50'])}/{_fmt(imu_h['sensor_dt_ms']['p95'])}/{_fmt(imu_h['sensor_dt_ms']['max'],'ms')} | "
        f"超阈掉帧(>{imu_h['drop_threshold_ms']}ms)={imu_h['drop_count']}"
    )
    print(
        f"  HB 心跳健康度    : n={hb_h['count']} | max_gap={_fmt(hb_h['max_gap_ms'],'ms')} (p95={_fmt(hb_h['p95_gap_ms'],'ms')}) | "
        f">2s={hb_h['gaps_over_2000ms']}, >30s={hb_h['gaps_over_30000ms']} | 锁屏占比={_pct(hb_h['screen_locked_ratio'])} | "
        f"P1保活={'PASS' if hb_h['p1_pass_max_gap_le_2000ms'] else 'WARN'}"
    )
    print(
        f"  AlarmKit/防杀续期: ok={dm_h['ok_count']} / fail={dm_h['fail_count']} | modes={dm_h['mode_counts']}"
        + (f" | failMsgs={dm_h['fail_messages']}" if dm_h["fail_messages"] else "")
    )
    print(
        f"  电量与系统状态   : {bt_h['start_pct']}% -> {bt_h['end_pct']}% (Δ={bt_h['delta_pct']}%, 折合={_fmt(bt_h['est_drain_pct_per_hr'],'%/h')}) | "
        f"thermal={sys_h['thermal_states']} | lowPower={sys_h['low_power_mode_seen']} | locErrors={sys_h['loc_error_count']} | watchdogGaps={len(sys_h['watchdog_gaps'])}"
    )
    if h["baro"]["count"] > 0:
        b = h["baro"]
        print(
            f"  气压计 & 计步    : baro n={b['count']} ({b.get('rate_hz')} Hz), "
            f"P=[{b.get('pressure_min_kPa')}, {b.get('pressure_max_kPa')}] kPa, "
            f"relAlt=[{b.get('relAlt_min_m')}, {b.get('relAlt_max_m')}] m | "
            f"motion steps={h['motion']['step_total']}, acts={h['motion']['activities']}"
        )

    # 2. Underground Location Diagnostics
    print("\n[2] 地下定位诊断 (WGS-84 1D Track Projection & Accuracy Tiers)")
    ov = loc["overall_effective"]
    print(
        f"  坐标系与投影线路 : coord_sys={loc['coord_sys']} ({'OK' if loc['coord_sys_valid'] else 'INVALID'}) | "
        f"line={loc['projection_line']} [{loc['projection_line_source']}]"
    )
    print(
        f"  定位总回调       : total={loc['total_fixes']} | 切档次数={len(loc['accuracy_switches'])} | "
        f"剔除切档后{loc['transition_exclude_s']:.0f}s过渡态={loc['excluded_transition_fixes']} | 有效={ov['count']}"
    )
    if ov["count"] > 0:
        print(
            f"  全局有效分布     : hAcc p50/p95={_fmt(ov['hAcc_m']['p50'])}/{_fmt(ov['hAcc_m']['p95'],'m')} | "
            f"滞后(recv-loc) p50/p90/p95/max={_fmt(ov['lag_ms']['p50'])}/{_fmt(ov['lag_ms']['p90'])}/{_fmt(ov['lag_ms']['p95'])}/{_fmt(ov['lag_ms']['max'],'ms')}"
        )
        print(
            f"  1D 轨道投影误差  : 垂直偏离(cross) p50/p95={_fmt(ov['cross_track_m']['p50'])}/{_fmt(ov['cross_track_m']['p95'],'m')} | "
            f"距最近站1D沿轨 p50/p95={_fmt(ov['nearest_station_along_m']['p50'])}/{_fmt(ov['nearest_station_along_m']['p95'],'m')} | "
            f"2D距站 p50={_fmt(ov['nearest_station_2d_m']['p50'],'m')}"
        )
        print(
            f"  门控与命中率     : 可用锚点(acc<=150m & lag<=15s & cross<=150m)={ov['usable_anchor_count']}/{ov['count']} ({_pct(ov['usable_anchor_rate'])}) | "
            f"站台<150m命中={ov['station_anchor_hit_count']}/{ov['count']} ({_pct(ov['station_anchor_hit_rate'])}) | "
            f"陈旧(>15s)={_pct(ov['stale_gt_15s_rate'])} | 粗精度(>150m)={_pct(ov['coarse_hacc_gt_150m_rate'])}"
        )

    if loc["by_accuracy_tier"]:
        print("  三档精度拆分 (已剔除每次 accuracySwitched 后前 10s 过渡态):")
        print("    tier       | eff_s | fixes | /min | hAcc p50/p95 | lag p50/p95(ms) | cross p50 | usable | st<150m")
        for tier, st in loc["by_accuracy_tier"].items():
            print(
                f"    {tier:10s} | {_fmt(st['effective_duration_s'],'',1):>5s} | {st['count']:5d} | "
                f"{_fmt(st['rate_per_min'],'',1):>4s} | "
                f"{_fmt(st['hAcc_m']['p50'],'',1):>5s}/{_fmt(st['hAcc_m']['p95'],'',1):<6s} | "
                f"{_fmt(st['lag_ms']['p50'],'',0):>6s}/{_fmt(st['lag_ms']['p95'],'',0):<8s} | "
                f"{_fmt(st['cross_track_m']['p50'],'',1):>9s} | "
                f"{_pct(st['usable_anchor_rate']):>6s} | {_pct(st['station_anchor_hit_rate']):>7s}"
            )

    sw_info = loc["station_stop_windows"]
    if sw_info["per_stop"]:
        print(
            f"  GT 停站窗口锚点  : 命中 {sw_info['hit_stops']}/{sw_info['evaluated_stops']} "
            f"({_pct(sw_info['hit_rate'])}) | 分档={sw_info['by_tier']}"
        )
        for item in sw_info["per_stop"]:
            flag = "HIT" if item.get("hit") is True else ("MISS" if item.get("hit") is False else "N/A")
            dwell_label = f"dwell={item['dwell_s']:4.1f}s" if item.get("dwell_s") is not None else "terminal"
            print(
                f"    - {item['station']:8s} [{item['window_s'][0]:6.1f}s..{item['window_s'][1]:6.1f}s, {dwell_label:>11s}] "
                f"fixes={item['fix_count']:2d} active={item.get('active_tiers', [])} minAlong={_fmt(item.get('min_along_err_m'),'m')} "
                f"minHAcc={_fmt(item.get('min_hAcc_m'),'m')} -> [{flag}]"
            )

    # 3. 100 Hz IMU Physical Feature Diagnostics
    print("\n[3] 100 Hz IMU 物理特征诊断 (Horiz 0.1-0.8Hz / Wheel-Rail Multi-Band / Gyro Gate)")
    if not imu.get("available"):
        print(f"  IMU 特征不可用: {imu.get('reason')}")
    else:
        ov_i = imu["overall"]
        print(
            f"  采样与窗长       : fs={imu['estimated_fs_hz']} Hz (Nyquist={imu['nyquist_hz']} Hz) | "
            f"FFT N={imu['fft_window_n']} (df={imu['fft_df_hz']} Hz) | 1s 特征帧={imu['frame_count_1s']}"
        )
        print(
            f"  水平面低频包络   : 3s-LP p50/p95/max={_fmt(ov_i['horiz_env_lp_ms2']['p50'],'',3)}/{_fmt(ov_i['horiz_env_lp_ms2']['p95'],'',3)}/{_fmt(ov_i['horiz_env_lp_ms2']['max'],' m/s²',3)} | "
            f"0.1~0.8Hz RMS p50/p95={_fmt(ov_i['horiz_band_01_08_rms_ms2']['p50'],'',3)}/{_fmt(ov_i['horiz_band_01_08_rms_ms2']['p95'],' m/s²',3)}"
        )
        b5 = ov_i["band_5_12_rms"]
        b12 = ov_i["band_12_18_rms"]
        b18 = ov_i["band_18_30_rms"]
        print(
            f"  轮轨高频多频带   : 5~12Hz p50/p95={_fmt(b5.get('p50'),'',4)}/{_fmt(b5.get('p95'),'',4)} | "
            f"12~18Hz p50/p95={_fmt(b12.get('p50'),'',4)}/{_fmt(b12.get('p95'),'',4)} | "
            f"18~30Hz p50/p95={_fmt(b18.get('p50'),'',4)}/{_fmt(b18.get('p95'),'',4)} (m/s²)"
        )
        print(
            f"  陀螺仪干扰门控   : gyro_rms p50/p95/max={_fmt(ov_i['gyro_rms_rads']['p50'],'',3)}/{_fmt(ov_i['gyro_rms_rads']['p95'],'',3)}/{_fmt(ov_i['gyro_rms_rads']['max'],' rad/s',3)} | "
            f"高干扰(>0.35rad/s或计步)占比={_pct(ov_i['high_interference_ratio'])} | 平均软权重 w_imu={ov_i['mean_soft_imu_weight']:.3f}"
        )

        # GT-aligned IMU table
        gt_states = imu["by_gt_state"]
        non_empty_states = [(k, v) for k, v in gt_states.items() if v.get("frame_count", 0) > 0]
        if non_empty_states:
            print("  按 GT 真值状态对齐统计 (中位数 p50):")
            print("    state           | frames | horiz3s | 0.1-0.8 |  5-12Hz | 12-18Hz | 18-30Hz | gyroRMS | highIntf")
            for sname, sv in non_empty_states:
                print(
                    f"    {sname:15s} | {sv['frame_count']:6d} | "
                    f"{_fmt(sv['horiz_env_lp_ms2']['p50'],'',3):>7s} | "
                    f"{_fmt(sv['horiz_band_01_08_rms_ms2']['p50'],'',3):>7s} | "
                    f"{_fmt(sv['band_5_12_rms'].get('p50'),'',4):>7s} | "
                    f"{_fmt(sv['band_12_18_rms'].get('p50'),'',4):>7s} | "
                    f"{_fmt(sv['band_18_30_rms'].get('p50'),'',4):>7s} | "
                    f"{_fmt(sv['gyro_rms_rads']['p50'],'',3):>7s} | "
                    f"{_pct(sv['high_interference_ratio']):>8s}"
                )
        if imu["running_vs_dwell_separation"]:
            sep_str = " | ".join(
                f"{k.replace('band_', '').replace('_rms', 'Hz').replace('08_2', '0.8-2').replace('_', '-')}: {v['ratio']}x ({v['snr_db']:+.1f} dB)"
                for k, v in imu["running_vs_dwell_separation"].items()
            )
            print(f"  动静频带分离度(全): {sep_str}")
        sep_cln = imu.get("running_vs_dwell_separation_clean", {})
        if sep_cln.get("bands"):
            sep_c_str = " | ".join(
                f"{k.replace('band_', '').replace('_rms', 'Hz').replace('08_2', '0.8-2').replace('_', '-')}: {v['ratio']}x ({v['snr_db']:+.1f} dB)"
                for k, v in sep_cln["bands"].items()
            )
            print(
                f"  动静频带分离度(净): {sep_c_str} "
                f"[dw={sep_cln['clean_dwell_frames']}, rn={sep_cln['clean_run_frames']}]"
            )

    # 4. GT & Amap Timeline Summary
    print("\n[4] 真值打标与高德对照摘要 (GT & Amap Baseline)")
    print(
        f"  GT 事件统计      : raw={gt['raw_count']} (同文件={gt['in_file_count']}, 独立副机={gt['external_count']}) | "
        f"undo={gt['undo_count']} (撤销={gt['undone_count']}) | 有效状态GT={gt['effective_state_events']} | amap_alert={gt['amap_alert_count']}"
    )
    if gt["station_dwells"]:
        print("  停站耗时明细:")
        for d in gt["station_dwells"]:
            extra = (
                f" (标称 {d['topo_nominal_s']}s / 上限 {d['topo_max_s']}s{' [超上限!]' if d.get('over_max_cap') else ''})"
                if "topo_nominal_s" in d
                else ""
            )
            print(
                f"    - {d['station']:8s}: t={d['start_s']:6.1f}s..{d['end_s']:6.1f}s | dwell={d['duration_s']:5.1f}s [{d.get('source','')}]"
                + extra
            )
    if gt["running_segments"]:
        print("  区间行车耗时明细:")
        for r in gt["running_segments"]:
            extra = (
                f" (标称 {r['topo_nominal_s']}s, Δ={r['delta_vs_nominal_s']:+.1f}s, {r['distance_m']}m"
                f"{' [极短<100s]' if r.get('is_short_segment') else ''})"
                if "topo_nominal_s" in r
                else ""
            )
            print(
                f"    - {r['from_station']} -> {r['to_station']}: "
                f"t={r['start_s']:6.1f}s..{r['end_s']:6.1f}s | run={r['duration_s']:5.1f}s"
                + extra
            )
    if gt["tunnel_stops"]:
        print("  隧道临停明细:")
        for ts in gt["tunnel_stops"]:
            print(f"    - 临近 {ts['near_station']}: t={ts['start_s']:6.1f}s..{ts['end_s']:6.1f}s | dur={ts['duration_s']:5.1f}s")
    if gt["amap_alerts"]:
        print("  高德地图对照提醒 (amap_alert):")
        for a in gt["amap_alerts"]:
            print(
                f"    - t={a['rel_s']:6.1f}s ({a.get('stationName')}) | "
                f"距下站停稳 T_lead={_fmt(a['t_lead_to_next_stop_s'],'s')} ({a['next_stop_station']}) | "
                f"距前站发车={_fmt(a['delta_after_prev_depart_s'],'s')} | {a['note']}"
            )
    print("=" * 78)


# ---------------------------------------------------------------------------
# Main CLI Entry Point
# ---------------------------------------------------------------------------

def inspect_trip(
    log_path: Path,
    gt_path: Optional[Path] = None,
    topology_path: Optional[Path] = None,
    line_override: Optional[str] = None,
    transition_exclude_s: float = 10.0,
    plot_path: Optional[Path] = None,
    json_out: Optional[Path] = None,
) -> Dict[str, Any]:
    if not log_path.exists():
        raise FileNotFoundError(f"Trip log not found: {log_path}")

    topo = MetroTopology.load(topology_path)
    by_type, bad_lines = parse_jsonl_events(log_path)

    metas = by_type.get("meta", [])
    meta_start = next((m for m in metas if m.get("phase") == "start"), metas[0] if metas else {})
    meta_end = next((m for m in reversed(metas) if m.get("phase") == "end"), None)

    # Determine monotonic & epoch origin
    all_mono: List[int] = []
    for recs in by_type.values():
        if recs:
            all_mono.append(int(recs[0]["monotonic_ns"]))
            all_mono.append(int(recs[-1]["monotonic_ns"]))
    if not all_mono:
        raise ValueError(f"Empty or unreadable JSONL log: {log_path}")

    t0_mono_ns = int(meta_start["monotonic_ns"]) if "monotonic_ns" in meta_start else min(all_mono)
    t1_mono_ns = int(meta_end["monotonic_ns"]) if (meta_end and "monotonic_ns" in meta_end) else max(all_mono)
    t0_epoch_ms = int(meta_start["epoch_ms"]) if "epoch_ms" in meta_start else 0

    # External GT file discovery / loading
    resolved_gt_path = gt_path if gt_path is not None else discover_external_gt_path(log_path)
    ext_gt_events: List[dict] = []
    if resolved_gt_path is not None and resolved_gt_path.exists():
        ext_by_type, _ = parse_jsonl_events(resolved_gt_path)
        ext_gt_events = ext_by_type.get("gt", [])

    gt_bundle = resolve_gt_stream(by_type.get("gt", []), ext_gt_events, t0_mono_ns, t0_epoch_ms)
    gt_intervals = extract_gt_intervals(gt_bundle["effective_gt"])

    health = analyze_health(by_type, meta_start, meta_end, t0_mono_ns, t1_mono_ns, bad_lines)
    loc_report, enriched_locs = analyze_location(
        by_type.get("loc", []),
        by_type.get("sys", []),
        gt_intervals,
        topo,
        meta_start,
        t0_mono_ns,
        t1_mono_ns,
        line_override=line_override,
        transition_exclude_s=transition_exclude_s,
    )
    imu_report, imu_frames = analyze_imu_features(
        by_type.get("imu", []),
        by_type.get("motion", []),
        gt_intervals,
        t0_mono_ns,
        target_hz=int(meta_start.get("imuTargetHz") or 100),
    )
    gt_summary = summarize_gt_and_amap(
        gt_bundle,
        gt_intervals,
        topo,
        loc_report["projection_line"],
        period=str(meta_start.get("period", "peak")),
    )

    report = {
        "schema_version": "1.0",
        "log_file": str(log_path),
        "gt_external_file": str(resolved_gt_path) if (resolved_gt_path and resolved_gt_path.exists()) else None,
        "meta": meta_start,
        "health": health,
        "location": loc_report,
        "imu_features": imu_report,
        "ground_truth": gt_summary,
    }

    print_report(report)

    if plot_path is not None:
        export_diagnostic_plot(
            plot_path,
            meta_start,
            imu_frames,
            enriched_locs,
            loc_report,
            by_type.get("baro", []),
            gt_bundle,
            t0_mono_ns,
        )

    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        with open(json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"[JSON] Saved structured report -> {json_out}")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect a Phase 0 Shanghai Metro JSONL trip log (Schema v1.0)."
    )
    parser.add_argument("log", type=Path, help="Path to main trip .jsonl file")
    parser.add_argument("--gt", type=Path, default=None, help="Optional standalone *_gt.jsonl file (auto-discovered if omitted)")
    parser.add_argument(
        "--topology",
        type=Path,
        default=Path(__file__).resolve().parent / "topology_shanghai_poc.json",
        help="Path to WGS-84 topology JSON",
    )
    parser.add_argument("--line", type=str, default=None, help="Override line ID for 1D track projection (e.g. L1, L34, L8)")
    parser.add_argument(
        "--transition-exclude-s",
        type=float,
        default=10.0,
        help="Seconds to exclude after each accuracySwitched event (default: 10.0)",
    )
    parser.add_argument("--plot", type=Path, default=None, help="Optional output PNG path for timeline diagnostic plot (requires matplotlib)")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional output JSON path for structured diagnostic report")
    args = parser.parse_args()

    inspect_trip(
        log_path=args.log,
        gt_path=args.gt,
        topology_path=args.topology,
        line_override=args.line,
        transition_exclude_s=args.transition_exclude_s,
        plot_path=args.plot,
        json_out=args.json_out,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
