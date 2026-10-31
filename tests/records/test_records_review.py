"""Regression tests for review finding 9: a date the model types that matches the schema's pattern but is not a real
date is the model's mistake (a counted refusal naming the field), never an internal failure."""

from __future__ import annotations

import copy

import pytest

from goldpaper.agent.gateway import Gateway
from goldpaper.knowledge.registries import predictor_tools

from kfixtures import make_rig, opinion, stage1, stage2


@pytest.fixture
def rig(kstore, settings):
    kstore.prices()
    kstore.fetches()
    r = make_rig(kstore, settings)
    stage1(r)
    return r


def gateway_of(rig):
    s = rig.store
    return Gateway(state=rig.state, readers=rig.readers, write_tools=rig.tools, runlog=rig.runlog,
                   tool_specs=predictor_tools(s.registries), reveal=lambda st: stage2(rig))


@pytest.mark.parametrize("field, value", [("occurred_at", "2026-02-30"), ("valid_until", "2026-13-45"),
                                          ("occurred_at", "2026-10-27T25:00+05:00")])
def test_an_impossible_date_in_a_view_is_a_counted_refusal(rig, field, value):
    out = copy.deepcopy(opinion())
    out["findings"][0][field] = value
    g = gateway_of(rig)
    answer = g.dispatch("write_opinion", {"stage": "blind", "output": out})
    receipt = answer.get("receipt") or answer
    assert receipt["status"] == "rejected", answer
    err = receipt["errors"][0]
    assert err["code"] == "LLM_OUTPUT_INVALID" and err["field"] == f"findings[0].{field}" and value in err["message"]
    assert g.failures == 0 and rig.state.rejected_writes["write_opinion"] == 1
    assert rig.tools.resends_left("write_opinion") == 2
    good = g.dispatch("write_opinion", {"stage": "blind", "output": opinion()})
    assert (good.get("receipt") or good)["status"] == "accepted"


def test_an_impossible_since_is_refused_as_the_models_input(rig):
    g = gateway_of(rig)
    answer = g.dispatch("ask", {"producer": "news", "since": "2026-13-45"})
    assert answer["problems"][0]["code"] == "LLM_OUTPUT_INVALID" and answer["problems"][0]["field"] == "since"
    assert "SOURCE_FAILED" not in str(answer) and g.failures == 0


def test_write_opinion_fixes_the_p_event_deadline_in_its_report_event(rig):
    """Review finding 19: the view's P(E) round-trip deadline is fixed when it is written (holiday list in force
    then), in the 'report' run event, because report@1.1 has no field for it; the checks engine reads it back."""
    receipt = rig.tools.write_opinion("blind", opinion())
    assert receipt.status == "accepted"
    ev = next(e for e in rig.runlog.events if e.type == "report" and e.data.get("report_id") == receipt.record_id)
    assert ev.data["p_event_deadline_at"] == "2026-11-11T19:00:00Z" and ev.data["calendar_version"]
    stored = [e for e in rig.store.reader.run_events(rig.state.cutoff.run_id) if e.type == "report"]
    assert stored and stored[0].data["p_event_deadline_at"] == "2026-11-11T19:00:00Z"
