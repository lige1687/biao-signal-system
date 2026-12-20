"""An HTTP success does not establish which choice was saved."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lei_signal.copilot.review_entry import save_feedback


class Client:
    def __init__(self):
        self.methods = []
        self.receipt = {"saved":True, "memory_version":5, "session_id":"s", "stance":"confirmed",
                        "item_cn":"模拟查明", "reason_cn":"先核实"}
        self.state = {"memory_version":5, "latest_session":{"session_id":"s"},
                      "confirmed_decisions":[{"decision_cn":"模拟查明", "reason_cn":"先核实"}]}
        self.drop = False

    def call(self, path, method="GET", payload=None):
        self.methods.append(method)
        if method == "POST":
            return self.receipt
        assert path == "/api/active-review/handoff"
        if self.drop:
            raise TimeoutError("simulated")
        return {"state":self.state}


def args(**kw):
    return SimpleNamespace(**{"view":"save-decision", "item":"模拟查明", "reason":"先核实", "proposal_id":"",
                              "revisit_trigger":"", "expected_version":4, "stance":"confirmed", **kw})


@pytest.mark.parametrize("fault", ["bad_response", "missing", "missing_state", "changed", "timeout",
                                  "wrong_stance", "wrong_session", "wrong_reason", "wrong_content"])
def test_unknown_save_result_does_not_retry_or_report_success(fault):
    client = Client()
    if fault == "bad_response":
        client.receipt = {}
    if fault == "missing":
        client.state["confirmed_decisions"] = []
    if fault == "missing_state":
        client.state = {}
    if fault == "changed":
        client.state["memory_version"] = 6
    if fault == "timeout":
        client.drop = True
    if fault == "wrong_stance":
        client.receipt["stance"] = "understood"
    if fault == "wrong_session":
        client.state["latest_session"] = {"session_id":"other"}
    if fault == "wrong_reason":
        client.state["confirmed_decisions"][0]["reason_cn"] = "另一条"
    if fault == "wrong_content":
        client.receipt["item_cn"] = "并非所问"
    with pytest.raises(ValueError, match="不要重复"):
        save_feedback(client, args())
    assert client.methods.count("POST") == 1


def test_choice_is_separate_from_understanding_and_retains_scope():
    client = Client()
    assert save_feedback(client, args())["readback_scope"] == "confirmed_decisions"
    client.receipt["stance"] = "understood"
    client.state["confirmed_decisions"] = []
    assert save_feedback(client, args(stance="understood"))["readback_scope"] == "receipt_and_version"
    assert client.methods == ["POST","GET"] * 2


def test_preference_requires_log_and_membership_at_written_revision():
    client = Client()
    client.state.update(long_term_preferences=["模拟查明"],
                        preference_change_log=[{"action":"add","reason_cn":"先核实","item_cn":"模拟查明","new_version":5}])
    client.receipt = deepcopy(client.state)
    a = args(view="update-preferences", action="add")
    assert save_feedback(client, a)["readback_scope"] == "long_term_preferences"
    client.state["long_term_preferences"] = []
    with pytest.raises(ValueError, match="不要重复"):
        save_feedback(client, a)
    client.state["long_term_preferences"] = ["模拟查明"]
    client.state["preference_change_log"][0]["new_version"] = 3
    with pytest.raises(ValueError, match="不要重复"):
        save_feedback(client, a)
