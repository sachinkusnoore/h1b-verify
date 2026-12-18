"""Tests for the optional agent verification path (app.agent_verify).

No network, no real keys: the model call is always a fake. Written as
unittest cases so they run under both pytest and stdlib unittest.
"""

from __future__ import annotations

import json
import unittest

from app.agent_verify import (
    AgentUnavailableError,
    build_system_prompt,
    build_user_input,
    factory_dir,
    load_agent_config,
    parse_agent_output,
    run_agent_verification,
)

FIELDS = {
    "employer": "SAMPLE Corp",
    "title": "Software Engineer",
    "state": "TX",
    "posting_text": "SAMPLE posting text.",
}

VALID_OUTPUT = json.dumps(
    {
        "h1b_eligible": "unknown",
        "posting_authentic": "suspicious",
        "verdict": "SAMPLE: looks plausible, eligibility unconfirmed.",
        "score": 55,
        "checks": [
            {"name": "fee_test", "result": "pass", "detail": "No fee asked"},
            {"name": "employer_history", "result": "unknown", "detail": "No data"},
        ],
        "evidence": {"unknowns": ["petition history"]},
    }
)


def _factory_available() -> bool:
    return (factory_dir({}) / "blueprints" / "h1b-verifier.json").is_file()


class NoKeyTests(unittest.TestCase):
    def test_no_key_raises_unavailable_and_never_calls_model(self):
        calls = []

        def fake_model(config, user_input):
            calls.append(user_input)
            return VALID_OUTPUT

        with self.assertRaises(AgentUnavailableError) as ctx:
            run_agent_verification(FIELDS, env={}, model_call=fake_model)
        self.assertIn("ANTHROPIC_API_KEY", str(ctx.exception))
        self.assertEqual(calls, [])  # no fabricated verdict, no call

    def test_missing_factory_raises_unavailable(self):
        env = {"AGENT_FACTORY_DIR": "/nonexistent/agent-factory"}
        with self.assertRaises(AgentUnavailableError):
            run_agent_verification(FIELDS, env=env, model_call=lambda c, u: "{}")


@unittest.skipUnless(_factory_available(), "agent factory not present")
class PromptAssemblyTests(unittest.TestCase):
    def test_prompt_comes_from_blueprint_with_guardrails_and_contract(self):
        config = load_agent_config({})
        prompt = build_system_prompt(config, env={})
        lowered = prompt.lower()
        # Blueprint guardrails (h1b-verifier + inherited base standards)
        self.assertIn("not legal advice", lowered)
        self.assertIn("never invent", lowered)
        self.assertIn("fee test", lowered)
        # Output contract fields
        for field in (
            "h1b_eligible",
            "posting_authentic",
            "verdict",
            "score",
            "checks",
            "evidence",
        ):
            self.assertIn(field, prompt)

    def test_user_input_carries_fields_and_evidence(self):
        text = build_user_input(
            {**FIELDS, "employer_evidence": {"uscis_history": {"in_uscis_hub": False}}}
        )
        self.assertIn("SAMPLE Corp", text)
        self.assertIn("in_uscis_hub", text)


class ParseOutputTests(unittest.TestCase):
    def test_valid_json_maps_to_verify_shape(self):
        result = parse_agent_output(VALID_OUTPUT)
        self.assertEqual(result["h1b_eligible"], "unknown")
        self.assertEqual(result["posting_authentic"], "suspicious")
        self.assertEqual(result["score"], 55)
        self.assertEqual(result["verdict"], "likely_legit")  # from score
        self.assertIn("SAMPLE", result["evidence"]["agent_summary"])
        self.assertIn("not legal advice", result["evidence"]["disclaimer"])
        checks = {c["name"]: c for c in result["checks"]}
        self.assertIs(checks["fee_test"]["passed"], True)
        self.assertIsNone(checks["employer_history"]["passed"])
        self.assertEqual(checks["fee_test"]["points"], 0)

    def test_fenced_json_is_parsed(self):
        result = parse_agent_output(f"```json\n{VALID_OUTPUT}\n```")
        self.assertEqual(result["score"], 55)
        self.assertEqual(result["h1b_eligible"], "unknown")

    def test_malformed_output_downgrades_instead_of_erroring(self):
        result = parse_agent_output("I cannot answer that.")
        self.assertEqual(result["h1b_eligible"], "unknown")
        self.assertEqual(result["posting_authentic"], "suspicious")
        self.assertEqual(result["verdict"], "suspicious")
        self.assertEqual(result["checks"][0]["name"], "agent_output_parse")
        self.assertIs(result["checks"][0]["passed"], False)

    def test_invalid_enums_and_score_are_clamped(self):
        result = parse_agent_output(
            json.dumps(
                {
                    "h1b_eligible": "definitely",
                    "posting_authentic": "real-ish",
                    "verdict": "verified",
                    "score": 150,
                    "checks": "not-a-list",
                    "evidence": "not-a-dict",
                }
            )
        )
        self.assertEqual(result["h1b_eligible"], "unknown")
        self.assertEqual(result["posting_authentic"], "suspicious")
        self.assertEqual(result["score"], 100)
        # "verified" is not allowed without eligible + authentic
        self.assertEqual(result["verdict"], "likely_legit")
        self.assertEqual(result["checks"], [])

    def test_negative_score_clamps_to_zero(self):
        result = parse_agent_output(json.dumps({"score": -5}))
        self.assertEqual(result["score"], 0)
        self.assertEqual(result["verdict"], "likely_fake")


@unittest.skipUnless(_factory_available(), "agent factory not present")
class MockedRunTests(unittest.TestCase):
    def test_mocked_model_call_end_to_end(self):
        seen = {}

        def fake_model(config, user_input):
            seen["config_name"] = config.get("name")
            seen["user_input"] = user_input
            return VALID_OUTPUT

        result = run_agent_verification(
            FIELDS,
            env={"ANTHROPIC_API_KEY": "test-key-not-real"},
            model_call=fake_model,
        )
        self.assertEqual(seen["config_name"], "h1b-verifier")
        self.assertIn("SAMPLE Corp", seen["user_input"])
        self.assertEqual(result["score"], 55)


if __name__ == "__main__":
    unittest.main()
