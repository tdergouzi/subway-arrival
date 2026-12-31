#!/usr/bin/env python3
"""T4.3-B Batch Evaluator, 100/50/25 Hz Downsampling Ablation & Tunnel-Stop Stress Suite.

Zero third-party dependencies (pure Python 3.9+).

Features:
  1. Manifest-driven trip management (trips_manifest.json): excludes preflight/transfer,
     applies effective posture overrides, supports dev / holdout split filtering.
  2. Target-station sweep: evaluates every valid downstream target station (k >= 2)
     across 1D HSMM (Fusion), 1D HSMM (Pure IMU Blind), and Pure Timetable Baseline.
  3. Offline 100 / 50 / 25 Hz anti-aliased IMU downsampling ablation broken down by
     overall / pocket / hand posture on all Phase 0 §6.3 KPIs.
  4. Deterministic 90s underground zero-anchor tunnel-stop + 0%/50%/80%/100% user-shake
     regression stress test (validates tunnel-stop strong false-alarm rate & self-healing).

Usage:
  python3 poc/offline-eval/eval_suite.py
  python3 poc/offline-eval/eval_suite.py --split dev --rates 100,50,25 --run-stress --md-out poc/offline-eval/out/t43_eval_report.md
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from geo_topology import DirectedRoute, MetroTopology
from hsmm_engine import (
    HSMMParams,
    IMUFeatureFrame,
    PreprocessedLocationFix,
    TargetTriggerResult,
    extract_imu_feature_stream,
    preprocess_location_stream,
    run_hsmm_replay,
    run_timetable_baseline,
)
from inspect_trip import (
    discover_external_gt_path,
    parse_jsonl_events,
    percentile,
    resolve_gt_stream,
)


# ---------------------------------------------------------------------------
# Trip Loading & GT Alignment
# ---------------------------------------------------------------------------

class LoadedTrip:
    def __init__(
        self,
        spec: Dict[str, Any],
        log_path: Path,
        topo: MetroTopology,
    ) -> None:
        self.spec = spec
        self.trip_id: str = spec["trip_id"]
        self.log_path = log_path
        self.line_id: str = topo.resolve_line_id(spec["line"]) or spec["line"]
        self.period: str = spec.get("period", "peak")
        self.posture: str = spec.get("effective_posture", spec.get("meta_posture", "unknown"))
        self.train_type: str = spec.get("train_type", "unknown")
        self.split: str = spec.get("split", "dev")

        by_type, bad_lines = parse_jsonl_events(log_path)
        self.bad_lines = bad_lines
        metas = by_type.get("meta", [])
        self.meta_start = next((m for m in metas if m.get("phase") == "start"), metas[0] if metas else {})
        self.t0_mono_ns = int(self.meta_start["monotonic_ns"])
        self.t0_epoch_ms = int(self.meta_start.get("epoch_ms", 0))

        ext_gt_path = discover_external_gt_path(log_path)
        ext_gt = []
        if ext_gt_path and ext_gt_path.exists():
            ext_by_type, _ = parse_jsonl_events(ext_gt_path)
            ext_gt = ext_by_type.get("gt", [])

        gt_bundle = resolve_gt_stream(by_type.get("gt", []), ext_gt, self.t0_mono_ns, self.t0_epoch_ms)
        self.effective_gt: List[dict] = gt_bundle["effective_gt"]

        # Map stationName -> {"stop": t_s, "depart": t_s}
        self.gt_by_station: Dict[str, Dict[str, float]] = {}
        for ev in self.effective_gt:
            st_name = ev.get("stationName")
            kind = ev.get("gtEvent")
            if not st_name:
                continue
            entry = self.gt_by_station.setdefault(st_name, {})
            if kind == "station_stop" and "stop" not in entry:
                entry["stop"] = float(ev["_rel_s"])
            elif kind == "station_depart" and "depart" not in entry:
                entry["depart"] = float(ev["_rel_s"])

        self.route: DirectedRoute = topo.build_directed_route(
            self.line_id, spec["start_station"], spec["end_station"]
        )
        start_name = self.route.stations[0]["name"]
        if start_name not in self.gt_by_station or "depart" not in self.gt_by_station[start_name]:
            raise ValueError(f"Trip {self.trip_id}: missing station_depart GT for start station {start_name}")
        self.start_depart_s: float = self.gt_by_station[start_name]["depart"]

        # Valid downstream targets: k >= 2 where GT has prev depart and target stop
        self.target_indices: List[int] = []
        for k in range(2, len(self.route.stations)):
            prev_name = self.route.stations[k - 1]["name"]
            tgt_name = self.route.stations[k]["name"]
            if "depart" in self.gt_by_station.get(prev_name, {}) and "stop" in self.gt_by_station.get(tgt_name, {}):
                self.target_indices.append(k)

        self.imu_events = by_type.get("imu", [])
        self.motion_events = by_type.get("motion", [])
        self.loc_events = by_type.get("loc", [])
        self.sys_events = by_type.get("sys", [])

        # Cache per-rate IMU frames & preprocessed locations
        self._imu_cache: Dict[int, List[IMUFeatureFrame]] = {}
        self._loc_cache: Optional[Tuple[List[PreprocessedLocationFix], Dict[str, int]]] = None

    def get_imu_frames(self, params: HSMMParams, rate_hz: int) -> List[IMUFeatureFrame]:
        if rate_hz not in self._imu_cache:
            self._imu_cache[rate_hz] = extract_imu_feature_stream(
                self.imu_events, self.motion_events, self.t0_mono_ns, params, downsample_hz=rate_hz
            )
        return self._imu_cache[rate_hz]

    def get_loc_fixes(self, topo: MetroTopology, params: HSMMParams) -> Tuple[List[PreprocessedLocationFix], Dict[str, int]]:
        if self._loc_cache is None:
            self._loc_cache = preprocess_location_stream(
                self.loc_events, self.sys_events, topo, self.route, self.t0_mono_ns, params
            )
        return self._loc_cache


# ---------------------------------------------------------------------------
# KPI Aggregation (§6.3 Scorecard Metrics)
# ---------------------------------------------------------------------------

def aggregate_kpis(
    rows: List[Tuple[str, str, TargetTriggerResult]],
    high_interf_ratios: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """Aggregate Phase 0 §6.3 KPIs over a set of (trip_id, posture, TargetTriggerResult)."""
    n = len(rows)
    if n == 0:
        return {"n_targets": 0}

    missed = sum(1 for _, _, r in rows if r.missed)
    node_b_hits = sum(1 for _, _, r in rows if r.node_b_hit)
    t_lead_pass = sum(1 for _, _, r in rows if r.t_lead_pass)
    escalated = sum(1 for _, _, r in rows if r.escalated_from_light)
    light_used = sum(1 for _, _, r in rows if r.light_trigger_s is not None)
    early_2stop = sum(1 for _, _, r in rows if r.early_2stop_light)

    delays = [r.node_b_delay_s for _, _, r in rows if r.node_b_delay_s is not None]
    abs_delays = [abs(d) for d in delays]
    t_leads = [r.t_lead_s for _, _, r in rows if r.t_lead_s is not None]

    reg_rows = [r for _, _, r in rows if not r.is_short_segment]
    short_rows = [r for _, _, r in rows if r.is_short_segment]
    reg_pass = sum(1 for r in reg_rows if r.t_lead_pass)
    short_pass = sum(1 for r in short_rows if r.t_lead_pass)

    return {
        "n_targets": n,
        "miss_count": missed,
        "miss_rate": round(missed / n, 4),
        "node_b_hit_count": node_b_hits,
        "node_b_hit_rate": round(node_b_hits / n, 4),
        "delay_p50_s": round(percentile(delays, 50.0) or 0.0, 1) if delays else None,
        "delay_p95_s": round(percentile(delays, 95.0) or 0.0, 1) if delays else None,
        "abs_delay_p50_s": round(percentile(abs_delays, 50.0) or 0.0, 1) if abs_delays else None,
        "abs_delay_p95_s": round(percentile(abs_delays, 95.0) or 0.0, 1) if abs_delays else None,
        "t_lead_pass_count": t_lead_pass,
        "t_lead_pass_rate": round(t_lead_pass / n, 4),
        "t_lead_reg_pass": f"{reg_pass}/{len(reg_rows)}",
        "t_lead_short_pass": f"{short_pass}/{len(short_rows)}",
        "t_lead_min_s": round(min(t_leads), 1) if t_leads else None,
        "t_lead_p50_s": round(percentile(t_leads, 50.0) or 0.0, 1) if t_leads else None,
        "light_triggered_count": light_used,
        "escalated_count": escalated,
        "escalated_rate": round(escalated / n, 4),
        "early_2stop_light_count": early_2stop,
        "early_2stop_light_rate": round(early_2stop / n, 4),
        "mean_high_interf_ratio": (
            round(sum(high_interf_ratios) / len(high_interf_ratios), 4) if high_interf_ratios else None
        ),
    }


# ---------------------------------------------------------------------------
# 90s Underground Zero-Anchor Tunnel-Stop + Shake Stress Test
# ---------------------------------------------------------------------------

def _build_synthetic_tunnel_stop_scenario(
    trip: LoadedTrip,
    topo: MetroTopology,
    params: HSMMParams,
    rate_hz: int,
    inject_seg_idx: int,
    stop_duration_s: float,
    shake_ratio: float,
) -> Tuple[List[IMUFeatureFrame], List[PreprocessedLocationFix], Dict[str, Dict[str, float]], float, float]:
    """Deterministically splice a 90s zero-anchor tunnel stop with real quiet/shake frames from the same trip.

    All timestamps (IMU, locs, GT) after injection point t_inj are shifted forward by +stop_duration_s.
    During [t_inj, t_inj + stop_duration_s]:
      - Zero location fixes (pure underground blind tunnel).
      - Leading 5s braking deceleration ramp (real quiet/decel profile) followed by stop frames:
        (1 - shake_ratio) fraction genuine stationary quiet frames + shake_ratio fraction real high-gyro shake frames.
      - Deterministic alternating pattern so shake_ratio=0.50 yields intermittent shaking, 0.80 heavy shaking, 1.00 continuous shaking.
    """
    orig_frames = trip.get_imu_frames(params, rate_hz)
    orig_locs, _ = trip.get_loc_fixes(topo, params)

    from_st = trip.route.stations[inject_seg_idx]["name"]
    to_st = trip.route.stations[inject_seg_idx + 1]["name"]
    t_seg_start = trip.gt_by_station[from_st]["depart"]
    t_seg_end = trip.gt_by_station[to_st]["stop"]
    # Inject at ~60% into the underground segment (classic approaching-station queue stop!)
    t_inj = t_seg_start + 0.60 * (t_seg_end - t_seg_start)

    # Harvest real quiet dwell frames & real high-gyro shake frames from the same trip
    quiet_pool = [
        f
        for f in orig_frames
        if f.gyro_rms <= 0.12 and f.band_low_rms <= 0.085 and f.horiz_vec_1s <= 0.06 and not f.has_step
    ]
    shake_pool = [
        f
        for f in orig_frames
        if f.gyro_rms >= 0.55 and f.band_low_rms >= 0.25
    ]
    if not quiet_pool:
        quiet_pool = sorted(orig_frames, key=lambda x: x.band_low_rms + x.horiz_vec_1s)[:20]
    if not shake_pool:
        shake_pool = sorted(orig_frames, key=lambda x: -(x.gyro_rms + x.band_low_rms))[:20]

    n_stop = int(round(stop_duration_s))
    before = [f for f in orig_frames if f.t_s < t_inj]
    after = [f for f in orig_frames if f.t_s >= t_inj]
    base_t = before[-1].t_s if before else t_inj

    # Build spliced stop frames using deterministic Bresenham-style accumulator for exact shake_ratio
    spliced: List[IMUFeatureFrame] = []
    acc = 0.0
    q_idx = 0
    s_idx = 0
    quiet_streak = 0

    for sec in range(1, n_stop + 1):
        t_cur = base_t + float(sec)
        # First 3s: realistic braking impulse before coming to full standstill
        if sec <= 3:
            src = quiet_pool[q_idx % len(quiet_pool)]
            q_idx += 1
            fr = copy.copy(src)
            fr.t_s = t_cur
            fr.horiz_vec_1s = 0.45 if sec <= 2 else 0.20
            fr.recent_brake_hvec = 0.45
            fr.quiet_streak_s = 0
            spliced.append(fr)
            continue

        acc += shake_ratio
        use_shake = False
        if acc >= 1.0 - 1e-9:
            use_shake = True
            acc -= 1.0

        if use_shake:
            src = shake_pool[s_idx % len(shake_pool)]
            s_idx += 1
            quiet_streak = max(0, quiet_streak - 1)
        else:
            src = quiet_pool[q_idx % len(quiet_pool)]
            q_idx += 1
            quiet_streak += 1

        fr = copy.copy(src)
        fr.t_s = t_cur
        # Preserve causal braking memory for first 18s after braking
        fr.recent_brake_hvec = 0.45 if sec <= 20 else 0.0
        fr.quiet_streak_s = quiet_streak
        spliced.append(fr)

    shifted_after: List[IMUFeatureFrame] = []
    for f in after:
        fc = copy.copy(f)
        fc.t_s = f.t_s + stop_duration_s
        shifted_after.append(fc)

    new_frames = before + spliced + shifted_after

    # Shift location fixes after t_inj (zero fixes during the 90s tunnel stop)
    new_locs: List[PreprocessedLocationFix] = []
    for loc in orig_locs:
        lc = copy.copy(loc)
        if lc.t_s >= t_inj:
            lc.t_s += stop_duration_s
        new_locs.append(lc)

    # Shift GT events after t_inj
    new_gt: Dict[str, Dict[str, float]] = {}
    for st_name, evs in trip.gt_by_station.items():
        new_gt[st_name] = {
            k: (v + stop_duration_s if v >= t_inj else v) for k, v in evs.items()
        }

    return new_frames, new_locs, new_gt, t_inj, t_inj + stop_duration_s


def run_stress_suite(
    trips_by_id: Dict[str, LoadedTrip],
    topo: MetroTopology,
    params: HSMMParams,
    rate_hz: int = 100,
    stop_duration_s: float = 90.0,
) -> List[Dict[str, Any]]:
    """Run deterministic 90s underground tunnel-stop + 0%/50%/80%/100% shake stress tests.

    Tested on:
      - 0908_L1 (pocket, underground zero-anchor seg: 上海马戏城 -> 延长路; checks downstream stop 1 中山北路 & stop 2 上海火车站)
      - 1836_L8 (hand, pure underground seg: 西藏北路 -> 中兴路; checks downstream stop 1 曲阜路 & stop 2 人民广场)
    """
    scenarios = [
        ("0908_L1", 2, [4, 5]),  # seg 2 = 上海马戏城->延长路; targets: 4=中山北路 (stop 1 after delay), 5=上海火车站 (stop 2 self-heal)
        ("1836_L8", 1, [3, 4]),  # seg 1 = 西藏北路->中兴路; targets: 3=曲阜路 (stop 1 after delay), 4=人民广场 (stop 2 self-heal)
    ]
    shake_levels = [0.0, 0.50, 0.80, 1.00]
    out_reports: List[Dict[str, Any]] = []

    for tid, seg_idx, target_idxs in scenarios:
        trip = trips_by_id.get(tid)
        if trip is None:
            continue
        seg = trip.route.segments[seg_idx]
        s_from = seg["from_station"]
        s_to = seg["to_station"]

        # Timetable baseline on shifted GT (same for all shake ratios)
        _, _, shifted_gt, t_stop_start, t_stop_end = _build_synthetic_tunnel_stop_scenario(
            trip, topo, params, rate_hz, seg_idx, stop_duration_s, 0.0
        )
        tt_res = run_timetable_baseline(
            trip.route, trip.period, trip.start_depart_s, shifted_gt, target_indices=target_idxs
        )
        rows_out = [
            {
                "mode": "纯时刻表基线",
                "shake_pct": None,
                "results": [asdict(r) for r in tt_res],
                "tunnel_stop_strong_false_alarm": any(
                    r.strong_trigger_s is not None and r.strong_trigger_s <= t_stop_end
                    for r in tt_res
                ),
            }
        ]

        for sh in shake_levels:
            frames, locs, gt_s, ts0, ts1 = _build_synthetic_tunnel_stop_scenario(
                trip, topo, params, rate_hz, seg_idx, stop_duration_s, sh
            )
            res, _ = run_hsmm_replay(
                route=trip.route,
                period=trip.period,
                imu_frames=frames,
                loc_fixes=locs,
                start_depart_s=trip.start_depart_s,
                gt_events_by_station=gt_s,
                params=params,
                use_location=True,
                target_indices=target_idxs,
            )
            # Check whether any downstream target falsely triggered a STRONG alert while still stopped in tunnel
            # (before the train even reached s_to and departed it!)
            false_alarm_in_stop = any(
                r.strong_trigger_s is not None and r.strong_trigger_s <= ts1
                for r in res
            )
            rows_out.append(
                {
                    "mode": f"1D HSMM ({int(sh * 100)}% 晃动)",
                    "shake_pct": int(sh * 100),
                    "results": [asdict(r) for r in res],
                    "tunnel_stop_strong_false_alarm": false_alarm_in_stop,
                }
            )

        out_reports.append(
            {
                "trip_id": tid,
                "posture": trip.posture,
                "inject_segment": f"{s_from} → {s_to}",
                "stop_duration_s": stop_duration_s,
                "stop_window_s": [round(t_stop_start, 1), round(t_stop_end, 1)],
                "target_stations": [trip.route.stations[k]["name"] for k in target_idxs],
                "rows": rows_out,
            }
        )

    return out_reports


# ---------------------------------------------------------------------------
# Markdown Formatting & Main CLI
# ---------------------------------------------------------------------------

def _fmt_signed(v: Optional[float], unit: str = "s") -> str:
    if v is None:
        return "N/A"
    return f"{v:+.1f}{unit}"


def _fmt_num(v: Optional[float], unit: str = "s") -> str:
    if v is None:
        return "N/A"
    return f"{v:.1f}{unit}"


def _fmt_pct(v: Optional[float]) -> str:
    if v is None:
        return "N/A"
    return f"{v * 100.0:.1f}%"


def render_markdown_report(summary: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("# T4.3 正式 1D HSMM 离线评估与 `100/50/25 Hz` 消融成绩单")
    lines.append("")
    lines.append(f"- **参数配置**：`{summary['params_status']}`（`{summary['params_source']}`）")
    lines.append(
        f"- **评测范围**：`split={summary['split']}`，纳入 **{len(summary['included_trips'])} 趟正式行车**（共 **{summary['total_targets']} 个下游目标站**），排除 `{summary['excluded_trips']}`"
    )
    lines.append("")

    # Section 1: 100 / 50 / 25 Hz Downsampling Ablation by Posture & Train Type
    lines.append("## 1. `100 / 50 / 25 Hz` 分姿态与分车型降采样消融 + 基线总览")
    lines.append("")
    lines.append(
        "| 引擎 / 采样率 | 分组维度 | 目标站数 | 漏报率（仅强提醒） | 节点 B `[-5,+15s]` 命中 | 延迟 P50 / P95 | `T_lead` 达标率（常规≥60 / 极短≥45） | 最小 `T_lead` | 仅轻提醒升级占比 | 提前≥2站轻提醒泛滥 |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")

    for entry in summary["ablation_table"]:
        k = entry["kpi"]
        group_tag = entry.get("group", entry.get("posture", "overall"))
        lines.append(
            f"| {entry['label']} | `{group_tag}` | {k['n_targets']} | "
            f"**{_fmt_pct(k['miss_rate'])}** ({k['miss_count']}/{k['n_targets']}) | "
            f"{_fmt_pct(k['node_b_hit_rate'])} ({k['node_b_hit_count']}/{k['n_targets']}) | "
            f"{_fmt_signed(k['delay_p50_s'])} / {_fmt_signed(k['delay_p95_s'])} | "
            f"**{_fmt_pct(k['t_lead_pass_rate'])}** (常 {k['t_lead_reg_pass']} / 短 {k['t_lead_short_pass']}) | "
            f"{_fmt_num(k['t_lead_min_s'])} | "
            f"{_fmt_pct(k['escalated_rate'])} ({k['escalated_count']}/{k['n_targets']}) | "
            f"{_fmt_pct(k['early_2stop_light_rate'])} ({k['early_2stop_light_count']}/{k['n_targets']}) |"
        )
    lines.append("")

    # Section 2: Per-Target-Station Detail (Primary Rate Fusion vs Pure IMU vs Timetable)
    primary_rate = summary["rates"][0] if summary.get("rates") else 50
    lines.append(f"## 2. 逐目标站明细对比（`{primary_rate} Hz`：纯时刻表 vs 1D HSMM 融合 vs 纯 IMU 盲跑）")
    lines.append("")
    lines.append(
        "| 行程（姿态 / 车型） | 目标站 | 区间类型 | 纯时刻表 Δ / `T_lead` | 1D HSMM 融合 Δ / `T_lead`（模式） | 1D HSMM 纯 IMU Δ / `T_lead` | 节点 B / `T_lead` |"
    )
    lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: |")

    for row in summary["per_target_100hz"]:
        seg_tag = "极短<100s" if row["is_short_segment"] else "常规"
        tt_str = f"{_fmt_signed(row['timetable']['node_b_delay_s'])} / {_fmt_num(row['timetable']['t_lead_s'])}"
        fu = row["hsmm_fusion"]
        im = row["hsmm_imu_only"]
        mode_short = {
            "strong_direct": "直触",
            "strong_after_light": "轻→强",
            "escalated_from_light": "超时升强",
            "missed": "漏报",
        }.get(fu["trigger_mode"], fu["trigger_mode"])
        fu_str = f"**{_fmt_signed(fu['node_b_delay_s'])}** / {_fmt_num(fu['t_lead_s'])} ({mode_short})"
        im_str = f"{_fmt_signed(im['node_b_delay_s'])} / {_fmt_num(im['t_lead_s'])}"
        verdict = f"{'✅' if fu['node_b_hit'] else '⚠️'} / {'✅' if fu['t_lead_pass'] else '❌'}"
        ttype = row.get("train_type", "?")
        lines.append(
            f"| `{row['trip_id']}` (`{row['posture']}/{ttype}`) | {row['target_station']} | {seg_tag} | "
            f"{tt_str} | {fu_str} | {im_str} | {verdict} |"
        )
    lines.append("")

    # Section 3: Location Gating, Anti-Backpull & Adaptive Idle-Floor Audit
    lines.append(f"## 3. 定位门控、防倒拉与在线自适应底噪审计（`{primary_rate} Hz` 融合运行统计）")
    lines.append("")
    lines.append("| 行程（车型） | 原始定位 | 切档剔除 | 陈旧>15s | 粗精度 | 偏轨 | 去重 | 入模 | 实际融合 | 防倒拉 | 高干扰帧 | 怠速样本 | `eff_low/high_mid` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    for d in summary["trip_diagnostics_100hz"]:
        ls = d["loc_preprocess"]
        hd = d["hsmm_diag"]
        ad = hd.get("adaptive_idle", {})
        ad_str = (
            f"{ad.get('eff_low_move_mid_ms2', 0):.3f}/{ad.get('eff_high_move_mid_ms2', 0):.3f}"
            if ad
            else "N/A"
        )
        obs_cnt = ad.get("calm_obs_low", 0) if ad else 0
        ttype = d.get("train_type", "?")
        lines.append(
            f"| `{d['trip_id']}` (`{ttype}`) | {ls['total']} | {ls['dropped_transition']} | {ls['dropped_stale']} | "
            f"{ls['dropped_coarse']} | {ls['dropped_cross_track']} | {ls['dropped_dedup']} | "
            f"{ls['accepted']} | {hd['loc_updates_applied']} | **{hd['loc_backpulls_blocked']}** | "
            f"{_fmt_pct(hd['high_interference_ratio'])} | {obs_cnt} | `{ad_str}` |"
        )
    lines.append("")

    # Section 4: 90s Tunnel Stop + Shake Stress Tests
    if summary.get("stress_tests"):
        lines.append("## 4. `90s` 地下零锚点隧道临停 + `0%/50%/80%/100%` 用户晃动压力测试")
        lines.append("")
        for sc in summary["stress_tests"]:
            t1, t2 = sc["target_stations"][0], sc["target_stations"][1]
            lines.append(
                f"### 场景：`{sc['trip_id']}`（`{sc['posture']}`），在 `{sc['inject_segment']}` 注入 `{sc['stop_duration_s']:.0f}s` 零锚点临停"
            )
            lines.append("")
            lines.append(
                f"| 方案 / 晃动强度 | 下游第 1 站「{t1}」Δ / `T_lead`（模式） | 下游第 2 站「{t2}」Δ / `T_lead`（自愈） | 临停期内强误报 |"
            )
            lines.append("| :--- | :---: | :---: | :---: |")
            for row in sc["rows"]:
                r1, r2 = row["results"][0], row["results"][1]
                fa = "❌ 是" if row["tunnel_stop_strong_false_alarm"] else "✅ 否"
                s1 = f"{_fmt_signed(r1['node_b_delay_s'])} / {_fmt_num(r1['t_lead_s'])} ({r1['trigger_mode']})"
                s2 = f"{_fmt_signed(r2['node_b_delay_s'])} / {_fmt_num(r2['t_lead_s'])} ({r2['trigger_mode']})"
                lines.append(f"| {row['mode']} | {s1} | {s2} | {fa} |")
            lines.append("")

    return "\n".join(lines)


def run_evaluation_suite(
    manifest_path: Path,
    topology_path: Path,
    params: HSMMParams,
    params_source: str,
    split_filter: str = "dev",
    rates: Sequence[int] = (100, 50, 25),
    run_stress: bool = True,
) -> Dict[str, Any]:
    topo = MetroTopology.load(topology_path)
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    raw_dir = (manifest_path.parent / manifest.get("raw_dir", "../data/raw")).resolve()
    included_trips: List[LoadedTrip] = []
    excluded_ids: List[str] = []

    for spec in manifest.get("trips", []):
        if not spec.get("include", False):
            excluded_ids.append(f"{spec['trip_id']} ({spec.get('role', 'excluded')})")
            continue
        if split_filter != "all" and spec.get("split") != split_filter:
            excluded_ids.append(f"{spec['trip_id']} (split={spec.get('split')})")
            continue
        log_path = raw_dir / spec["file"]
        included_trips.append(LoadedTrip(spec=spec, log_path=log_path, topo=topo))

    # 1) Pure Timetable Baseline
    tt_rows_all: List[Tuple[str, str, TargetTriggerResult]] = []
    tt_by_trip: Dict[str, Dict[int, TargetTriggerResult]] = {}
    for trip in included_trips:
        res_tt = run_timetable_baseline(
            trip.route, trip.period, trip.start_depart_s, trip.gt_by_station, trip.target_indices
        )
        tt_by_trip[trip.trip_id] = {r.target_idx: r for r in res_tt}
        for r in res_tt:
            tt_rows_all.append((trip.trip_id, trip.posture, r))

    # 2) Run HSMM across all sampling rates (Fusion + Pure IMU Blind at primary rate)
    ablation_table: List[Dict[str, Any]] = []
    per_target_100hz: List[Dict[str, Any]] = []
    trip_diagnostics_100hz: List[Dict[str, Any]] = []

    # Add Pure Timetable Baseline rows (overall / posture / train_type)
    trip_train_type = {t.trip_id: t.train_type for t in included_trips}
    postures_present = sorted(set(t.posture for t in included_trips))
    train_types_present = [tt for tt in ("new", "old") if any(t.train_type == tt for t in included_trips)]

    def emit_group_rows(
        label: str,
        rows_list: List[Tuple[str, str, TargetTriggerResult]],
        interf_map: Optional[Dict[str, List[float]]] = None,
    ) -> None:
        ablation_table.append(
            {
                "label": label,
                "posture": "overall",
                "group": "overall",
                "kpi": aggregate_kpis(rows_list, interf_map.get("overall") if interf_map else None),
            }
        )
        for p_group in postures_present:
            sub = [x for x in rows_list if x[1] == p_group]
            ablation_table.append(
                {
                    "label": label,
                    "posture": p_group,
                    "group": f"posture:{p_group}",
                    "kpi": aggregate_kpis(sub, interf_map.get(f"posture:{p_group}") if interf_map else None),
                }
            )
        for tt in train_types_present:
            sub = [x for x in rows_list if trip_train_type.get(x[0]) == tt]
            ablation_table.append(
                {
                    "label": label,
                    "posture": f"train:{tt}",
                    "group": f"train:{tt}",
                    "kpi": aggregate_kpis(sub, interf_map.get(f"train:{tt}") if interf_map else None),
                }
            )

    emit_group_rows("纯时刻表基线", tt_rows_all)

    for rate in rates:
        fusion_rows: List[Tuple[str, str, TargetTriggerResult]] = []
        imu_rows: List[Tuple[str, str, TargetTriggerResult]] = []
        interf_by_group: Dict[str, List[float]] = defaultdict(list)

        for trip in included_trips:
            frames = trip.get_imu_frames(params, rate)
            locs, loc_stats = trip.get_loc_fixes(topo, params)

            res_fu, diag_fu = run_hsmm_replay(
                trip.route,
                trip.period,
                frames,
                locs,
                trip.start_depart_s,
                trip.gt_by_station,
                params,
                use_location=True,
                target_indices=trip.target_indices,
            )
            res_im, _ = run_hsmm_replay(
                trip.route,
                trip.period,
                frames,
                locs,
                trip.start_depart_s,
                trip.gt_by_station,
                params,
                use_location=False,
                target_indices=trip.target_indices,
            )

            interf_by_group["overall"].append(diag_fu["high_interference_ratio"])
            interf_by_group[f"posture:{trip.posture}"].append(diag_fu["high_interference_ratio"])
            interf_by_group[f"train:{trip.train_type}"].append(diag_fu["high_interference_ratio"])

            for r in res_fu:
                fusion_rows.append((trip.trip_id, trip.posture, r))
            for r in res_im:
                imu_rows.append((trip.trip_id, trip.posture, r))

            if rate == rates[0]:
                trip_diagnostics_100hz.append(
                    {
                        "trip_id": trip.trip_id,
                        "posture": trip.posture,
                        "train_type": trip.train_type,
                        "loc_preprocess": loc_stats,
                        "hsmm_diag": diag_fu,
                    }
                )
                im_map = {r.target_idx: r for r in res_im}
                for rf in res_fu:
                    per_target_100hz.append(
                        {
                            "trip_id": trip.trip_id,
                            "posture": trip.posture,
                            "train_type": trip.train_type,
                            "target_station": rf.target_station,
                            "is_short_segment": rf.is_short_segment,
                            "timetable": asdict(tt_by_trip[trip.trip_id][rf.target_idx]),
                            "hsmm_fusion": asdict(rf),
                            "hsmm_imu_only": asdict(im_map[rf.target_idx]),
                        }
                    )

        emit_group_rows(f"1D HSMM 融合 ({rate} Hz)", fusion_rows, interf_by_group)
        if rate == rates[0]:
            emit_group_rows(f"1D HSMM 纯IMU盲跑 ({rate} Hz)", imu_rows, interf_by_group)

    # 3) 90s Underground Tunnel-Stop + Shake Regression Stress Tests
    stress_reports: List[Dict[str, Any]] = []
    if run_stress:
        trips_by_id = {t.trip_id: t for t in included_trips}
        stress_reports = run_stress_suite(trips_by_id, topo, params, rate_hz=rates[0], stop_duration_s=90.0)

    return {
        "params_status": params.status,
        "params_source": params_source,
        "split": split_filter,
        "rates": list(rates),
        "included_trips": [t.trip_id for t in included_trips],
        "excluded_trips": excluded_ids,
        "total_targets": len(tt_rows_all),
        "ablation_table": ablation_table,
        "per_target_100hz": per_target_100hz,
        "trip_diagnostics_100hz": trip_diagnostics_100hz,
        "stress_tests": stress_reports,
    }


def main() -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="T4.3 Batch Evaluator, 100/50/25 Hz Ablation & Stress Suite.")
    parser.add_argument("--manifest", type=Path, default=here / "trips_manifest.json")
    parser.add_argument("--topology", type=Path, default=here / "topology_shanghai_poc.json")
    parser.add_argument("--params", type=Path, default=None, help="Optional calibrated_params.json path")
    parser.add_argument("--save-default-params", type=Path, default=None, help="Export default HSMMParams JSON")
    parser.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    parser.add_argument("--rates", default="100,50,25", help="Comma-separated IMU sample rates (Hz)")
    parser.add_argument("--no-stress", action="store_true", help="Skip 90s tunnel-stop stress tests")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional structured JSON output path")
    parser.add_argument("--md-out", type=Path, default=None, help="Optional Markdown report output path")
    args = parser.parse_args()

    if args.params is not None and args.params.exists():
        params = HSMMParams.load_json(args.params)
        params_source = str(args.params.name)
    else:
        params = HSMMParams()
        params_source = "built-in default HSMMParams"

    if args.save_default_params is not None:
        params.save_json(args.save_default_params)
        print(f"[Saved] HSMMParams -> {args.save_default_params}")

    rates = [int(x.strip()) for x in args.rates.split(",") if x.strip()]
    summary = run_evaluation_suite(
        manifest_path=args.manifest,
        topology_path=args.topology,
        params=params,
        params_source=params_source,
        split_filter=args.split,
        rates=rates,
        run_stress=not args.no_stress,
    )

    md = render_markdown_report(summary)
    print(md)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"\n[Saved] JSON summary -> {args.json_out}")

    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.md_out, "w", encoding="utf-8") as f:
            f.write(md + "\n")
        print(f"[Saved] Markdown report -> {args.md_out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
