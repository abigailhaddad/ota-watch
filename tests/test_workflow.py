"""2026-11-28: the weekly workflow sends email only on a scheduled run with SEND_ENABLED=true, a held send fails
the run without skipping the later steps, and an example dispatch never opens a failure issue."""
from pathlib import Path

import yaml

WF = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text())
STEPS = {s.get("name"): s for s in WF["jobs"]["weekly"]["steps"] if s.get("name")}


def test_email_step_sends_only_on_a_scheduled_run_with_send_enabled():
    s = STEPS["Email the week's issue (Mondays only)"]
    run = s["run"]
    assert run.count("--mode send") == 1
    send_branch = run[:run.index("--mode send")].rsplit("elif", 1)[1]
    assert '"${{ github.event_name }}" = "schedule"' in send_branch and "vars.SEND_ENABLED }}\" = \"true\"" in send_branch
    assert "--mode draft" in run and "--example" in run and '--preview-to "$PREVIEW_TO"' in run


def test_email_failure_or_held_send_fails_the_run_at_the_end():
    s = STEPS["Email the week's issue (Mondays only)"]
    assert s["continue-on-error"] is True and s["id"] == "newsletter"
    names = list(STEPS)
    last = "Fail the run if the email step failed or held a send"
    assert names[-1] == last and "steps.newsletter.outcome == 'failure'" in STEPS[last]["if"]
    assert names.index("Deploy to Cloudflare Pages") < names.index("Email the week's issue (Mondays only)")


def test_example_runs_only_the_email():
    assert WF[True]["workflow_dispatch"]["inputs"]["example"]["type"] == "boolean"
    for name, s in STEPS.items():
        if name not in ("Email the week's issue (Mondays only)", "Fail the run if the email step failed or held a send"):
            assert s.get("if") == "${{ !inputs.example }}", name


def test_notify_skips_example_runs_and_can_open_issues():
    n = WF["jobs"]["notify"]
    assert n["needs"] == "weekly" and "always()" in n["if"] and "'cancelled'" in n["if"]
    assert "github.event_name == 'workflow_dispatch' && inputs.example" in n["if"]
    assert WF["permissions"]["issues"] == "write"
