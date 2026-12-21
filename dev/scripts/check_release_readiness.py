"""Check migration blockers before promoting an integration build to production."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from anvil import contract_audit  # noqa: E402


if __name__ == "__main__":
    findings = contract_audit.audit_removal_policy(for_release=True)
    if findings:
        sys.exit("\n".join(f"{f} — {f.detail}" for f in findings))
    print("No migration blockers in the canonical registry.")
