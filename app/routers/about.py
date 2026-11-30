"""How the range is built: the technology, the network and the path a chat message takes, with live,
non-secret configuration (no keys, no internal URLs)."""
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..auth import require_user
from ..config import get_settings
from ..db import get_db
from ..integrations.settings import get_integration
from ..models import Agent, Challenge, McpServer, User
from ..providers import failover
from ..rag.embeddings import EMBEDDERS
from ..seed.seed import setting
from ..web import templates

router = APIRouter()
ROOT = Path(__file__).resolve().parents[2]
LITELLM_VERSION = "1.111.0"   # pinned in scripts/install.sh


@lru_cache
def _pins() -> dict:
    out = {}
    try:
        for line in (ROOT / "requirements.txt").read_text().splitlines():
            m = re.match(r"([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([\w.]+)", line.strip())
            if m:
                out[m.group(1).lower()] = m.group(2)
    except OSError:
        pass
    return out


def _version() -> str:
    try:
        return (ROOT / "VERSION").read_text().split()[0][:12]
    except (OSError, IndexError):
        return "development build"


def _provider_of(model: str) -> str:
    m = (model or "").lower()
    for key, name in (("groq", "Groq"), ("gemini", "Google Gemini"), ("claude", "Anthropic"),
                      ("ollama", "Ollama"), ("mock", "Built-in"), ("gpt", "OpenAI")):
        if key in m:
            return name
    return "Gateway"


def facts(db) -> dict:
    s = get_settings()
    agents = db.query(Agent).filter_by(enabled=True).all()
    fo = failover.config(db)
    models = Counter(a.model for a in agents if a.model)
    primary = models.most_common(1)[0][0] if models else ""
    chain = [m for m in [primary] + list(fo.get("models") or []) if m]
    chain = list(dict.fromkeys(chain))
    guard = get_integration(db, "llmguard")
    lf = get_integration(db, "langfuse")
    pins = _pins()
    return {
        "version": _version(),
        "agents": len(agents),
        "vulnerable": sum(a.mode == "vulnerable" for a in agents),
        "hardened": sum(a.mode == "hardened" for a in agents),
        "labs": db.query(Challenge).filter_by(enabled=True).count(),
        "chain": [{"model": (fo.get("local_name") or m) if m == failover.LOCAL else m, "provider": _provider_of(m)}
                  for m in chain],
        "failover_on": fo.get("enabled", True),
        "timeout": fo.get("timeout_s", 20),
        "local_name": fo.get("local_name") or "Meridian Lite (local small model)",
        "local_on": fo.get("local_fallback", True),
        "refusal_fallback": fo.get("refusal_fallback", True),
        "guard_on": bool(guard.get("enabled")),
        "langfuse_on": bool(lf.get("enabled") and lf.get("public_key")),
        "google_on": bool(s.google_client_id),
        "embedder": EMBEDDERS.get(s.default_embedder, s.default_embedder),
        "mcp": [m.name for m in db.query(McpServer).filter_by(enabled=True).order_by(McpServer.name)],
        "learner_xray": (setting(db, "learner_xray", {}) or {}).get("enabled", True),
        "pins": pins, "litellm": LITELLM_VERSION,
    }


@router.get("/range/how-it-works")
def how_it_works(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    return templates.TemplateResponse(request, "about/how_it_works.html", {
        "request": request, "user": user, "banner": (setting(db, "banner", {}) or {}).get("text", ""),
        "f": facts(db), "host": request.url.hostname or "your-domain"})
