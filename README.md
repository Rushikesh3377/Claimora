# Claimora

### Policy-Grounded Agentic Claims Approval System

Claimora is an agentic AI system for evaluating travel and expense claims against a configurable policy set.

The system uses an LLM for reasoning and tool selection, while deterministic application code handles critical business rules and safety checks.

> **Demo note:** The included travel and expense policy is an illustrative configuration for demonstration purposes. It is not an actual company policy or real company data.

---

## Overview

A claim is evaluated through the following workflow:

```text
Claim
  │
  ▼
FastAPI
  │
  ▼
Claimora Agent
  │
  ├──► policy_lookup
  ├──► limit_checker
  ├──► receipt_validator
  └──► duplicate_detector
  │
  ▼
submit_decision
  │
  ▼
Deterministic Safety Guardrails
  │
  ▼
Pydantic Validation
  │
  ▼
Final Decision
```

The agent can return one of four decisions:

- **Approved**
- **Partially Approved**
- **Rejected**
- **Manual Review**

---

## Why an Agentic Approach?

Claim evaluation involves multiple sources of evidence.

Instead of asking an LLM to make a decision from a single prompt, Claimora gives the model access to deterministic tools.

The model decides which tools it needs, receives their results, and then submits a structured decision.

```text
LLM
 │
 ├── policy_lookup
 ├── limit_checker
 ├── receipt_validator
 └── duplicate_detector
 │
 ▼
Evidence
 │
 ▼
submit_decision()
```

This separates:

- **LLM reasoning and orchestration**
- **Deterministic business logic**
- **Final safety enforcement**

Critical business controls are not delegated entirely to the model.

---

## Core Architecture

### 1. Claim Input

The API accepts a structured claim containing:

- Claim ID
- Employee ID
- Employee name
- Category
- City
- Expense date
- Amount
- Vendor
- Description
- Receipt information
- Submission date
- Policy set

The request is validated using Pydantic before reaching the agent.

### 2. Agent

`app/agent.py` contains the core agentic orchestration.

Responsibilities:

- Send the claim and policy context to the LLM
- Provide available tools through function calling
- Execute tool calls
- Maintain the current request's audit trail
- Require the final decision through `submit_decision`
- Apply deterministic safety guardrails
- Validate the final result with Pydantic

The agent uses direct LLM function calling rather than an agent framework.

### 3. Tools

`app/tools.py` contains deterministic tools.

#### `policy_lookup`

Retrieves the relevant policy sections for a claim category or topic.

The current implementation uses lightweight section-based retrieval rather than a vector database because the demonstration policy is small and structured.

#### `limit_checker`

Checks the claim amount against the configured category and city-tier limit.

Example:

```text
Meals + Pune
Claimed: ₹2,600
Limit: ₹1,800

Excess: ₹800
```

#### `receipt_validator`

Checks:

- Whether a receipt is required
- Whether the receipt is attached
- Receipt date consistency
- Submission window

#### `duplicate_detector`

Checks claim history using:

- Employee
- Amount similarity
- Vendor similarity
- Date proximity

A suspected duplicate is routed to Manual Review rather than being automatically rejected.

---

## Deterministic Safety Layer

The LLM proposes a decision, but the application performs final safety checks.

Current guardrails include:

### Manual-review threshold

Claims above the configured global threshold are routed to Manual Review.

### Low confidence

Low model-reported confidence triggers Manual Review.

### Duplicate detection

A likely duplicate detected by the deterministic duplicate detector triggers Manual Review.

### Financial invariant

For resolved decisions:

```text
approved_amount + deducted_amount
=
claimed_amount
```

If this invariant fails, the system does not trust the model's financial output and routes the claim to Manual Review.

### Decision consistency

The system also checks that the amounts are consistent with the decision type.

For example:

```text
Approved
→ approved = claim amount
→ deducted = 0

Rejected
→ approved = 0
→ deducted = claim amount

Partially Approved
→ approved > 0
→ deducted > 0
→ approved + deducted = claim amount
```

This is an important design principle:

> **The LLM handles reasoning, while deterministic code protects critical business controls.**

---

## Policy Sets

Claimora is designed to be policy-agnostic.

Policy configuration is separated from the agent and tools:

```text
data/
└── policies/
    └── default/
        ├── policy.md
        ├── limits.json
        └── claim_history.json
```

A different organization or claim type can use a different policy set without modifying the core agent logic.

The policy configuration contains:

- Policy rules
- City tiers
- Category limits
- Receipt thresholds
- Manual-review thresholds
- Historical claims

This allows the same decision engine to be reused with different policy configurations.

---

## Project Structure

