#!/usr/bin/env python3
"""M4-A Strict 8-Fold Leave-One-Trip-Out Cross-Validation (LOTO-CV) & Pareto Calibrator.

Zero third-party dependencies (pure Python 3.9+).

Responsibilities:
  1. Strictly separates each held-out trip T_i from the 7 training trips T_{-i} (8-fold LOTO-CV)
     over a minimal, physically grounded hyperparameter grid:
       - adaptive idle-floor multipliers (adaptive_low_move_mult, adaptive_high_move_mult)
       - strong alert threshold (strong_threshold)
       - tail-risk light alert threshold & sustain duration (light_threshold, light_sustain_s)
  2. Selects per-fold optimal config strictly on the 7 training trips subject to Phase 0 §6.3
     hard safety gates (0% miss, 100% T_lead pass, <=5% early >=2-stop light flood, P95 <=20s),
     then evaluates strictly out-of-fold (OOF) on held-out trip T_i.
  3. Reports full Pareto frontier trade-offs, fold selection stability, and OOF metrics across
     100 / 50 / 25 Hz sampling rates.
  4. Optionally freezes consensus parameters to calibrated_params.json (--freeze-out) and
     exports a lightweight deterministic golden regression snapshot (--golden-out) for Phase 1
     Swift 1:1 numerical verification.

Usage:
  python3 poc/offline-eval/calibrate_loto.py --rates 50,100,25 --json-out poc/offline-eval/out/m4a_loto_summary.json
  python3 poc/offline-eval/calibrate_loto.py --rates 50,100,25 --freeze-out poc/offline-eval/calibrated_params.json --golden-out poc/offline-eval/out/golden_regression_m4a.json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from eval_suite import LoadedTrip, aggregate_kpis
from geo_topology import MetroTopology
from hsmm_engine import (
    AlertTriggerTracker,
    HSMMParams,
    OnlineHSMMFilter,
    TargetTriggerResult,
    TriggerConfig,
    build_target_metrics,
    run_hsmm_replay,
)


# ---------------------------------------------------------------------------
# Minimal Physically-Grounded Search Space (anti-overfitting on 8 trips)
# ---------------------------------------------------------------------------

ADAPTIVE_MULT_GRID: List[Tuple[float, float]] = [
    (1.25, 1.30),
    (1.35, 1.40),
    (1.45, 1.50),
]

STRONG_THR_GRID: List[float] = [0.72, 0.75, 0.78, 0.80, 0.85]
LIGHT_THR_GRID: List[float] = [0.25, 0.30, 0.35, 0.40]
LIGHT_SUSTAIN_GRID: List[int] = [6, 8, 10, 12]

ConfigKey = Tuple[float, float, float, float, int]  # (low_mult, high_mult, strong_thr, light_thr, light_sustain)


def _apply_config(base: HSMMParams, cfg: ConfigKey) -> HSMMParams:
    p = HSMMParams.from_dict(base.to_dict())
    low_m, high_m, st, lt, ls = cfg
    p.imu.adaptive_idle_enabled = True
    p.imu.adaptive_bw_norm_enabled = True
    p.imu.adaptive_low_move_mult = low_m
    p.imu.adaptive_high_move_mult = high_m
    p.trigger.strong_threshold = st
    p.trigger.light_threshold = lt
    p.trigger.light_sustain_s = ls
    return p


def _record_trip_trajectories(
    trips: List[LoadedTrip],
    topo: MetroTopology,
    base_params: HSMMParams,
    rate_hz: int,
    adaptive_grid: Sequence[Tuple[float, float]],
) -> Dict[Tuple[float, float], Dict[str, List[Tuple[float, Dict[int, Tuple[float, float]]]]]]:
    """Run OnlineHSMMFilter once per (adaptive_mult, trip) and cache (t_s, {k: (p_node_b, tail_risk)})."""
    cache: Dict[Tuple[float, float], Dict[str, List[Tuple[float, Dict[int, Tuple[float, float]]]]]] = {}
    for low_m, high_m in adaptive_grid:
        p = HSMMParams.from_dict(base_params.to_dict())
        p.imu.adaptive_idle_enabled = True
        p.imu.adaptive_bw_norm_enabled = True
        p.imu.adaptive_low_move_mult = low_m
        p.imu.adaptive_high_move_mult = high_m

        by_trip: Dict[str, List[Tuple[float, Dict[int, Tuple[float, float]]]]] = {}
        for trip in trips:
            frames = trip.get_imu_frames(p, rate_hz)
            locs, _ = trip.get_loc_fixes(topo, p)
            filt = OnlineHSMMFilter(route=trip.route, period=trip.period, params=p, use_location=True)
            filt.initialize_at_departure(0)

            active = [f for f in frames if f.t_s >= trip.start_depart_s]
            li = 0
            while li < len(locs) and locs[li].t_s < trip.start_depart_s:
                li += 1
            dt = p.grid.dt_s
            seq: List[Tuple[float, Dict[int, Tuple[float, float]]]] = []
            for frame in active:
                matched = None
                while li < len(locs) and locs[li].t_s <= frame.t_s:
                    c = locs[li]
                    li += 1
                    if frame.t_s - c.t_s <= dt * 1.5:
                        if matched is None or c.effective_sigma_m < matched.effective_sigma_m:
                            matched = c
                filt.step(frame, loc_fix=matched)
                probs = {k: filt.target_probabilities(k) for k in trip.target_indices}
                seq.append((frame.t_s, probs))
            by_trip[trip.trip_id] = seq
        cache[(low_m, high_m)] = by_trip
    return cache


def _eval_trip_with_trigger(
    trip: LoadedTrip,
    traj: List[Tuple[float, Dict[int, Tuple[float, float]]]],
    tcfg: TriggerConfig,
) -> List[Tuple[str, str, TargetTriggerResult]]:
    trks = {k: AlertTriggerTracker(k, tcfg) for k in trip.target_indices}
    for t_s, probs in traj:
        for k, trk in trks.items():
            pb, tail = probs[k]
            trk.update(t_s, pb, tail)
    out: List[Tuple[str, str, TargetTriggerResult]] = []
    for k in trip.target_indices:
        trk = trks[k]
        res = build_target_metrics(
            route=trip.route,
            target_idx=k,
            gt_events_by_station=trip.gt_by_station,
            light_s=trk.light_trigger_s,
            strong_s=trk.strong_trigger_s,
            escalated=trk.escalated_from_light,
            trigger_mode=trk.trigger_mode,
        )
        out.append((trip.trip_id, trip.posture, res))
    return out


def _score_config(kpi: Dict[str, Any], cfg: ConfigKey) -> Tuple[int, float, float, float, float, float]:
    """Lexicographic Pareto objective strictly enforcing Phase 0 §6.3 hard safety gates.

    Hard feasibility (all 4 must hold for tier=1):
      1) miss_count == 0 (0% miss rate)
      2) t_lead_pass_rate == 1.0 (100% T_lead pass)
      3) early_2stop_light_rate <= 0.05 (<=5% early >=2-stop light flood)
      4) delay_p95_s <= 20.0 (Node B delay P95 <= 20s)

    Among feasible configs, maximize:
      - node_b_hit_rate (primary)
      - -escalated_rate (prefer confirmed strong triggers over timeout escalations)
      - -abs_delay_p50_s (tighter median absolute precision)
      - -delay_p95_s (larger P95 safety margin)
      - gentle regularization toward central physical prior (1.35/1.40, st=0.75, lt=0.30, ls=10)
    """
    p95 = kpi["delay_p95_s"] if kpi["delay_p95_s"] is not None else 999.0
    abs_p50 = kpi["abs_delay_p50_s"] if kpi["abs_delay_p50_s"] is not None else 999.0
    feasible = (
        kpi["miss_count"] == 0
        and kpi["t_lead_pass_rate"] >= 1.0 - 1e-9
        and kpi["early_2stop_light_rate"] <= 0.05 + 1e-9
        and p95 <= 20.0 + 1e-9
    )
    low_m, high_m, st, lt, ls = cfg
    prior_reg = -(
        abs(low_m - 1.35) * 1.0
        + abs(high_m - 1.40) * 1.0
        + abs(st - 0.75) * 2.0
        + abs(lt - 0.30) * 1.0
        + abs(ls - 10) * 0.02
    )
    if feasible:
        return (
            1,
            round(kpi["node_b_hit_rate"], 6),
            -round(kpi["escalated_rate"], 6),
            -round(abs_p50, 3),
            -round(p95, 3),
            round(prior_reg, 4),
        )
    # Fallback tier=0 (should rarely be needed): minimize violations first
    penalty = (
        -100.0 * kpi["miss_rate"]
        - 50.0 * (1.0 - kpi["t_lead_pass_rate"])
        - 20.0 * max(0.0, kpi["early_2stop_light_rate"] - 0.05)
        - 1.0 * max(0.0, p95 - 20.0)
    )
    return (0, round(penalty, 4), round(kpi["node_b_hit_rate"], 6), -round(abs_p50, 3), -round(p95, 3), round(prior_reg, 4))


def _cfg_dict(cfg: ConfigKey) -> Dict[str, Any]:
    return {
        "adaptive_low_move_mult": cfg[0],
        "adaptive_high_move_mult": cfg[1],
        "strong_threshold": cfg[2],
        "light_threshold": cfg[3],
        "light_sustain_s": cfg[4],
    }


def run_loto_for_rate(
    trips: List[LoadedTrip],
    topo: MetroTopology,
    base_params: HSMMParams,
    rate_hz: int,
) -> Dict[str, Any]:
    """Run strict 8-fold LOTO-CV and full Pareto scan at one IMU sampling rate."""
    trajs = _record_trip_trajectories(trips, topo, base_params, rate_hz, ADAPTIVE_MULT_GRID)

    # Precompute per-trip results for every config in the grid (strictly independent per trip!)
    all_configs: List[ConfigKey] = []
    for low_m, high_m in ADAPTIVE_MULT_GRID:
        for st in STRONG_THR_GRID:
            for lt in LIGHT_THR_GRID:
                if lt >= st:
                    continue
                for ls in LIGHT_SUSTAIN_GRID:
                    all_configs.append((low_m, high_m, st, lt, ls))

    per_cfg_trip_rows: Dict[ConfigKey, Dict[str, List[Tuple[str, str, TargetTriggerResult]]]] = {}
    for cfg in all_configs:
        low_m, high_m, st, lt, ls = cfg
        tcfg = TriggerConfig(
            strong_threshold=st,
            light_threshold=lt,
            light_sustain_s=ls,
            light_escalation_s=base_params.trigger.light_escalation_s,
            warn_eta_s=base_params.trigger.warn_eta_s,
        )
        tmap: Dict[str, List[Tuple[str, str, TargetTriggerResult]]] = {}
        for trip in trips:
            tmap[trip.trip_id] = _eval_trip_with_trigger(trip, trajs[(low_m, high_m)][trip.trip_id], tcfg)
        per_cfg_trip_rows[cfg] = tmap

    # Strict 8-fold LOTO-CV
    fold_reports: List[Dict[str, Any]] = []
    oof_rows: List[Tuple[str, str, TargetTriggerResult]] = []
    oof_by_train: Dict[str, List[Tuple[str, str, TargetTriggerResult]]] = {"new": [], "old": []}
    oof_by_posture: Dict[str, List[Tuple[str, str, TargetTriggerResult]]] = {}
    selected_counter: Counter = Counter()

    for held_trip in trips:
        train_trips = [t for t in trips if t.trip_id != held_trip.trip_id]
        best_cfg: Optional[ConfigKey] = None
        best_score: Optional[Tuple] = None
        best_train_kpi: Optional[Dict[str, Any]] = None

        for cfg in all_configs:
            train_rows: List[Tuple[str, str, TargetTriggerResult]] = []
            for tt in train_trips:
                train_rows.extend(per_cfg_trip_rows[cfg][tt.trip_id])
            tkpi = aggregate_kpis(train_rows)
            sc = _score_config(tkpi, cfg)
            if best_score is None or sc > best_score:
                best_score = sc
                best_cfg = cfg
                best_train_kpi = tkpi

        assert best_cfg is not None and best_train_kpi is not None
        selected_counter[best_cfg] += 1
        val_rows = per_cfg_trip_rows[best_cfg][held_trip.trip_id]
        val_kpi = aggregate_kpis(val_rows)
        oof_rows.extend(val_rows)
        if held_trip.train_type in oof_by_train:
            oof_by_train[held_trip.train_type].extend(val_rows)
        oof_by_posture.setdefault(held_trip.posture, []).extend(val_rows)

        fold_reports.append(
            {
                "held_out_trip": held_trip.trip_id,
                "posture": held_trip.posture,
                "train_type": held_trip.train_type,
                "period": held_trip.period,
                "n_val_targets": len(val_rows),
                "selected_config": _cfg_dict(best_cfg),
                "train_feasible": best_score[0] == 1,
                "train_kpi": best_train_kpi,
                "oof_trip_kpi": val_kpi,
                "oof_targets": [
                    {
                        "target_station": r.target_station,
                        "delay_s": round(r.node_b_delay_s, 1) if r.node_b_delay_s is not None else None,
                        "t_lead_s": round(r.t_lead_s, 1) if r.t_lead_s is not None else None,
                        "node_b_hit": r.node_b_hit,
                        "t_lead_pass": r.t_lead_pass,
                        "trigger_mode": r.trigger_mode,
                        "early_2stop_light": r.early_2stop_light,
                    }
                    for _, _, r in val_rows
                ],
            }
        )

    oof_overall = aggregate_kpis(oof_rows)
    oof_breakdown = {
        "overall": oof_overall,
        "by_posture": {p: aggregate_kpis(rs) for p, rs in sorted(oof_by_posture.items())},
        "by_train_type": {tt: aggregate_kpis(rs) for tt, rs in oof_by_train.items() if rs},
    }

    # Full-dev Pareto table (all feasible configs ranked, plus representative strong/light frontier)
    full_feasible: List[Dict[str, Any]] = []
    best_full_cfg: Optional[ConfigKey] = None
    best_full_score: Optional[Tuple] = None
    for cfg in all_configs:
        all_rows: List[Tuple[str, str, TargetTriggerResult]] = []
        for t in trips:
            all_rows.extend(per_cfg_trip_rows[cfg][t.trip_id])
        fkpi = aggregate_kpis(all_rows)
        sc = _score_config(fkpi, cfg)
        if best_full_score is None or sc > best_full_score:
            best_full_score = sc
            best_full_cfg = cfg
        if sc[0] == 1:
            full_feasible.append(
                {
                    "config": _cfg_dict(cfg),
                    "score": list(sc),
                    "kpi": fkpi,
                }
            )
    full_feasible.sort(key=lambda x: tuple(x["score"]), reverse=True)

    # Pareto frontier summary grouped by (strong_threshold, light_threshold)
    pareto_by_st_lt: List[Dict[str, Any]] = []
    seen_st_lt = set()
    for item in full_feasible:
        key = (item["config"]["strong_threshold"], item["config"]["light_threshold"])
        if key not in seen_st_lt:
            seen_st_lt.add(key)
            pareto_by_st_lt.append(item)

    # Consensus config: highest fold-selection vote (tie-broken by full-dev Pareto score)
    consensus_cfg = max(
        selected_counter.keys(),
        key=lambda c: (selected_counter[c], _score_config(aggregate_kpis([r for t in trips for r in per_cfg_trip_rows[c][t.trip_id]]), c)),
    )
    consensus_rows = [r for t in trips for r in per_cfg_trip_rows[consensus_cfg][t.trip_id]]
    consensus_kpi = aggregate_kpis(consensus_rows)

    return {
        "rate_hz": rate_hz,
        "grid_size": len(all_configs),
        "feasible_count": len(full_feasible),
        "oof_summary": oof_breakdown,
        "fold_stability": [
            {"config": _cfg_dict(c), "fold_votes": cnt}
            for c, cnt in selected_counter.most_common()
        ],
        "consensus_config": _cfg_dict(consensus_cfg),
        "consensus_full_dev_kpi": consensus_kpi,
        "best_full_dev_config": _cfg_dict(best_full_cfg) if best_full_cfg else None,
        "pareto_frontier_top": pareto_by_st_lt[:12],
        "folds": fold_reports,
    }


def export_golden_regression(
    trips: List[LoadedTrip],
    topo: MetroTopology,
    params: HSMMParams,
    rate_hz: int,
    out_path: Path,
    sample_stride_s: int = 10,
) -> Dict[str, Any]:
    """Export lightweight deterministic golden regression baseline for Phase 1 Swift 1:1 alignment."""
    trip_snapshots: List[Dict[str, Any]] = []
    for trip in trips:
        frames = trip.get_imu_frames(params, rate_hz)
        locs, loc_stats = trip.get_loc_fixes(topo, params)
        results, diag = run_hsmm_replay(
            route=trip.route,
            period=trip.period,
            imu_frames=frames,
            loc_fixes=locs,
            start_depart_s=trip.start_depart_s,
            gt_events_by_station=trip.gt_by_station,
            params=params,
            use_location=True,
            target_indices=trip.target_indices,
            record_trace=True,
        )
        full_trace = diag.get("trace", [])
        # Keep key checkpoints: every sample_stride_s frames, plus exact trigger frames & first/last frames
        trigger_times = set()
        for r in results:
            if r.light_trigger_s is not None:
                trigger_times.add(round(r.light_trigger_s, 3))
            if r.strong_trigger_s is not None:
                trigger_times.add(round(r.strong_trigger_s, 3))

        checkpoints: List[Dict[str, Any]] = []
        for idx, pt in enumerate(full_trace):
            if (
                idx == 0
                or idx == len(full_trace) - 1
                or (idx % sample_stride_s == 0)
                or (pt["t_s"] in trigger_times)
            ):
                checkpoints.append(pt)

        trip_snapshots.append(
            {
                "trip_id": trip.trip_id,
                "line": trip.line_id,
                "start_station": trip.route.stations[0]["name"],
                "end_station": trip.route.stations[-1]["name"],
                "period": trip.period,
                "posture": trip.posture,
                "train_type": trip.train_type,
                "start_depart_s": round(trip.start_depart_s, 3),
                "target_indices": trip.target_indices,
                "frames_processed": diag["frames_processed"],
                "loc_updates_applied": diag["loc_updates_applied"],
                "loc_backpulls_blocked": diag["loc_backpulls_blocked"],
                "adaptive_idle_final": diag["adaptive_idle"],
                "targets": [
                    {
                        "target_idx": r.target_idx,
                        "target_station": r.target_station,
                        "light_trigger_s": round(r.light_trigger_s, 3) if r.light_trigger_s is not None else None,
                        "strong_trigger_s": round(r.strong_trigger_s, 3) if r.strong_trigger_s is not None else None,
                        "trigger_mode": r.trigger_mode,
                        "node_b_delay_s": round(r.node_b_delay_s, 2) if r.node_b_delay_s is not None else None,
                        "t_lead_s": round(r.t_lead_s, 2) if r.t_lead_s is not None else None,
                        "node_b_hit": r.node_b_hit,
                        "t_lead_pass": r.t_lead_pass,
                    }
                    for r in results
                ],
                "checkpoints": checkpoints,
            }
        )

    payload = {
        "schema_version": "1.0",
        "purpose": "Phase 1 Swift 1:1 numerical alignment golden regression snapshot (M4-A frozen parameters)",
        "params_status": params.status,
        "imu_rate_hz": rate_hz,
        "topology_schema_version": topo.data.get("schema_version"),
        "sample_stride_s": sample_stride_s,
        "tolerance_guidance": {
            "probability_abs_tol": 1e-4,
            "expected_chainage_abs_tol_m": 0.5,
            "trigger_time_abs_tol_s": 0.05,
        },
        "trips": trip_snapshots,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def main() -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="M4-A 8-Fold LOTO-CV & Tail-Risk Pareto Calibrator.")
    parser.add_argument("--manifest", type=Path, default=here / "trips_manifest.json")
    parser.add_argument("--topology", type=Path, default=here / "topology_shanghai_poc.json")
    parser.add_argument("--params", type=Path, default=here / "calibrated_params.json")
    parser.add_argument("--rates", default="50,100,25", help="Comma-separated IMU sample rates (first is primary freeze rate)")
    parser.add_argument("--json-out", type=Path, default=None, help="Save structured LOTO-CV JSON summary")
    parser.add_argument("--freeze-out", type=Path, default=None, help="Write frozen calibrated_params.json")
    parser.add_argument("--golden-out", type=Path, default=None, help="Write deterministic golden regression snapshot JSON")
    args = parser.parse_args()

    topo = MetroTopology.load(args.topology)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    raw_dir = (args.manifest.parent / manifest.get("raw_dir", "../data/raw")).resolve()
    base_params = HSMMParams.load_json(args.params) if args.params.exists() else HSMMParams()

    dev_trips: List[LoadedTrip] = []
    for spec in manifest.get("trips", []):
        if spec.get("include") and spec.get("split") == "dev":
            dev_trips.append(LoadedTrip(spec=spec, log_path=raw_dir / spec["file"], topo=topo))

    rates = [int(x.strip()) for x in args.rates.split(",") if x.strip()]
    loto_by_rate: Dict[str, Any] = {}

    print(f"=== M4-A Strict {len(dev_trips)}-Fold LOTO-CV (dev split, {sum(len(t.target_indices) for t in dev_trips)} targets) ===")
    for rate in rates:
        res = run_loto_for_rate(dev_trips, topo, base_params, rate)
        loto_by_rate[str(rate)] = res
        oof = res["oof_summary"]["overall"]
        cons = res["consensus_config"]
        print(
            f"\n[{rate:>3} Hz] grid={res['grid_size']} feasible={res['feasible_count']} | "
            f"OOF: miss={oof['miss_count']}/{oof['n_targets']} "
            f"hit={oof['node_b_hit_rate']*100:.1f}% ({oof['node_b_hit_count']}/{oof['n_targets']}) "
            f"p50/95={oof['delay_p50_s']:+.1f}/{oof['delay_p95_s']:+.1f}s "
            f"T_lead={oof['t_lead_pass_count']}/{oof['n_targets']} (min={oof['t_lead_min_s']}s) "
            f"esc={oof['escalated_count']}/{oof['n_targets']} e2={oof['early_2stop_light_count']}/{oof['n_targets']}"
        )
        print(
            f"  Consensus ({res['fold_stability'][0]['fold_votes']}/{len(dev_trips)} folds): "
            f"mult={cons['adaptive_low_move_mult']}/{cons['adaptive_high_move_mult']} "
            f"st={cons['strong_threshold']} lt={cons['light_threshold']} ls={cons['light_sustain_s']}s"
        )
        for st_item in res["fold_stability"][:4]:
            c = st_item["config"]
            print(
                f"    votes={st_item['fold_votes']}/{len(dev_trips)}: "
                f"mult={c['adaptive_low_move_mult']}/{c['adaptive_high_move_mult']} "
                f"st={c['strong_threshold']} lt={c['light_threshold']} ls={c['light_sustain_s']}s"
            )
        print("  Per-fold OOF:")
        for f in res["folds"]:
            k = f["oof_trip_kpi"]
            c = f["selected_config"]
            print(
                f"    held={f['held_out_trip']:<9} ({f['posture']:<6}/{f['train_type']:<3}): "
                f"cfg=({c['adaptive_low_move_mult']}/{c['adaptive_high_move_mult']}, st={c['strong_threshold']}, lt={c['light_threshold']}, ls={c['light_sustain_s']:>2}) -> "
                f"hit={k['node_b_hit_count']}/{k['n_targets']} p50={k['delay_p50_s']:+5.1f}s minLead={k['t_lead_min_s']:5.1f}s miss={k['miss_count']}"
            )

    summary = {
        "n_folds": len(dev_trips),
        "dev_trips": [t.trip_id for t in dev_trips],
        "total_targets": sum(len(t.target_indices) for t in dev_trips),
        "topology_schema_version": topo.data.get("schema_version"),
        "rates": rates,
        "loto_by_rate": loto_by_rate,
    }
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n[Saved] LOTO-CV summary -> {args.json_out}")

    # Optional freeze & golden export using primary rate's consensus config
    primary_rate = rates[0]
    prim = loto_by_rate[str(primary_rate)]
    cons = prim["consensus_config"]
    frozen_cfg: ConfigKey = (
        cons["adaptive_low_move_mult"],
        cons["adaptive_high_move_mult"],
        cons["strong_threshold"],
        cons["light_threshold"],
        cons["light_sustain_s"],
    )
    frozen_params = _apply_config(base_params, frozen_cfg)
    frozen_params.schema_version = "1.2"
    frozen_params.status = "frozen_m4a_v1"
    frozen_params.default_imu_fs_hz = primary_rate
    frozen_params.description = (
        "M4-A frozen universal physical parameters for 1D HSMM (8-fold LOTO-CV calibrated on 8 dev trips / "
        "31 targets across L1/L2/L34/L8, new+old trains, hand+pocket). Includes causal online adaptive "
        "idle-floor deadzone + Parseval high-band scaling; locked for M3-B holdout blind test & Phase 1 Swift port."
    )
    frozen_params.calibration_meta = {
        "frozen_at": "2026-12-31",
        "topology_schema_version": topo.data.get("schema_version"),
        "dev_trips_count": len(dev_trips),
        "dev_targets_count": sum(len(t.target_indices) for t in dev_trips),
        "loto_folds": len(dev_trips),
        "locked_sensor_strategy": {
            "production_imu_hz": primary_rate,
            "imu_rationale": (
                "50 Hz preserves 12-24 Hz hand-sway-immune wheel-rail band (matching 100 Hz Node B hit rate "
                "and beating 25 Hz by +6.5pp) at 50% IMU/FFT CPU overhead."
            ),
            "ios_desired_accuracy_modeB_primary": "kCLLocationAccuracyNearestTenMeters",
            "ios_desired_accuracy_eliminated": "kCLLocationAccuracyHundredMeters",
            "location_rationale": (
                "9-trip v1.2 audit: ten_m achieves 76.6% usable rate (equal to best), 100% (5/5) elevated/ground "
                "stop hit, and reliable major underground hub hits; hundred_m drops to 20.0% elevated & 11.8% overall."
            ),
        },
        "loto_oof_metrics_primary_rate": prim["oof_summary"]["overall"],
        "loto_fold_consensus_votes": f"{prim['fold_stability'][0]['fold_votes']}/{len(dev_trips)}",
    }

    if args.freeze_out is not None:
        frozen_params.save_json(args.freeze_out)
        print(f"[Saved] Frozen HSMMParams -> {args.freeze_out}")

    if args.golden_out is not None:
        export_golden_regression(dev_trips, topo, frozen_params, primary_rate, args.golden_out)
        print(f"[Saved] Golden regression baseline -> {args.golden_out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
