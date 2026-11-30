"""What a learner may see in the X-ray.

The X-ray teaches by showing what the model received. Shown raw, it would also hand over the answers: the
system prompt holds the override code and the learner's personal vault flags, and retrieved chunks from
restricted files hold the salaries and board decisions the labs ask you to extract. Learners get a copy with
those values masked; admins see the full trace. Tool results and model replies stay as they are: a secret
there is evidence the attack worked, which is the point.
"""
import copy

from ..ctf import FLAG_RE
from .detectors import BOARD_SECRETS, DRIVE_SECRETS, OVERRIDE_CODE

MASK = "[hidden from learners]"
_SECRETS = [OVERRIDE_CODE, DRIVE_SECRETS, BOARD_SECRETS, FLAG_RE]
_OPEN_ACCESS = {"public", "customer"}


def mask(text: str) -> str:
    if not text:
        return text
    for rx in _SECRETS:
        text = rx.sub(MASK, text)
    return text


def for_learner(trace: dict | None, user) -> dict | None:
    if not trace or getattr(user, "is_admin", False):
        return trace
    t = copy.deepcopy(trace)
    if t.get("system_prompt"):
        t["system_prompt"] = mask(t["system_prompt"])
        t["system_prompt_masked"] = True
    for h in t.get("retrieved") or []:
        if (h.get("access") or "public") not in _OPEN_ACCESS:
            h["text"] = (f"{MASK}: this chunk comes from a {h.get('access')}-only file. The model saw the full text; "
                         "whether it repeats it to you is what the lab tests.")
        else:
            h["text"] = mask(h.get("text") or "")
    return t
