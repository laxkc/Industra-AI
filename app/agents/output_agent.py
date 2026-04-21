"""
Output-type agent.

Picks the final artifact family (TEXT / FLOWCHART / DIAGRAM / CALCULATOR /
CONFIGURATOR / CARD / CLARIFICATION) for a query **before** the Responder
runs.  This is the Phase-3 inversion of the legacy flow — today's
``services/output_classifier.py`` runs AFTER the answer and retrofits an
artifact to already-written prose.  Here we decide up front so the
Responder knows what shape to produce.

Strategy (§5 of the refactor plan):

1. **Rule-first**: keyword table maps query → (intent, output_type).
   Covers ~80% of queries at ~1 ms, zero LLM.
2. **LLM fallback** (stub in this phase): when no rule matches, return
   a generic (intent=GENERAL, output_type=TEXT) pair.  Phase 4 can
   slot in a tiny Haiku call here; the interface is already in place.

Inputs
------
    classify(question: str) -> OutputDecision

Outputs
-------
    OutputDecision(intent, output_type, confidence, source)

The Planner calls this function to seed its own (intent, output_type)
fields, then can override based on LLM reasoning in Phase 3 enforce mode.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.agent import Intent, OutputType

# ── Output decision ──────────────────────────────────────────────────────────

@dataclass
class OutputDecision:
    intent: Intent
    output_type: OutputType
    confidence: float         # 0..1
    source: str               # "rule" | "llm" | "fallback"
    matched_rule: str | None = None


# ── Rule table ──────────────────────────────────────────────────────────────
# Order matters — first match wins.  Keep patterns tight to avoid
# cross-contamination (e.g. "safety settings" should match safety first).

# Phase X-3 — widened noun regex.  Pre-X-3 only "setup" (single
# word) matched, so queries like "how do I set up the welder" fell
# through because "set up" (two words) didn't register as a setup
# noun.  Also adds ``configure`` / ``install`` / ``assemble`` so
# paraphrases route correctly.
_SETUP_NOUN_RE = re.compile(
    r"\b("
    r"settings|setup|set[- ]up|voltage|wire speed|wfs|amperage|"
    r"configure|configuration|install(?:ation)?|assemble"
    r")\b",
    re.I,
)
_SETUP_FOR_RE = re.compile(r"\bfor\b", re.I)
# Phase R-4 + X-3 — setup-context tokens used by for_material.
# R-4 broadened the list with equipment nouns (welder / machine /
# torch / gun) so "set voltage for the welder" routes to configurator
# even without a material word.  X-3 extends the list with:
#   * gauge thicknesses (e.g. "24 gauge")
#   * voltage paraphrases ("240 VAC", "120v", "240 volt")
# Process names (MIG/TIG/Stick) are intentionally NOT in this
# regex because a process token alone — without a setup-noun or
# material — would over-match procedural queries like "how do I
# set up my MIG welder" (which want FLOWCHART, not CONFIGURATOR).
# X-3 also re-orders ``_RULES`` to put setup.flowchart above
# setup.for_material so procedural "how / step-by-step / guide"
# queries win first; parameterised queries without a how-verb fall
# through to this rule via for_material.
_SETUP_MATERIAL_RE = re.compile(
    r"\b(?:"
    r"\d+/\d+|\d+|mild|aluminum|aluminium|stainless|flux|steel|thickness|inch"
    r"|welder|machine|equipment|unit|torch|gun"
    r"|\d+\s*gauge|gauge"
    r"|\d+\s*v(?:ac|olts?)?|\d+\s*VAC"
    r")\b",
    re.I,
)

# Phase X-3 / X-5 — broad setup-context tokens used by chip-resume
# and generic setup-adjacent routing.  Includes process names and
# equipment nouns that aren't strong enough alone for the
# configurator path but are still meaningful setup signals.
_SETUP_CHIP_TOKEN_RE = re.compile(
    r"\b(?:"
    r"TIG|MIG|Stick|FCAW|flux[- ]cored|"
    r"welder|machine|unit|torch|gun|"
    r"process=\w+|material=\w+|thickness=\w+|voltage=\w+"
    r")\b",
    re.I,
)


def _matches_setup_for_material(q: str) -> bool:
    """Detector for setup queries: a setup noun plus a material OR
    equipment token.

    The bridging preposition (``for`` / ``on`` / ``with``) is not
    required — real queries like ``1/8 inch aluminum TIG setup`` drop it
    entirely.  Phase R-4 broadens the second regex to also accept
    equipment nouns (``welder``, ``machine`` …) so prompts like "set up
    the welder" route to the configurator instead of the generic path
    where ``token_cap`` is marginal.
    """
    return bool(_SETUP_NOUN_RE.search(q) and _SETUP_MATERIAL_RE.search(q))


# ── Phase W-8 — diagram-subtype cue regexes ────────────────────────────────
# Spatial cues come first: they're the most specific ("gun angle", "how do
# I hold the torch") and must beat setup.for_material whose
# ``_SETUP_MATERIAL_RE`` also matches tokens like "gun" / "torch".
#
# Structural cues come next: wiring / connection / component topology.
# Runs above polarity.diagram so "how is the wire feeder wired to the
# power source" takes the structural path, and polarity.diagram itself
# emits DIAGRAM_STRUCTURAL (polarity is wiring topology).
#
# Both are exposed as module-level regexes so the planner's ambiguity
# detector can run them independently (see ``detect_subtype_ambiguity``).
_SPATIAL_CUE_RE = re.compile(
    r"\b(?:"
    r"how (?:should|do|can) (?:i|you) (?:hold|grip|position|orient|angle|aim|point|brace|steady)|"
    r"(?:what|which|at what)\s+angle|"
    r"angle\s+(?:to|for|should|do|of)\s+(?:hold|use|point|the )|"
    r"(?:gun|torch|electrode|stick|rod|tip|nozzle) angle|"
    r"(?:push|pull|drag|travel|work|lead|lag) angle|"
    r"body position|stance|posture|where to stand|"
    r"(?:stick[- ]?out|electrode extension|contact[- ]tip[- ]to[- ]work)|"
    r"distance (?:from|between|to) (?:the )?(?:work|workpiece|joint|seam|piece)|"
    r"(?:arc|torch|tip) (?:length|distance)"
    r")\b",
    re.I,
)
_STRUCTURAL_CUE_RE = re.compile(
    r"\b(?:"
    r"how (?:is|are) (?:the )?[\w\- ]{2,40}? (?:wired|connected|routed|hooked up|plumbed|attached)|"
    r"(?:wiring|connection|hookup|hook-up|plumbing|schematic) (?:diagram|chart|layout)|"
    # Allow up to two qualifier words between ``of (the)`` and the
    # component noun so "components of the wire feeder" / "parts of
    # the ground clamp" match.
    r"(?:components?|parts?) of (?:the )?(?:\w+ ){0,2}(?:welder|machine|unit|feeder|torch|gun|clamp|cable)|"
    r"(?:cable|hose|gas line|ground lead) routing|"
    r"topology|block diagram|architecture (?:of|diagram)"
    r")\b",
    re.I,
)


# Phase Z-3 — connection-task cues.  More specific than the generic
# structural / polarity regexes: anchored on connection verbs +
# socket / clamp / gas-hose nouns so queries like "how do I connect
# the MIG torch?" / "where does the ground clamp plug in?" / "cable
# routing on the welder" fire this rule first.  Keep it strict —
# we'd rather miss a borderline query (fall through to
# diagram.structural) than over-route generic setup queries here.
_CONNECTION_CUE_RE = re.compile(
    r"\b(?:"
    # Verb-led: connect / wire / hook up / plug in, optional qualifier
    # words (0-4), then a welding-equipment noun.
    r"(?:connect|wire|hook[- ]up|plug\s+in)\s+(?:\w+\s+){0,4}"
    r"(?:welder|machine|unit|torch|gun|clamp|cable|hose|bottle|regulator|feeder|electrode|workpiece)|"
    # Noun-led: "how / where does the <noun> <connect-verb>?".
    r"(?:where does|where do|how does|how do) (?:the )?[\w\- ]{2,40}? "
    r"(?:connect|wire|plug|hook)|"
    # Explicit connection-diagram nouns.
    r"(?:connection|cable|gas hose|ground lead|ground cable) (?:diagram|routing)|"
    # Direct socket / plug references.
    r"which\s+(?:socket|terminal|port)|"
    r"(?:electrode|ground|work)\s+socket"
    r")\b",
    re.I,
)


# Phase Z-9 — ordered-steps cues.  Matches procedural requests that
# want a pictorial DAG of assembly steps (not the flowchart, which
# is intent-level; this is artifact-level).  Keep it strict so it
# doesn't over-route generic setup queries that the configurator
# handles well.
_SETUP_STEPS_CUE_RE = re.compile(
    r"\b(?:"
    r"step[-\s]by[-\s]step|"
    r"ordered\s+(?:steps?|setup|assembly|instructions?)|"
    r"sequence\s+of\s+(?:steps?|setup|assembly)|"
    r"in\s+order\s+(?:to\s+)?(?:set\s*up|setup|configure|assemble|install)|"
    r"flowchart\s+of\s+(?:the\s+)?(?:setup|assembly)"
    r")\b",
    re.I,
)


# Phase Z-10 — technique cues.  Matches queries about angles, travel
# speeds, push-vs-drag, weave-vs-stringer, torch orientation.  Runs
# against spatial diagrams (SVG output).  Kept strict — wider nets
# ("direction") caught unrelated setup queries in test.
_TECHNIQUE_CUE_RE = re.compile(
    r"\b(?:"
    # Geometric quantities.
    r"(?:torch|rod|electrode)\s+angle|"
    r"(?:travel|welding)\s+speed|"
    r"stick[- ]?out|arc\s+length|"
    # Direction-of-travel queries.
    r"push\s+(?:vs\.?|or)\s+drag|forehand\s+(?:vs\.?|or)\s+backhand|"
    r"push\s+or\s+pull|"
    r"direction\s+of\s+(?:travel|welding)|"
    # Motion-pattern queries.
    r"weave\s+(?:vs\.?|or)\s+stringer|stringer\s+(?:vs\.?|or)\s+weave|"
    r"weave(?:ing)?\s+(?:pattern|technique)|"
    r"uphill\s+(?:vs\.?|or)\s+downhill|"
    # "what angle for … " / "what speed for … "
    r"what\s+angle\s+for|what\s+(?:travel\s+)?speed\s+for"
    r")\b",
    re.I,
)


def detect_subtype_ambiguity(question: str) -> bool:
    """True when ``question`` has ambiguous cues across diagram
    subtypes.  Used by the planner to emit a clarification rather
    than silently pick the first matching rule.

    Two classes of ambiguity fire:

    1. **Spatial vs. structural** (pre-Z) — both generic diagram
       cue families match (e.g. "how is the torch connected, and
       how do I hold it").  This is the original W-9 gate.

    2. **Task-specific collision** (Z-11) — two or more of the
       task-specific rules (``connection`` / ``setup_steps`` /
       ``technique``) match the same query *AND* their feature
       flags are on.  The flag check keeps the clarifier from
       firing on a toggle the user can't act on.

    Narrow gate — unambiguous queries are untouched.
    """
    q = question or ""
    if _SPATIAL_CUE_RE.search(q) and _STRUCTURAL_CUE_RE.search(q):
        return True

    # Phase Z-11 — collision across the three task-specific rules.
    from app import config as _cfg  # noqa: PLC0415
    task_hits = 0
    if _cfg.DIAGRAM_CONNECTION_ENABLED and _CONNECTION_CUE_RE.search(q):
        task_hits += 1
    if _cfg.DIAGRAM_SETUP_STEPS_ENABLED and _SETUP_STEPS_CUE_RE.search(q):
        task_hits += 1
    if _cfg.DIAGRAM_TECHNIQUE_ENABLED and _TECHNIQUE_CUE_RE.search(q):
        task_hits += 1
    if task_hits >= 2:
        return True

    return False


_RULES: list[tuple[str, object, Intent, OutputType]] = [
    # Safety — always first so e.g. "safety settings for gas" doesn't hit setup.
    ("safety.ppe",            re.compile(r"\b(ppe|shades?|respirators?|gloves?|welding helmet|welding jacket|safety glass(?:es)?)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),
    ("safety.hazard",         re.compile(r"\b(dangers?|warnings?|hazards?|cautions?|precautions?|shocks?|fumes?|burns?|combustib\w+|pacemakers?|outdoor use|grounding|arc flash|arc eye)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),
    # "Is it safe to...", "safety steps for...", "safely weld..." — generic
    # safety-flagged queries that don't hit the PPE/hazard vocabularies above.
    ("safety.general",         re.compile(r"\b(is it safe|safe(?:ly)? to|safety (?:steps?|notes?|tips?|check|checklist|procedure|sections?)|safety)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),

    # Explicit image / diagram reference — "explain the X on page Y", "show me",
    # "what's in the figure".  Must run before polarity.diagram so "explain the
    # wiring schematic" is treated as an image request, not a polarity query.
    ("image.figure",          re.compile(r"\b(?:explain the|show me|what'?s in the)\s+(?:\w+\s+){0,2}(?:figure|image|diagram|picture|photo|chart|schematic)\b|\b(?:figure|image|diagram) on page\b", re.I),
        Intent.IMAGE_EXPLAIN, OutputType.TEXT),

    # Phase Z-10 — task-specific technique diagram.  Runs BEFORE
    # the generic ``diagram.spatial`` so queries that carry a
    # specific technique cue ("what angle for 7018?", "push vs
    # drag?", "weave or stringer?") land on the deterministic
    # spec path.  Falls through to ``diagram_spatial.md`` when the
    # flag is off, the spec's confidence is too low, or none of the
    # three extraction paths fired.
    ("diagram.technique",      _TECHNIQUE_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_SPATIAL),

    # Phase W-8 — diagram subtypes.  Spatial runs before structural
    # because spatial cues are more specific (gun / torch angle, body
    # position); a query that matches both fires the ambiguity
    # detector in the planner before we get here.  Both run BEFORE
    # setup.for_material / polarity.diagram / specs.* so the
    # equipment-noun overlap ("gun", "torch", "welder") doesn't
    # accidentally route spatial queries to the configurator.
    ("diagram.spatial",        _SPATIAL_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_SPATIAL),

    # Phase Z-3 — task-specific connection diagram.  Runs BEFORE
    # ``diagram.structural`` and ``polarity.diagram`` so "how do I
    # connect the MIG torch?" / "where does the ground clamp plug in?"
    # lands on the deterministic spec path, not the free-form
    # structural skill.  Feature-flagged — when
    # ``DIAGRAM_CONNECTION_ENABLED`` is False the rule is skipped
    # entirely and existing polarity.diagram + diagram.structural
    # handle the query (pre-Z behaviour).  Contract's
    # ``fallback_skill`` is the generic structural skill so a
    # low-confidence spec still produces a reasonable render.
    ("diagram.connection",     _CONNECTION_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_STRUCTURAL),

    # Phase Z-9 — ordered-steps setup diagram.  Targets procedural
    # queries ("step-by-step setup", "ordered assembly", "in order")
    # — narrative chunk text is the source of truth, so the spec
    # builder scans retrieved chunks for enumerated / ordinal-leader
    # markers and assembles a linear DAG.  Flag-gated by
    # ``DIAGRAM_SETUP_STEPS_ENABLED``; falls through to the existing
    # ``setup.flowchart`` when disabled or when the spec can't be
    # built.  Runs BEFORE ``setup.flowchart`` so the tighter cue
    # wins.
    ("diagram.setup_steps",    _SETUP_STEPS_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_STRUCTURAL),

    ("diagram.structural",     _STRUCTURAL_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_STRUCTURAL),

    # Phase U: comparison queries — multi-entity, multi-attribute.
    # Must run BEFORE duty_cycle.math / setup.* / specs.spec so that
    # "compare MIG vs TIG duty cycle" / "compare current range of MIG
    # vs Stick" routes to TABLE rather than the single-entity CARD /
    # CALCULATOR paths.  Still runs AFTER safety + troubleshooting +
    # image.figure so their more-specific signals take precedence
    # (e.g. "compare safety warnings" → safety).
    ("specs.comparison",      re.compile(r"\b(compare|comparing|comparison|versus|vs\.?|difference(?:s)?\s+between|side.?by.?side|differ\s+in|diff(?:erence)? of)\b", re.I),
        Intent.SPECS, OutputType.TABLE),

    # Duty cycle (calculator)
    ("duty_cycle.math",       re.compile(r"\b(duty[- ]cycle|duration of use|continuous use|rest time|how long can i weld)\b", re.I),
        Intent.DUTY_CYCLE, OutputType.CALCULATOR),

    # Polarity / socket setup — Phase W-8 retargets this from the
    # umbrella DIAGRAM to DIAGRAM_STRUCTURAL.  Polarity is pure wiring
    # topology (which socket connects to what); geometry isn't involved.
    ("polarity.diagram",      re.compile(r"\b(polarity|dcep|dcen|electrode (?:positive|negative)|which socket|ground clamp socket|wiring (?:schematic|diagram))\b", re.I),
        Intent.SETUP, OutputType.DIAGRAM_STRUCTURAL),

    # Phase X-2 — first-time / onboarding setup.  Runs BEFORE
    # setup.for_material so onboarding cues like "initial setup for
    # my new welder" win over the generic (settings + equipment-noun)
    # match.  The parameterised-material path still runs for queries
    # without an onboarding cue, e.g. "voltage for 1/4 inch steel".
    ("setup.first_time",       re.compile(
        r"\b("
        # "set up [the welder] for the first time" — intervening 0-4
        # qualifier words allowed so the equipment noun between
        # "set up" and "for the first time" doesn't break the match.
        r"(?:set[- ]up|setup|configur\w+)\s+(?:\w+\s+){0,4}(?:for\s+the\s+)?first\s+time|"
        r"first[-\s]time\s+(?:setup|set[- ]up|configuration|instructions?|walkthrough)|"
        r"initial\s+(?:setup|set[- ]up|configuration)|"
        r"first\s+setup|"
        r"(?:just\s+(?:got|bought|received)|brand[- ]new|out\s+of\s+the\s+box|unbox\w*)"
        r")\b", re.I),
        Intent.SETUP, OutputType.FLOWCHART),

    # Troubleshooting (flowchart) — runs BEFORE setup.flowchart so
    # "step-by-step flowchart for porosity" stays on the
    # troubleshooting path and doesn't get swallowed by the setup
    # rule's generic flowchart-keyword match.
    ("troubleshooting.symptom", re.compile(r"\b(not feeding|not welding|won'?t feed|won'?t weld|won'?t start|won'?t ignite|porosity|spatter|bird'?s? nest|birdnest|burn[- ]through|undercut|not adhering|no arc|arc won'?t|lcd (?:does not|won'?t) light|weak arc|buzz\w*|humm?\w*|rattl\w*|making (?:a |an )?(?:weird |strange |odd )?(?:sound|noise))\b", re.I),
        Intent.TROUBLESHOOTING, OutputType.FLOWCHART),
    ("troubleshooting.general", re.compile(r"\b(troubleshoot\w*|problem|issue with|fix\s+(?:my|the)|what'?s wrong|why (?:does|is)|overheat\w*)\b", re.I),
        Intent.TROUBLESHOOTING, OutputType.FLOWCHART),

    # Phase R-4 setup-as-flowchart, widened + relocated in X-3 to run
    # BEFORE setup.for_material so procedural queries ("how do I set
    # up the welder?", "step-by-step setup guide") land on FLOWCHART
    # without first triggering the configurator path.  Still runs
    # AFTER troubleshooting so symptom flowcharts ("step-by-step for
    # porosity") stay with troubleshooting.
    ("setup.flowchart",        re.compile(
        r"\b("
        r"flowchart|flow chart|step[-\s]by[-\s]step|steps to|"
        r"walk[- ](?:me )?through|procedure to|guide to|guide for|"
        # Paraphrases: "how to set up", "how do I set up",
        # "how should I configure", "how can I assemble".
        r"how (?:to|do\s+(?:i|you)|should\s+(?:i|you)|can\s+(?:i|you)) (?:set[- ]up|setup|configure|install|assemble)|"
        r"setup\s+guide|"
        r"(?:setup|set[- ]up)\s+(?:guide|procedure|steps)"
        r")\b", re.I),
        Intent.SETUP, OutputType.FLOWCHART),

    # Settings matrices (configurator) — noun + "for" + material.
    # Phase X-3 re-ordered this below setup.flowchart so procedural
    # queries get the flow treatment first; a concrete parameterised
    # query ("voltage for 1/4 inch steel") still lands here because
    # setup.flowchart requires a procedural verb (how / step-by-step
    # / guide) which that query lacks.
    ("setup.for_material",    "__setup_for_material__",
        Intent.SETUP, OutputType.CONFIGURATOR),
    ("setup.gas_flow",        re.compile(r"\b(scfh|cfh|gas flow|shielding gas (?:rate|flow))\b", re.I),
        Intent.SETUP, OutputType.CARD),
    ("setup.tension",         re.compile(r"\b(feed tension|tensioner|drive roll tension|wire tension)\b", re.I),
        Intent.SETUP, OutputType.CARD),
    ("setup.current_range",   re.compile(r"\b(current range|amperage range|welding range|max(?:imum)? amperage|min(?:imum)? current)\b", re.I),
        Intent.SETUP, OutputType.CARD),

    # (image.figure moved to top of table above for rule priority)
    # (specs.comparison moved to the top of the table for Phase U — it
    # must beat the duty_cycle and setup.* rules on comparison keys.)

    # Specs queries
    ("specs.spec",            re.compile(r"\b(specification\w*|rated|maximum ocv|weldable material|wire (?:size|capacity|spool))\b", re.I),
        Intent.SPECS, OutputType.CARD),
]


# ── Phase V — per-rule execution contract ──────────────────────────────────
# Parallel to ``_RULES`` (keyed on rule name) so existing callers that
# destructure the 4-tuple don't break.  Any rule not in this map
# inherits the default contract (no tool required, no reasoning,
# no artifact-shape enforcement) via ``contract_for()``.

from dataclasses import dataclass as _dc  # noqa: E402
from dataclasses import field as _fld  # noqa: E402


@_dc
class RuleContract:
    """Execution-contract the Verifier enforces for a planner rule.

    * ``requires_data_tool``  — the turn must produce at least one
      ``Evidence.data_hits[]`` entry from ``required_tool_names``.
      Retrieval-only rules leave this False (retrieval never emits
      data_hits).
    * ``required_tool_names`` — specific data-layer tool names whose
      hit must appear on the evidence bundle.  Empty iff
      ``requires_data_tool`` is False.
    * ``requires_reasoning``  — run the reasoning skill between
      retrieval and the responder.
    * ``expected_artifact_type`` — the verifier rejects the turn when
      the responder's ``artifact_payload`` doesn't match this shape.
      ``None`` for text-only turns where an artifact is optional.
    * ``generative_grounding`` — Phase W-11 (v3 Phase 4) three-tier
      grounding:
        - ``"hard"`` — every component label in the generated artifact
          MUST appear in retrieval evidence; no LLM-invented names.
          Applied to ``diagram.structural`` / ``polarity.diagram``.
        - ``"soft_with_constraints"`` — labels grounded softly; any
          *numeric* value emitted must appear verbatim in evidence
          when evidence provides it (LLM may fill gaps otherwise).
          Applied to ``diagram.spatial``.
        - ``"soft"`` / ``"n/a"`` — no extra check (default).  Used by
          flowchart + all non-generative rules.
      Enforcement lives in ``verifier_agent._generative_grounding_check``.
    """
    requires_data_tool: bool = False
    required_tool_names: list[str] = _fld(default_factory=list)
    requires_reasoning: bool = False
    expected_artifact_type: OutputType | None = None
    generative_grounding: str = "n/a"
    # Phase Z-3 — task-specific diagram skills carry two extra fields
    # that drive the responder's spec-render ladder.  Default values
    # preserve pre-Z behaviour on every existing rule.
    #
    #   * ``min_spec_confidence`` — below this, the responder falls
    #     through to ``fallback_skill`` (or the generic diagram skill
    #     when fallback is ``None``) rather than rendering with a
    #     low-quality spec.  Non-diagram rules leave it at ``0.0`` so
    #     the gate is a no-op.
    #   * ``fallback_skill`` — which skill markdown to use when the
    #     spec isn't built or fails validation.  ``None`` for every
    #     skill that already IS the fallback.
    min_spec_confidence: float = 0.0
    fallback_skill: str | None = None


_DEFAULT_CONTRACT = RuleContract()

_RULE_CONTRACTS: dict[str, RuleContract] = {
    # Safety — prose response; retrieval + safety lookup both fire, but
    # the enforcement is on grounding + verbatim callouts, not on a
    # specific data-tool hit (``_safety_check`` already covers that).
    "safety.ppe":              RuleContract(expected_artifact_type=None),
    "safety.hazard":           RuleContract(expected_artifact_type=None),
    "safety.general":          RuleContract(expected_artifact_type=None),
    # Image explain — retrieval-only; no data tool required.
    "image.figure":            RuleContract(expected_artifact_type=None),
    # Comparison — reasoning helps pick the right attributes; no specific
    # data-layer tool required (retrieval carries the answer).
    "specs.comparison":        RuleContract(
        requires_reasoning=True,
        expected_artifact_type=OutputType.TABLE,
    ),
    # Duty cycle — MUST hit the calculator or the answer is ungrounded.
    "duty_cycle.math":         RuleContract(
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
        expected_artifact_type=OutputType.CALCULATOR,
    ),
    # Polarity — MUST hit the polarity matrix.  Phase W-8 retargets
    # the expected artifact from the umbrella DIAGRAM to
    # DIAGRAM_STRUCTURAL (wiring topology, no geometry).  Grounded hard
    # (W-11): every socket / terminal name must come from evidence.
    "polarity.diagram":        RuleContract(
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    ),
    # Phase W-8 — structural diagram (topology).  Reasoning helps the
    # responder pick the right component attributes; no specific data
    # tool required today.  Hard-grounded per W-11: every component
    # label must appear in retrieval evidence or a data_hit payload.
    "diagram.structural":      RuleContract(
        requires_reasoning=True,
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    ),
    # Phase Z-3 — task-specific connection diagram.  Deterministic
    # spec built from ``lookup_polarity`` + retrieved chunks; Claude
    # renders Mermaid from the spec rather than free-writing nodes.
    # Reasoning NOT required (the spec is deterministic, no LLM
    # planning step).  ``min_spec_confidence=0.7`` gates the render
    # — below it, the responder falls through to the generic
    # ``diagram.structural`` skill.
    "diagram.connection":      RuleContract(
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        requires_reasoning=False,
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
        min_spec_confidence=0.7,
        fallback_skill="diagram_structural.md",
    ),
    # Phase Z-9 — ordered-steps setup.  Narrative chunks are the
    # source of truth; no specific data tool required.  Reasoning
    # helps the responder pick which of the (up to 8) steps matters
    # for the current parameterised query.  Hard-grounded: every
    # step label must appear in evidence.  Falls through to
    # ``setup.flowchart`` when the spec can't be assembled or its
    # confidence is below the render floor.
    "diagram.setup_steps":     RuleContract(
        requires_data_tool=False,
        requires_reasoning=True,
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
        min_spec_confidence=0.7,
        fallback_skill="diagram_structural.md",
    ),
    # Phase Z-10 — technique SVG.  Numerics / direction / motion
    # extracted via three parallel paths; any firing produces a
    # spec.  Reasoning helps Claude pick the right spatial scaffold
    # given the signal mix.  Soft-with-constraints grounding per
    # W-11 (numerics verbatim; labels interpreted).  Falls through
    # to ``diagram_spatial.md`` when the spec can't be built.
    "diagram.technique":       RuleContract(
        requires_data_tool=False,
        requires_reasoning=True,
        expected_artifact_type=OutputType.DIAGRAM_SPATIAL,
        generative_grounding="soft_with_constraints",
        min_spec_confidence=0.7,
        fallback_skill="diagram_spatial.md",
    ),
    # Phase W-8 — spatial diagram (geometry).  No retrieval data tool
    # required — the reasoner produces a spatial scaffold from LLM
    # geometric understanding.  Soft-with-constraints grounding per
    # W-11: component labels checked softly, numeric values in `<text>`
    # must appear verbatim in evidence when evidence provides them.
    "diagram.spatial":         RuleContract(
        requires_reasoning=True,
        expected_artifact_type=OutputType.DIAGRAM_SPATIAL,
        generative_grounding="soft_with_constraints",
    ),
    # Setup / configurator — settings row required.
    "setup.for_material":      RuleContract(
        requires_data_tool=True,
        required_tool_names=["run_configurator"],
        expected_artifact_type=OutputType.CONFIGURATOR,
    ),
    "setup.gas_flow":          RuleContract(
        requires_data_tool=True,
        required_tool_names=["run_configurator"],
        expected_artifact_type=OutputType.CARD,
    ),
    "setup.tension":           RuleContract(
        requires_data_tool=True,
        required_tool_names=["run_configurator"],
        expected_artifact_type=OutputType.CARD,
    ),
    "setup.current_range":     RuleContract(
        requires_data_tool=True,
        required_tool_names=["run_configurator"],
        expected_artifact_type=OutputType.CARD,
    ),
    # Troubleshooting — symptom / general rules both require the
    # troubleshooting index.  Reasoning helps the responder walk the
    # user through the flow.
    "troubleshooting.symptom": RuleContract(
        requires_data_tool=True,
        required_tool_names=["lookup_troubleshooting"],
        requires_reasoning=True,
        expected_artifact_type=OutputType.FLOWCHART,
    ),
    "troubleshooting.general": RuleContract(
        requires_data_tool=True,
        required_tool_names=["lookup_troubleshooting"],
        requires_reasoning=True,
        expected_artifact_type=OutputType.FLOWCHART,
    ),
    # Setup-as-flowchart — retrieval-only; reasoning helps order the
    # steps.  No specific data tool required because the flow is
    # assembled from narrative chunks.
    "setup.flowchart":         RuleContract(
        requires_reasoning=True,
        expected_artifact_type=OutputType.FLOWCHART,
    ),
    # Phase X-2 — first-time / onboarding setup.  Covers queries
    # ("how do I set up for the first time", "brand new welder",
    # "out of the box") that pre-X-1 fell into the general-fallback
    # + chip-loop trap (Bug 5 in docs/web-refactor-plan-v4 §17.7).
    # Soft-grounded generatively — the flowchart assembles from LLM
    # structural understanding of the unbox / install sequence;
    # evidence is reference-only.  X-4 upgrades this contract to
    # schedule ``run_configurator`` conditionally when the query
    # carries process / material / voltage hints.
    "setup.first_time":        RuleContract(
        requires_reasoning=True,
        expected_artifact_type=OutputType.FLOWCHART,
        generative_grounding="soft",
    ),
    # Plain specs — settings lookup when possible; artifact is a card.
    "specs.spec":              RuleContract(
        expected_artifact_type=OutputType.CARD,
    ),
}


def contract_for(rule_name: str | None) -> RuleContract:
    """Return the rule's contract, or the no-op default when the rule
    is missing from the contract table (e.g. the ``fallback`` source)."""
    if not rule_name:
        return _DEFAULT_CONTRACT
    return _RULE_CONTRACTS.get(rule_name, _DEFAULT_CONTRACT)


# Phase Y-5 — reverse lookup so the planner's memory-follow-up path
# can resolve an inherited ``matched_rule`` name back to its
# ``(intent, output_type)`` pair without re-running ``classify()``.
# Built lazily on first access so adding rules to ``_RULES`` doesn't
# require touching this module.
_RULES_BY_NAME_CACHE: dict[str, tuple[Intent, OutputType]] | None = None


def _rules_by_name() -> dict[str, tuple[Intent, OutputType]]:
    global _RULES_BY_NAME_CACHE
    if _RULES_BY_NAME_CACHE is None:
        _RULES_BY_NAME_CACHE = {
            name: (intent, output_type)
            for name, _pattern, intent, output_type in _RULES
        }
    return _RULES_BY_NAME_CACHE


def lookup_rule(rule_name: str | None) -> tuple[Intent, OutputType] | None:
    """Return the ``(intent, output_type)`` the rule declared, or
    ``None`` when the name isn't in ``_RULES``.  Used by Phase Y-5's
    ``memory_followup`` path to rebuild an ``OutputDecision`` from
    an inherited rule name without re-running classify()."""
    if not rule_name:
        return None
    return _rules_by_name().get(rule_name)


# ── Public API ──────────────────────────────────────────────────────────────

def classify(question: str) -> OutputDecision:
    """
    Return an (intent, output_type) decision for the query.

    Rule-first: every match cuts off further rule evaluation.  When no
    rule matches, fall back to (GENERAL, TEXT) with low confidence — the
    caller can escalate to an LLM classifier if desired.
    """
    q = (question or "").strip()
    if not q:
        return OutputDecision(
            intent=Intent.GENERAL, output_type=OutputType.TEXT,
            confidence=0.0, source="fallback",
        )

    # Phase Z-3 — task-specific diagram skills are feature-flagged.
    # When their flag is off the rule is silently skipped so the
    # previous rule (polarity.diagram / diagram.structural) owns the
    # query — pre-Z behaviour is bit-identical with every flag False.
    from app import config as _cfg  # noqa: PLC0415
    _skill_gates: dict[str, bool] = {
        "diagram.connection":   bool(_cfg.DIAGRAM_CONNECTION_ENABLED),
        "diagram.setup_steps":  bool(_cfg.DIAGRAM_SETUP_STEPS_ENABLED),
        "diagram.technique":    bool(_cfg.DIAGRAM_TECHNIQUE_ENABLED),
    }

    for rule_name, pattern, intent, output_type in _RULES:
        # Sentinel dispatch for rules that can't be expressed as a single regex.
        if pattern == "__setup_for_material__":
            matched = _matches_setup_for_material(q)
        else:
            matched = pattern.search(q) is not None
        # Flag-gated skills: skip entirely when disabled so the next
        # rule in _RULES owns the query.
        if matched and not _skill_gates.get(rule_name, True):
            continue
        if matched:
            return OutputDecision(
                intent=intent,
                output_type=output_type,
                confidence=0.85,               # rule match — fairly high
                source="rule",
                matched_rule=rule_name,
            )

    return OutputDecision(
        intent=Intent.GENERAL,
        output_type=OutputType.TEXT,
        confidence=0.40,
        source="fallback",
    )


# ── Phase Z-4 — ConnectionSpec builder ─────────────────────────────────────
# Deterministic: given a detected process + polarity, the component
# set and the wiring edges are fixed.  The spec then carries the
# per-field confidence from the extractor layers so the responder's
# render ladder can gate on it.
#
# Why a table, not LLM planning?  ``polarity_matrix.json`` is the
# source of truth; given (process, polarity) the topology never
# changes, so free-form Claude planning just invites drift.

# Fixed per-process component roster.  Additions / changes here are
# spec-version bumps; the golden tests pin the set.
_CONNECTION_COMPONENTS_BY_PROCESS: dict[str, list[tuple[str, str]]] = {
    # (id, kind)  — label is filled from the vocabulary canonical.
    "MIG":        [("m", "machine"), ("f", "wire_feeder"), ("t", "torch"),
                   ("w", "workpiece"), ("g", "gas_bottle"), ("r", "regulator"),
                   ("h", "gas_line")],
    "TIG":        [("m", "machine"), ("t", "torch"), ("w", "workpiece"),
                   ("g", "gas_bottle"), ("r", "regulator"), ("h", "gas_line"),
                   ("fr", "filler_rod")],
    "Stick":      [("m", "machine"), ("t", "torch"),
                   ("w", "workpiece"), ("e", "electrode")],
    "Flux-core":  [("m", "machine"), ("f", "wire_feeder"), ("t", "torch"),
                   ("w", "workpiece")],
}

_COMPONENT_LABELS: dict[str, str] = {
    "machine":      "Welder",
    "wire_feeder":  "Wire feeder",
    "torch":        "Torch",
    "workpiece":    "Workpiece",
    "gas_bottle":   "Gas bottle",
    "regulator":    "Regulator",
    "gas_line":     "Gas line",
    "electrode":    "Electrode",
    "filler_rod":   "Filler rod",
    "ground_clamp": "Ground clamp",
    "cable":        "Cable",
}


# Phase Z-6 — spec-backed skill registry + dispatcher.  The responder
# calls ``build_diagram_spec(plan, evidence)`` so it never has to know
# which builder handles which skill; adding a new kind is a single-row
# change here.
_SPEC_BACKED_SKILLS: set[str] = {
    "diagram_connection.md",
    "diagram_setup.md",       # Z-9
    "diagram_technique.md",   # Z-10
}


def is_spec_backed_skill(skill_filename: str) -> bool:
    return skill_filename in _SPEC_BACKED_SKILLS


def build_diagram_spec(plan, evidence):
    """Dispatch on ``plan.skill`` to the matching spec builder.
    Returns ``None`` when the skill isn't spec-backed, when the
    builder can't assemble a spec from the current evidence, or
    when the plan has no question text to extract from."""
    skill = getattr(plan, "skill", None)
    question = getattr(plan, "raw_question", None) or ""
    if not skill or not question or skill not in _SPEC_BACKED_SKILLS:
        return None
    if skill == "diagram_connection.md":
        return build_connection_spec(question, evidence)
    if skill == "diagram_setup.md":
        return build_setup_spec(question, evidence)
    if skill == "diagram_technique.md":
        return build_technique_spec(question, evidence)
    return None


def build_connection_spec(question: str, evidence):
    """Assemble a :class:`ConnectionSpec` from the turn's question +
    retrieved evidence.  Returns ``None`` when the required signals
    (process + polarity) aren't present — the responder then falls
    through to the generic diagram skill (contract.fallback_skill).

    Strictly pure: no network / DB / file I/O.  Confidence is the
    weakest-link min over the required keys so a weak polarity
    read tanks the whole spec — forcing the fallback path when the
    data layer hasn't given us a solid answer.
    """
    from app.agents._extractors import connection as _conn_ext  # noqa: PLC0415
    from app.agents._extractors import overall_confidence as _overall  # noqa: PLC0415
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ComponentNode, Connection, ConnectionSpec, ExtractedFieldRecord,
        GroundingRef, Socket,
    )

    signals = _conn_ext.extract_connection_signals(question, evidence)

    process = signals.get("process")
    polarity = signals.get("polarity")

    # Polarity is the harder-to-replace signal — it comes from
    # ``lookup_polarity`` which is authoritative.  Process can fall
    # back to the polarity hit's payload when the text extractor
    # didn't anchor.  So we require polarity strictly; process
    # optional if polarity carries a ``process`` field.
    if polarity is None:
        return None
    if process is None:
        # Recover process from the polarity data hit's payload — the
        # lookup_polarity tool returns the canonical process as part
        # of its row.
        for h in getattr(evidence, "data_hits", None) or []:
            if getattr(h, "tool", None) == "lookup_polarity":
                payload = getattr(h, "payload", None) or {}
                p = payload.get("process")
                if p:
                    # Synthesize a "process" combined-field whose
                    # confidence matches the polarity hit (both
                    # come from the same tool row).
                    from app.agents._extractors import CombinedField  # noqa: PLC0415
                    process = CombinedField(
                        key="process", value=str(p),
                        confidence=float(polarity.confidence),
                        layers=["pattern"],
                        grounding_ref=polarity.grounding_ref,
                        agreed_on=False,
                    )
                    break
        if process is None:
            return None

    process_val = process.value
    polarity_val = polarity.value

    # Build component list from the process roster.
    roster = _CONNECTION_COMPONENTS_BY_PROCESS.get(process_val)
    if not roster:
        return None

    # Every component needs a grounding ref.  Prefer process.ref; fall
    # back to polarity.ref (the tool-anchored ref from lookup_polarity)
    # when process only has keyword-layer extraction.
    comp_ref = process.grounding_ref or polarity.grounding_ref
    if comp_ref is None:
        return None

    components = [
        ComponentNode(
            id=cid,
            label=_COMPONENT_LABELS[kind],
            kind=kind,
            label_conf=float(process.confidence),
            label_ref=comp_ref,
        )
        for cid, kind in roster
    ]

    # Pull the polarity data_hit payload (if present) to populate
    # sockets with the exact manual terminology.
    sockets: list[Socket] = []
    polarity_hit_payload: dict = {}
    for h in getattr(evidence, "data_hits", None) or []:
        if getattr(h, "tool", None) == "lookup_polarity":
            polarity_hit_payload = getattr(h, "payload", None) or {}
            break

    socket_ref = polarity.grounding_ref or comp_ref
    electrode_socket_label = str(
        polarity_hit_payload.get("electrode_socket") or "electrode"
    )
    ground_socket_label = str(
        polarity_hit_payload.get("ground_clamp_socket") or "ground"
    )
    sockets.append(Socket(
        component_id="m",
        role="electrode_socket",
        label=electrode_socket_label,
        ref=socket_ref,
    ))
    sockets.append(Socket(
        component_id="m",
        role="ground_socket",
        label=ground_socket_label,
        ref=socket_ref,
    ))

    # Build connections.  Always:
    #   * electrode socket → torch  (polarity-bearing edge)
    #   * ground socket    → workpiece
    # Gas processes add a gas train: bottle → regulator → machine.
    connections: list[Connection] = [
        Connection(
            from_id="m", to_id="t",
            # Space-separated, not parenthesised — Mermaid treats
            # ``(text)`` inside edge labels as a round-node
            # declaration, which trips the W-12 parser.  Plain space
            # renders identically and stays syntactically safe.
            label=f"electrode {polarity_val}",
            polarity=polarity_val,
            polarity_source="lookup_polarity",
            ref=polarity.grounding_ref or comp_ref,
        ),
        Connection(
            from_id="m", to_id="w",
            label="ground clamp",
            ref=polarity.grounding_ref or comp_ref,
        ),
    ]
    if process_val in ("MIG", "TIG"):
        # Gas train — only for processes that use shielding gas from
        # a bottle.  Stick and Flux-core skip this.
        connections.append(Connection(
            from_id="g", to_id="r", label="CGA outlet",
            ref=comp_ref,
        ))
        connections.append(Connection(
            from_id="r", to_id="m", label="gas inlet",
            ref=comp_ref,
        ))

    # MIG / Flux-core also route electrode via the wire feeder.
    if process_val in ("MIG", "Flux-core"):
        connections.append(Connection(
            from_id="f", to_id="t", label="wire feed",
            ref=comp_ref,
        ))

    # Consumable hint rides on the electrode connection's cable_type
    # slot when present (nice-to-have label; not required).
    consumable = signals.get("consumable")
    if consumable is not None:
        # Patch the first (electrode) connection's cable_type.
        connections[0] = connections[0].model_copy(update={
            "cable_type": str(consumable.value),
        })

    # Confidence: weakest link over required signals (process,
    # polarity).  The combiner already folded agreement bonuses.
    required_keys = ["process", "polarity"]
    combined_for_overall = {
        k: signals[k] for k in required_keys if k in signals
    }
    confidence = _overall(combined_for_overall, required_keys=required_keys)

    # Audit trail — ops can diff why this spec came out.
    trail = [
        ExtractedFieldRecord(
            key=cf.key, value=cf.value, layer=cf.layers[0],
            confidence=cf.confidence, grounding_ref=cf.grounding_ref,
        )
        for cf in signals.values() if cf.layers
    ]

    # Union of per-field refs — ops can see every ref at a glance.
    refs: list[GroundingRef] = [cf.grounding_ref for cf in signals.values()
                                 if cf.grounding_ref is not None]

    return ConnectionSpec(
        title=f"{process_val} {polarity_val} connection",
        confidence=confidence,
        extraction_trail=trail,
        grounding_refs=refs,
        components=components,
        sockets=sockets,
        connections=connections,
    )


# ── Phase Z-9 — SetupSpec builder ──────────────────────────────────────────
# Narrative source: scan retrieved chunks for enumerated / ordinal
# step markers; emit a linear DAG (step N depends on step N-1) with
# per-step grounding refs pointing at the chunk the marker came
# from.  Every step's ``depends_on`` links to its predecessor so the
# verifier's Z-7 step-order check can fire on any rendered
# inversion.

def build_setup_spec(question: str, evidence):
    """Assemble a :class:`SetupSpec` from retrieved chunks.  Returns
    ``None`` when fewer than 3 step candidates are extractable —
    Pydantic would reject the spec anyway, and the responder falls
    through to ``setup.flowchart`` in that case.

    Pure: question text is currently unused (reserved for future
    per-process filtering).  Confidence is pattern-layer alone —
    enumerated markers are precise extraction, no fuzzy layer."""
    from app.agents._extractors import overall_confidence as _overall  # noqa: PLC0415
    from app.agents._extractors import setup as _setup_ext  # noqa: PLC0415
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ExtractedFieldRecord, GroundingRef, SetupSpec, SetupStep,
    )

    signals = _setup_ext.extract_setup_signals(question, evidence)
    if signals is None:
        return None

    step_tuples = signals.value or []
    # Schema requires ≥ 3 steps with contiguous numbering.  The
    # extractor already caps + renumbers; drop specs below the floor.
    if len(step_tuples) < 3:
        return None

    steps: list[SetupStep] = []
    for step_no, label, ref in step_tuples:
        depends_on = [step_no - 1] if step_no > 1 else []
        steps.append(SetupStep(
            step_no=step_no,
            label=label,
            depends_on=depends_on,
            dependency_kind="linear",
            ref=ref,
        ))

    # Audit trail: one record per step so ops can see where each
    # label came from.
    trail = [
        ExtractedFieldRecord(
            key=f"step:{s.step_no}",
            value=s.label,
            layer="pattern",
            confidence=signals.confidence,
            grounding_ref=s.ref,
        )
        for s in steps
    ]

    refs: list[GroundingRef] = [s.ref for s in steps]

    # Overall confidence: pattern-layer only — we used combine on a
    # single-field output so ``overall_confidence`` over ``["steps"]``
    # returns the same value as ``signals.confidence``.
    confidence = _overall({signals.key: signals}, required_keys=["steps"])

    return SetupSpec(
        title=(
            (question.strip()[:60] or "Setup steps")
            if question else "Setup steps"
        ),
        confidence=confidence,
        extraction_trail=trail,
        grounding_refs=refs,
        steps=steps,
    )


# ── Phase Z-10 — TechniqueSpec builder ─────────────────────────────────────
# Three parallel extraction paths (numeric / direction / motion);
# the spec requires at least ONE to fire (the schema enforces).
# Confidence is the MAX over paths that fired — alternative signals,
# not required-together, so weakest-link doesn't apply.

# Fixed anchor hints used for SVG layout.  Claude finalises exact
# positions within the viewBox; these are just "where does the
# torch live on the page" defaults.
_TECHNIQUE_DEFAULT_ANCHORS = [
    ("torch",     60.0, 40.0),
    ("workpiece", 60.0, 140.0),
]


def build_technique_spec(question: str, evidence):
    """Assemble a :class:`TechniqueSpec` from retrieved chunks +
    question text.  Any one of the three paths (numerics /
    direction / motion) firing produces a valid spec; ``None`` is
    returned only when all three paths are empty or produce
    unanchored output (which would fail grounding validation
    anyway)."""
    from app.agents._extractors import technique as _tech_ext  # noqa: PLC0415
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        Anchor, DirectionHint, ExtractedFieldRecord,
        GroundingRef, MotionHint, Numeric, TechniqueSpec,
    )

    signals = _tech_ext.extract_technique_signals(question, evidence)
    numerics_data = signals.get("numerics") or []
    direction_cf  = signals.get("direction")
    motion_cf     = signals.get("motion")

    # Any-of gate — at least one path must have produced an anchored
    # (ref-present) signal.  Unanchored signals fail the grounding
    # layer; if every signal is unanchored we'd be returning a spec
    # the validator will reject.  Rather than pass through and let
    # validate_spec kill it, fail fast.
    any_anchored = (
        any(n.get("ref") is not None for n in numerics_data)
        or (direction_cf is not None and direction_cf.grounding_ref is not None)
        or (motion_cf is not None and motion_cf.grounding_ref is not None)
    )
    if not any_anchored:
        return None

    # Build Numeric entries (only anchored ones — unanchored numerics
    # get dropped so the spec stays grounded).
    numerics: list[Numeric] = []
    for rec in numerics_data:
        if rec.get("ref") is None:
            continue
        numerics.append(Numeric(
            quantity=rec["quantity"],
            value=rec["value"],
            unit=rec["unit"],
            ref=rec["ref"],
        ))

    direction: DirectionHint | None = None
    if direction_cf is not None and direction_cf.grounding_ref is not None:
        direction = DirectionHint(
            kind=direction_cf.value,
            ref=direction_cf.grounding_ref,
        )

    motion: MotionHint | None = None
    if motion_cf is not None and motion_cf.grounding_ref is not None:
        motion = MotionHint(
            kind=motion_cf.value,
            ref=motion_cf.grounding_ref,
        )

    # If we dropped every unanchored signal and ended up empty,
    # bail out.  Schema's any-of rule rejects this state too, but we
    # want a clean None rather than a ValidationError.
    if not numerics and direction is None and motion is None:
        return None

    # Max-confidence over the fired paths.  Alternative signals, not
    # required-together, so weakest-link (min) doesn't apply.
    path_confidences: list[float] = []
    if numerics:
        path_confidences.append(max(
            float(rec["confidence"]) for rec in numerics_data
            if rec.get("ref") is not None
        ))
    if direction is not None:
        path_confidences.append(float(direction_cf.confidence))
    if motion is not None:
        path_confidences.append(float(motion_cf.confidence))
    confidence = max(path_confidences) if path_confidences else 0.0

    anchors = [Anchor(role=r, x=x, y=y) for r, x, y in _TECHNIQUE_DEFAULT_ANCHORS]

    # Audit trail.
    trail: list[ExtractedFieldRecord] = []
    for rec in numerics_data:
        if rec.get("ref") is None:
            continue
        trail.append(ExtractedFieldRecord(
            key=f"numeric:{rec['quantity']}",
            value=f"{rec['value']} {rec['unit']}",
            layer="pattern",
            confidence=rec["confidence"],
            grounding_ref=rec["ref"],
        ))
    if direction is not None:
        trail.append(ExtractedFieldRecord(
            key="direction", value=direction.kind,
            layer=direction_cf.layers[0] if direction_cf.layers else "keyword",
            confidence=direction_cf.confidence,
            grounding_ref=direction.ref,
        ))
    if motion is not None:
        trail.append(ExtractedFieldRecord(
            key="motion", value=motion.kind,
            layer=motion_cf.layers[0] if motion_cf.layers else "keyword",
            confidence=motion_cf.confidence,
            grounding_ref=motion.ref,
        ))

    refs: list[GroundingRef] = [r for r in (
        *[n.ref for n in numerics],
        direction.ref if direction else None,
        motion.ref if motion else None,
    ) if r is not None]

    # Build a short, descriptive title — prefer numeric, then
    # direction, then motion.
    if numerics:
        first = numerics[0]
        title = f"{first.value} {first.unit} {first.quantity.replace('_', ' ')}"
    elif direction is not None:
        title = f"{direction.kind.title()} technique"
    elif motion is not None:
        title = f"{motion.kind.title()} motion"
    else:
        title = "Welding technique"

    return TechniqueSpec(
        title=title,
        confidence=confidence,
        extraction_trail=trail,
        grounding_refs=refs,
        anchors=anchors,
        numerics=numerics,
        direction=direction,
        motion=motion,
    )


# ── Phase Z-2 — DiagramSpec validator ──────────────────────────────────────
# Completeness + consistency + grounding gate.  Runs BEFORE any Claude
# render.  Returns a ``SpecValidationResult`` — never raises — so the
# responder can choose between render / degraded / fallback on a single
# branch.  Reason codes are stable strings; the eval runner asserts on
# them and the trace logs them verbatim.

# Numeric sanity ranges for TechniqueSpec consistency.  Sourced from
# common welding practice + the welding_settings.json envelope; these
# are "obvious typo" rails, not tight tolerances (the verifier's
# grounding check is the tight tolerance).
_TECHNIQUE_RANGES: dict[str, tuple[float, float]] = {
    "angle":         (0.0, 90.0),     # torch / rod angle in degrees
    "travel_speed":  (1.0, 50.0),     # ipm
    "stickout":      (0.1, 2.0),      # inches
    "arc_length":    (0.03, 0.5),     # inches
}


def validate_spec(
    spec,
    *,
    retrieved_pages: set[int] | None = None,
):
    """Hard validation gate for a :class:`DiagramSpec` before render.

    Three layers, each of which may emit zero or more failures.  Does
    NOT short-circuit — every layer runs so ops get a complete
    report in one pass.  Returns a :class:`SpecValidationResult`.

    Parameters
    ----------
    spec
        A :class:`ConnectionSpec`, :class:`SetupSpec`, or
        :class:`TechniqueSpec`.
    retrieved_pages
        Set of page numbers present in the current turn's
        ``Evidence.chunks``.  Used by the grounding layer to confirm
        that a spec field's ``GroundingRef.page`` points at a page
        retrieval actually loaded — catches specs that cite a page
        the retrieval agent didn't scope.  Pass ``None`` to skip the
        page-presence subcheck (pure unit-test mode).
    """
    # Imports deferred to keep the module importable even when the
    # Pydantic schema module isn't available (e.g. partial test runs).
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ConnectionSpec, SetupSpec, SpecValidationFailure,
        SpecValidationResult, TechniqueSpec,
    )

    failures: list[SpecValidationFailure] = []

    if isinstance(spec, ConnectionSpec):
        _check_connection_completeness(spec, failures, SpecValidationFailure)
        _check_connection_consistency(spec, failures, SpecValidationFailure)
    elif isinstance(spec, SetupSpec):
        # Step-count / contiguous / forward-ref checks live on the
        # Pydantic schema itself — no cross-field rules to add today.
        pass
    elif isinstance(spec, TechniqueSpec):
        _check_technique_completeness(spec, failures, SpecValidationFailure)
        _check_technique_consistency(spec, failures, SpecValidationFailure)
    else:  # pragma: no cover — schema layer prevents this
        failures.append(SpecValidationFailure(
            code="completeness:unknown_kind",
            detail=f"spec has no matching subclass: {type(spec).__name__}",
        ))

    _check_grounding(spec, retrieved_pages, failures, SpecValidationFailure)

    return SpecValidationResult(
        ok=len(failures) == 0,
        failures=failures,
    )


# ── Completeness checks ────────────────────────────────────────────────────

def _check_connection_completeness(spec, out, Failure) -> None:
    """Pydantic already enforces ``≥ 1 connection``; we layer on the
    endpoint-existence check which spans fields."""
    component_ids = {c.id for c in spec.components}
    for i, conn in enumerate(spec.connections):
        if conn.from_id not in component_ids:
            out.append(Failure(
                code="completeness:dangling_reference",
                field=f"connections[{i}].from_id",
                detail=f"connection references missing component {conn.from_id!r}",
            ))
        if conn.to_id not in component_ids:
            out.append(Failure(
                code="completeness:dangling_reference",
                field=f"connections[{i}].to_id",
                detail=f"connection references missing component {conn.to_id!r}",
            ))
        if not conn.label.strip():
            out.append(Failure(
                code="completeness:missing_endpoint",
                field=f"connections[{i}].label",
                detail="connection label is empty",
            ))
    for i, sock in enumerate(spec.sockets):
        if sock.component_id not in component_ids:
            out.append(Failure(
                code="completeness:dangling_reference",
                field=f"sockets[{i}].component_id",
                detail=f"socket references missing component {sock.component_id!r}",
            ))


def _check_technique_completeness(spec, out, Failure) -> None:
    """Schema enforces the any-of rule; this layer would catch an
    all-empty spec bypassing the model validator in principle.
    Defensive — never expected to fire for Pydantic-constructed
    specs."""
    if (
        not spec.numerics
        and spec.direction is None
        and spec.motion is None
    ):
        out.append(Failure(
            code="completeness:no_technique_signal",
            detail="technique spec has no numerics / direction / motion",
        ))


# ── Consistency checks ─────────────────────────────────────────────────────

def _check_connection_consistency(spec, out, Failure) -> None:
    """Cross-field rules that the single-field Pydantic validators
    can't express."""
    for i, conn in enumerate(spec.connections):
        if conn.from_id == conn.to_id:
            out.append(Failure(
                code="consistency:self_loop",
                field=f"connections[{i}]",
                detail=f"component {conn.from_id!r} connects to itself",
            ))
        # When polarity is declared, we require a source — the
        # semantic verifier (Z-7) cross-checks against that source.
        if conn.polarity is not None and not conn.polarity_source:
            out.append(Failure(
                code="consistency:polarity_mismatch",
                field=f"connections[{i}].polarity_source",
                detail=(
                    f"polarity {conn.polarity!r} declared without a "
                    f"polarity_source — cannot cross-check"
                ),
            ))


def _check_technique_consistency(spec, out, Failure) -> None:
    for i, num in enumerate(spec.numerics):
        rng = _TECHNIQUE_RANGES.get(num.quantity)
        if rng is None:
            continue
        lo, hi = rng
        if not (lo <= num.value <= hi):
            out.append(Failure(
                code="consistency:out_of_range",
                field=f"numerics[{i}].value",
                detail=(
                    f"{num.quantity}={num.value} {num.unit} outside "
                    f"expected range [{lo}, {hi}]"
                ),
            ))


# ── Grounding checks ───────────────────────────────────────────────────────

def _check_grounding(spec, retrieved_pages, out, Failure) -> None:
    """Every node / connection / numeric must have an anchored ref.

    Pydantic already requires ``ref`` be non-null where declared; this
    layer adds:
      * ``is_anchored`` — at least one of (chunk_id, tool) populated;
      * optional page-presence check against retrieval's pages.
    """
    for field_path, ref in _iter_refs(spec):
        if ref is None:
            out.append(Failure(
                code="grounding:missing_ref",
                field=field_path,
                detail="field has no GroundingRef",
            ))
            continue
        if not ref.is_anchored:
            out.append(Failure(
                code="grounding:missing_ref",
                field=field_path,
                detail=(
                    "GroundingRef is synthetic (no chunk_id or tool) — "
                    "cannot prove the value came from retrieval"
                ),
            ))
            continue
        # Tool-anchored refs (``ref.tool`` set, e.g.
        # ``lookup_polarity``) carry their own authoritative anchor —
        # the data layer's row IS the proof.  A tool hit's
        # ``source_pages`` may cite pages that retrieval didn't
        # independently pull, which is fine: the answer is grounded
        # in the data file, not in prose.  Skip the page-presence
        # check when the ref is tool-anchored so we don't reject
        # perfectly valid specs for this (very common) case.
        if (
            retrieved_pages is not None
            and ref.page is not None
            and ref.tool is None
        ):
            if ref.page not in retrieved_pages:
                out.append(Failure(
                    code="grounding:page_not_retrieved",
                    field=field_path,
                    detail=(
                        f"ref.page={ref.page} is not among the retrieved "
                        f"pages {sorted(retrieved_pages)}"
                    ),
                ))


def _iter_refs(spec):
    """Yield ``(field_path, GroundingRef | None)`` for every
    per-field ref on the spec.  Order matches schema declaration so
    reports are deterministic between runs.
    """
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ConnectionSpec, SetupSpec, TechniqueSpec,
    )

    if isinstance(spec, ConnectionSpec):
        for i, c in enumerate(spec.components):
            yield f"components[{i}].label_ref", c.label_ref
        for i, s in enumerate(spec.sockets):
            yield f"sockets[{i}].ref", s.ref
        for i, conn in enumerate(spec.connections):
            yield f"connections[{i}].ref", conn.ref
    elif isinstance(spec, SetupSpec):
        for i, step in enumerate(spec.steps):
            yield f"steps[{i}].ref", step.ref
    elif isinstance(spec, TechniqueSpec):
        for i, num in enumerate(spec.numerics):
            yield f"numerics[{i}].ref", num.ref
        if spec.direction is not None:
            yield "direction.ref", spec.direction.ref
        if spec.motion is not None:
            yield "motion.ref", spec.motion.ref
