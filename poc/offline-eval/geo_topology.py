#!/usr/bin/env python3
"""Zero-dependency WGS-84 geometry and 1D subway topology helpers for Phase 0 offline evaluation."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

EARTH_RADIUS_M = 6371000.0
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS-84 coordinates."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def latlon_to_local_xy_m(
    lat: float, lon: float, ref_lat: float, ref_lon: float
) -> Tuple[float, float]:
    """Local tangent-plane (east_m, north_m) approximation accurate to <0.1% at city scale."""
    lat_rad = math.radians(ref_lat)
    north_m = math.radians(lat - ref_lat) * EARTH_RADIUS_M
    east_m = math.radians(lon - ref_lon) * EARTH_RADIUS_M * math.cos(lat_rad)
    return east_m, north_m


def _gcj_transform_lat(x: float, y: float) -> float:
    r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    r += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return r


def _gcj_transform_lon(x: float, y: float) -> float:
    r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return r


def wgs84_to_gcj02(lat: float, lon: float) -> Tuple[float, float]:
    """Convert WGS-84 to GCJ-02 (used solely to detect ~480m GCJ-02 contamination in Shanghai)."""
    dlat = _gcj_transform_lat(lon - 105.0, lat - 35.0)
    dlon = _gcj_transform_lon(lon - 105.0, lat - 35.0)
    radlat = math.radians(lat)
    magic = 1.0 - _GCJ_EE * (math.sin(radlat) ** 2)
    sqrt_magic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1.0 - _GCJ_EE)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (_GCJ_A / sqrt_magic * math.cos(radlat) * math.pi)
    return lat + dlat, lon + dlon


def gcj02_to_wgs84(lat: float, lon: float, iterations: int = 10) -> Tuple[float, float]:
    """Iterative inverse conversion from GCJ-02 to WGS-84 (<0.01m precision)."""
    w_lat, w_lon = lat, lon
    for _ in range(iterations):
        g_lat, g_lon = wgs84_to_gcj02(w_lat, w_lon)
        w_lat -= g_lat - lat
        w_lon -= g_lon - lon
    return w_lat, w_lon


@dataclass
class ProjectionResult:
    line_id: str
    chainage_m: float
    cross_track_m: float
    signed_cross_track_m: float
    segment_index: int
    segment_from: str
    segment_to: str
    segment_frac: float
    segment_morphology: str
    nearest_station_name: str
    nearest_station_dist_2d_m: float
    nearest_station_along_m: float


class MetroTopology:
    """In-memory representation of topology_shanghai_poc.json with 1D track projection."""

    def __init__(self, data: Dict[str, Any], source_path: Optional[Path] = None) -> None:
        if data.get("coord_sys") != "WGS-84":
            raise ValueError(f"Unsupported coord_sys: {data.get('coord_sys')} (expected WGS-84)")
        self.data = data
        self.source_path = source_path
        self.lines: Dict[str, Dict[str, Any]] = data.get("lines", {})
        self._alias_map: Dict[str, str] = {}
        self._station_chainage: Dict[str, Dict[str, float]] = {}
        self._line_ref: Dict[str, Tuple[float, float]] = {}
        self._line_xy: Dict[str, List[Tuple[float, float]]] = {}

        for line_id, line_obj in self.lines.items():
            self._alias_map[line_id.upper()] = line_id
            for alias in line_obj.get("aliases", []):
                self._alias_map[str(alias).upper()] = line_id

            stations = line_obj.get("stations", [])
            segments = line_obj.get("segments", [])
            if not stations:
                continue

            ref_lat = sum(s["lat"] for s in stations) / len(stations)
            ref_lon = sum(s["lon"] for s in stations) / len(stations)
            self._line_ref[line_id] = (ref_lat, ref_lon)
            self._line_xy[line_id] = [
                latlon_to_local_xy_m(s["lat"], s["lon"], ref_lat, ref_lon) for s in stations
            ]

            chainage: Dict[str, float] = {stations[0]["name"]: 0.0}
            cum = 0.0
            for idx, seg in enumerate(segments):
                cum += float(seg["distance_m"])
                if idx + 1 < len(stations):
                    chainage[stations[idx + 1]["name"]] = cum
            self._station_chainage[line_id] = chainage

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "MetroTopology":
        if path is None:
            path = Path(__file__).resolve().parent / "topology_shanghai_poc.json"
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(data=data, source_path=path)

    def resolve_line_id(self, line_hint: Optional[str]) -> Optional[str]:
        if not line_hint:
            return None
        key = str(line_hint).strip().upper()
        line_id = self._alias_map.get(key)
        if line_id and self.lines[line_id].get("stations"):
            return line_id
        return None

    def active_line_ids(self) -> List[str]:
        return [
            lid for lid, obj in self.lines.items() if obj.get("status") == "active_poc" and obj.get("stations")
        ]

    def get_station(self, line_id: str, station_name: str) -> Optional[Dict[str, Any]]:
        resolved = self.resolve_line_id(line_id)
        if not resolved:
            return None
        for st in self.lines[resolved]["stations"]:
            if st["name"] == station_name:
                return st
        return None

    def get_station_chainage_m(self, line_id: str, station_name: str) -> Optional[float]:
        resolved = self.resolve_line_id(line_id)
        if not resolved:
            return None
        return self._station_chainage.get(resolved, {}).get(station_name)

    def project_point(self, line_id: str, lat: float, lon: float) -> ProjectionResult:
        """Project a WGS-84 point onto the piecewise-linear 1D track of a given line."""
        resolved = self.resolve_line_id(line_id)
        if not resolved:
            raise KeyError(f"Line '{line_id}' not active in topology")

        line_obj = self.lines[resolved]
        stations = line_obj["stations"]
        segments = line_obj["segments"]
        ref_lat, ref_lon = self._line_ref[resolved]
        pts = self._line_xy[resolved]
        px, py = latlon_to_local_xy_m(lat, lon, ref_lat, ref_lon)

        best_dist = float("inf")
        best_signed = 0.0
        best_seg_idx = 0
        best_t = 0.0

        for idx in range(len(pts) - 1):
            ax, ay = pts[idx]
            bx, by = pts[idx + 1]
            vx, vy = bx - ax, by - ay
            seg_len_sq = vx * vx + vy * vy
            if seg_len_sq <= 1e-9:
                t = 0.0
            else:
                t = ((px - ax) * vx + (py - ay) * vy) / seg_len_sq
                t = max(0.0, min(1.0, t))
            qx = ax + t * vx
            qy = ay + t * vy
            dx = px - qx
            dy = py - qy
            dist = math.hypot(dx, dy)
            if dist < best_dist:
                best_dist = dist
                best_seg_idx = idx
                best_t = t
                # Cross product sign: positive = left of forward track direction
                cross = vx * (py - ay) - vy * (px - ax)
                best_signed = dist if cross >= 0 else -dist

        seg = segments[best_seg_idx]
        s0 = self._station_chainage[resolved][stations[best_seg_idx]["name"]]
        chainage_m = s0 + best_t * float(seg["distance_m"])

        # Nearest station (2D Haversine and 1D along-track)
        nearest_st = None
        nearest_2d = float("inf")
        for st in stations:
            d2 = haversine_m(lat, lon, st["lat"], st["lon"])
            if d2 < nearest_2d:
                nearest_2d = d2
                nearest_st = st
        assert nearest_st is not None
        st_chainage = self._station_chainage[resolved][nearest_st["name"]]
        along_err = abs(chainage_m - st_chainage)

        return ProjectionResult(
            line_id=resolved,
            chainage_m=chainage_m,
            cross_track_m=best_dist,
            signed_cross_track_m=best_signed,
            segment_index=best_seg_idx,
            segment_from=seg["from_station"],
            segment_to=seg["to_station"],
            segment_frac=best_t,
            segment_morphology=seg["morphology"],
            nearest_station_name=nearest_st["name"],
            nearest_station_dist_2d_m=nearest_2d,
            nearest_station_along_m=along_err,
        )

    def infer_nearest_line(self, lat: float, lon: float) -> Optional[ProjectionResult]:
        """Find the active line with minimum cross-track distance (tie-break by 2D nearest station)."""
        best: Optional[ProjectionResult] = None
        for lid in self.active_line_ids():
            proj = self.project_point(lid, lat, lon)
            if best is None or (
                proj.nearest_station_dist_2d_m,
                proj.cross_track_m,
            ) < (
                best.nearest_station_dist_2d_m,
                best.cross_track_m,
            ):
                best = proj
        return best
