"""#402: the split policy modules stand alone; the facade is gone.

``context_policy`` used to be one 1,021-line module. It is now two pure
modules by reason to change: windows/thresholds/failures/slots/delivery in
``context_window_policy``, and the context-fit ladder in
``context_fit_policy``. No caller keeps the old import.
"""
from __future__ import annotations

import importlib.util

import pytest

from anvil.services import context_fit_policy as fit
from anvil.services import context_window_policy as window


def test_old_facade_module_is_deleted():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("anvil.services.context_policy")
    assert importlib.util.find_spec(
        "anvil.services.context_policy") is None


def test_export_sets_are_disjoint_and_complete():
    assert not (set(window.__all__) & set(fit.__all__))
    assert "cic_threshold" in window.__all__
    assert "choose_context_fit_remediation" in fit.__all__


def test_each_module_only_owns_its_concept():
    # Window policy must not leak context-fit decisions...
    for name in ("ContextFitCause", "ContextFitDecision",
                 "choose_context_fit_remediation", "parse_context_fit_flags",
                 "next_r2_budget"):
        assert not hasattr(window, name)
    # ...and the fit policy must not own window/threshold/failure/slot math.
    for name in ("cic_threshold", "hard_threshold", "effective_context_window",
                 "failure_category", "reply_slot", "run_budget_state"):
        assert not hasattr(fit, name)


def test_both_modules_stay_free_of_db_and_io():
    import inspect

    for module in (window, fit):
        source = inspect.getsource(module)
        assert "sqlite3" not in source
        assert "open_conn" not in source
        assert "from ..db" not in source


def test_behaviour_matches_the_old_primitives():
    assert window.cic_threshold(200_000) == 160_000
    assert window.hard_threshold(200_000) == 148_000
    decision = fit.choose_context_fit_remediation(
        fit.ContextFitCause.INTRINSIC_SCOPE)
    assert decision.level == fit.CONTEXT_FIT_R1
