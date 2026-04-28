---
name: detect-intent
description: Classify the user's request into a single intent from the supported set. Use this to route each turn to the right skill before the responder fires.
---

## Goal
Identify the primary intent behind the user's request.

## The single most important rule: shape over topic

Artifact intents (**diagram**, **flowchart**, **calculator**, **configurator**) require an
**imperative drawing/building verb** ("show", "draw", "illustrate", "sketch",
"build", "make", "configure", "plot"). Without one, the request is a
**question** — even when it references something visual or spatial.

A wh-question about geometry ("Which socket does X plug into?", "Where does
the gas hose connect?", "What pin is the foot pedal on?") expects a
**discrete textual answer** like *"the negative socket [page 27]"* — not a
generated SVG. Route those to **question**.

The intent is determined by *what kind of answer the user wants*, not by what
nouns the question contains. "Socket", "TIG", "ground clamp", "wiring",
"polarity" are all topics that can be answered as text OR drawn as a
diagram — the user's verb is the deciding signal.

## Steps
1. Read the full user input (and prior turn context if provided).
2. Identify the **verb shape** first:
   - **Imperative drawing verb** ("show", "draw", "illustrate", "sketch",
     "diagram", "graph", "plot") + visual topic → **diagram** / **flowchart**
   - **Imperative building verb** ("build", "make", "create") + tool-shaped
     noun ("calculator", "configurator", "picker", "tool") → **calculator** /
     **configurator** / **flowchart**
   - **Wh-question** ("which", "what", "where", "how", "why") with NO
     imperative drawing/building verb → **question** (or **setup** /
     **troubleshooting** / **safety** based on topic, see below)
3. If the verb shape didn't fix the intent, refine by topic:
   - "how to", "install", "setup", "set up", "configure (a process)" →
     **setup** (procedural answer expected)
   - "not working", "issue", "problem", "broken", "fault", "error code" →
     **troubleshooting**
   - "danger", "hazard", "shock", "safety", "warning", "ppe", "fire", "burn",
     "fume", "ventilation" → **safety**
   - "what is", "spec", "explain", "how does", pronoun follow-ups
     ("what about", "and") → **question**
4. **Tool-builder requests dominate**: "build me a X" / "make a tool that…"
   requests map to **calculator** / **configurator** / **flowchart** depending
   on shape — not to **setup** and not to **question**. Single-number tools
   → calculator. Multi-input choice pickers → configurator. Decision trees
   → flowchart.
5. **Drawing requests dominate safety**: if the user explicitly asks to "draw"
   or requests a "diagram" of something (even if the topic is safety-related,
   e.g. "draw a diagram of the hazards"), classify as **diagram**. Only
   classify as **safety** when the user wants safety *information*.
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

## Examples — shape over topic

**Wh-questions stay as `question` even when they reference geometry / wiring:**
- "Which socket does the ground clamp go in for TIG?" → **question**
  *(answer is a discrete value — "the negative socket". No imperative verb.)*
- "Where does the gas hose connect?" → **question**
- "What pin is the foot pedal on?" → **question**
- "Which polarity is correct for aluminium?" → **question**

**Imperative drawing/building verbs route to artifact intents:**
- "Show me the wiring for stick welding" → **diagram**
- "Draw the ground clamp wiring path" → **diagram**
- "Illustrate the gas-hose routing" → **diagram**
- "Build me a duty cycle calculator" → **calculator**
- "Make a tool that picks settings for MIG / steel / thickness" → **configurator**
- "Show troubleshooting as a flowchart" → **flowchart**

**Topic-based examples (no imperative needed):**
- "What's the duty cycle at 200A?" → **question** (lookup)
- "How do I set up MIG?" → **setup** (procedural)
- "My welder won't strike an arc" → **troubleshooting**
- "What PPE do I need for welding?" → **safety**

## Gotchas
- Do not combine intents.
- Do not assume missing context.
- A wh-question with spatial/wiring nouns BUT no imperative drawing verb is
  still a **question**, not a **diagram**. The user wants a sentence
  answering "which X is it", not a generated picture.