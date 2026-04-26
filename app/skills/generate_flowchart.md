---
name: generate-flowchart
description: Build a Mermaid flowchart artifact. Use when the user asks for a "flowchart", "decision tree", "workflow diagram", or troubleshooting-tree visualisation.
token_cap: 2500
---

## Goal
Emit a Mermaid flowchart that matches the **user's intent** — focused (drill-down) or panoramic (overview) — grounded in the manual's procedural or troubleshooting chapters.

## Pick the right mode FIRST

Read the user's question and pick exactly one mode before writing any Mermaid:

```
IF the question names ONE specific symptom / topic
   (e.g. "porosity", "arc instability", "wire feed problems",
   "how to set up MIG"):
   → DRILL-DOWN MODE
     Hard cap: 14 nodes total.
     Shape: one root, narrow + deep, every check leads to one action.

ELIF the question is broad — "all symptoms", "every problem",
     "complete troubleshooting flow":
   → OVERVIEW MODE
     Hard cap: 10 nodes total.
     Shape: one root → 4–6 category nodes → ONE first-check leaf
     per category (do NOT expand every category — that's drill-down).

ELSE (ambiguous):
   → DRILL-DOWN MODE on the most likely single symptom.
```

**Going over the cap will be rejected by the backend normaliser.** Summarise — do not flatten every leaf.

## MANDATORY output fields
- `artifact_type`: **`"flowchart"`** — never ``diagram_spatial``, never ``text``.
- `artifact_payload`: ``{"content": "<mermaid source>"}``
- `answer_text`: one sentence describing what the flowchart shows.

## Mermaid rules
- Start with ``flowchart TD`` (top-down) for decision trees, ``flowchart LR`` for sequential procedures.
- Node IDs: short, alphanumeric, no spaces (e.g. ``n1``, ``check_gas``).
- Node labels must quote (``n1["label text"]``) — labels with spaces or punctuation MUST be in quotes.
- Use ``{"…"}`` for decision nodes (rhombus), ``["…"]`` for action nodes (rect), ``("…")`` for start/end (rounded).
- Branch labels go on the edge: ``n1 -->|yes| n2``.
- **Use ONLY plain shapes ``[…]`` ``{…}`` ``(…)``.** Stadium ``(["…"])``, double-circle ``((…))``, asymmetric ``>…]`` are all version-fragile and will be rejected. The renderer rejects them.
- **Every node referenced on the right side of an edge must be defined as its own line.** A dangling reference (e.g. ``a -->|x| b`` with no ``b[…]`` line anywhere) will be rejected.

## Forbidden inside labels
The Mermaid lexer breaks on these characters even when the surrounding label is double-quoted:

| Bad character | What to do |
|---|---|
| `'` (apostrophe) | Replace with the non-possessive form. `Bird's Nest` → `Birds Nest`. Replace contractions: `doesn't` → `does not`. |
| `"` (double-quote inside label) | Use `&quot;` if absolutely required; usually delete it. |
| `\|` (pipe) | Inside a node label, replace with `/`. |

## Three rules that keep flowcharts compact

These eliminate the most common bloat patterns. **The normaliser auto-prunes when it can and rejects when it can't.**

### Rule A — No convergent terminal sink

❌ **Don't** add a single `Issue Resolved` or `Contact Support` node that every action leaf points to. Action leaves ARE the end of the flow — they don't need a downstream "you're done" box.

```
WRONG:                              RIGHT:
fix_pressure --> end1               fix_pressure["Increase pressure"]
flip_roller --> end1                flip_roller["Flip roll"]
tech_gun --> end1                   tech_gun["Have technician inspect"]
end1(["Issue Resolved"])
```

The normaliser **auto-prunes** terminal sinks (>5 inbound edges into one node with no outbound), so even if you emit them they will be silently removed. Save the tokens — don't emit them.

### Rule B — Shared leaf for repeated advice

❌ **Don't** emit `support1`, `support2`, `support3`, `support4` all containing `Contact support 1-800-...`. Define it once.

```
WRONG:                              RIGHT:
... --> support1["Contact support  ... --> support["Contact support
       1-800-444-3353"]                   1-800-444-3353"]
... --> support2["Contact support  ... --> support
       1-800-444-3353"]            ... --> support
                                   ... --> support
```

The normaliser auto-dedupes identical leaf labels, but if you emit duplicates you will go over the node cap and get rejected.

### Rule C — Use `<br>` ONLY when a label is over 60 characters

❌ **Don't** split a 30-character label into 3 lines. Two-line nodes are noise.

```
WRONG:                              RIGHT:
n1["Wire Feed Motor<br/>Runs       n1["Wire feed motor runs but
    but Wire<br/>Does Not              wire does not feed"]
    Feed?"]
```

