#!/usr/bin/env python3
"""T4.1 Coordinate System & Geometry Verifier for topology_shanghai_poc.json.

Verifies:
1. All active stations use WGS-84 within Shanghai bounding box;
2. Consecutive station Haversine distances agree with official track chainage (catches any ~480m GCJ-02 jump);
3. Cross-line transfer platform distances (人民广场, 上海火车站, 虹口足球场) are physically consistent;
4. Live WGS-84 validation against M2 P5 field log (Hongkou Football Stadium L8 entrance), proving zero ~480m GCJ-02 shift.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from geo_topology import (
    MetroTopology,
    haversine_m,
    latlon_to_local_xy_m,
    wgs84_to_gcj02,
)

SHANGHAI_LAT_RANGE = (30.7, 31.6)
SHANGHAI_LON_RANGE = (121.0, 122.0)


def load_loc_points(log_path: Path) -> List[dict]:
    locs: List[dict] = []
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("type") == "loc":
                locs.append(obj)
    return locs


def verify_topology(
    topo: MetroTopology,
    p5_log: Optional[Path] = None,
    expected_station: str = "虹口足球场",
    expected_line: str = "L8",
) -> Tuple[bool, List[str]]:
    ok = True
    warnings: List[str] = []

    print("=" * 72)
    print(f"Shanghai Metro WGS-84 Topology Verification ({topo.source_path})")
    print(f"coord_sys={topo.data.get('coord_sys')} | active_lines={topo.active_line_ids()}")
    print("=" * 72)

    # 1. Bounding box & segment track/straight-line ratio check
    print("\n[1] Station Bounding Box & Inter-Station Geometry Check")
    for lid in topo.active_line_ids():
        line_obj = topo.lines[lid]
        stations = line_obj["stations"]
        segments = line_obj["segments"]
        print(f"\n  Line {lid}: {line_obj['name']} ({len(stations)} stations, {len(segments)} segments)")

        for st in stations:
            lat, lon = st["lat"], st["lon"]
            in_box = (
                SHANGHAI_LAT_RANGE[0] <= lat <= SHANGHAI_LAT_RANGE[1]
                and SHANGHAI_LON_RANGE[0] <= lon <= SHANGHAI_LON_RANGE[1]
            )
            if not in_box:
                ok = False
                warnings.append(f"OUT_OF_BOUNDS: {st['station_id']} ({lat}, {lon})")
            if st.get("is_major_transfer") and st["dwell_s"]["max_s"] < 90:
                ok = False
                warnings.append(f"MAJOR_TRANSFER_DWELL_CAP: {st['station_id']} max_s < 90")

        if len(segments) != len(stations) - 1:
            ok = False
            warnings.append(f"SEGMENT_COUNT_MISMATCH on {lid}")
            continue

        for i, seg in enumerate(segments):
            s_a, s_b = stations[i], stations[i + 1]
            straight_m = haversine_m(s_a["lat"], s_a["lon"], s_b["lat"], s_b["lon"])
            poly_m = topo.get_segment_polyline_length_m(lid, i) or straight_m
            track_m = float(seg["distance_m"])
            ratio = track_m / straight_m if straight_m > 0 else 0.0
            poly_ratio = track_m / poly_m if poly_m > 0 else 0.0
            wp_count = len(seg.get("waypoints", []))
            short_tag = " [SHORT<100s]" if seg.get("is_short_segment") else ""
            shared_tag = f" [SHARED:{'/'.join(seg.get('shared_lines', []))}]" if len(seg.get("shared_lines", [])) > 1 else ""
            portal_tag = f" [PORTAL:{seg['morphology_transition']}]" if seg.get("morphology_transition") else ""
            wp_tag = f" [WP:{wp_count} poly={poly_m:.0f}m pr={poly_ratio:.3f}]" if wp_count > 0 else ""
            status = "OK"
            if not (0.90 <= ratio <= 1.30):
                status = "WARN"
                ok = False
                warnings.append(
                    f"RATIO_ANOMALY {seg['segment_id']}: track={track_m:.0f}m, straight={straight_m:.1f}m, ratio={ratio:.3f}"
                )
            if wp_count > 0 and not (0.85 <= poly_ratio <= 1.15):
                status = "WARN"
                ok = False
                warnings.append(
                    f"POLY_RATIO_ANOMALY {seg['segment_id']}: track={track_m:.0f}m, poly={poly_m:.1f}m, poly_ratio={poly_ratio:.3f}"
                )
            print(
                f"    {s_a['name']} <-> {s_b['name']}: "
                f"straight={straight_m:6.1f}m | track={track_m:5.0f}m | ratio={ratio:.3f} | "
                f"{seg['morphology']:11s} | run={seg['run_time_s']['offpeak_nominal']}/{seg['run_time_s']['peak_nominal']}s"
                f"{short_tag}{shared_tag}{portal_tag}{wp_tag} [{status}]"
            )

    # 2. Cross-line transfer platform consistency
    print("\n[2] Cross-Line Transfer Platform Consistency (Anti-GCJ-02 Split Check)")
    transfer_pairs = [
        ("人民广场", "L1", "L8", 220.0),
        ("人民广场", "L1", "L2", 200.0),
        ("人民广场", "L2", "L8", 220.0),
        ("上海火车站", "L1", "L34", 380.0),
        ("虹口足球场", "L34", "L8", 200.0),
        ("中山公园", "L34", "L2", 200.0),
        ("曲阜路", "L8", "L12", 150.0),
        ("汉中路", "L1", "L12", 150.0),
        ("南京西路", "L2", "L12", 150.0),
        ("陕西南路", "L1", "L12", 220.0),
    ]
    for name, l_a, l_b, max_expected_m in transfer_pairs:
        st_a = topo.get_station(l_a, name)
        st_b = topo.get_station(l_b, name)
        if not st_a or not st_b:
            ok = False
            warnings.append(f"MISSING_TRANSFER_STATION: {name} ({l_a}/{l_b})")
            continue
        dist_m = haversine_m(st_a["lat"], st_a["lon"], st_b["lat"], st_b["lon"])
        de, dn = latlon_to_local_xy_m(st_b["lat"], st_b["lon"], st_a["lat"], st_a["lon"])
        status = "OK" if dist_m <= max_expected_m else "FAIL"
        if dist_m > max_expected_m:
            ok = False
            warnings.append(f"TRANSFER_SPLIT_TOO_LARGE: {name} {l_a}<->{l_b} = {dist_m:.1f}m")
        print(
            f"    {name}: {l_a} <-> {l_b} = {dist_m:5.1f}m (dE={de:+6.1f}m, dN={dn:+6.1f}m, limit<={max_expected_m:.0f}m) [{status}]"
        )

    # 3. Placeholder lines check
    placeholders = [
        lid for lid, obj in topo.lines.items() if obj.get("status") == "placeholder"
    ]
    print(f"\n[3] Reserved Extension Lines: {placeholders}")

    # 4. Field P5 WGS-84 log verification
    if p5_log is not None:
        print(f"\n[4] Field P5 WGS-84 Log Verification: {p5_log.name}")
        if not p5_log.exists():
            ok = False
            warnings.append(f"P5_LOG_NOT_FOUND: {p5_log}")
        else:
            locs = load_loc_points(p5_log)
            if not locs:
                ok = False
                warnings.append(f"P5_NO_LOC_EVENTS: {p5_log}")
            else:
                med_lat = statistics.median(x["lat"] for x in locs)
                med_lon = statistics.median(x["lon"] for x in locs)
                med_hacc = statistics.median(x["hAcc"] for x in locs)
                min_hacc = min(x["hAcc"] for x in locs)

                st_l8 = topo.get_station(expected_line, expected_station)
                st_l34 = topo.get_station("L34", expected_station)
                assert st_l8 is not None and st_l34 is not None

                proj_l8 = topo.project_point(expected_line, med_lat, med_lon)
                proj_l34 = topo.project_point("L34", med_lat, med_lon)

                dist_l8 = haversine_m(med_lat, med_lon, st_l8["lat"], st_l8["lon"])
                de8, dn8 = latlon_to_local_xy_m(med_lat, med_lon, st_l8["lat"], st_l8["lon"])
                dist_l34 = haversine_m(med_lat, med_lon, st_l34["lat"], st_l34["lon"])
                de34, dn34 = latlon_to_local_xy_m(med_lat, med_lon, st_l34["lat"], st_l34["lon"])

                # Counterfactual GCJ-02 contamination distance
                gcj_lat, gcj_lon = wgs84_to_gcj02(st_l8["lat"], st_l8["lon"])
                dist_if_gcj02 = haversine_m(med_lat, med_lon, gcj_lat, gcj_lon)

                # Per-fix distribution on L8
                fix_dists_2d = [haversine_m(x["lat"], x["lon"], st_l8["lat"], st_l8["lon"]) for x in locs]
                fix_projs = [topo.project_point(expected_line, x["lat"], x["lon"]) for x in locs]
                med_along = statistics.median(p.nearest_station_along_m for p in fix_projs)
                med_cross = statistics.median(p.cross_track_m for p in fix_projs)
                within_150 = sum(1 for p in fix_projs if p.nearest_station_along_m < 150.0 and p.cross_track_m < 150.0)

                p5_pass = dist_l8 < 150.0 and dist_if_gcj02 > 350.0
                if not p5_pass:
                    ok = False
                    warnings.append(
                        f"P5_PROJECTION_FAIL: dist_l8={dist_l8:.1f}m, dist_if_gcj02={dist_if_gcj02:.1f}m"
                    )

                print(f"    P5 fixes         : n={len(locs)}, median WGS-84=({med_lat:.6f}, {med_lon:.6f}), hAcc med={med_hacc:.1f}m (min={min_hacc:.1f}m)")
                print(f"    vs {expected_line} {expected_station} : 2D={dist_l8:.1f}m (dE={de8:+.1f}m, dN={dn8:+.1f}m) | 1D along={proj_l8.nearest_station_along_m:.1f}m | cross-track={proj_l8.cross_track_m:.1f}m")
                print(f"    vs L34 {expected_station}: 2D={dist_l34:.1f}m (dE={de34:+.1f}m, dN={dn34:+.1f}m) | 1D along={proj_l34.nearest_station_along_m:.1f}m | cross-track={proj_l34.cross_track_m:.1f}m")
                print(f"    All-fix L8 stats : 2D med={statistics.median(fix_dists_2d):.1f}m, 1D along med={med_along:.1f}m, cross med={med_cross:.1f}m, <150m hit={within_150}/{len(locs)} ({within_150/len(locs)*100:.1f}%)")
                print(f"    GCJ-02 counterfact: if station were GCJ-02 ({gcj_lat:.6f}, {gcj_lon:.6f}) -> error would jump to {dist_if_gcj02:.1f}m!")
                print(f"    P5 WGS-84 verdict: {'PASS (confirmed WGS-84, zero ~480m GCJ-02 shift)' if p5_pass else 'FAIL'}")

    print("\n" + "=" * 72)
    if ok:
        print("OVERALL VERDICT: PASS (All WGS-84 geometry & coordinate checks passed)")
    else:
        print("OVERALL VERDICT: FAIL")
        for w in warnings:
            print(f"  - {w}")
    print("=" * 72)
    return ok, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Shanghai Metro WGS-84 topology seed.")
    parser.add_argument(
        "--topology",
        type=Path,
        default=Path(__file__).resolve().parent / "topology_shanghai_poc.json",
        help="Path to topology_shanghai_poc.json",
    )
    parser.add_argument(
        "--p5-log",
        type=Path,
        default=None,
        help="Optional path to P5 preflight JSONL log for live WGS-84 projection check",
    )
    parser.add_argument("--station", default="虹口足球场", help="Expected station name for P5 log")
    parser.add_argument("--line", default="L8", help="Expected line ID for P5 log")
    args = parser.parse_args()

    p5_path = args.p5_log
    if p5_path is None:
        default_p5 = (
            Path(__file__).resolve().parents[1]
            / "data"
            / "raw"
            / "trip_20261228_1452_ios_preflight_modeA_pocket.jsonl"
        )
        if default_p5.exists():
            p5_path = default_p5

    topo = MetroTopology.load(args.topology)
    ok, _ = verify_topology(topo, p5_log=p5_path, expected_station=args.station, expected_line=args.line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
