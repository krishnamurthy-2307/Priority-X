#!/usr/bin/env python3
"""PRIORITY-X software-only end-to-end communication simulator.

Flow: JSON sensor events -> PriorityEngine -> priority queue -> unpredictable
contact windows -> simulated DATA/ACK/loss/retry -> receiver deduplication.

This is an application-level simulator, not a LoRaWAN radio/network simulator.
"""
from __future__ import annotations

import argparse
import heapq
import json
import random
from pathlib import Path
from typing import Any

from priority_x_sender import PriorityEngine


SAMPLE_EVENTS: list[dict[str, Any]] = [
    {
        "node_id": "PAN-03",
        "water_depth_readings_cm": [18.0, 11.5],
        "water_speed_mps": 0.8,
        "water_level_rise_5min_cm": 2.1,
        "rainfall_24h_mm": 70.0,
        "continuous_rain_minutes": 25,
        "active_rain": True,
        "drain_blockage_pct": 60,
        "soil_saturation_pct": 82,
        "drainage_ratio": 1.2,
        "sensor_last_sample_age_s": 10,
        "vulnerable_location": False,
        "worsening_water_conditions": True,
    },
    {
        "node_id": "PAN-07",
        "water_depth_cm": 8.0,
        "water_speed_mps": 0.4,
        "water_level_rise_5min_cm": 1.3,
        "rainfall_24h_mm": 40.0,
        "continuous_rain_minutes": 20,
        "active_rain": False,
        "soil_saturation_pct": 55.0,
        "drainage_ratio": 0.7,
        "drain_blockage_pct": 10.0,
        "sensor_last_sample_age_s": 15,
        "vulnerable_location": False,
        "worsening_water_conditions": False,
    },
    {
        "node_id": "PAN-11",
        "water_depth_cm": 2.0,
        "water_speed_mps": 0.2,
        "water_level_rise_5min_cm": 0.2,
        "rainfall_24h_mm": 8.0,
        "continuous_rain_minutes": 0,
        "active_rain": False,
        "soil_saturation_pct": 40.0,
        "drainage_ratio": 0.5,
        "drain_blockage_pct": 10.0,
        "sensor_last_sample_age_s": 12,
        "vulnerable_location": False,
        "worsening_water_conditions": False,
    },
    {
        # Low measured road water, but the combination of heavy rainfall,
        # saturated soil, drainage failure, vulnerable location and worsening
        # conditions escalates the prototype cumulative rule.
        "node_id": "PAN-14",
        "water_depth_cm": 2.0,
        "water_speed_mps": 0.2,
        "water_level_rise_5min_cm": 0.2,
        "rainfall_24h_mm": 150.0,
        "continuous_rain_minutes": 90,
        "active_rain": True,
        "soil_saturation_pct": 90.0,
        "drainage_ratio": 2.2,
        "drain_blockage_pct": 80.0,
        "sensor_last_sample_age_s": 10,
        "vulnerable_location": True,
        "worsening_water_conditions": True,
    },
]


def load_events(path: str | None) -> list[dict[str, Any]]:
    if path is None:
        # Return copies so callers cannot mutate the module-level examples.
        return [dict(event) for event in SAMPLE_EVENTS]
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ValueError("Input JSON must be an object or a list of event objects.")
    return raw


