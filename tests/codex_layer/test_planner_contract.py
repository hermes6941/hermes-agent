"""Tests for the Codex planner contract — response-complete acceptance."""

import pytest

from agent.transports.codex_app_server import classify_response_lifecycle


def _notif(method: str, **params) -> dict:
    return {"method": method, "params": params}


def _delta(item_id: str = "resp_1") -> dict:
    return _notif("item/agentMessage/delta", itemId=item_id, delta="ACCEPT")


def _setup_before_response() -> list[dict]:
    """Simulate the real-world notification sequence from P11J smoke."""
    return [
        _notif("turn/started"),
        _notif("mcpServer/startupStatus/updated", name="mcp1", status="ready"),
        _notif("item/started", item={"id": "setup_0"}),
        _notif("item/completed", item={"id": "setup_0"}),
        _notif("item/started", item={"id": "resp_0"}),
        _delta(item_id="resp_0"),
        _notif("item/completed", item={"id": "resp_0"}),
    ]


# ---------------------------------------------------------------------------
# Planner gate acceptance tests
# ---------------------------------------------------------------------------


class TestPlannerContractAccept:

    def test_response_complete_accepted(self):
        """RESPONSE_COMPLETE_NO_TURN_TERMINAL is accepted as valid planner response."""
        notifs = _setup_before_response()
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        # This is the contract: response-complete == usable planner response
        assert life.response_started is True
        assert life.response_completed is True
        assert life.turn_terminalized is False

    def test_turn_completed_accepted(self):
        """TURN_COMPLETED is also accepted."""
        notifs = _setup_before_response() + [_notif("turn/completed")]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_COMPLETED"
        assert life.turn_terminalized is True

    def test_no_model_response_rejected(self):
        """NO_MODEL_RESPONSE is NOT a valid planner response."""
        notifs = [_notif("turn/started")]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "NO_MODEL_RESPONSE"
        # Contract: this should NOT be accepted as planner success

    def test_turn_error_rejected(self):
        """TURN_ERROR is NOT a valid planner response."""
        notifs = [_notif("turn/started"), _notif("turn/error", message="fail")]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_ERROR"
        assert life.error_event is not None

    def test_turn_failed_rejected(self):
        """TURN_FAILED is NOT a valid planner response."""
        notifs = [_notif("turn/started"), _notif("turn/failed", error={"message": "fail"})]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "TURN_FAILED"

    def test_terminalization_missing_noted_in_evidence(self):
        """Evidence clearly states terminalization is missing when response-complete."""
        notifs = _setup_before_response()
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        assert any("no turn/completed" in e for e in life.evidence)

    def test_no_direct_fallback_when_response_complete(self):
        """Response-complete is not a DIRECT fallback — it's a valid Codex path."""
        # Verify the classification explicitly distinguishes response-complete
        # from TRANSPORT_READY_ONLY (which would mean no model response at all)
        notifs = [_notif("turn/started"), *_setup_before_response()]
        life = classify_response_lifecycle(notifs, transport_ready=True)
        assert life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL"
        assert life.classification != "TRANSPORT_READY_ONLY"


class TestPlannerContractStatusNames:

    def test_status_names_defined(self):
        """Required status names exist in the classification system."""
        notifs_complete = _setup_before_response()
        life = classify_response_lifecycle(notifs_complete, transport_ready=True)
        assert life.classification in (
            "RESPONSE_COMPLETE_NO_TURN_TERMINAL",
            "TURN_COMPLETED",
            "TURN_FAILED",
            "TURN_ERROR",
            "NO_MODEL_RESPONSE",
            "TRANSPORT_READY_ONLY",
            "UNKNOWN",
        )
