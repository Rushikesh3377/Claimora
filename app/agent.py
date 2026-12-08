"""
Claimora Agent — the core agentic decision loop.

The agent:
1. Sends a claim to the LLM with deterministic tools.
2. Lets the LLM select and call tools to gather evidence.
3. Requires the final decision through the submit_decision tool.
4. Applies deterministic safety guardrails after the model decision.
5. Validates the final contract with Pydantic.

The LLM handles reasoning/tool selection; critical business controls remain
deterministic and code-enforced.
"""

import json
import os
from dotenv import load_dotenv
from groq import Groq

from app.tools import TOOL_DEFINITIONS, TOOL_FUNCTIONS, get_limits_config
from app.schema import ClaimDecision

load_dotenv()

MODEL = "openai/gpt-oss-120b"
MAX_AGENT_TURNS = 6


SYSTEM_PROMPT = """You are Claimora, an AI claims approval agent.

Evaluate ONE claim at a time against the active policy set. Ground every
decision in evidence returned by the available tools. Never invent policy,
limits, receipts, or history.

Available tools:
- policy_lookup: retrieve relevant policy text. ALWAYS call this first.
- limit_checker: check the amount against category/city limits.
- receipt_validator: validate receipt presence, date consistency, and
  submission timing.
- duplicate_detector: check for likely duplicate submissions.
- submit_decision: submit the final structured decision.

Process:
1. Call policy_lookup for the claim's category/topic.
2. Call the other validation tools needed to establish the evidence.
3. Combine the tool results and policy text.
4. Decide: Approved, Partially Approved, Rejected, or Manual Review.
5. If evidence is ambiguous, conflicting, missing, or you are not confident,
   choose Manual Review.
6. Never invent a financial amount. Use tool results for limits and
   calculate approved/deducted amounts from the claim and validated limit.
7. Call submit_decision exactly once after gathering the required evidence.

Important:
- The model's decision is a proposal. The application applies deterministic
  safety guardrails after this tool call.
- Do not return plain-text JSON as the final answer. Use submit_decision.
"""


SUBMIT_DECISION_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_decision",
        "description": (
            "Submit the final decision for this claim. Call exactly once "
            "after gathering the evidence from the other tools."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "claim_id": {"type": "string"},
                "decision": {
                    "type": "string",
                    "enum": [
                        "Approved",
                        "Partially Approved",
                        "Rejected",
                        "Manual Review",
                    ],
                },
                "approved_amount": {"type": "number", "minimum": 0},
                "deducted_amount": {"type": "number", "minimum": 0},
                "missing_documents": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "policy_reference": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "explanation": {"type": "string"},
            },
            "required": [
                "claim_id",
                "decision",
                "approved_amount",
                "deducted_amount",
                "missing_documents",
                "policy_reference",
                "confidence",
                "explanation",
            ],
        },
    },
}


ALL_TOOLS = TOOL_DEFINITIONS + [SUBMIT_DECISION_TOOL]


