#!/usr/bin/env python3
"""PRIORITY-X rule-based priority engine and priority queue.

The sender engine is the sole authority for P0/P1/P2 decisions. The dashboard
only creates simulated sensor events and displays the returned classification.
"""
from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2}
MAX_ESP32_TEXT_BYTES = 179


@dataclass
class Classification:
    priority: str
    label: str
    reasons: list[str]
    provisional: bool = False
    do_not_enter: bool = False


@dataclass(order=True)
class QueueItem:
    rank: int
    sequence: int
    priority: str = field(compare=False)
    node_id: str = field(compare=False)
    summary: str = field(compare=False)
    transport_text: str = field(compare=False)
    classification: Optional[Classification] = field(default=None, compare=False)


def num(value: Any) -> Optional[float]:
    """Convert finite numeric values; reject booleans and invalid values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def flag(data: dict[str, Any], key: str) -> bool:
    return data.get(key) is True


def node_name(value: Any) -> str:
    text = "".join(
        char for char in str(value or "UNKNOWN").strip()
        if char.isalnum() or char in "-_"
    )
    return (text or "UNKNOWN")[:20]


class PriorityEngine:
    """Classifies events, retains unresolved P0s, and maintains a priority heap."""

    def __init__(self, state_file: Path | str = "active_p0_incidents.json"):
        self.state_file = Path(state_file)
        self.active_p0 = self._load_state()
        self.queue: list[QueueItem] = []
        self.sequence = 0

    def _load_state(self) -> dict[str, list[str]]:
        try:
            loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                return {}
            return {
                str(node): [str(reason) for reason in reasons]
                for node, reasons in loaded.items()
                if isinstance(reasons, list)
            }
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_state(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(
            json.dumps(self.active_p0, indent=2), encoding="utf-8"
        )

    def resolve_incident(self, node_id: str) -> bool:
        """Resolve a node's latched P0 incident. Returns False if none exists."""
        node = node_name(node_id)
        if node not in self.active_p0:
            return False
        del self.active_p0[node]
        self._save_state()
        return True

    def classify(self, data: dict[str, Any]) -> Classification:
        """Return a priority from validated sensor data and cumulative context.

        Direct, established P0 triggers always override lower priorities.
        Cumulative risk uses independent domains to avoid counting correlated
        inputs (rainfall + duration, or drainage ratio + blockage) twice.

        The prototype D x V and cumulative-P0 combination thresholds are
        explicit engineering heuristics and require field validation.
        """
        node = node_name(data.get("node_id"))
        p0: list[str] = []
        p1: list[str] = []
        p2: list[str] = []
        provisional = False
        do_not_enter = False

        # 1. Sensor quality / freshness.
        age = num(data.get("sensor_last_sample_age_s"))
        if age is None or age < 0:
            p1.append("missing_or_invalid_sensor_sample_age")
        elif age > 300:
            p1.append("sensor_failed_no_sample_over_300s")
        elif age > 120:
            p1.append("sensor_stale_over_120s")

        self_test_failed = flag(data, "sensor_self_test_failed")
        if self_test_failed:
            p1.append("sensor_self_test_failed")
        fresh = age is not None and 0 <= age <= 120 and not self_test_failed

        # 2. Validate depth readings. Never average away one dangerous valid value.
        readings = data.get("water_depth_readings_cm")
        if readings is None:
            single = data.get("water_depth_cm")
            readings = [] if single is None else [single]
        elif not isinstance(readings, list):
            readings = [readings]

        valid_depths: list[float] = []
        invalid_depth_present = False
        for raw in readings:
            value = num(raw)
            if value is None or not 0 <= value <= 300:
                invalid_depth_present = True
            else:
                valid_depths.append(value)

        if invalid_depth_present:
            p1.append("invalid_water_depth_outside_0_to_300cm")
        if not readings or not valid_depths:
            p1.append("missing_current_valid_water_depth")

        current_depths = valid_depths if fresh else []
        disagreement = (
            len(current_depths) >= 2
            and max(current_depths) - min(current_depths) > 5
        )
        if disagreement:
            p1.append("sensor_disagreement_over_5cm")

        max_depth = max(current_depths) if current_depths else None
        if max_depth is not None:
            if max_depth >= 15:
                p0.append("road_water_depth_at_least_15cm")
                if disagreement:
                    provisional = True
                    p0.append("provisional_due_to_sensor_disagreement")
            elif max_depth >= 10:
                p1.append("road_water_depth_10_to_under_15cm")
                do_not_enter = True
            elif max_depth >= 5:
                p1.append("road_water_depth_5_to_under_10cm")

        # 3. Water-level rate of rise.
        rise = num(data.get("water_level_rise_5min_cm"))
        if data.get("water_level_rise_5min_cm") is not None and rise is None:
            p1.append("invalid_water_level_rise")
        elif rise is not None and fresh:
            if rise >= 2.0:
                p0.append("water_level_rise_at_least_2cm_per_5min")
            elif rise >= 1.0:
                p1.append("water_level_rise_1_to_under_2cm_per_5min")

        # 4. Flow speed and depth x velocity. Speed by itself is not P0.
        water_speed = num(data.get("water_speed_mps"))
        depth_velocity: Optional[float] = None
        if data.get("water_speed_mps") is not None and (
            water_speed is None or water_speed < 0
        ):
            p1.append("invalid_water_speed")
        elif water_speed is not None:
            if max_depth is not None and fresh:
                depth_velocity = (max_depth / 100.0) * water_speed
                if depth_velocity >= 1.0:
                    p0.append("prototype_critical_depth_velocity_product_at_least_1_0")
                elif depth_velocity > 0.6:
                    p1.append("prototype_elevated_depth_velocity_product_over_0_6")
                elif water_speed > 2.0:
                    p1.append("high_velocity_flow_hazard_over_2m_per_s")
            elif water_speed > 2.0:
                p1.append("high_velocity_flow_depth_unavailable")

        # 5. Confirmed emergency inputs. Debris flow is now wired explicitly.
        emergency_inputs = {
            "road_closure_confirmed": "confirmed_road_closure",
            "person_trapped_confirmed": "person_trapped_rescue_required",
            "rescue_required_confirmed": "rescue_required",
            "underpass_inaccessible_confirmed": "underpass_inaccessible",
            "vehicle_submerged_confirmed": "vehicle_submerged_or_immediate_danger",
            "fast_moving_floodwater_confirmed": "fast_moving_floodwater_confirmed",
            "dangerous_debris_flow_confirmed": "dangerous_debris_flow_confirmed",
        }
        for key, reason in emergency_inputs.items():
            if flag(data, key):
                p0.append(reason)

        # 6. Rainfall burden. Heavy/very-heavy/extreme rainfall is at least P1,
        # even when current road-water depth remains low.
        rain = num(data.get("rainfall_24h_mm"))
        rainfall_domain = False
        if data.get("rainfall_24h_mm") is not None and (rain is None or rain < 0):
            p1.append("invalid_rainfall")
        elif rain is not None:
            if rain >= 204.5:
                rainfall_domain = True
                p1.append("extremely_heavy_rainfall_204_5mm_or_more")
            elif rain >= 115.6:
                rainfall_domain = True
                p1.append("very_heavy_rainfall_115_6_to_204_4mm")
            elif rain >= 64.5:
                rainfall_domain = True
                p1.append("heavy_rainfall_64_5_to_115_5mm")
            elif rain >= 15.6:
                rainfall_domain = True
                p2.append("moderate_rainfall_context")
            else:
                p2.append("low_rainfall_context")

        # 7. Duration / current rain state. Duration is part of the rainfall
        # domain, not a separate domain, to prevent double-counting.
        rain_minutes = num(data.get("continuous_rain_minutes"))
        active_rain = flag(data, "active_rain")
        if data.get("continuous_rain_minutes") is not None and (
            rain_minutes is None or rain_minutes < 0
        ):
            p1.append("invalid_continuous_rain_duration")
        prolonged_rain = rain_minutes is not None and rain_minutes >= 60
        rainfall_domain = rainfall_domain or (prolonged_rain and active_rain)

        # 8. Soil saturation.
        soil = num(data.get("soil_saturation_pct"))
        soil_domain = False
        if data.get("soil_saturation_pct") is not None:
            if soil is None or not 0 <= soil <= 100:
                p1.append("invalid_soil_saturation_percentage")
            elif soil >= 80:
                soil_domain = True
                if active_rain or flag(data, "worsening_water_conditions"):
                    p1.append("soil_saturation_at_least_80_with_rain_or_worsening")
                else:
                    p2.append("high_soil_saturation_context_no_active_rain")

        vulnerable = flag(data, "vulnerable_location")
        if prolonged_rain and (vulnerable or (soil is not None and soil >= 80)):
            p1.append("continuous_rain_60min_with_vulnerable_or_saturated_location")

        # 9. Drainage capacity and blockage are one combined domain.
        drainage_ratio = num(data.get("drainage_ratio"))
        drainage_ratio_domain = False
        if data.get("drainage_ratio") is not None:
            if drainage_ratio is None or drainage_ratio < 0:
                p1.append("invalid_drainage_ratio")
            elif drainage_ratio >= 2.0:
                drainage_ratio_domain = True
                p1.append("drainage_severely_exceeded_ratio_at_least_2")
            elif drainage_ratio >= 1.0:
                drainage_ratio_domain = True
                p1.append("drainage_capacity_exceeded_ratio_1_to_under_2")
            else:
                p2.append("drainage_capacity_not_exceeded")

        blockage = num(data.get("drain_blockage_pct"))
        blockage_domain = False
        if data.get("drain_blockage_pct") is not None:
            if blockage is None or not 0 <= blockage <= 100:
                p1.append("invalid_drain_blockage_percentage")
            elif active_rain and blockage >= 75:
                blockage_domain = True
                p1.append("severe_drain_blockage_75_to_100_with_active_rain")
            elif active_rain and blockage >= 50:
                blockage_domain = True
                p1.append("drain_blockage_50_to_under_75_with_active_rain")
            elif blockage < 50:
                p2.append("drain_blockage_below_50")

        drainage_domain = drainage_ratio_domain or blockage_domain

        # 10. Location context. Vulnerability contributes to cumulative risk,
        # but does not cause P1 on its own.
        if vulnerable:
            p2.append("vulnerable_location_context")

        # 11. Cumulative assessment across five independent domains.
        worsening = flag(data, "worsening_water_conditions")
        water_domain = (
            (max_depth is not None and max_depth >= 5)
            or (rise is not None and fresh and rise >= 1.0)
            or (depth_velocity is not None and depth_velocity > 0.6)
        )
        hazard_domains = {
            "rainfall": rainfall_domain,
            "soil": soil_domain,
            "drainage": drainage_domain,
            "location": vulnerable,
            "water_behaviour": water_domain,
        }
        cumulative_count = sum(hazard_domains.values())

        if cumulative_count >= 2:
            p1.append(
                "cumulative_environmental_risk_2_or_more_independent_domains"
            )

        # Prototype critical combination approved for the concept: at least
        # four independent domains plus explicitly worsening water conditions.
        # This is a candidate rule for testing, not a validated safety standard.
        if cumulative_count >= 4 and worsening:
            p0.append("prototype_critical_cumulative_environmental_risk")

        # 12. Receding water is not considered recovered until checks pass.
        falling = flag(data, "water_level_falling") or (rise is not None and rise < 0)
        if max_depth is not None and max_depth < 5 and falling:
            if flag(data, "recovery_checks_passed"):
                p2.append("water_below_5cm_recovery_checks_passed")
            else:
                p1.append("water_receding_recovery_not_confirmed")

        # 13. Latch unresolved P0 incidents for this node.
        if node in self.active_p0:
            p0.append("previous_p0_remains_active_until_resolved")

        # 14. Final priority selection.
        if p0:
            reasons = list(dict.fromkeys(p0 + p1))
            self.active_p0[node] = list(
                dict.fromkeys(self.active_p0.get(node, []) + p0)
            )
            self._save_state()
            return Classification(
                "P0",
                "P0 - PROVISIONAL" if provisional else "P0 - CRITICAL",
                reasons,
                provisional,
                do_not_enter,
            )

        if p1:
            return Classification(
                "P1",
                "P1 - HIGH" if do_not_enter else "P1 - URGENT",
                list(dict.fromkeys(p1)),
                False,
                do_not_enter,
            )

        return Classification(
            "P2",
            "P2 - ROUTINE",
            list(dict.fromkeys(p2)) or ["valid_fresh_reading_no_higher_priority_trigger"],
        )

    def add_event(self, data: dict[str, Any]) -> QueueItem:
        """Classify exactly once, enqueue the result, and return the queue item.

        `item.classification` is the exact Classification used to create the
        queue item. The dashboard should display this instead of calling
        classify() a second time.
        """
        result = self.classify(data)
        node = node_name(data.get("node_id"))
        self.sequence += 1
        reasons = ";".join(result.reasons[:4])
        prefix = f"{result.priority}|{node}" + (
            "|PROVISIONAL" if result.provisional else ""
        )
        transport_text = f"{prefix}|{reasons}"
        transport_text = transport_text.encode("ascii", errors="replace").decode("ascii")
        transport_text = transport_text[:MAX_ESP32_TEXT_BYTES]

        item = QueueItem(
            rank=PRIORITY_RANK[result.priority],
            sequence=self.sequence,
            priority=result.priority,
            node_id=node,
            summary=f"{result.label}: {reasons}",
            transport_text=transport_text,
            classification=result,
        )
        heapq.heappush(self.queue, item)
        return item

    def show_queue(self) -> None:
        if not self.queue:
            print("Queue is empty.")
            return
        for item in sorted(self.queue):
            print(f"  {item.priority} | {item.node_id} | {item.summary}")

    def pop_next(self) -> Optional[QueueItem]:
        return heapq.heappop(self.queue) if self.queue else None

    def peek_next(self) -> Optional[QueueItem]:
        return self.queue[0] if self.queue else None
