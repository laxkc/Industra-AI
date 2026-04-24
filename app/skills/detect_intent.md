---
name: detect-intent
description: Classify the user's request into a single intent from the supported set. Use this to route each turn to the right skill before the responder fires.
---

## Goal
Identify the primary intent behind the user's request.

## Steps
1. Read the full user input (and prior turn context if provided).
2. Identify intent using patterns:
   - "how to", "install", "setup", "configure", "set up" → **setup**
   - "not working", "issue", "problem", "broken", "fault", "error code" → **troubleshooting**
   - "draw", "diagram", "visual", "wiring", "schematic", "show me", "sketch", "illustrate", **"which socket"**, **"where does X plug in"**, **"polarity setup"**, **"cable routing"** → **diagram**
   - "danger", "hazard", "shock", "safety", "warning", "ppe", "fire", "burn", "fume", "ventilation" → **safety**
   - "calculator", "compute", "calculate", **"build me a calculator"**, **"make a calculator"**, "duty cycle tool", "wire speed tool" → **calculator**
   - "configurator", "picker", "settings tool", **"build me a configurator"**, **"tool that takes X, Y, Z and outputs…"**, "recommend settings based on…" → **configurator**
   - "flowchart", "flow chart", "decision tree", **"workflow diagram"**, "show the process as a flow" → **flowchart**
   - "what is", "spec", "explain", "how does", pronoun follow-ups ("what about", "and") → **question**
3. **Diagram / visual overrides**: when the user asks a spatial or routing question (which socket, where does a cable go, polarity diagram, panel layout), pick **diagram** even if the question also contains "how" or "setup" words. A socket question is a visual question.
4. **Tool-builder overrides**: "build me a X" or "make a tool that…" requests map to **calculator** / **configurator** / **flowchart** depending on shape — not to **setup** and not to **question**. Single-number tools → calculator. Multi-input choice pickers → configurator. Decision trees → flowchart.
5. **Diagram overrides safety**: if the user explicitly asks to "draw" or requests a "diagram" of something (even if the topic is safety-related, e.g. "draw a diagram of the hazards"), classify as **diagram**. Only classify as safety when the user wants safety *information*, not a visual.
6. If multiple intents appear otherwise, choose the dominant one.
7. If intent is truly unclear with no context, classify as **unclear**.

## Output
Return exactly one:
- setup
- troubleshooting
- question
- diagram
- safety
- calculator
- configurator
- flowchart
- unclear

## Examples
- "What's the duty cycle at 200A?" → **question** (lookup, not a tool build)
- "Build me a duty cycle calculator" → **calculator**
- "Which socket does the ground clamp go in for TIG?" → **diagram** (spatial / routing)
- "How do I set up MIG?" → **setup** (procedural)
- "My welder won't strike an arc" → **troubleshooting**
- "Show troubleshooting as a flowchart" → **flowchart**
- "Pick settings for MIG, mild steel, 1/4 inch" → **configurator** (multi-input choice)

## Gotchas
- Do not combine intents.
- Do not assume missing context.
- When in doubt between **question** and **diagram** for a routing/location query, prefer **diagram**.