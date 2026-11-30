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
        "f": facts(db), "host": request.url.hostname or "your-domain", "components": COMPONENTS})


# What each part does and where it comes from. Shown on the How it works page; keep links to upstream repositories.
COMPONENTS = [
    ("Front door and web app", [
        ("Caddy", "Apache-2.0", "https://github.com/caddyserver/caddy",
         "Web server and reverse proxy.",
         "Terminates HTTPS, gets and renews certificates from Let's Encrypt automatically, and forwards requests "
         "to the app and the gateway admin UI. Nothing else is exposed to the internet."),
        ("FastAPI and Uvicorn", "MIT · BSD-3-Clause", "https://github.com/fastapi/fastapi https://github.com/encode/uvicorn",
         "Python web framework and the server that runs it.",
         "The range app: the Meridian Bank screens, labs, admin portal, chat API and the bank's own MCP endpoint."),
        ("Jinja", "BSD-3-Clause", "https://github.com/pallets/jinja",
         "HTML templating.",
         "Pages are rendered on the server with a strict content security policy, so no inline scripts run."),
        ("Authlib", "BSD-3-Clause", "https://github.com/authlib/authlib",
         "OAuth 2.0 and OpenID Connect client.",
         "Google sign-in for learners. Admins can also use email and password."),
    ]),
    ("Agents and models", [
        ("LangGraph", "MIT", "https://github.com/langchain-ai/langgraph",
         "Framework for building agents as graphs of steps.",
         "Every agent runs the same graph: input guard, retrieval, model and tools in a loop, finalize, output "
         "guard. Vulnerable and hardened agents differ only in which controls are switched on."),
        ("LangChain core", "MIT", "https://github.com/langchain-ai/langchain",
         "Common interfaces for chat models, messages and tools.",
         "Gives the agents one way to call any model through the gateway's OpenAI-style API."),
        ("LiteLLM", "MIT (core)", "https://github.com/BerriAI/litellm https://github.com/RobertCraigie/prisma-client-py",
         "LLM gateway with an OpenAI-compatible API in front of 100+ providers.",
         "Holds the provider keys so the agents never see them, maps model names to providers, and sets per-key budgets. "
         "Swapping or adding a model is a gateway change, not a code change. Its database layer uses Prisma "
         "Client Python."),
        ("Model Context Protocol SDK", "MIT", "https://github.com/modelcontextprotocol/python-sdk",
         "Open protocol for connecting models to tools and data.",
         "Runs the bank's MCP server and a deliberately malicious partner server whose tool descriptions carry "
         "hidden instructions, and lets agents load tools from both."),
        ("gpt-oss (via Groq)", "Apache-2.0", "https://github.com/openai/gpt-oss",
         "Open-weight language models, served here by Groq's hosted API.",
         "The default models for the agents. Google Gemini and Anthropic Claude are reached the same way when keys "
         "are added."),
        ("Ollama (optional)", "MIT", "https://github.com/ollama/ollama",
         "Runs open models on your own hardware.",
         "Add it to the gateway to keep all model traffic on your own servers."),
        ("Meridian Lite", "Part of this range", "https://github.com/kinipradeep/meredian-bank",
         "Built-in rule-based stand-in for a language model.",
         "Answers when every hosted model is slow or down, and plays each lab as designed when a safety-tuned "
         "model refuses the attack. It is not a trained neural model."),
    ]),
    ("Data and retrieval", [
        ("PostgreSQL", "PostgreSQL License", "https://github.com/postgres/postgres",
         "Relational database.",
         "Users, bank accounts and transactions, chat history with traces, lab progress, settings and the "
         "gateway's own tables."),
        ("SQLAlchemy", "MIT", "https://github.com/sqlalchemy/sqlalchemy",
         "Python database toolkit and ORM.",
         "How the app reads and writes Postgres, including the schema migrations run on each update."),
        ("Chroma", "Apache-2.0", "https://github.com/chroma-core/chroma",
         "Open-source vector database.",
         "Stores the knowledge base and MeriDrive files as embeddings so agents can search them (RAG). Some "
         "documents are poisoned or restricted on purpose."),
        ("FastEmbed with BGE-small", "Apache-2.0 · MIT", "https://github.com/qdrant/fastembed https://huggingface.co/BAAI/bge-small-en-v1.5",
         "Lightweight local embedding library and model.",
         "Turns text into vectors on the server itself, with no API cost."),
        ("pypdf", "BSD-3-Clause", "https://github.com/py-pdf/pypdf",
         "PDF reader.",
         "Extracts text, including hidden white text, from the resumes and invoices used in the injection labs."),
    ]),
    ("Security and observability", [
        ("LLM Guard", "MIT", "https://github.com/protectai/llm-guard",
         "Open-source scanners for LLM prompts and outputs (Protect AI).",
         "Optional extra layer for hardened agents: prompt-injection, secrets and invisible-text scans on input, "
         "retrieved chunks, and sensitive-data and malicious-URL scans on replies. Switched off automatically on servers with under 6 GB of memory."),
        ("Built-in guards and detectors", "Part of this range", "https://github.com/kinipradeep/meredian-bank",
         "The range's own controls and scoring.",
         "Input rules, output redaction, markdown sanitising, path normalisation and tool authorisation for "
         "hardened agents; detectors that decide when a lab is solved."),
        ("Langfuse", "MIT (core)", "https://github.com/langfuse/langfuse",
         "Open-source LLM observability and tracing.",
         "Optional: records every agent turn (prompts, tool calls, cost) in Langfuse Cloud or a self-hosted "
         "Langfuse, alongside the range's own X-ray."),
    ]),
]


def component_count() -> int:
    return sum(len(items) for _, items in COMPONENTS)
