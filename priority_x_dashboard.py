#!/usr/bin/env python3
"""PRIORITY-X monitoring and simulated-sensor dashboard.

This UI supplies simulated readings and displays the classification returned
by priority_x_sender.PriorityEngine. It does not calculate priorities itself.
"""
from pathlib import Path

import streamlit as st

from priority_x_sender import PriorityEngine

st.set_page_config(
    page_title="PRIORITY-X",
    page_icon="🌊",
    layout="wide",
)

st.title("🌊 PRIORITY-X")
st.subheader("Flood-alert prioritisation for intermittent networks")
st.caption(
    "Monitoring and simulation interface. All P0/P1/P2 decisions are made "
    "by priority_x_sender.py."
)

if "priority_engine" not in st.session_state:
    st.session_state.priority_engine = PriorityEngine(
        Path("active_p0_incidents.json")
    )
if "last_classification" not in st.session_state:
    st.session_state.last_classification = None
if "last_event" not in st.session_state:
    st.session_state.last_event = None

engine: PriorityEngine = st.session_state.priority_engine

st.sidebar.header("Simulated sensor inputs")
st.sidebar.info(
    "These controls generate simulated sensor readings for software testing. "
    "They do not let you choose P0/P1/P2. The sender engine makes that decision."
)

with st.sidebar.form("event_form"):
    node_id = st.text_input("Sensor node ID", "PAN-01")

    st.markdown("**Water measurements**")
    water_depth = st.number_input(
        "Road water depth (cm)", min_value=0.0, max_value=300.0,
        value=3.0, step=0.5,
    )
    water_speed = st.number_input(
        "Water-flow speed (m/s)", min_value=0.0, max_value=20.0,
        value=0.0, step=0.1,
        help="Simulated sensor measurement. The sender calculates depth × speed automatically.",
    )
    water_rise = st.number_input(
        "Water-level rise in 5 min (cm)", min_value=-20.0,
        max_value=100.0, value=0.0, step=0.1,
    )
    sensor_age = st.number_input(
        "Age of last sensor sample (seconds)", min_value=0.0,
        max_value=3600.0, value=0.0, step=5.0,
    )
    self_test_failed = st.checkbox("Sensor self-test failed")

    st.markdown("**Environmental measurements**")
    rainfall = st.number_input(
        "Rainfall in 24 hours (mm)", min_value=0.0,
        max_value=1000.0, value=10.0, step=1.0,
    )
    rain_minutes = st.number_input(
        "Continuous rain duration (minutes)", min_value=0.0,
        max_value=1440.0, value=0.0, step=5.0,
    )
    vulnerable_location = st.checkbox("Location is vulnerable / flood-prone")
    soil_saturation = st.number_input(
        "Soil saturation (%)", min_value=0.0, max_value=100.0,
        value=40.0, step=1.0,
    )
    active_rain = st.checkbox("Rain is currently active")
    drainage_ratio = st.number_input(
        "Rainfall rate / drainage capacity ratio", min_value=0.0,
        max_value=20.0, value=0.5, step=0.1,
    )
    drain_blockage = st.number_input(
        "Drain blockage (%)", min_value=0.0, max_value=100.0,
        value=10.0, step=1.0,
    )
    worsening_water = st.checkbox("Water conditions are worsening")

    st.markdown("**Confirmed emergency conditions**")
    road_closed = st.checkbox("Road closure confirmed")
    person_trapped = st.checkbox("Person trapped confirmed")
    rescue_required = st.checkbox("Rescue required confirmed")
    underpass_inaccessible = st.checkbox("Underpass inaccessible confirmed")
    vehicle_submerged = st.checkbox("Vehicle submerged / immediate danger confirmed")
    fast_water = st.checkbox("Fast-moving floodwater confirmed")
    debris_flow = st.checkbox("Dangerous debris flow confirmed")

    submitted = st.form_submit_button(
        "Classify and add event to priority queue",
        type="primary",
        use_container_width=True,
    )

if submitted:
    event = {
        "node_id": node_id,
        "water_depth_cm": water_depth,
        "water_speed_mps": water_speed,
        "water_level_rise_5min_cm": water_rise,
        "sensor_last_sample_age_s": sensor_age,
        "sensor_self_test_failed": self_test_failed,
        "rainfall_24h_mm": rainfall,
        "continuous_rain_minutes": rain_minutes,
        "vulnerable_location": vulnerable_location,
        "soil_saturation_pct": soil_saturation,
        "active_rain": active_rain,
        "drainage_ratio": drainage_ratio,
        "drain_blockage_pct": drain_blockage,
        "worsening_water_conditions": worsening_water,
        "road_closure_confirmed": road_closed,
        "person_trapped_confirmed": person_trapped,
        "rescue_required_confirmed": rescue_required,
        "underpass_inaccessible_confirmed": underpass_inaccessible,
        "vehicle_submerged_confirmed": vehicle_submerged,
        "fast_moving_floodwater_confirmed": fast_water,
        "dangerous_debris_flow_confirmed": debris_flow,
    }

    # add_event() classifies once, enqueues, and carries that exact result.
    queued_item = engine.add_event(event)
    classification = queued_item.classification
    st.session_state.last_event = event
    st.session_state.last_classification = classification
    st.success(f"{classification.priority} event from {node_id} added to the queue.")

st.divider()
st.header("Latest classification")
result = st.session_state.last_classification
if result is None:
    st.info("Enter simulated sensor readings in the sidebar and submit the event.")
else:
    col1, col2, col3 = st.columns(3)
    col1.metric("Priority", result.priority)
    col2.metric("Provisional P0", "Yes" if result.provisional else "No")
    col3.metric("Do not enter", "Yes" if result.do_not_enter else "No")

    if result.priority == "P0":
        st.error(result.label)
    elif result.priority == "P1":
        st.warning(result.label)
    else:
        st.success(result.label)

    st.markdown("**Classification reasons (returned by sender engine)**")
    for reason in result.reasons:
        st.write(f"• `{reason}`")

    with st.expander("Show exact readings sent to the sender engine"):
        st.json(st.session_state.last_event)

st.divider()
st.header("Priority message queue")
if not engine.queue:
    st.info("The queue is empty. Add a classified event using the sidebar.")
else:
    queue_rows = [
        {
            "Priority": item.priority,
            "Node": item.node_id,
            "Summary": item.summary,
            "Transport text": item.transport_text,
            "Sequence": item.sequence,
        }
        for item in sorted(engine.queue)
    ]
    st.dataframe(queue_rows, use_container_width=True, hide_index=True)
    st.caption(
        "Queue order is P0 first, then P1, then P2; earlier events retain order "
        "within the same priority."
    )

st.divider()
st.header("Active P0 incidents")
if engine.active_p0:
    for active_node, reasons in list(engine.active_p0.items()):
        with st.expander(f"🚨 {active_node} — unresolved P0"):
            st.write(", ".join(reasons))
            if st.button("Resolve this P0 incident", key=f"resolve_{active_node}"):
                engine.resolve_incident(active_node)
                st.success(f"P0 incident for {active_node} marked resolved.")
                st.rerun()
else:
    st.write("No active P0 incidents recorded.")

st.divider()
st.header("Communication stage")
st.info(
    "The sender engine and priority queue are connected. The simulator models "
    "unpredictable contact windows, message delivery, ACKs, retries and receiver "
    "deduplication. This is application-level software simulation only; no ESP32, "
    "LoRa radio or LoRaWAN network is active."
)
st.caption(
    "PRIORITY-X software prototype | Simulated sensor data | "
    "Application-level communication model"
)
