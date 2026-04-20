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


def detect_subtype_ambiguity(question: str) -> bool:
    """True when ``question`` triggers BOTH spatial and structural cues.

    Used by the planner to emit a subtype-disambiguation clarification
    ("connections & parts, or how to hold & position?") instead of
    picking one subtype arbitrarily.  Narrow gate — both regexes must
    fire — so unambiguous queries are untouched.
    """
    q = question or ""
    return bool(_SPATIAL_CUE_RE.search(q) and _STRUCTURAL_CUE_RE.search(q))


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

    # Phase W-8 — diagram subtypes.  Spatial runs before structural
    # because spatial cues are more specific (gun / torch angle, body
    # position); a query that matches both fires the ambiguity
    # detector in the planner before we get here.  Both run BEFORE
    # setup.for_material / polarity.diagram / specs.* so the
    # equipment-noun overlap ("gun", "torch", "welder") doesn't
    # accidentally route spatial queries to the configurator.
    ("diagram.spatial",        _SPATIAL_CUE_RE,
        Intent.SETUP, OutputType.DIAGRAM_SPATIAL),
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

    for rule_name, pattern, intent, output_type in _RULES:
        # Sentinel dispatch for rules that can't be expressed as a single regex.
        if pattern == "__setup_for_material__":
            matched = _matches_setup_for_material(q)
        else:
            matched = pattern.search(q) is not None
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
