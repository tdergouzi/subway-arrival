#!/usr/bin/env python3
"""T4.3-A Production-Oriented 1D Deterministic Grid HSMM Offline Engine.

Zero third-party dependencies (pure Python 3.9+), strictly aligned with:
  - docs/02-tech-architecture.md (v0.6 §2.1-2.3, §3.1-3.2, §6.3)
  - docs/04-phase0-poc-plan.md (v0.5 T4.3/T4.4)
  - docs/reports/2026-12-29-m3a-batch1-analysis.md (4 Batch-1 engineering upgrades)

Architecture is cleanly decoupled into:
  1. HSMMParams (structured config + calibrated_params.json I/O)
  2. IMU Feature Extractor with anti-aliased 100/50/25 Hz offline downsampling
     - Dual-band wheel-rail RMS: 0.8-8 Hz (pocket primary) + 12-30 Hz (hand complement)
     - 1s vector-averaged horizontal acceleration (hVec) & causal braking/decel feature
  3. Location Preprocessor & Anti-Lag/Anti-Backpull Gating
     - 10s tier-switch transition exclusion + 15s staleness gate + 1s burst deduplication
     - Platform spatial extent (±90m) + GNSS speed fusion + temporal decorrelation
     - Underground speedless Wi-Fi sigma >= 120m floor + one-way anti-backpull constraint
  4. OnlineHSMMFilter (deterministic 1D grid Bayes filter: AT_STATION / RUNNING / CREEPING / TUNNEL_STOPPED)
     - Monotonic dual-band IMU log-likelihoods (zero upper-tail penalty, pocket-safe 12-30 Hz)
     - Asymmetric gyro interference gating (human motion downweights, never falsifies AT_STATION)
     - Anti-smooth-coasting freeze via braking verification & CREEPING progression
  5. AlertTriggerSimulator (unified Node B strong trigger + tail-risk light alert with 15-20s escalation)
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from geo_topology import DirectedRoute, MetroTopology, ProjectionResult
from inspect_trip import _biquad_lowpass, _fft_radix2

# Motion modes inside an inter-station segment E_{e -> e+1}
MODE_RUNNING = 0
MODE_CREEPING = 1
MODE_TUNNEL_STOPPED = 2
MODE_NAMES = ("RUNNING", "CREEPING", "TUNNEL_STOPPED")


# ---------------------------------------------------------------------------
# 1. Structured Parameter Configuration (calibrated_params.json I/O)
# ---------------------------------------------------------------------------

@dataclass
class GridConfig:
    dt_s: float = 1.0
    progress_bins: int = 30
    dwell_bin_s: float = 3.0
    min_dwell_hard_bins: int = 2  # Strictly 0 departure hazard for first 2 dwell bins (~6s, blocks station-skip tunneling)
    min_dwell_s: float = 7.0
    arrive_frac_min: float = 0.78
    arrive_dock_rate_max: float = 0.25


@dataclass
class TransitionConfig:
    p_run_to_creep: float = 0.030
    p_creep_to_run: float = 0.25
    p_creep_to_stop: float = 0.055
    p_run_to_stop_direct: float = 0.004
    p_stop_to_creep: float = 0.025
    p_stop_to_run: float = 0.020
    creep_speed_ratio: float = 0.55
    dwell_launch_boost_max: float = 4.0
    dwell_launch_min_tau_s: float = 7.0
    dwell_hazard_floor: float = 0.010
    dwell_hazard_max: float = 0.30


@dataclass
class IMULikelihoodConfig:
    # Dual-band frequency ranges (Hz)
    low_band_hz: Tuple[float, float] = (0.8, 8.0)
    high_band_hz: Tuple[float, float] = (12.0, 30.0)
    # Monotonic sigmoid midpoints & scales (m/s^2 RMS): universal physical thresholds
    low_mid_ms2: float = 0.088
    low_scale_ms2: float = 0.032
    high_mid_ms2: float = 0.048
    high_scale_ms2: float = 0.020
    hvec_move_mid_ms2: float = 0.140
    hvec_move_scale_ms2: float = 0.085
    hvec_quiet_thr_ms2: float = 0.085
    hvec_quiet_scale_ms2: float = 0.035
    # Evidence weights (nats)
    w_low_move: float = 1.05
    w_high_move: float = 0.90  # One-way positive complement (pocket-safe!)
    w_hvec_move: float = 1.15  # One-way positive boost (steady-cruise-safe!)
    w_quiet_base: float = 0.70
    w_quiet_hvec_bonus: float = 0.95
    # Asymmetric gyro interference gating (Upgrade #2): human motion must NOT falsify AT_STATION / TUNNEL_STOPPED
    gyro_quiet_thr: float = 0.15
    gyro_scale_low: float = 0.24
    gyro_scale_high: float = 0.55  # 12-30 Hz survives moderate hand sway
    gyro_scale_hvec: float = 0.28
    step_weight_mult: float = 0.20
    asymmetric_station_penalty_cap: float = 0.03
    # Anti-smooth-coasting freeze (Upgrade #3)
    brake_window_s: int = 18
    brake_hvec_thr: float = 0.28
    no_brake_stop_penalty: float = 0.75
    coasting_hvec_thr: float = 0.11
    coasting_stop_penalty: float = 1.25
    quiet_streak_for_stop_s: int = 5
    # Outlier Clipping per 1s frame (nats)
    max_frame_ll_span: float = 2.6
    # Upgrade #5 (M4-A): Purely causal online adaptive idle-floor tracking with neutral deadzone
    # Tracks per-trip train idle noise (0.8-8 Hz & 12-30 Hz) on strictly calm standstill frames
    # (low gyro, no steps, low hVec, low 0.8-2 Hz bogie sway) and raises ONLY moving midpoints
    # above the train's idle floor so old-train HVAC/compressor hum never falsifies AT_STATION
    # without causing premature docking during smooth cruising.
    adaptive_idle_enabled: bool = True
    adaptive_bw_norm_enabled: bool = True
    adaptive_window_size: int = 120
    adaptive_warmup_frames: int = 8
    adaptive_quantile: float = 0.60
    adaptive_hvec_max_ms2: float = 0.075
    adaptive_sway_08_2_max_ms2: float = 0.045
    adaptive_low_cap_ms2: float = 0.170
    adaptive_high_cap_ms2: float = 0.070
    adaptive_low_move_mult: float = 1.35
    adaptive_high_move_mult: float = 1.40
    adaptive_low_move_max_ms2: float = 0.180
    adaptive_high_move_max_ms2: float = 0.078


@dataclass
class LocationGatingConfig:
    transition_exclude_s: float = 10.0
    max_lag_ms: float = 15000.0
    same_sec_dedup_s: float = 1.0
    max_hacc_m: float = 250.0
    max_hacc_seg_frac: float = 0.60
    max_cross_track_m: float = 160.0
    # Platform half-length (8-car Shanghai A-type train ~186m -> +/-90m is still at platform)
    platform_half_len_m: float = 90.0
    # Temporal decorrelation window for consecutive GNSS fixes (prevents 1Hz over-weighting)
    loc_decorrelation_s: float = 4.0
    gnss_sigma_floor_m: float = 45.0
    underground_wifi_sigma_floor_m: float = 120.0
    cross_track_sigma_slope: float = 0.8
    # GNSS speed consistency (when speed >= 0)
    gnss_moving_speed_mps: float = 3.0
    gnss_stopped_speed_mps: float = 1.0
    gnss_speed_ll_weight: float = 1.4
    # One-way anti-backpull constraint for speedless underground Wi-Fi fixes (Upgrade #4)
    anti_backpull_enabled: bool = True
    anti_backpull_margin_m: float = 45.0
    # Outlier clipping per location update (nats)
    gnss_max_ll_span: float = 3.2
    wifi_max_ll_span: float = 1.8


@dataclass
class TriggerConfig:
    # Unified Node B strong trigger & tail-risk light alert escalation (§2.3)
    strong_threshold: float = 0.75
    light_threshold: float = 0.25
    light_sustain_s: int = 6
    light_escalation_s: float = 18.0  # 15~20s auto-escalation to strong alert
    warn_eta_s: float = 55.0


@dataclass
class HSMMParams:
    schema_version: str = "1.2"
    status: str = "initial_physics_prior_m4a"
    description: str = (
        "Universal physical parameters for 1D HSMM (M4-A). "
        "Monotonic dual-band IMU likelihoods + causal online adaptive idle-floor deadzone + "
        "Parseval high-band scaling + platform extent + anti-backpull; "
        "not tuned to individual stations."
    )
    default_imu_fs_hz: int = 50
    grid: GridConfig = field(default_factory=GridConfig)
    transition: TransitionConfig = field(default_factory=TransitionConfig)
    imu: IMULikelihoodConfig = field(default_factory=IMULikelihoodConfig)
    location: LocationGatingConfig = field(default_factory=LocationGatingConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    calibration_meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "HSMMParams":
        imu_d = dict(raw.get("imu", {}))
        if "low_band_hz" in imu_d:
            imu_d["low_band_hz"] = tuple(imu_d["low_band_hz"])
        if "high_band_hz" in imu_d:
            imu_d["high_band_hz"] = tuple(imu_d["high_band_hz"])
        return cls(
            schema_version=str(raw.get("schema_version", "1.2")),
            status=str(raw.get("status", "loaded")),
            description=str(raw.get("description", "")),
            default_imu_fs_hz=int(raw.get("default_imu_fs_hz", 50)),
            grid=GridConfig(**raw.get("grid", {})),
            transition=TransitionConfig(**raw.get("transition", {})),
            imu=IMULikelihoodConfig(**imu_d),
            location=LocationGatingConfig(**raw.get("location", {})),
            trigger=TriggerConfig(**raw.get("trigger", {})),
            calibration_meta=dict(raw.get("calibration_meta", {})),
        )

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)

    @classmethod
    def load_json(cls, path: Path) -> "HSMMParams":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls.from_dict(data)


# ---------------------------------------------------------------------------
# 2. IMU Feature Extraction & Offline 100 / 50 / 25 Hz Downsampling
# ---------------------------------------------------------------------------

@dataclass
class IMUFeatureFrame:
    t_s: float
    band_low_rms: float             # 0.8-8 Hz (pocket primary + clean hand)
    band_high_rms: Optional[float]  # 12-30 Hz (hand complement; None at 25 Hz)
    band_08_2_rms: float
    band_2_5_rms: float
    band_5_12_rms: float
    horiz_vec_1s: float             # 1s vector-averaged horizontal accel (m/s^2)
    gyro_rms: float                 # 3-axis angular rate RMS (rad/s)
    has_step: bool
    interference_high: bool
    recent_brake_hvec: float        # Causal max clean hVec in [t-18s, t-2s]
    quiet_streak_s: int             # Consecutive quiet seconds (low vib + low hVec)
    effective_fs_hz: float


def _band_rms_from_fft(
    cx: List[complex],
    cy: List[complex],
    cz: List[complex],
    bins: Optional[List[int]],
    scale: float,
) -> Optional[float]:
    if not bins:
        return None
    p_sum = 0.0
    for k in bins:
        p_sum += (
            (cx[k].real * cx[k].real + cx[k].imag * cx[k].imag)
            + (cy[k].real * cy[k].real + cy[k].imag * cy[k].imag)
            + (cz[k].real * cz[k].real + cz[k].imag * cz[k].imag)
        ) * scale
    return math.sqrt(max(0.0, p_sum))


def extract_imu_feature_stream(
    imu_events: List[dict],
    motion_events: List[dict],
    t0_mono_ns: int,
    params: HSMMParams,
    downsample_hz: Optional[int] = None,
) -> List[IMUFeatureFrame]:
    """Extract 1 Hz aligned dual-band IMU feature frames with anti-aliased 100/50/25 Hz downsampling."""
    if len(imu_events) < 32:
        return []

    t_first = (int(imu_events[0]["monotonic_ns"]) - t0_mono_ns) / 1e9
    t_last = (int(imu_events[-1]["monotonic_ns"]) - t0_mono_ns) / 1e9
    span_s = max(1e-6, t_last - t_first)
    raw_fs = (len(imu_events) - 1) / span_s

    n_raw = len(imu_events)
    rel_t = [0.0] * n_raw
    ax = [0.0] * n_raw
    ay = [0.0] * n_raw
    az = [0.0] * n_raw
    hx = [0.0] * n_raw
    hy = [0.0] * n_raw
    hz = [0.0] * n_raw
    rx = [0.0] * n_raw
    ry = [0.0] * n_raw
    rz = [0.0] * n_raw

    for i, rec in enumerate(imu_events):
        rel_t[i] = (int(rec["monotonic_ns"]) - t0_mono_ns) / 1e9
        x, y, z = float(rec["ax"]), float(rec["ay"]), float(rec["az"])
        gx, gy, gz = float(rec["gx"]), float(rec["gy"]), float(rec["gz"])
        ax[i], ay[i], az[i] = x, y, z
        rx[i], ry[i], rz[i] = float(rec["rx"]), float(rec["ry"]), float(rec["rz"])
        gn = math.sqrt(gx * gx + gy * gy + gz * gz)
        if gn > 1e-3:
            ux, uy, uz = gx / gn, gy / gn, gz / gn
            av = x * ux + y * uy + z * uz
            hx[i], hy[i], hz[i] = x - av * ux, y - av * uy, z - av * uz
        else:
            hx[i], hy[i], hz[i] = x, y, z

    target_fs = downsample_hz if downsample_hz is not None else int(round(raw_fs))
    decim = max(1, int(round(raw_fs / max(10.0, float(target_fs)))))
    if decim > 1:
        eff_fs = raw_fs / decim
        cutoff = 0.42 * eff_fs
        ax = _biquad_lowpass(ax, raw_fs, cutoff)[::decim]
        ay = _biquad_lowpass(ay, raw_fs, cutoff)[::decim]
        az = _biquad_lowpass(az, raw_fs, cutoff)[::decim]
        hx = _biquad_lowpass(hx, raw_fs, cutoff)[::decim]
        hy = _biquad_lowpass(hy, raw_fs, cutoff)[::decim]
        hz = _biquad_lowpass(hz, raw_fs, cutoff)[::decim]
        rx = _biquad_lowpass(rx, raw_fs, cutoff)[::decim]
        ry = _biquad_lowpass(ry, raw_fs, cutoff)[::decim]
        rz = _biquad_lowpass(rz, raw_fs, cutoff)[::decim]
        rel_t = rel_t[::decim]
        fs = eff_fs
    else:
        fs = raw_fs

    n = len(rel_t)
    nyquist = fs * 0.5
    g_norm_sq = [rx[i] * rx[i] + ry[i] * ry[i] + rz[i] * rz[i] for i in range(n)]

    step_seconds: set = set()
    for m in motion_events:
        if int(m.get("stepDelta", 0)) > 0:
            sec = int(math.floor((int(m["monotonic_ns"]) - t0_mono_ns) / 1e9))
            step_seconds.add(sec)

    # Matched window duration (~1.28s, df ~0.78 Hz) across 100 / 50 / 25 Hz
    fft_n = 128 if fs >= 70.0 else (64 if fs >= 35.0 else 32)
    step_samples = max(1, int(round(fs * params.grid.dt_s)))
    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * k / (fft_n - 1))) for k in range(fft_n)]
    hann_power = sum(w * w for w in hann)
    df = fs / fft_n
    scale = 2.0 / (fft_n * hann_power)

    def make_bins(f_lo: float, f_hi: float, require_min_span_hz: float = 0.0) -> Optional[List[int]]:
        eff_hi = min(f_hi, nyquist * 0.96)
        if eff_hi <= f_lo or (eff_hi - f_lo) < require_min_span_hz:
            return None
        k_lo = max(1, int(math.ceil(f_lo / df)))
        k_hi = min(fft_n // 2, int(math.floor(eff_hi / df)))
        return list(range(k_lo, k_hi + 1)) if k_hi >= k_lo else None

    bins_low = make_bins(params.imu.low_band_hz[0], params.imu.low_band_hz[1])
    bins_high = make_bins(params.imu.high_band_hz[0], params.imu.high_band_hz[1], require_min_span_hz=3.0)
    bins_08_2 = make_bins(0.8, 2.0)
    bins_2_5 = make_bins(2.0, 5.0)
    bins_5_12 = make_bins(5.0, 12.0)

    frames: List[IMUFeatureFrame] = []
    clean_hvec_hist: List[float] = []
    quiet_streak = 0
    brake_win = max(4, params.imu.brake_window_s)

    for start in range(0, n - fft_n + 1, step_samples):
        end = start + fft_n
        t_center = 0.5 * (rel_t[start] + rel_t[end - 1])
        sec_key = int(math.floor(t_center))

        mx = sum(ax[start:end]) / fft_n
        my = sum(ay[start:end]) / fft_n
        mz = sum(az[start:end]) / fft_n
        cx = [complex((ax[start + k] - mx) * hann[k], 0.0) for k in range(fft_n)]
        cy = [complex((ay[start + k] - my) * hann[k], 0.0) for k in range(fft_n)]
        cz = [complex((az[start + k] - mz) * hann[k], 0.0) for k in range(fft_n)]
        _fft_radix2(cx)
        _fft_radix2(cy)
        _fft_radix2(cz)

        b_low = _band_rms_from_fft(cx, cy, cz, bins_low, scale) or 0.0
        b_high = _band_rms_from_fft(cx, cy, cz, bins_high, scale)
        b_08_2 = _band_rms_from_fft(cx, cy, cz, bins_08_2, scale) or 0.0
        b_2_5 = _band_rms_from_fft(cx, cy, cz, bins_2_5, scale) or 0.0
        b_5_12 = _band_rms_from_fft(cx, cy, cz, bins_5_12, scale) or 0.0

        mhx = sum(hx[start:end]) / fft_n
        mhy = sum(hy[start:end]) / fft_n
        mhz = sum(hz[start:end]) / fft_n
        h_vec = math.sqrt(mhx * mhx + mhy * mhy + mhz * mhz)
        gyro_rms = math.sqrt(sum(g_norm_sq[start:end]) / fft_n)
        has_step = sec_key in step_seconds
        interf_high = (gyro_rms > 0.35) or has_step

        # Causal braking detector: peak clean horizontal accel in [t - brake_win, t - 2s]
        if len(clean_hvec_hist) >= 2:
            lo_idx = max(0, len(clean_hvec_hist) - brake_win)
            hi_idx = max(lo_idx + 1, len(clean_hvec_hist) - 1)
            recent_brake = max(clean_hvec_hist[lo_idx:hi_idx])
        else:
            recent_brake = 0.0

        clean_hv = h_vec if (gyro_rms <= 0.35 and not has_step) else 0.0
        clean_hvec_hist.append(clean_hv)

        # Genuine standstill frame: quiet in low band AND quiet in horizontal acceleration
        is_genuinely_quiet = (
            b_low <= params.imu.low_mid_ms2
            and h_vec <= params.imu.coasting_hvec_thr
        )
        if is_genuinely_quiet:
            quiet_streak += 1
        elif gyro_rms <= params.imu.gyro_quiet_thr and (b_low > params.imu.low_mid_ms2 + 0.03 or h_vec > 0.20):
            quiet_streak = 0
        else:
            quiet_streak = max(0, quiet_streak - 1)

        frames.append(
            IMUFeatureFrame(
                t_s=t_center,
                band_low_rms=b_low,
                band_high_rms=b_high,
                band_08_2_rms=b_08_2,
                band_2_5_rms=b_2_5,
                band_5_12_rms=b_5_12,
                horiz_vec_1s=h_vec,
                gyro_rms=gyro_rms,
                has_step=has_step,
                interference_high=interf_high,
                recent_brake_hvec=recent_brake,
                quiet_streak_s=quiet_streak,
                effective_fs_hz=fs,
            )
        )
    return frames


# ---------------------------------------------------------------------------
# 3. Location Stream Preprocessing & Anti-Lag Gating (Upgrade #4)
# ---------------------------------------------------------------------------

@dataclass
class PreprocessedLocationFix:
    t_s: float
    route_chainage_m: float
    cross_track_m: float
    hacc_m: float
    lag_ms: float
    speed_mps: float
    is_gnss: bool
    effective_sigma_m: float
    nearest_station_name: str
    accuracy_mode: str


def preprocess_location_stream(
    loc_events: List[dict],
    sys_events: List[dict],
    topo: MetroTopology,
    route: DirectedRoute,
    t0_mono_ns: int,
    params: HSMMParams,
) -> Tuple[List[PreprocessedLocationFix], Dict[str, int]]:
    """Gate raw CoreLocation callbacks and deduplicate burst callbacks within 1s."""
    cfg = params.location
    switches = [s for s in sys_events if s.get("event") == "accuracySwitched"]
    switch_times = sorted((int(s["monotonic_ns"]) - t0_mono_ns) / 1e9 for s in switches)

    min_seg_dist = min(float(s["distance_m"]) for s in route.segments) if route.segments else 800.0
    eff_max_hacc = min(cfg.max_hacc_m, cfg.max_hacc_seg_frac * min_seg_dist)

    stats = {
        "total": len(loc_events),
        "dropped_transition": 0,
        "dropped_stale": 0,
        "dropped_coarse": 0,
        "dropped_cross_track": 0,
        "dropped_dedup": 0,
        "accepted": 0,
    }

    candidates: List[PreprocessedLocationFix] = []
    for loc in loc_events:
        rel_s = (int(loc["monotonic_ns"]) - t0_mono_ns) / 1e9
        if any(0.0 <= (rel_s - sw_t) < cfg.transition_exclude_s for sw_t in switch_times):
            stats["dropped_transition"] += 1
            continue

        lag_ms = float(int(loc["recvTs_ms"]) - int(loc["locTs_ms"]))
        if lag_ms > cfg.max_lag_ms or lag_ms < -5000.0:
            stats["dropped_stale"] += 1
            continue

        hacc = float(loc["hAcc"])
        if hacc <= 0.0 or hacc > eff_max_hacc:
            stats["dropped_coarse"] += 1
            continue

        proj: ProjectionResult = topo.project_point(route.line_id, float(loc["lat"]), float(loc["lon"]))
        if proj.cross_track_m > cfg.max_cross_track_m:
            stats["dropped_cross_track"] += 1
            continue

        route_ch = route.line_chainage_to_route_chainage(proj.chainage_m)
        speed = float(loc.get("speed", -1.0))
        is_gnss = speed >= 0.0 and proj.segment_morphology in ("elevated", "ground")

        if is_gnss:
            sigma = max(hacc, cfg.gnss_sigma_floor_m) + cfg.cross_track_sigma_slope * max(0.0, proj.cross_track_m - 25.0)
        else:
            # Underground / speedless Wi-Fi fix: enforce >= 120m sigma floor
            sigma = max(hacc, cfg.underground_wifi_sigma_floor_m) + cfg.cross_track_sigma_slope * max(
                0.0, proj.cross_track_m - 30.0
            )

        candidates.append(
            PreprocessedLocationFix(
                t_s=rel_s,
                route_chainage_m=route_ch,
                cross_track_m=proj.cross_track_m,
                hacc_m=hacc,
                lag_ms=lag_ms,
                speed_mps=speed,
                is_gnss=is_gnss,
                effective_sigma_m=sigma,
                nearest_station_name=proj.nearest_station_name,
                accuracy_mode=str(loc.get("accuracyMode", "unknown")),
            )
        )

    candidates.sort(key=lambda x: x.t_s)
    deduped: List[PreprocessedLocationFix] = []
    for fix in candidates:
        if deduped and (fix.t_s - deduped[-1].t_s) < cfg.same_sec_dedup_s:
            stats["dropped_dedup"] += 1
            if (not deduped[-1].is_gnss and fix.is_gnss) or (fix.effective_sigma_m < deduped[-1].effective_sigma_m):
                deduped[-1] = fix
        else:
            deduped.append(fix)

    stats["accepted"] = len(deduped)
    return deduped, stats


# ---------------------------------------------------------------------------
# 4. Deterministic 1D Grid HSMM Filter
# ---------------------------------------------------------------------------

class OnlineHSMMFilter:
    """Deterministic 1D discrete-grid Bayesian filter with explicit dwell & motion sub-states."""

    def __init__(
        self,
        route: DirectedRoute,
        period: str,
        params: HSMMParams,
        use_location: bool = True,
    ) -> None:
        self.route = route
        self.period = "peak" if period == "peak" else "offpeak"
        self.params = params
        self.use_location = use_location

        self.n_stations = len(route.stations)
        self.n_segments = len(route.segments)
        self.B = params.grid.progress_bins
        self.dwell_bin_s = params.grid.dwell_bin_s

        # Flat state arrays (fast and 1:1 Swift portable)
        self.state_kind: List[int] = []       # 0 = AT_STATION, 1 = SEGMENT
        self.state_node: List[int] = []       # station_idx or seg_idx
        self.state_mode: List[int] = []       # -1 for station, 0/1/2 for segment
        self.state_bin: List[int] = []        # dwell_bin or prog_bin
        self.state_chainage_m: List[float] = []

        self.station_state_ids: List[List[int]] = []
        self.seg_state_ids: List[List[List[int]]] = []

        for s_idx, st in enumerate(route.stations):
            max_s = float(st["dwell_s"]["max_s"])
            n_dbins = max(4, int(math.ceil((max_s + 10.0) / self.dwell_bin_s)))
            ids: List[int] = []
            ch_m = route.station_route_chainage_m[s_idx]
            for d in range(n_dbins):
                sid = len(self.state_kind)
                self.state_kind.append(0)
                self.state_node.append(s_idx)
                self.state_mode.append(-1)
                self.state_bin.append(d)
                self.state_chainage_m.append(ch_m)
                ids.append(sid)
            self.station_state_ids.append(ids)

        for e_idx, seg in enumerate(route.segments):
            s0_m = route.station_route_chainage_m[e_idx]
            dist_m = float(seg["distance_m"])
            mode_lists: List[List[int]] = []
            for m in range(3):
                bids: List[int] = []
                for b in range(self.B):
                    sid = len(self.state_kind)
                    frac = (b + 0.5) / self.B
                    self.state_kind.append(1)
                    self.state_node.append(e_idx)
                    self.state_mode.append(m)
                    self.state_bin.append(b)
                    self.state_chainage_m.append(s0_m + frac * dist_m)
                    bids.append(sid)
                mode_lists.append(bids)
            self.seg_state_ids.append(mode_lists)

        self.n_states = len(self.state_kind)
        self.prob: List[float] = [0.0] * self.n_states

        nom_key = "peak_nominal" if self.period == "peak" else "offpeak_nominal"
        std_key = "peak_std" if self.period == "peak" else "offpeak_std"

        self.seg_t_nom: List[float] = [float(seg["run_time_s"][nom_key]) for seg in route.segments]
        self.seg_t_std: List[float] = [float(seg["run_time_s"][std_key]) for seg in route.segments]
        self.station_dwell_nom: List[float] = [float(st["dwell_s"][nom_key]) for st in route.stations]
        self.station_dwell_std: List[float] = [float(st["dwell_s"][std_key]) for st in route.stations]
        self.station_dwell_max: List[float] = [float(st["dwell_s"]["max_s"]) for st in route.stations]

        self.dwell_base_hazard: List[List[float]] = []
        inv_sqrt2 = 1.0 / math.sqrt(2.0)
        inv_sqrt2pi = 1.0 / math.sqrt(2.0 * math.pi)
        for s_idx in range(self.n_stations):
            mu = self.station_dwell_nom[s_idx]
            sd = max(6.0, self.station_dwell_std[s_idx])
            mx = self.station_dwell_max[s_idx]
            hazards: List[float] = []
            for d in range(len(self.station_state_ids[s_idx])):
                tau = (d + 0.5) * self.dwell_bin_s
                if s_idx == self.n_stations - 1:
                    hazards.append(0.0)
                elif d < params.grid.min_dwell_hard_bins or tau < params.grid.min_dwell_s:
                    # Strictly zero departure hazard during initial docking bins -> eliminates station-skip tunneling
                    hazards.append(0.0)
                else:
                    # True Gaussian survival hazard: phi(z) / (sd * (1 - Phi(z))) preserves mean dwell = mu
                    z = (tau - mu) / sd
                    pdf = inv_sqrt2pi * math.exp(-0.5 * z * z)
                    sf = max(1e-4, 0.5 * math.erfc(z * inv_sqrt2))
                    h = max(params.transition.dwell_hazard_floor, pdf / (sd * sf))
                    if tau >= mx:
                        h = max(h, 0.25)
                    hazards.append(min(params.transition.dwell_hazard_max, h))
            self.dwell_base_hazard.append(hazards)

        # Conditional docking rate: ONLY active when IMU/GNSS actually indicates stopping/quietness
        # (prevents premature arrival & mean-time bias while train is still cruising at full speed!)
        self.arrive_dock_rate: List[float] = []
        for b in range(self.B):
            frac = (b + 0.5) / self.B
            if frac < params.grid.arrive_frac_min:
                self.arrive_dock_rate.append(0.0)
            else:
                u = (frac - params.grid.arrive_frac_min) / max(1e-6, 1.0 - params.grid.arrive_frac_min)
                self.arrive_dock_rate.append(params.grid.arrive_dock_rate_max * (u * u))

        self.loc_updates_applied = 0
        self.loc_backpulls_blocked = 0
        self._last_loc_t_s: Optional[float] = None

        # Causal online adaptive idle-floor tracking state (M4-A Upgrade #5)
        self._calm_low_buf: List[float] = []
        self._calm_high_buf: List[float] = []
        self._idle_low_est: float = 0.072
        self._idle_high_est: Optional[float] = None
        self._eff_quiet_streak: int = 0
        self._last_effective_fs_hz: float = float(params.default_imu_fs_hz)

        self.initialize_at_departure(0)

    def _reset_online_state(self) -> None:
        self._last_loc_t_s = None
        self._calm_low_buf = []
        self._calm_high_buf = []
        self._idle_low_est = 0.072
        self._idle_high_est = None
        self._eff_quiet_streak = 0

    def initialize_at_departure(self, station_idx: int = 0) -> None:
        self.prob = [0.0] * self.n_states
        self._reset_online_state()
        if station_idx < self.n_segments:
            self.prob[self.seg_state_ids[station_idx][MODE_RUNNING][0]] = 0.90
            self.prob[self.seg_state_ids[station_idx][MODE_CREEPING][0]] = 0.10
        else:
            self.prob[self.station_state_ids[station_idx][0]] = 1.0

    def initialize_at_station(self, station_idx: int = 0) -> None:
        self.prob = [0.0] * self.n_states
        self._reset_online_state()
        self.prob[self.station_state_ids[station_idx][0]] = 1.0

    def _high_band_bw_scale(self, effective_fs_hz: float) -> float:
        """Parseval RMS scale factor for 12-30 Hz band under anti-aliased 50/100 Hz sampling."""
        cfg = self.params.imu
        if not cfg.adaptive_bw_norm_enabled:
            return 1.0
        f_lo, f_hi = cfg.high_band_hz
        ref_bw = max(1.0, f_hi - f_lo)
        eff_hi = min(f_hi, 0.45 * effective_fs_hz)
        eff_bw = max(1.0, eff_hi - f_lo)
        return math.sqrt(eff_bw / ref_bw)

    def _effective_imu_thresholds(self, effective_fs_hz: float) -> Tuple[float, float, float, float]:
        """Return (eff_low_move_mid, eff_low_quiet_mid, eff_high_move_mid, eff_high_scale)."""
        cfg = self.params.imu
        bw_s = self._high_band_bw_scale(effective_fs_hz)
        base_high_mid = cfg.high_mid_ms2 * bw_s
        base_high_scale = cfg.high_scale_ms2 * bw_s

        if not cfg.adaptive_idle_enabled:
            return cfg.low_mid_ms2, cfg.low_mid_ms2, base_high_mid, base_high_scale

        warmup = float(max(1, cfg.adaptive_warmup_frames))
        conf_low = min(1.0, len(self._calm_low_buf) / warmup)
        cand_low_move = min(cfg.adaptive_low_move_max_ms2, self._idle_low_est * cfg.adaptive_low_move_mult)
        eff_low_move = cfg.low_mid_ms2 + conf_low * max(0.0, cand_low_move - cfg.low_mid_ms2)
        eff_low_quiet = cfg.low_mid_ms2

        if self._idle_high_est is not None:
            conf_hi = min(1.0, len(self._calm_high_buf) / warmup)
            cand_high_move = min(cfg.adaptive_high_move_max_ms2 * bw_s, self._idle_high_est * cfg.adaptive_high_move_mult)
            eff_high_move = base_high_mid + conf_hi * max(0.0, cand_high_move - base_high_mid)
        else:
            eff_high_move = base_high_mid

        return eff_low_move, eff_low_quiet, eff_high_move, base_high_scale

    def _update_causal_idle_floor(self, frame: IMUFeatureFrame) -> None:
        """Strictly causal idle-floor update (invoked AFTER step(t) for t+1 onward)."""
        cfg = self.params.imu
        self._last_effective_fs_hz = frame.effective_fs_hz
        if not cfg.adaptive_idle_enabled:
            return
        if (
            frame.gyro_rms <= cfg.gyro_quiet_thr
            and not frame.has_step
            and frame.horiz_vec_1s <= cfg.adaptive_hvec_max_ms2
            and frame.band_08_2_rms <= cfg.adaptive_sway_08_2_max_ms2
        ):
            win = max(8, cfg.adaptive_window_size)
            q = min(0.95, max(0.05, cfg.adaptive_quantile))
            self._calm_low_buf.append(min(cfg.adaptive_low_cap_ms2, frame.band_low_rms))
            if len(self._calm_low_buf) > win:
                self._calm_low_buf.pop(0)
            s_low = sorted(self._calm_low_buf)
            self._idle_low_est = s_low[min(len(s_low) - 1, int(q * len(s_low)))]

            if frame.band_high_rms is not None:
                bw_s = self._high_band_bw_scale(frame.effective_fs_hz)
                self._calm_high_buf.append(min(cfg.adaptive_high_cap_ms2 * bw_s, frame.band_high_rms))
                if len(self._calm_high_buf) > win:
                    self._calm_high_buf.pop(0)
                s_hi = sorted(self._calm_high_buf)
                self._idle_high_est = s_hi[min(len(s_hi) - 1, int(q * len(s_hi)))]

    def adaptive_idle_summary(self) -> Dict[str, Any]:
        eff_low_move, eff_low_quiet, eff_high_move, _ = self._effective_imu_thresholds(self._last_effective_fs_hz)
        return {
            "enabled": self.params.imu.adaptive_idle_enabled,
            "calm_obs_low": len(self._calm_low_buf),
            "calm_obs_high": len(self._calm_high_buf),
            "idle_low_est_ms2": round(self._idle_low_est, 4),
            "idle_high_est_ms2": round(self._idle_high_est, 4) if self._idle_high_est is not None else None,
            "eff_low_move_mid_ms2": round(eff_low_move, 4),
            "eff_low_quiet_mid_ms2": round(eff_low_quiet, 4),
            "eff_high_move_mid_ms2": round(eff_high_move, 4),
        }

    def expected_chainage_m(self) -> float:
        return sum(p * ch for p, ch in zip(self.prob, self.state_chainage_m))

    def _compute_imu_mode_logliks(self, frame: IMUFeatureFrame) -> Tuple[float, float, float, float]:
        """Compute monotonic dual-band IMU log-likelihoods: (ll_station, ll_run, ll_creep, ll_tunnel_stop).

        Key physical properties:
          1) Upgrade #1 (Dual-band + hVec):
             - 0.8-8 Hz: bidirectional cue (penetrates both pocket & calm hand)
             - 12-30 Hz: one-way positive moving complement (penetrates hand sway; neutral when low so
               pocket/bag cloth attenuation never penalizes running!)
             - hVec: one-way positive moving boost (captures launch/brake/curve; low hVec during steady
               cruise never penalizes RUNNING unless 0.8-8 Hz is ALSO quiet!)
          2) Upgrade #2 (Asymmetric gyro gating):
             - When gyro > 0.15 rad/s or stepping, cap (ll_moving - ll_station) so user movement
               never falsifies AT_STATION or TUNNEL_STOPPED.
          3) Upgrade #3 (Anti-smooth-coasting freeze):
             - If hVec > coasting_hvec_thr (calm coasting/decel) or lacking recent braking + sustained
               silence, penalize TUNNEL_STOPPED so probability flows via CREEPING/RUNNING instead of freezing.
        """
        cfg = self.params.imu
        eff_low_move, eff_low_quiet, eff_high_move, eff_high_scale = self._effective_imu_thresholds(frame.effective_fs_hz)

        # Causal standstill quiet streak using adaptive moving threshold to avoid false reset on old-train HVAC hum
        if frame.band_low_rms <= eff_low_quiet and frame.horiz_vec_1s <= cfg.coasting_hvec_thr:
            self._eff_quiet_streak += 1
        elif frame.gyro_rms <= cfg.gyro_quiet_thr and (frame.band_low_rms > eff_low_move + 0.03 or frame.horiz_vec_1s > 0.20):
            self._eff_quiet_streak = 0
        else:
            self._eff_quiet_streak = max(0, self._eff_quiet_streak - 1)

        g = frame.gyro_rms
        step_mult = cfg.step_weight_mult if frame.has_step else 1.0

        # Continuous interference weights (12-30 Hz degrades much slower under hand motion)
        w_low = math.exp(-((g / cfg.gyro_scale_low) ** 2)) * step_mult
        w_high = math.exp(-((g / cfg.gyro_scale_high) ** 2)) * step_mult
        w_hvec = math.exp(-((g / cfg.gyro_scale_hvec) ** 2)) * step_mult

        # Monotonic feature scores with adaptive neutral deadzone [eff_low_quiet, eff_low_move]
        low_move = max(0.0, math.tanh((frame.band_low_rms - eff_low_move) / max(1e-6, cfg.low_scale_ms2)))
        low_quiet = max(0.0, math.tanh((eff_low_quiet - frame.band_low_rms) / max(1e-6, cfg.low_scale_ms2)))

        if frame.band_high_rms is not None:
            high_move = max(0.0, math.tanh((frame.band_high_rms - eff_high_move) / max(1e-6, eff_high_scale)))
        else:
            high_move = 0.0

        hvec_move = max(0.0, math.tanh((frame.horiz_vec_1s - cfg.hvec_move_mid_ms2) / max(1e-6, cfg.hvec_move_scale_ms2)))
        hvec_quiet = max(0.0, math.tanh((cfg.hvec_quiet_thr_ms2 - frame.horiz_vec_1s) / max(1e-6, cfg.hvec_quiet_scale_ms2)))

        # Aggregate moving & quiet evidence
        e_move = (
            cfg.w_low_move * w_low * low_move
            + cfg.w_high_move * w_high * high_move
            + cfg.w_hvec_move * w_hvec * hvec_move
        )
        # Quiet evidence: requires low 0.8-8 Hz, amplified when hVec is also near zero
        e_quiet = low_quiet * (cfg.w_quiet_base + cfg.w_quiet_hvec_bonus * hvec_quiet) * (0.25 if frame.has_step else 1.0)

        ll_run = e_move - 0.90 * e_quiet
        ll_station = e_quiet - 0.90 * e_move
        ll_tunnel_stop = e_quiet - 0.90 * e_move
        # CREEPING is intermediate: slightly below RUNNING when moving strongly, slightly below STOP when deeply quiet
        ll_creep = 0.45 * e_move + 0.15 * e_quiet - 0.20

        # Upgrade #2: Asymmetric gyro interference gating
        if g > cfg.gyro_quiet_thr or frame.has_step:
            best_moving = max(ll_run, ll_creep)
            # Under heavy gyro (>0.35) or walking steps, cap penalty even tighter
            cap_scale = 0.25 if frame.has_step else (0.50 if g > 0.35 else 1.0)
            cap = cfg.asymmetric_station_penalty_cap * cap_scale
            if ll_station < best_moving - cap:
                ll_station = best_moving - cap
            if ll_tunnel_stop < best_moving - cap:
                ll_tunnel_stop = best_moving - cap

        # Upgrade #3: Anti-smooth-coasting freeze
        # a) Active coasting/braking horizontal accel while calm -> NOT completely stopped in tunnel
        if frame.horiz_vec_1s > cfg.coasting_hvec_thr and g <= cfg.gyro_quiet_thr * 1.6:
            ll_tunnel_stop -= cfg.coasting_stop_penalty

        # b) Require recent braking deceleration or sustained complete silence before freezing TUNNEL_STOPPED
        has_brake_or_silence = (
            frame.recent_brake_hvec >= cfg.brake_hvec_thr
            or self._eff_quiet_streak >= cfg.quiet_streak_for_stop_s
        )
        if not has_brake_or_silence:
            ll_tunnel_stop -= cfg.no_brake_stop_penalty
            ll_creep += 0.22

        # Robust Outlier Clipping
        vals = (ll_station, ll_run, ll_creep, ll_tunnel_stop)
        vmax = max(vals)
        floor = vmax - cfg.max_frame_ll_span
        return (
            max(floor, ll_station),
            max(floor, ll_run),
            max(floor, ll_creep),
            max(floor, ll_tunnel_stop),
        )

    def _predict_step(
        self,
        frame: IMUFeatureFrame,
        ll_st: float,
        ll_run: float,
        loc_fix: Optional[PreprocessedLocationFix] = None,
    ) -> List[float]:
        """Exact mean-preserving sparse 1-second forward probability propagation."""
        tr = self.params.transition
        dt = self.params.grid.dt_s
        dwell_adv = min(1.0, dt / self.dwell_bin_s)

        # Launch boost requires BOTH clean horizontal acceleration AND active vibration above adaptive idle floor
        eff_low_move, _, eff_high_move, _ = self._effective_imu_thresholds(frame.effective_fs_hz)
        has_vib = (frame.band_low_rms >= eff_low_move) or (
            frame.band_high_rms is not None and frame.band_high_rms >= eff_high_move
        )
        clean_launch = (
            frame.gyro_rms <= 0.32
            and not frame.has_step
            and frame.horiz_vec_1s >= 0.30
            and has_vib
        )
        launch_mult = 1.0
        if clean_launch:
            launch_mult = min(tr.dwell_launch_boost_max, 1.0 + 3.5 * (frame.horiz_vec_1s - 0.22))

        # Conditional early-arrival docking gate: ONLY open when train appears quiet/stopped
        # (and never when GNSS confirms high speed >= 3 m/s!)
        gnss_fast = loc_fix is not None and loc_fix.is_gnss and loc_fix.speed_mps >= self.params.location.gnss_moving_speed_mps
        gnss_stopped = loc_fix is not None and loc_fix.is_gnss and (0.0 <= loc_fix.speed_mps <= self.params.location.gnss_stopped_speed_mps)
        dock_active = (not gnss_fast) and (gnss_stopped or (ll_st > ll_run + 0.15))

        stop_ready = (
            frame.recent_brake_hvec >= self.params.imu.brake_hvec_thr
            or self._eff_quiet_streak >= self.params.imu.quiet_streak_for_stop_s
        )
        p_c2s = tr.p_creep_to_stop * (1.8 if stop_ready else 0.45)
        p_r2s = tr.p_run_to_stop_direct * (1.6 if stop_ready else 0.35)

        nxt = [0.0] * self.n_states
        prob = self.prob

        # 1) Station states
        for s_idx in range(self.n_stations):
            s_ids = self.station_state_ids[s_idx]
            n_d = len(s_ids)
            hazards = self.dwell_base_hazard[s_idx]
            is_last = s_idx == self.n_stations - 1

            for d, sid in enumerate(s_ids):
                p = prob[sid]
                if p <= 1e-15:
                    continue
                if is_last:
                    d_next = min(n_d - 1, d + 1)
                    nxt[s_ids[d]] += p * (1.0 - dwell_adv)
                    nxt[s_ids[d_next]] += p * dwell_adv
                    continue

                h_base = hazards[d]
                if h_base <= 0.0:
                    h_dep = 0.0
                else:
                    tau = (d + 0.5) * self.dwell_bin_s
                    mult = launch_mult if tau >= tr.dwell_launch_min_tau_s else 1.0
                    h_dep = min(0.55, h_base * mult)

                p_stay = p * (1.0 - h_dep)
                p_dep = p * h_dep

                d_next = min(n_d - 1, d + 1)
                nxt[s_ids[d]] += p_stay * (1.0 - dwell_adv)
                nxt[s_ids[d_next]] += p_stay * dwell_adv

                if p_dep > 0.0:
                    nxt[self.seg_state_ids[s_idx][MODE_RUNNING][0]] += p_dep * 0.92
                    nxt[self.seg_state_ids[s_idx][MODE_CREEPING][0]] += p_dep * 0.08

        # 2) Segment states
        B = self.B
        for e_idx in range(self.n_segments):
            t_nom = max(20.0, self.seg_t_nom[e_idx])
            r_run = min(0.85, (B / t_nom) * dt)
            r_creep = min(0.65, r_run * tr.creep_speed_ratio)
            next_station_id = self.station_state_ids[e_idx + 1][0]

            run_ids = self.seg_state_ids[e_idx][MODE_RUNNING]
            crp_ids = self.seg_state_ids[e_idx][MODE_CREEPING]
            stp_ids = self.seg_state_ids[e_idx][MODE_TUNNEL_STOPPED]

            # RUNNING
            p_r_stay_mode = max(0.0, 1.0 - tr.p_run_to_creep - p_r2s)
            for b, sid in enumerate(run_ids):
                p = prob[sid]
                if p <= 1e-15:
                    continue
                nxt[crp_ids[b]] += p * tr.p_run_to_creep
                nxt[stp_ids[b]] += p * p_r2s

                pr = p * p_r_stay_mode
                dock = self.arrive_dock_rate[b] if dock_active else 0.0
                if dock > 0.0:
                    nxt[next_station_id] += pr * dock
                    pr *= (1.0 - dock)

                if b + 1 < B:
                    nxt[run_ids[b]] += pr * (1.0 - r_run)
                    nxt[run_ids[b + 1]] += pr * r_run
                else:
                    # Terminal bin: enter AT_STATION unless GNSS proves still fast away from station
                    arr_r = r_run * (0.25 if gnss_fast else 1.0)
                    nxt[run_ids[b]] += pr * (1.0 - arr_r)
                    nxt[next_station_id] += pr * arr_r

            # CREEPING (advances slowly, avoids false freeze during smooth coasting)
            p_c_stay_mode = max(0.0, 1.0 - tr.p_creep_to_run - p_c2s)
            for b, sid in enumerate(crp_ids):
                p = prob[sid]
                if p <= 1e-15:
                    continue
                nxt[run_ids[b]] += p * tr.p_creep_to_run
                nxt[stp_ids[b]] += p * p_c2s

                pc = p * p_c_stay_mode
                dock = min(0.35, self.arrive_dock_rate[b] * 1.4) if dock_active else 0.0
                if dock > 0.0:
                    nxt[next_station_id] += pc * dock
                    pc *= (1.0 - dock)

                if b + 1 < B:
                    nxt[crp_ids[b]] += pc * (1.0 - r_creep)
                    nxt[crp_ids[b + 1]] += pc * r_creep
                else:
                    arr_c = r_creep * (0.25 if gnss_fast else 1.0)
                    nxt[crp_ids[b]] += pc * (1.0 - arr_c)
                    nxt[next_station_id] += pc * arr_c

            # TUNNEL_STOPPED (true standstill freeze!)
            p_s_stay = max(0.0, 1.0 - tr.p_stop_to_creep - tr.p_stop_to_run)
            for b, sid in enumerate(stp_ids):
                p = prob[sid]
                if p <= 1e-15:
                    continue
                nxt[stp_ids[b]] += p * p_s_stay
                nxt[crp_ids[b]] += p * tr.p_stop_to_creep
                nxt[run_ids[b]] += p * tr.p_stop_to_run

        return nxt

    def _apply_location_update(self, pred_prob: List[float], fix: PreprocessedLocationFix) -> List[float]:
        """Truncated Gaussian 1D chainage + platform extent + GNSS speed + anti-backpull."""
        cfg = self.params.location
        prior_ch = sum(p * ch for p, ch in zip(pred_prob, self.state_chainage_m))

        # Upgrade #4: One-way anti-backpull constraint for speedless underground Wi-Fi fixes
        if cfg.anti_backpull_enabled and (not fix.is_gnss):
            if fix.route_chainage_m < prior_ch - cfg.anti_backpull_margin_m:
                self.loc_backpulls_blocked += 1
                return pred_prob

        # Temporal decorrelation weight for consecutive 1 Hz GNSS callbacks
        if self._last_loc_t_s is not None and fix.is_gnss:
            dt_loc = max(0.5, fix.t_s - self._last_loc_t_s)
            temp_weight = min(1.0, dt_loc / max(1.0, cfg.loc_decorrelation_s))
        else:
            temp_weight = 1.0
        self._last_loc_t_s = fix.t_s

        sigma = max(20.0, fix.effective_sigma_m)
        inv_2var = 0.5 / (sigma * sigma)
        max_span = (cfg.gnss_max_ll_span if fix.is_gnss else cfg.wifi_max_ll_span) * temp_weight
        plat_half = cfg.platform_half_len_m

        # GNSS speed consistency (prevents entering AT_STATION while moving at 15-30 km/h)
        gnss_moving = fix.is_gnss and fix.speed_mps >= cfg.gnss_moving_speed_mps
        gnss_stopped = fix.is_gnss and (0.0 <= fix.speed_mps <= cfg.gnss_stopped_speed_mps)
        spd_w = cfg.gnss_speed_ll_weight * temp_weight

        lls: List[float] = [0.0] * self.n_states
        best_ll = -1e18
        for sid in range(self.n_states):
            raw_diff = abs(self.state_chainage_m[sid] - fix.route_chainage_m)
            # Platform spatial extent: any fix within +/-platform_half_len_m of station centroid matches AT_STATION
            if self.state_kind[sid] == 0:
                eff_diff = max(0.0, raw_diff - plat_half)
            else:
                eff_diff = raw_diff
            ll = -(eff_diff * eff_diff) * inv_2var * temp_weight

            # Speed consistency term for valid GNSS fixes
            if gnss_moving:
                if self.state_kind[sid] == 0 or self.state_mode[sid] == MODE_TUNNEL_STOPPED:
                    ll -= spd_w
            elif gnss_stopped:
                if self.state_kind[sid] == 1 and self.state_mode[sid] == MODE_RUNNING:
                    ll -= spd_w

            lls[sid] = ll
            if ll > best_ll:
                best_ll = ll

        floor_ll = best_ll - max_span
        out = [0.0] * self.n_states
        for sid, p in enumerate(pred_prob):
            if p <= 1e-18:
                continue
            adj_ll = max(floor_ll, lls[sid]) - best_ll
            out[sid] = p * math.exp(adj_ll)

        self.loc_updates_applied += 1
        return out

    def step(
        self,
        frame: IMUFeatureFrame,
        loc_fix: Optional[PreprocessedLocationFix] = None,
    ) -> None:
        ll_st, ll_run, ll_crp, ll_stp = self._compute_imu_mode_logliks(frame)
        pred = self._predict_step(frame, ll_st=ll_st, ll_run=ll_run, loc_fix=loc_fix if self.use_location else None)

        mmax = max(ll_st, ll_run, ll_crp, ll_stp)
        st_w = math.exp(ll_st - mmax)
        mode_w = (
            math.exp(ll_run - mmax),
            math.exp(ll_crp - mmax),
            math.exp(ll_stp - mmax),
        )

        updated = [0.0] * self.n_states
        for sid, p in enumerate(pred):
            if p <= 1e-18:
                continue
            if self.state_kind[sid] == 0:
                updated[sid] = p * st_w
            else:
                updated[sid] = p * mode_w[self.state_mode[sid]]

        if self.use_location and loc_fix is not None:
            updated = self._apply_location_update(updated, loc_fix)

        total = sum(updated)
        if total > 1e-18:
            inv = 1.0 / total
            self.prob = [p * inv for p in updated]
        else:
            pt = sum(pred)
            if pt > 1e-18:
                self.prob = [p / pt for p in pred]

        # Strictly causal idle-floor update AFTER belief update at time t (affects t+1 onward only)
        self._update_causal_idle_floor(frame)

    def target_probabilities(self, target_station_idx: int) -> Tuple[float, float]:
        """Return (p_node_b, tail_risk) for downstream target station index k >= 1."""
        p_node_b = 0.0
        p_imminent_prev_station = 0.0
        prev_idx = target_station_idx - 1
        warn_eta = self.params.trigger.warn_eta_s
        seg_t_nom = self.seg_t_nom[prev_idx] if 0 <= prev_idx < self.n_segments else 999.0

        for sid, p in enumerate(self.prob):
            if p <= 1e-15:
                continue
            kind = self.state_kind[sid]
            node = self.state_node[sid]
            if kind == 0:
                if node >= target_station_idx:
                    p_node_b += p
                elif node == prev_idx and seg_t_nom <= warn_eta:
                    tau = (self.state_bin[sid] + 0.5) * self.dwell_bin_s
                    rem_dwell = max(0.0, self.station_dwell_nom[prev_idx] - tau)
                    if rem_dwell + seg_t_nom <= warn_eta:
                        p_imminent_prev_station += p
            else:
                if node >= prev_idx:
                    p_node_b += p

        return p_node_b, min(1.0, p_node_b + p_imminent_prev_station)

    def mode_probabilities(self) -> Dict[str, float]:
        out = {"AT_STATION": 0.0, "RUNNING": 0.0, "CREEPING": 0.0, "TUNNEL_STOPPED": 0.0}
        for sid, p in enumerate(self.prob):
            if self.state_kind[sid] == 0:
                out["AT_STATION"] += p
            else:
                out[MODE_NAMES[self.state_mode[sid]]] += p
        return out


# ---------------------------------------------------------------------------
# 5. Unified Node B Strong Trigger & Tail-Risk Escalation Simulator
# ---------------------------------------------------------------------------

@dataclass
class TargetTriggerResult:
    target_station: str
    target_idx: int
    prev_station: str
    is_short_segment: bool
    gt_prev_depart_s: float
    gt_target_stop_s: float
    gt_prev2_depart_s: Optional[float]
    gt_prev_stop_s: Optional[float]
    light_trigger_s: Optional[float]
    strong_trigger_s: Optional[float]
    escalated_from_light: bool
    trigger_mode: str  # "strong_direct" | "strong_after_light" | "escalated_from_light" | "missed"
    node_b_delay_s: Optional[float]
    t_lead_s: Optional[float]
    missed: bool
    t_lead_pass: bool
    node_b_hit: bool
    early_2stop_light: bool


class AlertTriggerTracker:
    """Tracks unified Node B strong trigger & tail-risk light alert escalation for one target station."""

    def __init__(self, target_idx: int, cfg: TriggerConfig) -> None:
        self.target_idx = target_idx
        self.cfg = cfg
        self.light_sustain_count = 0
        self.light_trigger_s: Optional[float] = None
        self.strong_trigger_s: Optional[float] = None
        self.escalated_from_light = False
        self.trigger_mode = "missed"

    def update(self, t_s: float, p_node_b: float, tail_risk: float) -> None:
        if self.strong_trigger_s is not None:
            return

        if p_node_b >= self.cfg.strong_threshold:
            self.strong_trigger_s = t_s
            self.trigger_mode = "strong_after_light" if self.light_trigger_s is not None else "strong_direct"
            return

        if self.light_trigger_s is None:
            if tail_risk >= self.cfg.light_threshold:
                self.light_sustain_count += 1
                if self.light_sustain_count >= self.cfg.light_sustain_s:
                    self.light_trigger_s = t_s
            else:
                self.light_sustain_count = 0
        else:
            if (t_s - self.light_trigger_s) >= self.cfg.light_escalation_s:
                self.strong_trigger_s = t_s
                self.escalated_from_light = True
                self.trigger_mode = "escalated_from_light"


def build_target_metrics(
    route: DirectedRoute,
    target_idx: int,
    gt_events_by_station: Dict[str, Dict[str, float]],
    light_s: Optional[float],
    strong_s: Optional[float],
    escalated: bool,
    trigger_mode: str,
) -> TargetTriggerResult:
    target_st = route.stations[target_idx]["name"]
    prev_st = route.stations[target_idx - 1]["name"]
    prev2_st = route.stations[target_idx - 2]["name"] if target_idx >= 2 else None
    seg = route.segments[target_idx - 1]
    is_short = bool(seg.get("is_short_segment", False))

    gt_prev_dep = gt_events_by_station[prev_st]["depart"]
    gt_tgt_stop = gt_events_by_station[target_st]["stop"]
    gt_prev_stop = gt_events_by_station.get(prev_st, {}).get("stop")
    gt_prev2_dep = gt_events_by_station.get(prev2_st, {}).get("depart") if prev2_st else None

    if strong_s is not None:
        delay = strong_s - gt_prev_dep
        t_lead = gt_tgt_stop - strong_s
        missed = t_lead < 30.0
        lead_req = 45.0 if is_short else 60.0
        t_lead_pass = (not missed) and (t_lead >= lead_req)
        node_b_hit = -5.0 <= delay <= 15.0
    else:
        delay = None
        t_lead = None
        missed = True
        t_lead_pass = False
        node_b_hit = False

    early_2stop = False
    if light_s is not None:
        if gt_prev2_dep is not None and light_s < gt_prev2_dep:
            early_2stop = True
        elif gt_prev_stop is not None and light_s < gt_prev_stop - 15.0:
            early_2stop = True

    return TargetTriggerResult(
        target_station=target_st,
        target_idx=target_idx,
        prev_station=prev_st,
        is_short_segment=is_short,
        gt_prev_depart_s=gt_prev_dep,
        gt_target_stop_s=gt_tgt_stop,
        gt_prev2_depart_s=gt_prev2_dep,
        gt_prev_stop_s=gt_prev_stop,
        light_trigger_s=light_s,
        strong_trigger_s=strong_s,
        escalated_from_light=escalated,
        trigger_mode=trigger_mode if not missed else "missed",
        node_b_delay_s=delay,
        t_lead_s=t_lead,
        missed=missed,
        t_lead_pass=t_lead_pass,
        node_b_hit=node_b_hit,
        early_2stop_light=early_2stop,
    )


# ---------------------------------------------------------------------------
# 6. High-Level Replay Entrypoints (HSMM + Pure Timetable Baseline)
# ---------------------------------------------------------------------------

def run_hsmm_replay(
    route: DirectedRoute,
    period: str,
    imu_frames: List[IMUFeatureFrame],
    loc_fixes: List[PreprocessedLocationFix],
    start_depart_s: float,
    gt_events_by_station: Dict[str, Dict[str, float]],
    params: HSMMParams,
    use_location: bool = True,
    target_indices: Optional[List[int]] = None,
    record_trace: bool = False,
) -> Tuple[List[TargetTriggerResult], Dict[str, Any]]:
    if target_indices is None:
        target_indices = list(range(2, len(route.stations)))

    filt = OnlineHSMMFilter(route=route, period=period, params=params, use_location=use_location)
    filt.initialize_at_departure(0)

    trackers = {k: AlertTriggerTracker(k, params.trigger) for k in target_indices}

    active_frames = [f for f in imu_frames if f.t_s >= start_depart_s]
    loc_idx = 0
    while loc_idx < len(loc_fixes) and loc_fixes[loc_idx].t_s < start_depart_s:
        loc_idx += 1

    dt = params.grid.dt_s
    high_interf_frames = 0
    trace: List[Dict[str, Any]] = []
    for frame in active_frames:
        if frame.interference_high:
            high_interf_frames += 1

        matched_fix: Optional[PreprocessedLocationFix] = None
        while loc_idx < len(loc_fixes) and loc_fixes[loc_idx].t_s <= frame.t_s:
            cand = loc_fixes[loc_idx]
            loc_idx += 1
            if frame.t_s - cand.t_s <= dt * 1.5:
                if matched_fix is None or cand.effective_sigma_m < matched_fix.effective_sigma_m:
                    matched_fix = cand

        filt.step(frame, loc_fix=matched_fix)

        target_probs: Dict[int, Tuple[float, float]] = {}
        for k, trk in trackers.items():
            p_b, tail = filt.target_probabilities(k)
            trk.update(frame.t_s, p_b, tail)
            if record_trace:
                target_probs[k] = (p_b, tail)
        if record_trace:
            mp = filt.mode_probabilities()
            trace.append(
                {
                    "t_s": round(frame.t_s, 3),
                    "expected_chainage_m": round(filt.expected_chainage_m(), 2),
                    "p_at_station": round(mp["AT_STATION"], 5),
                    "p_running": round(mp["RUNNING"], 5),
                    "p_creeping": round(mp["CREEPING"], 5),
                    "p_tunnel_stopped": round(mp["TUNNEL_STOPPED"], 5),
                    "targets": {
                        str(k): [round(v[0], 5), round(v[1], 5)] for k, v in target_probs.items()
                    },
                }
            )

    results: List[TargetTriggerResult] = []
    for k in target_indices:
        trk = trackers[k]
        results.append(
            build_target_metrics(
                route=route,
                target_idx=k,
                gt_events_by_station=gt_events_by_station,
                light_s=trk.light_trigger_s,
                strong_s=trk.strong_trigger_s,
                escalated=trk.escalated_from_light,
                trigger_mode=trk.trigger_mode,
            )
        )

    diag: Dict[str, Any] = {
        "frames_processed": len(active_frames),
        "high_interference_ratio": round(high_interf_frames / len(active_frames), 4) if active_frames else 0.0,
        "loc_updates_applied": filt.loc_updates_applied,
        "loc_backpulls_blocked": filt.loc_backpulls_blocked,
        "adaptive_idle": filt.adaptive_idle_summary(),
    }
    if record_trace:
        diag["trace"] = trace
    return results, diag


def run_timetable_baseline(
    route: DirectedRoute,
    period: str,
    start_depart_s: float,
    gt_events_by_station: Dict[str, Dict[str, float]],
    target_indices: Optional[List[int]] = None,
) -> List[TargetTriggerResult]:
    if target_indices is None:
        target_indices = list(range(2, len(route.stations)))

    nom_key = "peak_nominal" if period == "peak" else "offpeak_nominal"
    pred_depart: Dict[int, float] = {0: start_depart_s}
    cur_t = start_depart_s
    for e_idx, seg in enumerate(route.segments):
        cur_t += float(seg["run_time_s"][nom_key])
        next_st = route.stations[e_idx + 1]
        cur_t += float(next_st["dwell_s"][nom_key])
        pred_depart[e_idx + 1] = cur_t

    results: List[TargetTriggerResult] = []
    for k in target_indices:
        trig_s = pred_depart[k - 1]
        results.append(
            build_target_metrics(
                route=route,
                target_idx=k,
                gt_events_by_station=gt_events_by_station,
                light_s=None,
                strong_s=trig_s,
                escalated=False,
                trigger_mode="strong_direct",
            )
        )
    return results