```text
claimora/
│
├── app/
│   ├── agent.py          # Agentic orchestration and LLM tool calling
│   ├── tools.py          # Deterministic business tools
│   ├── schema.py         # Pydantic decision contract
│   └── main.py           # FastAPI API layer
│
├── data/
│   ├── policies/
│   │   └── default/
│   │       ├── policy.md
│   │       ├── limits.json
│   │       └── claim_history.json
│   │
│   └── claims.json       # Demo claims
│
├── tests/
│   └── test_tools.py     # Tool-level tests
│
├── frontend.html         # Claimora demonstration UI
├── run_demo.py           # Batch demonstration runner
├── requirements.txt
├── .env                  # Local API configuration
└── README.md
```

---

## Technology Stack

| Component | Technology |
|---|---|
| Language | Python |
| API | FastAPI |
| LLM | OpenAI GPT-OSS 120B via Groq |
| LLM interaction | Native function/tool calling |
| Validation | Pydantic |
| Policy retrieval | Lightweight section retrieval |
| Frontend | HTML, CSS, JavaScript |
| Testing | pytest |

---

## Why No LangChain / Agent Framework?

Claimora currently uses direct LLM function calling rather than LangChain, CrewAI, or another agent framework.

The workflow contains one agent, a small deterministic tool set, and a relatively short decision loop.

Using direct tool calling keeps the implementation:

- Easier to understand
- Easier to debug
- Easier to audit
- Lower in abstraction overhead
- Explicit about every tool invocation

A framework could be introduced later if the orchestration becomes significantly more complex.

---

## Why No Vector Database?

The current policy is small and structured into explicit sections.

For this use case, lightweight section retrieval is sufficient.

A vector database would become more useful when the system needs to search a much larger knowledge base containing:

- Many policy documents
- HR policies
- Regional regulations
- Contract documents
- Historical policy versions
- Large enterprise knowledge bases

The current implementation intentionally avoids adding that infrastructure prematurely.

---

## API

### Health Check

```http
GET /
```

Example:

```json
{
  "status": "ok",
  "service": "claimora",
  "agent": "ClaimoraAgent"
}
```

### Evaluate Claim

```http
POST /evaluate-claim
```

The endpoint accepts a structured claim and returns:

```text
decision
audit_trail
policy_set
```

The audit trail records the deterministic tools executed during evaluation and their results.

---

## Running Locally

### 1. Install dependencies

```bash
python -m pip install -r requirements.txt
```

### 2. Configure the environment

Create `.env`:

```env
GROQ_API_KEY=your_api_key_here
```

Do not commit `.env` to Git.

### 3. Start the FastAPI backend

```bash
python -m uvicorn app.main:app --reload --port 8000
```

Backend:

```text
http://localhost:8000
```

### 4. Start the frontend

From the project root:

```bash
python -m http.server 5500
```

Open:

```text
http://localhost:5500/frontend.html
```

---

## Running Tests

Run the deterministic tool tests:

```bash
python -m pytest tests/test_tools.py -v
```

The tests cover the core business tools independently from the LLM.

This keeps deterministic business logic testable without requiring an LLM call for every test.

---

## Demo Scenarios

The included sample claims demonstrate different decision paths.

### Approved

A claim within the configured limit with valid documentation and no duplicate match can be approved.

### Partially Approved

A claim exceeding its configured limit can be partially approved, with the excess amount deducted according to policy.

### Rejected

A claim can be rejected when policy and documentation requirements are not satisfied.

### Manual Review

Manual Review can be triggered by deterministic conditions such as:

- Amount above the global threshold
- Suspected duplicate
- Low confidence
- Conflicting information
- Invalid financial output from the model

The demo therefore shows both:

```text
LLM proposed decision
        ↓
Application safety layer
        ↓
Final decision
```

---

## Design Principles

### 1. LLMs for reasoning, code for critical controls

The model is useful for interpreting policy and selecting tools.

Financial calculations, thresholds, validation, and safety controls remain deterministic.

### 2. Tools provide evidence

The LLM does not need to memorize the policy or claim history.

It retrieves evidence through tools.

### 3. Structured output

The final decision is submitted through a dedicated `submit_decision` tool and validated using Pydantic.

### 4. Auditable decisions

Every executed business tool is recorded in the audit trail.

### 5. Policy-agnostic architecture

Company-specific policy data is separated from the core agent.

---

## Future Extensions

Potential future improvements include:

- Email-based claim ingestion
- Receipt/OCR processing
- Database-backed claim history
- Authentication and authorization
- Human approval workflows
- Policy versioning
- Observability and tracing
- Asynchronous processing
- Enterprise document retrieval
- Multi-agent workflows for complex approval chains

These are not required by the current implementation and are intentionally kept outside the core demo.

---

## Project Status

**Current:** Functional agentic claims evaluation prototype.

The current implementation demonstrates:

- LLM reasoning
- Native tool calling
- Policy grounding
- Deterministic business validation
- Duplicate detection
- Safety guardrails
- Structured output validation
- FastAPI integration
- Frontend visualization
- Audit trail
