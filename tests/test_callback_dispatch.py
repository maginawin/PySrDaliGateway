"""Unit tests for panel callback delivery without gateway hardware."""

import asyncio
from threading import get_ident
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from PySrDaliGateway import DaliGateway
from PySrDaliGateway.helper import gen_device_unique_id
from PySrDaliGateway.types import CallbackEventType, PanelEventType, PanelStatus

GATEWAY_SERIAL = "6A242121110E"
PANEL_ID = gen_device_unique_id("0308", 0, 1, GATEWAY_SERIAL)

DPID_TO_EVENT = {
    1: PanelEventType.PRESS,
    2: PanelEventType.HOLD,
    3: PanelEventType.DOUBLE_PRESS,
    5: PanelEventType.RELEASE,
}


def _create_gateway(loop: asyncio.AbstractEventLoop | None = None) -> DaliGateway:
    """Create a gateway with a mocked MQTT client."""
    with patch("PySrDaliGateway.gateway.paho_mqtt.Client"):
        return DaliGateway(
            GATEWAY_SERIAL,
            "192.0.2.1",
            1883,
            "test_user",
            "test_password",
            loop=loop,
        )


@pytest.mark.parametrize(
    "properties",
    [
        pytest.param(
            [{"dpid": 1, "keyNo": 1}, {"dpid": 1, "keyNo": 1}],
            id="repeated_press",
        ),
        pytest.param(
            [{"dpid": 1, "keyNo": 1}, {"dpid": 1, "keyNo": 8}],
            id="different_buttons",
        ),
        pytest.param(
            [{"dpid": 2, "keyNo": 1}, {"dpid": 5, "keyNo": 1}],
            id="hold_release",
        ),
        pytest.param(
            [
                {"dpid": 1, "keyNo": 2},
                {"dpid": 3, "keyNo": 2},
                {"dpid": 2, "keyNo": 2},
                {"dpid": 5, "keyNo": 2},
            ],
            id="all_push_button_events",
        ),
    ],
)
async def test_panel_events_are_not_merged(properties: List[Dict[str, Any]]) -> None:
    """Preserve all panel events, in order, from a single gateway message."""
    gateway = _create_gateway(asyncio.get_running_loop())
    received: List[PanelStatus] = []
    other_device = MagicMock()
    gateway.register_listener(CallbackEventType.PANEL_STATUS, received.append, PANEL_ID)
    gateway.register_listener(
        CallbackEventType.PANEL_STATUS, other_device, "other_panel"
    )

    gateway._process_device_status(
        {
            "data": {
                "devType": "0308",
                "channel": 0,
                "address": 1,
                "property": properties,
            }
        }
    )
    await asyncio.sleep(0)

    assert [event["key_no"] for event in received] == [
        prop["keyNo"] for prop in properties
    ]
    assert [event["event_type"] for event in received] == [
        DPID_TO_EVENT[prop["dpid"]] for prop in properties
    ]
    other_device.assert_not_called()


@pytest.mark.parametrize(
    ("dev_type", "max_key"),
    [
        pytest.param("0302", 2, id="2_key_panel"),
        pytest.param("0304", 4, id="4_key_panel"),
        pytest.param("0306", 6, id="6_key_panel"),
        pytest.param("0308", 8, id="8_key_panel"),
    ],
)
async def test_push_button_panel_models_dispatch_all_event_types(
    dev_type: str, max_key: int
) -> None:
    """Dispatch all push-button event types for 2/4/6/8-key panels in order."""
    gateway = _create_gateway(asyncio.get_running_loop())
    dev_id = gen_device_unique_id(dev_type, 0, 1, GATEWAY_SERIAL)
    received: List[PanelStatus] = []
    gateway.register_listener(CallbackEventType.PANEL_STATUS, received.append, dev_id)

    reports = [
        {"dpid": 1, "keyNo": 1},
        {"dpid": 3, "keyNo": max_key},
        {"dpid": 2, "keyNo": max_key},
        {"dpid": 5, "keyNo": max_key},
    ]
    for prop in reports:
        gateway._process_device_status(
            {
                "data": {
                    "devType": dev_type,
                    "channel": 0,
                    "address": 1,
                    "property": [prop],
                }
            }
        )
    await asyncio.sleep(0)

    assert [(event["key_no"], event["event_type"]) for event in received] == [
        (1, PanelEventType.PRESS),
        (max_key, PanelEventType.DOUBLE_PRESS),
        (max_key, PanelEventType.HOLD),
        (max_key, PanelEventType.RELEASE),
    ]


async def test_panel_events_from_mqtt_thread() -> None:
    """Run every callback on the event loop when reports arrive from MQTT."""
    gateway = _create_gateway(asyncio.get_running_loop())
    received: List[PanelStatus] = []
    second_received: List[PanelStatus] = []
    threads: List[int] = []

    def on_event(status: PanelStatus) -> None:
        received.append(status)
        threads.append(get_ident())

    unsubscribe = gateway.register_listener(
        CallbackEventType.PANEL_STATUS, on_event, PANEL_ID
    )
    gateway.register_listener(
        CallbackEventType.PANEL_STATUS, second_received.append, PANEL_ID
    )

    hold_report = {
        "data": {
            "devType": "0308",
            "channel": 0,
            "address": 1,
            "property": [{"dpid": 2, "keyNo": 1}],
        }
    }
    release_report = {
        "data": {
            "devType": "0308",
            "channel": 0,
            "address": 1,
            "property": [{"dpid": 5, "keyNo": 1}],
        }
    }
    await asyncio.to_thread(gateway._process_device_status, hold_report)
    await asyncio.to_thread(gateway._process_device_status, release_report)
    await asyncio.sleep(0)

    assert [event["event_type"] for event in received] == [
        PanelEventType.HOLD,
        PanelEventType.RELEASE,
    ]
    assert [event["event_type"] for event in second_received] == [
        PanelEventType.HOLD,
        PanelEventType.RELEASE,
    ]
    assert threads == [get_ident(), get_ident()]

    unsubscribe()
    await asyncio.to_thread(gateway._process_device_status, hold_report)
    await asyncio.sleep(0)
    assert len(received) == 2
    assert len(second_received) == 3


async def test_light_status_still_merges() -> None:
    """Retain batching for state updates while keeping panel events separate."""
    gateway = _create_gateway(asyncio.get_running_loop())
    listener = MagicMock()
    gateway.register_listener(CallbackEventType.LIGHT_STATUS, listener, "light")
    gateway._notify_listeners(
        CallbackEventType.LIGHT_STATUS, "light", {"is_on": True, "brightness": 10}
    )
    gateway._notify_listeners(
        CallbackEventType.LIGHT_STATUS, "light", {"brightness": 20}
    )
    listener.assert_not_called()
    await asyncio.sleep(0)
    gateway._flush_callbacks()
    listener.assert_called_once_with({"is_on": True, "brightness": 20})


def test_panel_callback_without_loop() -> None:
    """Retain synchronous delivery when no event loop was supplied."""
    gateway = _create_gateway()
    listener = MagicMock()
    gateway.register_listener(CallbackEventType.PANEL_STATUS, listener, PANEL_ID)
    gateway._process_device_status(
        {
            "data": {
                "devType": "0308",
                "channel": 0,
                "address": 1,
                "property": [{"dpid": 1, "keyNo": 1}],
            }
        }
    )
    listener.assert_called_once_with(
        {
            "event_name": "button_1_press",
            "key_no": 1,
            "event_type": PanelEventType.PRESS,
            "rotate_value": None,
        }
    )
