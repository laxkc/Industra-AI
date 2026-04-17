# Phase 0 Working Map: `owner-manual.pdf`

## Purpose

This document is the Phase 0 working map for [owner-manual.pdf](/Users/laxmankc/Challenges/prox-challenge/files/owner-manual.pdf). It defines the manual structure, high-value evidence zones, and the recommended evaluation coverage needed to create the ground-truth dataset.

This is not the final evaluation dataset. It is the source map used to build and validate that dataset.

## Manual Facts

- File: [owner-manual.pdf](/Users/laxmankc/Challenges/prox-challenge/files/owner-manual.pdf)
- Size: `6.5 MB`
- Total pages: `48`
- PDF type: tagged, unencrypted
- Product: `OMNIPRO 220 Multiprocess Welding System`

## Primary Section Map

Based on the manual table of contents:

| Section | Starts On Manual Page |
| --- | --- |
| Safety | 2 |
| Specifications | 7 |
| Controls | 8 |
| MIG / Flux-Cored Wire Welding | 10 |
| TIG / Stick Welding | 24 |
| Welding Tips | 34 |
| Maintenance | 41 |
| Parts List and Diagram | 46 |
| Warranty | 48 |

## High-Value Evaluation Zones

These are the most useful areas for Phase 0 question generation.

### 1. Specifications

Start page: `7`

High-value question types:

- Duty cycle questions
- Input power questions
- Welding current range questions
- Wire speed and spool capacity questions
- Material compatibility questions

Why this matters:

- This section is likely to produce high-quality factual questions with exact answers and numeric grounding.

### 2. Controls

Start pages: `8–9`

Observed content:

- Front panel controls
- Interior controls
- Labeled control and socket diagrams

High-value question types:

- Control identification
- Socket identification
- Cable connection questions
- Diagram-based questions

Why this matters:

- This is a strong source of `image` and `mixed` questions.

### 3. MIG / Flux-Cored Wire Welding

Start page: `10`

Observed and indexed topics:

- Wire spool installation and wire setup
- Negative wire setup for flux-cored welding
- Polarity setup
- Setup for solid-core gas-shielded welding
- Optional spool gun setup
- Basic wire welding
- Basic wire welding technique

High-value question types:

- Setup procedures
- Polarity and cable connection questions
- Process-specific setup differences
- Cross-page procedural questions

Why this matters:

- This is one of the most important sources for procedural and mixed-modality evaluation.

### 4. TIG / Stick Welding

Start page: `24`

Observed content:

- TIG setup
- Shielding gas connection
- Power cord connection
- Stick setup
- Basic TIG / Stick welding
- TIG welding
- Stick welding

High-value question types:

- TIG setup steps
- Stick setup steps
- Socket and polarity questions
- Gas connection questions

Why this matters:

- This is another primary source of operational procedure questions.

### 5. Welding Tips

Start page: `34`

Observed content:

- Weld appearance guidance
- Strike test
- Cleaning the weld
- Wire weld diagnosis
- Penetration and heat-control diagrams
- Wrong polarity references

High-value question types:

- Troubleshooting questions
- Weld diagnosis questions
- Diagram-based questions
- Cross-section questions combining setup and symptom analysis

Why this matters:

- This section is likely to expose whether retrieval and grounding work for symptom-based reasoning.

### 6. Troubleshooting

Observed indexed topics:

- Troubleshooting – MIG / Flux-Cored Welding
- Troubleshooting – TIG / Stick Welding
- Welding arc issues
- Incorrect polarity references

High-value question types:

- Symptom-to-cause questions
- Troubleshooting steps
- Questions requiring references to setup plus troubleshooting pages

Why this matters:

- This is critical for realistic user-facing evaluation because owners often ask troubleshooting questions rather than chapter-title questions.

### 7. Parts List and Diagram

Start page: `46`

High-value question types:

- Part identification
- Component lookup
- Diagram reference questions

Why this matters:

- This section can produce image and diagram grounding checks.

## Recommended Dataset Coverage

Target total:

- `50–100` questions

Suggested distribution:

| Category | Target Count |
| --- | --- |
| Factual lookup | 10–15 |
| Procedural steps | 15–20 |
| Diagram-based | 10–15 |
| Cross-section | 5–10 |
| Troubleshooting-heavy questions | 10–15 |

Modality target:

| Modality | Target |
| --- | --- |
| text | meaningful representation required |
| image | meaningful representation required |
| mixed | meaningful representation required |

## Question Design Rules

Each evaluation question should:

- Reflect a realistic owner or operator question
- Be answerable from this manual only
- Map to exact page references
- Use exact manual evidence for the answer

Each question should avoid:

- Vague wording with multiple plausible answers
- Questions that depend on external welding knowledge
- Duplicate prompts with only superficial rewording
- Questions whose source cannot be cited exactly

## Manual-Specific Risk Areas

### Repetitive Safety Content

Risk:

- Safety pages are long and repetitive, which can create low-value questions that do not test the core system well.

Mitigation:

- Limit safety questions and prioritize setup, specifications, troubleshooting, and diagram-heavy content.

### Process-Specific Polarity Confusion

Risk:

- Polarity and socket guidance appears across multiple welding processes, which can lead to ambiguous or mixed-up questions.

Mitigation:

- Ensure every polarity question is tied to a specific process such as flux-cored, solid-core gas-shielded, TIG, or stick.

### Diagram Dependency

Risk:

- Controls, cable connections, and parts identification may be incompletely answerable from text alone.

Mitigation:

- Explicitly include `image` and `mixed` questions from controls, setup diagrams, and parts sections.

### Cross-Section Reasoning

Risk:

- Some practical questions may require both setup pages and troubleshooting pages.

Mitigation:

- Include cross-section questions and require all supporting pages to be recorded in the dataset.

## Immediate Next Actions

1. Finish a full manual read for page-by-page evidence collection.
2. Create the first draft of the evaluation dataset with `50–100` entries.
3. Validate every entry against exact section and page references.
4. Remove ambiguous or weakly grounded entries before Phase 0 is marked complete.

## Phase 0 Exit Criteria

Phase 0 for this manual is complete only when:

- The dataset contains `50–100` manually validated questions.
- Every answer is tied to exact page references.
- The set includes factual, procedural, diagram-based, and cross-section questions.
- `text`, `image`, and `mixed` modality labels are all meaningfully represented.