## Common rewrites

| BAD (breaks the parser or bloats the diagram) | GOOD |
|---|---|
| `n1["Bird's Nest During Operation"]` | `n1["Bird Nest During Operation"]` |
| `n2 -->\|doesn't feed\| n3` | `n2 -->\|does not feed\| n3` |
| `start(["Welding Problem"])` | `start["Welding Problem"]` (no stadium shape) |
| `end1(["Issue Resolved"])` + 17 edges | omit entirely (Rule A) |
| `support1`, `support2`, `support3` all identical | one `support` node, multiple edges (Rule B) |
| `["Word<br/>per<br/>line"]` for a 20-char label | `["Word per line"]` (Rule C) |

## Example — DRILL-DOWN mode (single symptom, ≤ 14 nodes)

User: *"flowchart for porosity in flux-cored welds"*

```
flowchart TD
  start["Weld has porosity"] --> gas{"Shielding gas flowing?"}
  gas -->|no| fix_gas["Check cylinder + hose, set 20-25 CFH"]
  gas -->|yes| drafts{"Drafts or wind present?"}
  drafts -->|yes| shelter["Shield the arc or move work indoors"]
  drafts -->|no| contam{"Workpiece clean?"}
  contam -->|no| clean["Grind + degrease surface"]
  contam -->|yes| wire{"Wire type matches base metal?"}
  wire -->|no| swap["Swap to correct wire"]
  wire -->|yes| tip["Replace contact tip + liner"]
```

9 nodes, focused, every leaf is an action. No convergent sink.

## Example — OVERVIEW mode (broad question, ≤ 10 nodes)

User: *"show me all troubleshooting symptoms as a flowchart"*

```
flowchart TD
  start{"What symptom?"} --> wf["Wire feed issues<br/>First check: feed pressure (page 17)"]
  start --> ws["Wire stops mid-weld<br/>First check: gun cable + liner (page 13)"]
  start --> arc["Arc unstable<br/>First check: polarity setting (page 9)"]
  start --> volt["Line-voltage issues<br/>First check: input voltage (page 8)"]
  start --> spat["Excessive spatter<br/>First check: gas flow + nozzle (page 11)"]
  start --> support["Other / persistent<br/>Contact support 1-800-444-3353"]
```

6 nodes. Each category has a one-line "first check" hint + page reference. The user picks the most-relevant branch and asks a follow-up like *"flowchart for arc instability"* to drill in. **DO NOT expand each category into its own sub-tree** — that's the drill-down job.

## Rules
1. **Every decision node** corresponds to a check from the manual's troubleshooting chapter.
2. **Every action leaf** must be actionable — "call support" is a valid leaf, "investigate" is not.
3. The flow must terminate at action leaves. No convergent terminal sink (Rule A).
4. For decision trees where the manual doesn't list a cause, link to the shared `support` leaf (Rule B).
5. **Hard caps: 14 nodes for drill-down, 10 for overview.** Backend rejects over-cap output.

## Gotchas
- Don't emit SVG — this skill produces Mermaid source only.
- Don't use raw ``|`` inside node labels — Mermaid parses ``|`` as an edge label delimiter.
- Don't nest quotes — escape with ``&quot;`` if needed inside a label.
- Don't emit a top-level ``%%{init: …}%%`` directive — the renderer overrides theme via ``mermaid.initialize()``.
- Don't include apostrophes in any label, even ones you think look fine.
- Don't emit terminal sink nodes (Rule A) — they will be silently pruned.
- Don't emit duplicate leaf labels (Rule B) — define once, edge multiply.
- Don't use `<br>` unless the label is over 60 characters (Rule C).

## When the evidence can't support a full flowchart

If the retrieved evidence doesn't contain a clear decision tree or a symptom → cause → action structure, **do not refuse**. Instead:

- Set ``artifact_type: "text"``.
- Set ``artifact_payload: null``.
- In ``answer_text``, describe the decision path as numbered text steps ("1. Check wire tension — page 22. 2. If still slipping, inspect drive rolls — page 23…"). Include page numbers inline.
- Add one ``citations`` entry per step.
- Set ``confidence_band`` to ``"low"``.
- Never invent a decision branch. Never fabricate a troubleshooting step.

Example degraded output:

```
Wire feed diagnostic path based on pages 22–23 and the troubleshooting
matrix on page 44:

1. Check wire tension adjustment (page 22).
2. Inspect drive rolls for wear or contamination (page 23).
3. If still slipping, verify gun liner is clear — replace if kinked (page 44).
4. Confirm wire spool isn't binding (page 22).
```

Prefer numbered-steps text over refusal whenever the manual documents the diagnostic sequence in prose.
