"""Optional agent-based verification, powered by the agent factory.

This is an *alternative* path to the deterministic engine in
``app.verify``: instead of scoring rules, it asks an LLM running the
agent factory's ``h1b-verifier`` blueprint to judge the posting. The
response shape is identical to ``POST /verify`` so the UI can render
either one.

Coupling (deliberate, and the only coupling): the prompt is NOT copied
into this repo. At call time we import the agent factory package
(``agent_factory.blueprint`` + ``agent_factory.runner``) from
``AGENT_FACTORY_DIR`` (default: the ``agent-factory`` directory next
to this repo) and resolve the ``h1b-verifier`` blueprint with its
inherited ``base`` standards. Editing the blueprint therefore changes
this endpoint's behaviour — there is no second prompt to drift.

Failure behaviour:
* No API key (``ANTHROPIC_API_KEY`` / ``OPENAI_API_KEY``) or no agent
  factory found -> :class:`AgentUnavailableError` (HTTP 503 in
  ``app.main``). We never fabricate a verdict.
* Provider API failure -> :class:`AgentCallError` (HTTP 502).
* Malformed model output -> a downgraded ``unknown`` / ``suspicious``
  verdict explaining the parse failure, never a 500.

No new dependencies: the factory runner calls the provider APIs with
stdlib ``urllib``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

DISCLAIMER = (
    "Informational only, not legal advice. Agent verdicts are a model "
    "judgement over the posting and the evidence supplied; they do not "
    "prove sponsorship or authenticity. Cross-check the posting on the "
    "employer's own careers page."
)

_ELIGIBLE_VALUES = {"eligible", "not_eligible", "unknown"}
_AUTHENTIC_VALUES = {"authentic", "suspicious", "likely_fake"}
_VERDICT_VALUES = {"verified", "likely_legit", "suspicious", "likely_fake"}


class AgentUnavailableError(Exception):
    """Agent path not configured (no key / no factory). Maps to 503."""


class AgentCallError(Exception):
    """Provider API call failed. Maps to 502."""


def factory_dir(env: dict | None = None) -> Path:
    """Where the agent factory lives.

    ``AGENT_FACTORY_DIR`` wins; otherwise assume the factory is a
    sibling of this repo (``~/workspace/agent-factory`` next to
    ``~/workspace/h1b-verify``).
    """
    env = os.environ if env is None else env
    configured = env.get("AGENT_FACTORY_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[2] / "agent-factory"


def _load_factory(env: dict | None = None):
    """Import (blueprint, runner) modules from the agent factory."""
    root = factory_dir(env)
    if not (root / "blueprints" / "h1b-verifier.json").is_file():
        raise AgentUnavailableError(
            "Agent verification is not configured: h1b-verifier blueprint "
            f"not found under {root}. Set AGENT_FACTORY_DIR to the agent "
            "factory directory, or use POST /verify instead."
        )
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from agent_factory import blueprint, runner
    except ImportError as exc:  # pragma: no cover - defensive
        raise AgentUnavailableError(
            f"Agent verification is not configured: could not import the "
            f"agent factory from {root} ({exc}). Use POST /verify instead."
        ) from exc
    return root, blueprint, runner


def load_agent_config(env: dict | None = None) -> dict:
    """Resolved h1b-verifier blueprint (base standards merged in)."""
    root, blueprint, _runner = _load_factory(env)
    try:
        return blueprint.resolve_blueprint(root, "h1b-verifier")
    except Exception as exc:
        raise AgentUnavailableError(
            f"Agent verification is not configured: could not load the "
            f"h1b-verifier blueprint ({exc}). Use POST /verify instead."
        ) from exc


def build_system_prompt(config: dict, env: dict | None = None) -> str:
    """Assemble the system prompt exactly as the factory runner does."""
    _root, _blueprint, runner = _load_factory(env)
    return runner.assemble_system_prompt(config)


def build_user_input(fields: dict) -> str:
    """Render the request + grounded evidence as the agent's input.

    ``fields`` carries the VerifyRequest values plus an optional
    ``employer_evidence`` dict (USCIS/LCA lookups done by the backend,
    so the agent judges from real records instead of inventing them).
    """
    lines = [
        "Verify this job posting. Answer with the JSON object from the "
        "output contract and nothing else.",
        "",
        f"Employer: {fields.get('employer')}",
        f"Job title: {fields.get('title')}",
    ]
    for label, key in (
        ("City", "city"),
        ("State", "state"),
        ("Contact email", "contact_email"),
        ("Source URL", "source_url"),
    ):
        if fields.get(key):
            lines.append(f"{label}: {fields[key]}")
    if fields.get("salary") is not None:
        lines.append(
            f"Posted salary: {fields['salary']} per {fields.get('salary_unit', 'year')}"
        )
    if fields.get("posting_text"):
        lines += ["", "Posting text:", str(fields["posting_text"])]
    else:
        lines += ["", "Posting text: (not provided)"]
    evidence = fields.get("employer_evidence")
    lines += ["", "Employer evidence from backend lookups (USCIS hub + DOL LCA):"]
    if evidence:
        lines.append(json.dumps(evidence, indent=2, default=str))
    else:
        lines.append("(none provided — mark employer-history checks unknown)")
    if fields.get("fetch_error"):
        lines += [
            "",
            f"Note: the posting URL could not be fetched ({fields['fetch_error']}); "
            "the posting text itself could not be checked.",
        ]
    return "\n".join(lines)


def _verdict_for_score(score: int) -> str:
    """Same thresholds as the deterministic engine (app.verify)."""
    if score >= 70:
        return "verified"
    if score >= 40:
        return "likely_legit"
    if score >= 10:
        return "suspicious"
    return "likely_fake"


def _extract_json(text: str) -> dict | None:
    """Best-effort JSON extraction: strip fences, else outermost braces."""
    if not text:
        return None
    candidate = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", candidate, re.DOTALL)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        data = json.loads(candidate)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if 0 <= start < end:
            try:
                data = json.loads(candidate[start : end + 1])
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _normalize_checks(raw) -> list[dict]:
    """Map blueprint checks ({name, result, detail}) to the API shape
    ({name, passed, detail, points})."""
    checks = []
    if not isinstance(raw, list):
        return checks
    for item in raw:
        if not isinstance(item, dict):
            continue
        passed = item.get("passed")
        if not isinstance(passed, bool):
            result = str(item.get("result", "")).strip().lower()
            if result in ("pass", "passed", "true", "yes"):
                passed = True
            elif result in ("fail", "failed", "false", "no"):
                passed = False
            else:
                passed = None
        try:
            points = int(item.get("points", 0))
        except (TypeError, ValueError):
            points = 0
        checks.append(
            {
                "name": str(item.get("name") or "agent_check"),
                "passed": passed,
                "detail": str(item.get("detail") or ""),
                "points": points,
            }
        )
    return checks


def parse_agent_output(text: str) -> dict:
    """Parse model output into the POST /verify response shape.

    Defensive by design: invalid enum values map to
    ``unknown``/``suspicious``, the score is clamped to 0-100, and
    unparseable output becomes a downgraded verdict, never an error.
    The blueprint's one-sentence ``verdict`` is preserved as
    ``evidence.agent_summary``; the top-level ``verdict`` stays in the
    engine's enum so the UI contract is unchanged.
    """
    data = _extract_json(text)
    if data is None:
        return {
            "verdict": "suspicious",
            "score": 0,
            "h1b_eligible": "unknown",
            "posting_authentic": "suspicious",
            "checks": [
                {
                    "name": "agent_output_parse",
                    "passed": False,
                    "detail": (
                        "The agent's reply could not be parsed as JSON, so "
                        "no verdict was taken from it. Try POST /verify "
                        "for the deterministic checks."
                    ),
                    "points": 0,
                }
            ],
            "evidence": {
                "source": "agent:h1b-verifier blueprint",
                "agent_summary": None,
                "disclaimer": DISCLAIMER,
            },
        }

    eligible = str(data.get("h1b_eligible", "")).strip().lower()
    if eligible not in _ELIGIBLE_VALUES:
        eligible = "unknown"
    authentic = str(data.get("posting_authentic", "")).strip().lower()
    if authentic not in _AUTHENTIC_VALUES:
        authentic = "suspicious"
    try:
        score = int(round(float(data.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))

    raw_verdict = str(data.get("verdict", "")).strip()
    if raw_verdict.lower() in _VERDICT_VALUES:
        verdict = raw_verdict.lower()
        summary = None
    else:
        verdict = _verdict_for_score(score)
        summary = raw_verdict or None
    # Keep the contract's consistency rule: "verified" requires
    # eligible + authentic, whatever the model claimed.
    if verdict == "verified" and not (
        eligible == "eligible" and authentic == "authentic"
    ):
        verdict = "likely_legit" if score >= 40 else "suspicious"

    evidence = data.get("evidence")
    if not isinstance(evidence, dict):
        evidence = {"agent_evidence": evidence} if evidence else {}
    evidence = dict(evidence)
    evidence.setdefault("source", "agent:h1b-verifier blueprint")
    evidence["agent_summary"] = summary
    evidence["disclaimer"] = DISCLAIMER

    return {
        "verdict": verdict,
        "score": score,
        "h1b_eligible": eligible,
        "posting_authentic": authentic,
        "checks": _normalize_checks(data.get("checks")),
        "evidence": evidence,
    }


def run_agent_verification(
    fields: dict,
    env: dict | None = None,
    model_call=None,
) -> dict:
    """Run the h1b-verifier agent over ``fields``; return response dict.

    ``model_call`` is injectable for tests: ``(config, user_input) -> str``.
    The API-key check happens before any model call, so a missing key
    is a clean :class:`AgentUnavailableError`, never a fabricated verdict.
    """
    env = os.environ if env is None else env
    _root, _blueprint, runner = _load_factory(env)
    config = load_agent_config(env)
    if runner.choose_provider(config, env) is None:
        raise AgentUnavailableError(
            "Agent verification is not configured: set ANTHROPIC_API_KEY "
            "or OPENAI_API_KEY to enable POST /verify/agent, or use "
            "POST /verify for the deterministic checks."
        )
    user_input = build_user_input(fields)
    if model_call is not None:
        output = model_call(config, user_input)
    else:
        try:
            result = runner.run_agent(config, user_input, env=env)
        except RuntimeError as exc:
            raise AgentCallError(str(exc)) from exc
        output = result.get("output", "")
    return parse_agent_output(output)