def main() -> int:
    parser = argparse.ArgumentParser(description="PRIORITY-X software-only simulator")
    parser.add_argument("--events", help="JSON file containing one event or a list of events")
    parser.add_argument("--seed", type=int, default=7, help="Random seed for repeatable tests")
    parser.add_argument("--min-gap", type=float, default=5.0, help="Minimum wait between windows, seconds")
    parser.add_argument("--max-gap", type=float, default=15.0, help="Maximum wait between windows, seconds")
    parser.add_argument("--min-window", type=float, default=1.0, help="Minimum window duration, seconds")
    parser.add_argument("--max-window", type=float, default=5.0, help="Maximum window duration, seconds")
    parser.add_argument("--airtime", type=float, default=0.45, help="Simulated airtime per message, seconds")
    parser.add_argument("--packet-loss", type=float, default=0.10, help="DATA packet loss probability (0 to 1)")
    parser.add_argument("--ack-loss", type=float, default=0.05, help="ACK loss probability (0 to 1)")
    parser.add_argument("--max-windows", type=int, default=100, help="Maximum contact windows to simulate")
    parser.add_argument("--state-file", default="sim_active_p0_incidents.json")
    parser.add_argument(
        "--reset-state", action="store_true",
        help="Delete the simulator's saved unresolved-P0 state before this run",
    )
    args = parser.parse_args()

    if not (0 <= args.packet_loss <= 1 and 0 <= args.ack_loss <= 1):
        parser.error("--packet-loss and --ack-loss must be between 0 and 1")
    if args.min_gap < 0 or args.max_gap < args.min_gap:
        parser.error("Invalid window-gap range")
    if args.min_window <= 0 or args.max_window < args.min_window:
        parser.error("Invalid window-duration range")
    if args.airtime <= 0:
        parser.error("--airtime must be positive")
    if args.max_windows < 1:
        parser.error("--max-windows must be at least 1")

    state_path = Path(args.state_file)
    if args.reset_state and state_path.exists():
        state_path.unlink()

    rng = random.Random(args.seed)
    engine = PriorityEngine(state_path)
    events = load_events(args.events)

    print("\n=== PRIORITY-X SOFTWARE-ONLY SIMULATION ===")
    print("No ESP32 hardware, radio or serial connection is used.")
    print(
        f"Seed: {args.seed} | DATA loss: {args.packet_loss:.0%} | "
        f"ACK loss: {args.ack_loss:.0%}"
    )
    print("\n--- CLASSIFICATION ---")

    for event in events:
        item = engine.add_event(event)  # one classification per event
        print(f"{item.priority:2} | {item.node_id:10} | {item.summary}")

    print("\n--- INITIAL QUEUE (priority order) ---")
    engine.show_queue()

    # A stable message key survives retries. Receiver deduplication prevents
    # a message whose ACK was lost from being delivered to the application twice.
    delivered_to_receiver: set[tuple[str, int]] = set()
    acknowledged_by_sender: set[tuple[str, int]] = set()
    attempts: dict[tuple[str, int], int] = {}
    simulated_clock = 0.0
    total_attempts = 0
    window_number = 0

    print("\n--- CONTACT-WINDOW SIMULATION ---")
    while engine.queue and window_number < args.max_windows:
        window_number += 1
        gap = rng.uniform(args.min_gap, args.max_gap)
        duration = rng.uniform(args.min_window, args.max_window)
        simulated_clock += gap
        window_open = simulated_clock
        remaining = duration
        sent_in_window = 0
        deferred = []

        print(
            f"\n[t={window_open:7.2f}s] WINDOW {window_number} OPEN "
            f"(duration {duration:.2f}s)"
        )

        # Failed transmissions are deferred until a later window, not retried
        # repeatedly inside the same contact opportunity.
        while engine.queue:
            next_item = engine.peek_next()
            if next_item is None or args.airtime > remaining:
                if next_item is not None:
                    print(
                        f"  Not enough time for next packet "
                        f"({remaining:.2f}s left; {args.airtime:.2f}s needed)."
                    )
                break

            item = engine.pop_next()
            if item is None:
                break

            message_key = (item.node_id, item.sequence)
            attempts[message_key] = attempts.get(message_key, 0) + 1
            total_attempts += 1
            remaining -= args.airtime
            sent_in_window += 1
            print(f"  TX {item.priority} {item.node_id} seq={item.sequence}: {item.transport_text}")

            if rng.random() < args.packet_loss:
                print("     DATA LOST -> retained for a later contact window")
                deferred.append(item)
                continue

            if message_key in delivered_to_receiver:
                print("     Receiver detected duplicate DATA -> suppress duplicate delivery")
            else:
                delivered_to_receiver.add(message_key)
                print("     Receiver accepted DATA (first delivery)")

            if rng.random() < args.ack_loss:
                print("     ACK LOST -> sender retries in a later window")
                deferred.append(item)
                continue

            acknowledged_by_sender.add(message_key)
            print("     ACK RECEIVED -> sender marks delivery confirmed")

        # Restore deferred messages to the priority heap for later windows.
        for item in deferred:
            heapq.heappush(engine.queue, item)

        simulated_clock = window_open + duration
        print(
            f"[t={simulated_clock:7.2f}s] WINDOW {window_number} CLOSE "
            f"({sent_in_window} attempt(s))"
        )

    print("\n--- RESULTS ---")
    print(f"Events classified:          {len(events)}")
    print(f"Unique messages received:   {len(delivered_to_receiver)}")
    print(f"Messages ACK-confirmed:     {len(acknowledged_by_sender)}")
    print(f"Transmission attempts:      {total_attempts}")
    print(f"Windows used:               {window_number}")
    print(f"Simulated elapsed time:     {simulated_clock:.2f}s")
    print(f"Messages still queued:      {len(engine.queue)}")

    if engine.queue:
        print("\nStill pending (retained, not discarded):")
        engine.show_queue()
        print("\nIncrease --max-windows or lower packet/ACK loss to continue.")
    else:
        print("\nAll queued messages were acknowledged in this run.")

    print(
        "\nNOTE: This models application-level contact windows, retries, ACKs and "
        "receiver deduplication. It does not model LoRa modulation, LoRaWAN MAC, "
        "gateway/network-server operation, RF conditions or regulatory duty cycle."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
