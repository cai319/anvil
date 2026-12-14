"""#398: expand the policy seam without breaking the old facade.

``context_policy`` used to be one 1,021-line module. The split keeps every
existing import and export working while giving each concept its own pure
module: windows/thresholds/failures/slots/delivery in
``context_window_policy``, and the context-fit ladder in
``context_fit_policy``.
"""
from __future__ import annotations

from anvil.services import context_fit_policy as fit
from anvil.services import context_policy as facade
from anvil.services import context_window_policy as window


def test_facade_exports_exactly_the_union_of_both_modules():
    assert facade.__all__ == [*window.__all__, *fit.__all__]
    assert len(facade.__all__) == len(set(facade.__all__))
    assert not (set(window.__all__) & set(fit.__all__))


def test_every_facade_name_resolves_to_one_owner_module():
    for name in window.__all__:
        assert getattr(facade, name) is getattr(window, name)
    for name in fit.__all__:
        assert getattr(facade, name) is getattr(fit, name)


def test_each_module_only_owns_its_concept():
    # Window policy must not leak context-fit decisions...
    for name in ("ContextFitCause", "ContextFitDecision", "choose_context_fit_remediation",
                 "parse_context_fit_flags", "next_r2_budget"):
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


def test_facade_still_drives_the_same_behaviour():
    assert facade.cic_threshold(200_000) == window.cic_threshold(200_000) == 160_000
    assert facade.hard_threshold(200_000) == window.hard_threshold(200_000) == 148_000
    decision = facade.choose_context_fit_remediation(fit.ContextFitCause.INTRINSIC_SCOPE)
    assert decision.level == fit.CONTEXT_FIT_R1
