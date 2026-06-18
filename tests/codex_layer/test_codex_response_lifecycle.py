"""Tests for the Codex app-server response lifecycle contract."""

import pytest

from agent.transports.codex_app_server import (
    CodexResponseLifecycle,
    classify_response_lifecycle,
)


def _notif(method: str, **params) -> dict:
    """Helper to build a notification dict."""
    return {"method": method, "params": params}


def _item_completed(item_id: str = "item_1") -> dict:
    return _notif("item/completed", item={"id": item_id})


def _delta(item_id: str = "item_1") -> dict:
    return _notif("item/agentMessage/delta", itemId=item_id, delta="ok")


def _setup_item_pair(num: int = 1) -> list[dict]:
    """Simulate a setup/processing item (no model delta)."""
    iid = f"setup_{num}"
    return [
        _notif("item/started", item={"id": iid}),
        _notif("item/completed", item={"id": iid}),
    ]


def _response_item_pair(content: str = "ok", item_num: int = 1) -> list[dict]:
    """Simulate a model-response item (delta + completed)."""
    iid = f"resp_{item_num}"
    return [
        _notif("item/started", item={"id": iid}),
        _delta(item_id=iid),
        _notif("item/completed", item={"id": iid}),
    ]


# ---------------------------------------------------------------------------
# response-complete, no terminal
# ---------------------------------------------------------------------------


class TestResponseCompleteNoTurnTerminal:
    def test_single_response_item(self):
        """turn/started + delta + completed + no terminal."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        assert life.transport_ready is True
        assert life.response_started is True
        assert life.response_completed is True
        assert life.turn_terminalized is False

    def test_with_setup_items(self):
        """Setup items before model response must not interfere."""
        notifs = [
            _notif("turn/started"),
            *_setup_item_pair(1),
            *_response_item_pair(item_num=1),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"

    def test_multiple_response_items(self):
        """Multiple item pairs — classify the last one as response."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(item_num=1),
            *_response_item_pair(content="more", item_num=2),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"

    def test_setup_items_no_delta(self):
        """Setup item completed before delta must NOT trigger response_completed."""
        notifs = [
            _notif("turn/started"),
            _notif("item/started"),
            _notif("item/completed"),  # setup — no delta yet
            _delta(),
            _item_completed(),  # response
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        # Must be True because delta happened BEFORE the final item/completed
        assert life.response_completed is True

    def test_no_transport_ready_flag(self):
        """classification still works without transport_ready assertion."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=False)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"

    def test_edge_setup_before_delta_no_pass(self):
        """item/completed that appears BEFORE delta must NOT count as response."""
        notifs = [
            _notif("turn/started"),
            _notif("item/started", item={"id": "setup"}),
            _notif("item/completed", item={"id": "setup"}),  # before delta
            _delta(),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        # Delta seen, but no item/completed AFTER delta → not response_completed
        assert life.response_completed is False
        assert life.classification in ("NO_MODEL_RESPONSE", "UNKNOWN")

    def test_real_world_timeline(self):
        """Replay actual notification sequence from P11G probe."""
        notifs = [
            _notif("turn/started"),
            _notif("mcpServer/startupStatus/updated", name="mcp1", status="ready"),
            _notif("item/started", item={"id": "setup_0"}),
            _notif("item/completed", item={"id": "setup_0"}),
            _notif("account/rateLimits/updated", rateLimits={}),
            _notif("item/started", item={"id": "resp_0"}),
            _delta(item_id="resp_0"),
            _notif("item/completed", item={"id": "resp_0"}),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        assert life.response_started is True
        assert life.response_completed is True
        assert life.turn_terminalized is False
        assert len(life.evidence) >= 4


# ---------------------------------------------------------------------------
# turn completed
# ---------------------------------------------------------------------------


class TestTurnCompleted:
    def test_basic(self):
        """Full chain: response + turn/completed."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
            _notif("turn/completed"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_COMPLETED"
        assert life.turn_terminalized is True
        assert life.terminal_event == "turn/completed"

    def test_no_response_items(self):
        """turn/completed without any response items."""
        notifs = [
            _notif("turn/started"),
            _notif("turn/completed"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_COMPLETED"

    def test_response_completed_and_terminal(self):
        """Both response_completed and terminal are set."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
            _notif("turn/completed"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.response_completed is True
        assert life.turn_terminalized is True


# ---------------------------------------------------------------------------
# turn error / failed
# ---------------------------------------------------------------------------


class TestTurnError:
    def test_turn_error(self):
        """turn/error sets error_event."""
        notifs = [
            _notif("turn/started"),
            _notif("turn/error", message="something broke"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_ERROR"
        assert life.turn_terminalized is True
        assert life.error_event == "turn/error"
        assert life.terminal_event == "turn/error"

    def test_turn_failed(self):
        """turn/failed classification."""
        notifs = [
            _notif("turn/started"),
            _notif("turn/failed", error={"message": "timeout"}),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_FAILED"
        assert life.turn_terminalized is True
        assert life.terminal_event == "turn/failed"


# ---------------------------------------------------------------------------
# no model response
# ---------------------------------------------------------------------------


class TestNoModelResponse:
    def test_no_delta(self):
        """turn started but no model response content."""
        notifs = [
            _notif("turn/started"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "NO_MODEL_RESPONSE"
        assert life.response_started is True
        assert life.response_completed is False

    def test_setup_items_only(self):
        """Only setup items, no model delta."""
        notifs = [
            _notif("turn/started"),
            _notif("item/started", item={"id": "setup"}),
            _notif("item/completed", item={"id": "setup"}),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "NO_MODEL_RESPONSE"
        assert life.response_started is True
        assert life.response_completed is False


# ---------------------------------------------------------------------------
# transport ready only
# ---------------------------------------------------------------------------


class TestTransportReadyOnly:
    def test_no_turn(self):
        """Transport ready but no turn activity."""
        life = classify_response_lifecycle([], transport_ready=True)
        assert life.classification == "TRANSPORT_READY_ONLY"

    def test_transport_not_ready(self):
        """transport_ready=False when no turn."""
        life = classify_response_lifecycle([], transport_ready=False)
        assert life.classification == "UNKNOWN"


# ---------------------------------------------------------------------------
# evidence
# ---------------------------------------------------------------------------


class TestEvidence:
    def test_evidence_populated(self):
        """Evidence list contains meaningful entries."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
            _notif("turn/completed"),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert len(life.evidence) >= 3
        assert any("turn/started" in e for e in life.evidence)
        assert any("turn/completed" in e for e in life.evidence)
        assert any("delta" in e for e in life.evidence)

    def test_evidence_no_terminal(self):
        """Evidence includes missing-terminal notice."""
        notifs = [
            _notif("turn/started"),
            *_response_item_pair(),
        ]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert any("no turn/completed" in e for e in life.evidence)
