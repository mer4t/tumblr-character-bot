from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def test_state_committing_workflows_check_out_the_branch_tip():
    # A queued run checking out its trigger commit would load a stale state.json and
    # answer posts the previous run already answered.
    for name in ("bot.yml", "link.yml"):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "git add state.json" in text and "group: bot" in text, name
        assert "ref: ${{ github.ref }}" in text, name
