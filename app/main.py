"""
Claimora API.

Run with:
    python -m uvicorn app.main:app --reload --port 8000
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.agent import ClaimoraAgent


app = FastAPI(title="Claimora — AI Claims Approval Platform")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Restrict to the frontend domain in production.
    allow_methods=["*"],
    allow_headers=["*"],
)

agent = ClaimoraAgent()


class ClaimInput(BaseModel):
    claim_id: str
    employee_id: str
    employee_name: str
    category: str
    city: str
    date: str
    amount: float
    vendor: str
    description: str
    receipt_attached: bool
    receipt_date: str | None = None
    submitted_date: str
    policy_set: str = "default"


@app.get("/")
def root():
    return {
        "status": "ok",
        "service": "claimora",
        "agent": "ClaimoraAgent",
    }


@app.post("/evaluate-claim")
def evaluate_claim(claim: ClaimInput):
    try:
        data = claim.model_dump()
        policy_set = data.pop("policy_set")

        return agent.evaluate_claim(
            data,
            policy_set=policy_set,
        )

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except Exception:
        # Avoid exposing internal implementation details in production.
        raise HTTPException(
            status_code=500,
            detail="Claim evaluation failed",
        )