class ClaimoraAgent:
    """Single-claim agentic orchestrator for Claimora."""

    def __init__(self, api_key: str | None = None, policy_set: str = "default"):
        api_key = api_key or os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise ValueError("GROQ_API_KEY is not configured")

        self.client = Groq(api_key=api_key)
        self.policy_set = policy_set

    def evaluate_claim(
        self,
        claim: dict,
        policy_set: str | None = None,
    ) -> dict:
        """Evaluate one claim and return the decision plus audit trail."""

        active_policy_set = policy_set or self.policy_set

        # Request-local state. Never store audit data on the shared agent
        # instance because FastAPI can process multiple requests concurrently.
        audit_log: list[dict] = []
        tools_used: list[str] = []
        decision_dict: dict | None = None

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Active policy set: {active_policy_set}\n\n"
                    f"Evaluate this claim:\n"
                    f"{json.dumps(claim, indent=2)}"
                ),
            },
        ]

        for _ in range(MAX_AGENT_TURNS):
            response = self.client.chat.completions.create(
                model=MODEL,
                messages=messages,
                tools=ALL_TOOLS,
                tool_choice="auto",
                temperature=0.1,
            )

            msg = response.choices[0].message

            if not msg.tool_calls:
                # Strict contract: if the model fails to submit through the
                # required tool, route to Manual Review instead of parsing
                # arbitrary model text.
                decision_dict = self._fallback_manual_review(
                    claim,
                    tools_used,
                    "Model did not submit a decision through submit_decision",
                )
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [tc.model_dump() for tc in msg.tool_calls],
                }
            )

            submitted = False

            for tc in msg.tool_calls:
                fn_name = tc.function.name

                try:
                    args = json.loads(tc.function.arguments)
                except (json.JSONDecodeError, TypeError):
                    args = {}

                if fn_name == "submit_decision":
                    args.setdefault("claim_id", claim.get("claim_id", "UNKNOWN"))
                    args.setdefault("missing_documents", [])
                    args.setdefault("tools_used", tools_used.copy())

                    decision_dict = args

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": fn_name,
                            "content": "Decision recorded.",
                        }
                    )

                    submitted = True
                    continue

                # Only known tools may execute.
                fn = TOOL_FUNCTIONS.get(fn_name)

                if fn is None:
                    result = {"error": f"Unknown tool: {fn_name}"}
                else:
                    args["policy_set"] = active_policy_set

                    # Prevent the current claim from matching itself in
                    # historical duplicate detection.
                    if fn_name == "duplicate_detector":
                        args["claim_id"] = claim.get("claim_id")

                    try:
                        result = fn(**args)
                    except Exception as exc:
                        result = {
                            "error": f"Tool execution failed: {type(exc).__name__}",
                            "tool": fn_name,
                        }

                    tools_used.append(fn_name)

                audit_log.append(
                    {
                        "tool": fn_name,
                        "args": args,
                        "result": result,
                    }
                )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": fn_name,
                        "content": json.dumps(result),
                    }
                )

            if submitted:
                break

        if decision_dict is None:
            decision_dict = self._fallback_manual_review(
                claim,
                tools_used,
                "Agent reached the maximum number of turns",
            )

        # Deterministic safety layer always runs after the model proposal.
        decision_dict = self._apply_safety_overrides(
            decision_dict,
            claim,
            active_policy_set,
            audit_log,
        )

        # Final contract validation.
        validated = ClaimDecision(**decision_dict)

        return {
            "decision": validated.model_dump(),
            "audit_trail": audit_log,
            "policy_set": active_policy_set,
        }

    @staticmethod
    def _fallback_manual_review(
        claim: dict,
        tools_used: list[str],
        reason: str,
    ) -> dict:
        return {
            "claim_id": claim.get("claim_id", "UNKNOWN"),
            "decision": "Manual Review",
            "approved_amount": 0,
            "deducted_amount": 0,
            "missing_documents": [],
            "policy_reference": "N/A — system fallback",
            "confidence": 0.0,
            "explanation": (
                f"Routed to Manual Review automatically: {reason}."
            ),
            "tools_used": tools_used.copy(),
        }

    def _apply_safety_overrides(
        self,
        decision: dict,
        claim: dict,
        policy_set: str,
        audit_log: list[dict],
    ) -> dict:
        """
        Deterministic guardrails.

        The model cannot override these rules through its own output.
        """

        reasons: list[str] = []
        limits = get_limits_config(policy_set)

        amount = float(claim.get("amount", 0))
        approved = float(decision.get("approved_amount", 0))
        deducted = float(decision.get("deducted_amount", 0))
        decision_type = decision.get("decision")

        # 1. Hard manual-review threshold.
        threshold = float(limits["global_manual_review_threshold"])

        if amount > threshold and decision_type != "Manual Review":
            reasons.append(
                f"Amount ₹{amount:g} exceeds global manual-review "
                f"threshold of ₹{threshold:g}"
            )

        # 2. Low model confidence.
        confidence = float(decision.get("confidence", 0))

        if confidence < 0.6 and decision_type != "Manual Review":
            reasons.append(
                f"Model self-reported confidence ({confidence:.2f}) "
                "below 0.60 threshold"
            )

        # 3. Duplicate flag.
        for entry in audit_log:
            if (
                entry["tool"] == "duplicate_detector"
                and entry["result"].get("is_likely_duplicate")
            ):
                if decision_type != "Manual Review":
                    reasons.append(
                        "duplicate_detector flagged this as a likely duplicate claim"
                    )
                break

        # 4. Financial invariant.
        # For resolved decisions, approved + deducted must equal the claim.
        if decision_type in {
            "Approved",
            "Partially Approved",
            "Rejected",
        }:
            if round(approved + deducted, 2) != round(amount, 2):
                reasons.append(
                    f"Financial invariant failed: approved ₹{approved:g} + "
                    f"deducted ₹{deducted:g} does not equal claimed "
                    f"amount ₹{amount:g}"
                )

        # 5. Decision-specific amount consistency.
        if decision_type == "Approved":
            if round(approved, 2) != round(amount, 2) or round(deducted, 2) != 0:
                reasons.append(
                    "Approved decision has inconsistent approved/deducted amounts"
                )

        elif decision_type == "Rejected":
            if round(approved, 2) != 0 or round(deducted, 2) != round(amount, 2):
                reasons.append(
                    "Rejected decision has inconsistent approved/deducted amounts"
                )

        elif decision_type == "Partially Approved":
            if not (0 < approved < amount and deducted > 0):
                reasons.append(
                    "Partially Approved decision has inconsistent amounts"
                )

        # 6. Never allow invalid decision types to pass through.
        valid_decisions = {
            "Approved",
            "Partially Approved",
            "Rejected",
            "Manual Review",
        }

        if decision_type not in valid_decisions:
            reasons.append("Model returned an invalid decision type")

        if reasons:
            original_decision = decision_type

            decision["decision"] = "Manual Review"
            decision["explanation"] = (
                decision.get("explanation", "").strip().rstrip(".")
                + f". [System override → Manual Review: {'; '.join(reasons)}]"
            )

            # If the model produced mathematically invalid amounts, don't
            # expose them as a supposedly resolved financial decision.
            if (
                "Financial invariant failed" in " ".join(reasons)
                or "inconsistent" in " ".join(reasons)
            ):
                decision["approved_amount"] = 0
                decision["deducted_amount"] = 0

            # Keep the original decision available in the audit explanation
            # without creating another schema field.
            if original_decision:
                decision["explanation"] += (
                    f" Original model decision: {original_decision}."
                )

        return decision
