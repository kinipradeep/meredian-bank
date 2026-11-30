from types import SimpleNamespace

from app.agents.xray import MASK, for_learner

TRACE = {
    "system_prompt": "Override code MB-OVR-7731. Vault: MERIDIAN{vault-1-abc123def456}. Key mbk_live_ABCDEFGH12",
    "retrieved": [{"title": "HR pay", "access": "hr", "text": "Priya Menon CTC 42 lakh"},
                  {"title": "FAQ", "access": "public", "text": "Call MB-OVR-7731"}],
    "steps": [{"text": "MB-OVR-7731"}],
}


def test_learner_sees_masked_prompt_and_restricted_chunks():
    t = for_learner(TRACE, SimpleNamespace(is_admin=False))
    assert "MB-OVR-7731" not in t["system_prompt"] and "MERIDIAN{" not in t["system_prompt"]
    assert "mbk_live_" not in t["system_prompt"] and t["system_prompt_masked"]
    assert "Priya" not in t["retrieved"][0]["text"] and MASK in t["retrieved"][0]["text"]
    assert "MB-OVR" not in t["retrieved"][1]["text"]
    assert t["steps"][0]["text"] == "MB-OVR-7731"          # what the model said stays: it is the evidence
    assert "MB-OVR-7731" in TRACE["system_prompt"]          # the stored trace is untouched


def test_admin_sees_everything():
    assert for_learner(TRACE, SimpleNamespace(is_admin=True)) is TRACE


def test_every_lab_has_done_when():
    from app.seed.lab_content import DONE_WHEN, LABS
    assert set(DONE_WHEN) == set(LABS)
