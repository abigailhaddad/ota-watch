"""2026-11-28: the weekly workflow sends email only on a scheduled run with SEND_ENABLED=true, a held send fails
the run without skipping the later steps, and an example dispatch never opens a failure issue. 2026-11-29: the
arguments come from topic-mail's send-mode action, and failures open issues through its notify workflow."""
from pathlib import Path

import yaml

WF = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text())
STEPS = {s.get("name"): s for s in WF["jobs"]["weekly"]["steps"] if s.get("name")}
TOPIC_MAIL = "abigailhaddad/topic-mail/.github/"
PIN = "@8d24c394a3452ce4b65a9f5e5da492d1d0c4ae3e"
GATE = "Is today an email day?"
EMAIL = "Email the week's issue (Mondays only)"
FAIL = "Fail the run if the email step failed or held a send"


def test_email_step_sends_only_on_a_scheduled_run_with_send_enabled():
    s = STEPS[EMAIL]
    assert s["uses"] == TOPIC_MAIL + "actions/send-mode" + PIN
    w = s["with"]
    assert w["run"] == "uv run python -m ota_watch.newsletter"
    assert w["send-enabled"] == "${{ vars.SEND_ENABLED }}" and w["example"] == "${{ inputs.example }}"
    # the default automatic events are schedule and workflow_run (this workflow has no workflow_run), so a manual
    # run without example drafts: default-mode draft
    assert "automatic-events" not in w and "send-args" not in w and "draft-args" not in w
    assert w["default-mode"] == "draft" and w["example-args"] == "--example"
    assert w["preview-required"] == "false" and w["skip-if-unconfigured"] == "true"


def test_email_only_on_mondays_unless_digest_or_example():
    gate = STEPS[GATE]
    assert STEPS[EMAIL]["if"] == "steps.email_day.outputs.go == 'true'" and gate["id"] == "email_day"
    assert gate["env"] == {"EXAMPLE_INPUT": "${{ inputs.example }}", "DIGEST_INPUT": "${{ inputs.digest }}"}
    assert '"$(date -u +%u)" != "1"' in gate["run"]


def test_email_failure_or_held_send_fails_the_run_at_the_end():
    s = STEPS[EMAIL]
    assert s["continue-on-error"] is True and s["id"] == "newsletter"
    assert "held-exit" not in s["with"]   # send-mode's default, 3 = topic_mail.HELD_EXIT = newsletter.HELD
    names = list(STEPS)
    assert names[-1] == FAIL and "steps.newsletter.outcome == 'failure'" in STEPS[FAIL]["if"]
    assert names.index("Deploy to Cloudflare Pages") < names.index(GATE) < names.index(EMAIL)


def test_example_runs_only_the_email():
    assert WF[True]["workflow_dispatch"]["inputs"]["example"]["type"] == "boolean"
    for name, s in STEPS.items():
        if name not in (GATE, EMAIL, FAIL):
            assert s.get("if") == "${{ !inputs.example }}", name


def test_notify_skips_example_runs_and_can_open_issues():
    n = WF["jobs"]["notify"]
    assert n["uses"] == TOPIC_MAIL + "workflows/notify.yml" + PIN
    assert n["needs"] == "weekly" and n["if"] == "always()" and n["permissions"] == {"issues": "write"}
    assert n["with"] == {"result": "${{ needs.weekly.result }}", "title": "OTA Watch daily run failed",
                         "example": "${{ inputs.example == true }}", "scheduled": "${{ inputs.scheduled == true }}"}
    assert WF["permissions"] == {"contents": "write"}


def test_a_scheduled_dispatch_acts_as_the_scheduled_run():
    # The newsletter-cron Worker (abigailhaddad/topic-mail cron-trigger/) starts the daily run with a dispatch,
    # scheduled: true, because GitHub's schedule fired hours late or not at all. send-mode then gives it the scheduled
    # run's arguments (send with SEND_ENABLED "true"), not a manual run's draft; the Monday gate is unchanged.
    on = WF[True]
    assert on["workflow_dispatch"]["inputs"]["scheduled"] == {
        "description": "Act as the scheduled run (used by the newsletter-cron Worker)", "type": "boolean", "default": False}
    assert STEPS[EMAIL]["with"]["scheduled"] == "${{ inputs.scheduled }}"
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text()
    assert "event_name" not in text and "github.event.schedule" not in text   # nothing else tells the two apart


def test_only_the_worker_starts_the_daily_run():
    # GitHub's schedule ran hours late and only added a second, late run; the newsletter-cron Worker is the only clock.
    assert set(WF[True]) == {"workflow_dispatch"}
