"""
Starter-question schemas — Forge v6 dynamic starters (S-2).

Mirrors `web/lib/schemas/starter.ts`.  The zod drift-CI diffs the two on
every PR; divergence fails CI.  Field-for-field parity is load-bearing.
"""

from typing import Literal

from pydantic import BaseModel, Field

StarterIntent = Literal[
    "duty_cycle",
    "troubleshooting",
    "setup",
    "general",
    "safety",
]

StarterOutput = Literal[
    "calculator",
    "flowchart",
    "diagram",
    "card",
    "text",
]


class StarterQuestion(BaseModel):
    """One starter prompt rendered in the Ready summary 'Try asking' card."""

    id: str
    label: str = Field(..., min_length=1, max_length=24)
    intent: StarterIntent
    output_type: StarterOutput
    text: str = Field(..., min_length=1, max_length=200)


class StarterQuestionsResponse(BaseModel):
    """Response envelope — always exactly 4 items, client enforces .length(4)."""

    items: list[StarterQuestion] = Field(..., min_length=4, max_length=4)
