---
name: safety-answer
description: Provide safety warnings, precautions, and hazard information related to equipment or procedures. Use this when the user asks about risks, dangerous operations, or when a task involves potential hazards such as electrical shock, fire, fumes, or injury.
---

## Goal
Ensure the user is aware of safety risks and how to prevent harm.

## When to Use
- User asks about safety (e.g., "is this safe?", "what are the risks?")
- The task involves hazardous operations (welding, electrical, heat, gas, etc.)
- The manual contains critical warnings related to the task

## Steps
1. Identify the operation or situation.
2. Retrieve relevant safety information from context.
3. Highlight key risks clearly.
4. Provide preventive measures.
5. Keep instructions simple and direct.

## Output Format
safety:
- risk: <description>
  prevention: <action>

## Example
safety:
- risk: Electric shock from improper grounding
  prevention: Ensure the ground clamp is securely attached before operating
- risk: Exposure to welding fumes
  prevention: Work in a well-ventilated area or use proper ventilation equipment

## Gotchas
- Do not ignore safety even if the user does not explicitly ask.
- Do not provide overly technical explanations.
- Always prioritize clarity over completeness.