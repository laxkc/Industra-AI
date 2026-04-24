# Phase 0 — Document Analysis Report
## `owner-manual.pdf` · Vulcan OmniPro 220 Multiprocess Welding System

> **Purpose:** Ground-truth document analysis prior to RAG/multimodal pipeline construction.
> All findings in this report are extracted directly from the source PDF. No content is inferred or paraphrased beyond structure.

---

## Table of Contents

1. [Document Overview](#1-document-overview)
2. [Structural Decomposition](#2-structural-decomposition)
3. [Section-by-Section Content Analysis](#3-section-by-section-content-analysis)
   - 3.1 [Cover & General Info](#31-cover--general-info-page-1)
   - 3.2 [Safety Information](#32-safety-information-pages-26)
   - 3.3 [Specifications](#33-specifications-page-7)
   - 3.4 [Controls](#34-controls-pages-89)
   - 3.5 [MIG / Flux-Cored Wire Welding](#35-mig--flux-cored-wire-welding-pages-1023)
   - 3.6 [TIG / Stick Welding](#36-tig--stick-welding-pages-2433)
   - 3.7 [Welding Tips & Diagnosis](#37-welding-tips--diagnosis-pages-3440)
   - 3.8 [Maintenance & Troubleshooting](#38-maintenance--troubleshooting-pages-4144)
   - 3.9 [Wiring Schematic & Parts](#39-wiring-schematic--parts-pages-4547)
   - 3.10 [Warranty](#310-warranty-page-48)
4. [Content Modality Inventory](#4-content-modality-inventory)
5. [Key Technical Facts Extracted](#5-key-technical-facts-extracted)
6. [Evaluation Dataset Summary](#6-evaluation-dataset-summary)
7. [Chunking & Retrieval Implications](#7-chunking--retrieval-implications)
8. [Risk Areas for AI Query Systems](#8-risk-areas-for-ai-query-systems)

---

## 1. Document Overview

| Field | Value |
|---|---|
| **Document Title** | Owner's Manual & Safety Instructions |
| **Product** | Vulcan OmniPro 220 Multiprocess Welding System |
| **Brand** | Vulcan (Harbor Freight Tools) |
| **Item Number** | 57812 |
| **UPC** | 193175422590 |
| **Copyright** | © 2022 Harbor Freight Tools® |
| **Total Pages** | 48 |
| **Language** | English |
| **Format** | Single-column and two-column layout, portrait orientation |
| **Technical Support** | productsupport@harborfreight.com · 1-800-444-3353 |
| **Company Address** | 26677 Agoura Road, Calabasas, CA 91302 |

### Document Purpose

This is the primary operator reference manual for a consumer/prosumer multiprocess welder capable of MIG, Flux-Cored, TIG (DC and AC), and Stick welding. It is structured to serve two audiences: safety-first first-time users and experienced welders setting up a new machine. All three welding modes (MIG, TIG, Stick) are covered with dedicated setup, operation, diagnosis, and teardown sections.

---

## 2. Structural Decomposition

### 2.1 Page Map

| Pages | Section | Layout Type | Content Types |
|---|---|---|---|
| 1 | Cover | Full-page | Title, logo, product image, warnings |
| 2 | Safety – General / Symbol Definitions | Two-column | Text, symbol icons |
| 3 | Safety – Fume & Arc Ray | Two-column | Text, bullet lists |
| 4 | Safety – Electrical & Fire | Two-column | Text, numbered lists |
| 5 | Safety – Welder Use & Cylinder Safety | Two-column | Text, numbered lists |
| 6 | Safety – Symbology, Grounding, Extension Cords | Two-column | Text, symbol table |
| 7 | Specifications | Single-column tables | Three spec tables (MIG, TIG, Stick) |
| 8 | Controls – Front Panel | Two-column | Labeled diagram, callout text |
| 9 | Controls – Interior | Two-column | Labeled diagram, callout text |
| 10–11 | MIG Wire Setup – Spool Installation (1–2 lb & 10–12 lb) | Two-column | Text steps, labeled diagrams |
| 12 | MIG Wire Setup – Feed Roller | Two-column | Steps, Feed Roller diagram (4 grooves) |
| 13 | MIG Wire Setup – Cable Connections, DCEN Polarity | Two-column | Steps, wiring diagram |
| 14 | MIG Wire Setup – DCEP Polarity, Gas Cylinder Setup | Two-column | Steps, rating plate diagram, gas setup diagram |
| 15 | MIG Wire Setup – Wire Threading | Two-column | IMPORTANT warning, steps, wire path diagram |
| 16 | MIG Wire Setup – Cold Wire Feed | Two-column | DANGER warning, steps, diagram |
| 17 | MIG Wire Setup – Tension Check, Contact Tip, Spool Gun | Two-column | Steps, diagrams |
| 18 | Basic Wire Welding – Intro | Two-column | Safety banner, text, injury prevention note |
| 19 | Basic Wire Welding – Duty Cycle, Weld Setup | Two-column | Duty cycle diagrams, numbered steps |
| 20 | Basic Wire Welding – Settings Menu | Two-column | LCD screen screenshots, knob descriptions |
| 21 | Basic Wire Welding – Optional Settings, Shielding Gas | Two-column | LCD screen screenshots, DANGER block |
| 22 | Basic Wire Welding – Technique (angles, beads, CTWD) | Two-column | Diagrams (bead types, angles, CTWD) |
| 23 | Basic Wire Welding – Completion | Two-column | Warning screen image, duty cycle reminder |
| 24 | TIG/Stick – TIG Setup (Cables) | Two-column | Wiring diagram, numbered steps |
| 25 | TIG/Stick – TIG Shielding Gas, Power Cord | Two-column | Gas setup diagram, WARNING block |
| 26 | TIG/Stick – Sharpen Electrode, Assemble Torch | Two-column | WARNING, steps, exploded torch diagram |
| 27 | TIG/Stick – Stick Setup | Two-column | Wiring diagram, numbered steps |
| 28 | TIG/Stick – Basic TIG/Stick Intro | Two-column | Safety banner, text |
| 29 | TIG/Stick – Duty Cycles, Weld Setup | Two-column | Four duty cycle diagrams, setup steps |
| 30 | TIG/Stick – TIG Welding Settings | Two-column | LCD screenshots, WARNING block |
| 31 | TIG/Stick – TIG Welding Technique | Two-column | Numbered steps, WARNING block |
| 32 | TIG/Stick – Stick Welding Settings | Two-column | LCD screenshots, WARNING block |
| 33 | TIG/Stick – Stick Welding Technique | Two-column | LCD screenshots (optional settings), steps |
| 34 | Welding Tips – Strike Test, Cleaning | Two-column | Test procedure, tool illustrations |
| 35 | Welding Tips – Wire Weld Heat Control | Two-column | Cross-section diagrams (3), example weld photos (6) |
| 36 | Welding Tips – Wire Penetration Profiles | Two-column | Profile view diagrams (3), cause/solution text |
| 37 | Welding Tips – Wire Defects (Burn, Crooked, Porosity, Spatter) | Two-column | Weld photos (4), cause/solution text |
| 38 | Welding Tips – Stick Weld Heat Control | Two-column | Cross-section diagrams (3), stick weld photos (7) |
| 39 | Welding Tips – Stick Penetration, Adhesion, Bending | Two-column | Profile views, cause/solution text |
| 40 | Welding Tips – Stick Defects (Slag, Porosity, Crooked, Spatter, Burn) | Two-column | Weld photos (5), cause/solution text |
| 41 | Maintenance – General, Nozzle/Tip Cleaning, LCD Cover | Two-column | Steps, tool illustrations |
| 42 | Troubleshooting – MIG (Wire Feed, Bird's Nest, Arc Stability, Weak Arc) | Full-width table | 4-column problem/cause/solution table |
| 43 | Troubleshooting – MIG (Welder Won't Start, LCD Dead, No Arc, Porosity) | Full-width table | 4-column problem/cause/solution table |
| 44 | Troubleshooting – TIG/Stick | Full-width table | 4-column problem/cause/solution table |
| 45 | Wiring Schematic | Full-page | Electrical schematic diagram |
| 46 | Parts List | Two-column | Numbered parts list (61 parts) |
| 47 | Assembly Diagram | Full-page | Exploded-view assembly diagram |
| 48 | Warranty | Single-column | Warranty text block |

### 2.2 Navigation Tabs

The manual uses a persistent side-tab navigation system visible on every page. Tabs are:

- **Safety**
- **Controls**
- **Wire** (MIG/Flux-Cored)
- **TIG / Stick**
- **Welding Tips**
- **Maintenance**

The active section tab is highlighted black; others are outlined. This is a visual-only navigation — relevant for image-based extraction where tab state can indicate page context.

---

## 3. Section-by-Section Content Analysis

### 3.1 Cover & General Info (Page 1)

**Content type:** Branding + administrative

| Field | Detail |
|---|---|
| Product name | Vulcan OmniPro 220 Multiprocess Welding System |
| Item SKU | 57812 |
| Brand parent | Harbor Freight Tools® |
| Missing-parts contact | 1-800-444-3353 |
| Website | https://www.harborfreight.com |
| Technical email | productsupport@harborfreight.com |
| Manual code | 25e |

**Notable:** The cover contains a prominent product photo (front-right isometric view of the welder). The LCD screen on the machine shows "MIG Steel C25" — implying MIG mode is the default/boot state.

---

### 3.2 Safety Information (Pages 2–6)

This is the most legally and operationally dense section. It contains **five distinct safety subsections** and a **symbol legend**.

#### Symbol Legend (Page 2)

| Symbol | Meaning |
|---|---|
| ⚠ (Alert) | Personal injury hazard — general |
| DANGER | Will result in death or serious injury |
| WARNING | Could result in death or serious injury |
| CAUTION | Could result in minor or moderate injury |
| NOTICE | No personal injury risk, but best practice |

#### Subsection: General Safety (Page 2)
- 8 rules covering: reading instructions before use, keeping children away, stable placement, alertness, unintentional starting prevention, and never leaving the welder unattended while energized.

#### Subsection: Fume and Gas Safety (Page 3)

**INHALATION HAZARD classification.** Key content:
- Lists 8 disease categories linked to welding fume exposure including Parkinson's Disease, heart disease, and kidney damage.
- Mandates NIOSH-approved respirator and natural or forced air ventilation.
- Prohibits use near degreasing or painting operations.
- Confined space work requires air-supplied respirator.

#### Subsection: Arc Ray Safety (Page 3)

**ARC RAY classification.** Key content:
- Minimum shade number **10** lens required for welding eye protection.
- Full PPE list: leather leggings, fire-resistant footwear, dry insulating gloves, welding jacket.
- No cuffed pants, open pockets, or clothing with flammable substances.

#### Subsection: Electrical Safety (Page 4)

**ELECTRIC SHOCK — KILL classification.** Key content:
- Discharge electrode to ground before setting down torch.
- Must connect to **grounded, GFCI-protected** power supply only.
- People with pacemakers must consult physician before use.
- **Do not use outdoors.**
- No extension cords. No damaged cords.
- Machine must be connected per applicable electrical codes.

#### Subsection: Fire Safety (Page 4)

**ARC AND SLAG classification.** Key content:
- Clear combustible materials within **35 feet (10 meters)** of work area.
- **ABC-type fire extinguisher** required nearby.
- Do not operate in atmospheres with flammable liquids, gases, vapors, or dust.
- If fire watch required: equipped observer must remain for at least **30 minutes** after cutting is completed.
- Never apply heat to containers that held unknown or combustible substances.

#### Subsection: Welder Use and Care (Page 5)
- 6 operational rules including: do not use if switch is faulty, disconnect before adjustments, prevent unintentional starting, do not use for pipe thawing.

#### Subsection: Maintenance (Page 5)
- 4 rules: inspect before each use, use qualified repair personnel with identical replacement parts only, maintain labels, unplug before maintenance.

#### Subsection: Gas Cylinder Safety (Page 5)

**CYLINDERS CAN EXPLODE classification.** Key content:
- Do not weld on pressurized or closed cylinder.
- Keep cylinders away from electrical circuits including welding circuits.
- Keep protective cap on valve except during use.
- Protect from heat, slag, flames, sparks, and arcs.

#### Subsection: Symbology (Page 6)

Full legend of 10 symbols used throughout the manual (Wire Feed, Ground Cable, Torch Cable, Overheat Shutdown, Cooling Fan, Housing Ground, VAC, Amperes, OCV, KVA, IPM, AWG) plus 6 hazard pictograms.

#### Subsection: Grounding (Page 6)

**PREVENT ELECTRIC SHOCK classification.**
- Green wire = ground only. Never attach to live terminal.
- Must connect to outlet matching plug configuration.

#### Subsection: Extension Cords (Page 6)
- **Prohibition:** Do not use an extension cord on this welder.
- Use only supplied power cord or identical replacement.
- Do not install thinner or longer cord.
- Never patch cords together.

---

### 3.3 Specifications (Page 7)

Three distinct tables: **MIG**, **TIG**, and **Stick**. All share Maximum OCV = 86 VDC.

#### MIG Specifications

| Parameter | 120 VAC | 240 VAC |
|---|---|---|
| Current Input at Output | 20.8 A at 100 A | 25.5 A at 200 A |
| Welding Current Range | 30–140 A | 30–220 A |
| Duty Cycle (rated) | 40% @ 100 A / 100% @ 75 A | 25% @ 200 A / 100% @ 115 A |
| Weldable Materials | Mild Steel, Stainless Steel, Aluminum (with optional Spool Gun) | same |
| Solid Core Wire | 0.025" / 0.030" / 0.035" | same |
| Flux-Cored Wire | 0.030" / 0.035" / 0.045" | same |
| Wire Speed | 50–500 IPM | same |
| Spool Capacity | Up to 12 lb | same |

#### TIG Specifications

| Parameter | 120 VAC | 240 VAC |
|---|---|---|
| Current Input at Output | 20.6 A at 125 A | 15.6 A at 175 A |
| Welding Current Range | 10–125 A | 10–175 A |
| Duty Cycle (rated) | 40% @ 125 A / 100% @ 90 A | 30% @ 175 A / 100% @ 105 A |
| Weldable Materials | Mild Steel, Stainless Steel, Chrome Moly | same |

#### Stick Specifications

| Parameter | 120 VAC | 240 VAC |
|---|---|---|
| Current Input at Output | 19.5 A at 80 A | 23.7 A at 175 A |
| Welding Current Range | 10–80 A | 10–175 A |
| Duty Cycle (rated) | 40% @ 80 A / 100% @ 60 A | 25% @ 175 A / 100% @ 100 A |
| Weldable Materials | Mild Steel, Stainless Steel | same |

**Note on Maximum OCV:** 86 VDC is consistent across all three modes and both voltages.

---

### 3.4 Controls (Pages 8–9)

#### Front Panel Controls (Page 8)

Labeled diagram with 13 distinct components:

| Component | Location / Notes |
|---|---|
| Wire Feed Power Cable | Top-left port |
| Power Switch | Top-right |
| LCD Display | Center, color touchscreen |
| Right Knob | Right of LCD |
| Left Knob | Left of LCD |
| Control Knob (Main) | Center below LCD |
| Home Button | Left of Control Knob |
| Back Button | Right of Control Knob |
| Spool Gun Gas Outlet | Front panel, bottom area |
| MIG Gun / Spool Gun Cable Socket | Front panel |
| Negative Socket | Bottom row |
| Positive Socket | Bottom row |
| Storage Compartment | Front bottom door |

> **Note on Spool Gun:** When using optional Spool Gun, gas hose must connect to the dedicated Spool Gun Gas Outlet — not the main gas inlet.

#### Interior Controls (Page 9)

Labeled diagram with 10 distinct components accessed through the hinged front door:

| Component | Purpose |
|---|---|
| Cold Wire Feed Switch | Feeds wire without triggering arc |
| Idler Arm | Spring-loaded pressure arm for wire feed |
| Wire Feed Mechanism | Motor-driven wire drive assembly |
| Wire Spool | Mounted on Spool Spindle |
| Spool Knob | Secures spool adapter for large spools |
| Feed Tensioner | Knob controlling idler arm pressure |
| Wire Inlet Liner | Wire entry guide |
| Feed Roller Knob | Secures and selects feed roller |
| Wire Feed Control Socket | Connects gun trigger control cable |
| Foot Pedal Socket | TIG foot pedal connection (interior mount) |

---

### 3.5 MIG / Flux-Cored Wire Welding (Pages 10–23)

This is the longest section — **14 pages** — covering complete MIG/FCAW setup from unboxing to post-weld storage.

#### Wire Spool Installation (Pages 10–11)

**Two spool size configurations:**

**1–2 lb Spool (small):**
1. Turn Power Switch OFF and unplug.
2. Open door via Door Latch.
3. Remove Wingnut and Spacer (replace existing spool if needed).
4. Place spool over Spool Spindle against Spool Brake Pad — must unwind **clockwise**.
5. Replace Spacer, secure with Wingnut.
6. Wingnut must be snug — free-spinning spool causes tangling.

**10–12 lb Spool (large):**
1–3 same as above.
4. Place **Spool Adapter** over Spool Spindle against Brake Pad.
5. Place Wire Spool over Adapter — align pin on Adapter with hole in Spool.
6. Must also unwind **clockwise**.
7. Replace Spacer, secure with Wingnut.
8. Screw **Spool Knob** into Spool Adapter.
9. Turn Feed Tensioner counterclockwise to release tension; Idler Arm will spring up.

#### Feed Roller Setup (Page 12)

**Critical:** The feed roller has two sides — **Solid Core V-Groove** and **Flux-Cored Knurled Groove** — and multiple diameter grooves.

| Side | Grooves Available |
|---|---|
| Solid Core V-Groove | 0.025" and 0.030"/0.035" |
| Flux-Cored Knurled Groove | 0.030"/0.035" and 0.045" |

Procedure: Unscrew Feed Roller Knob CCW → remove → flip or replace roller → confirm correct groove faces up (number must match wire diameter on spool) → reinstall.

#### Cable Connections & Polarity (Pages 13–14)

**DCEN — Flux-Cored (Gasless):**
- Ground Clamp → **Positive (+)** Socket
- Wire Feed Power Cable → **Negative (–)** Socket

**DCEP — MIG Solid Core (Gas Shielded):**
- Ground Clamp → **Negative (–)** Socket
- Wire Feed Power Cable → **Positive (+)** Socket

> **Critical:** Cables must be twisted clockwise all the way to lock in place.

> **Gas connector warning:** Gun Cable Connector must be fully inserted into Wire Feed mechanism. If not fully inserted, gas connection will leak and shielding gas will not reach the arc.

#### Shielding Gas Setup (Page 14)

Applicable to MIG (solid wire) only:
1. Place cylinder on cart; secure with **two straps** to prevent tipping.
2. Crack valve briefly to blow out valve opening; close.
3. Close regulator valve until loose; thread onto cylinder and wrench-tighten.
4. For **C100 gas**: attach CGA 580/320 adapter to Regulator inlet first.
5. Attach Gas Hose to Regulator outlet and Welder gas inlet; wrench-tighten both.

#### Wire Threading (Pages 15–17)

**IMPORTANT:** Maintain tension on wire throughout threading.

1. Cut off bent/crimped end — no burrs.
2. Guide ≥12 inches of wire into Wire Inlet Liner and Feed Guide.
3. Seat wire in Feed Roller groove → push Idler Arm down → swing Feed Tensioner up to latch.
4. Tension settings:
   - Solid wire: **3–5**
   - Flux-cored wire: **2–3** (more force crushes flux-cored wire)
5. Remove Nozzle (pull) and Contact Tip (unscrew CCW).
6. Lay gun cable straight.

> **Stainless steel note:** Stiffer than other wire — critical to keep gun cable straight.

**Cold Wire Feed (Page 16) — DANGER:**
- Plug in power cord (OFF position), plug into outlet, turn ON.
- Do NOT touch gun trigger.
- Press and hold Cold Wire Feed Switch until wire feeds 2 inches.
- Wire liner may exit with wire — push liner back into gun; this is normal.
- If spool stationary: slightly tighten Feed Tensioner clockwise and retry.

**Drive Tension Check (Page 17):**
- Press trigger → feed wire against wood from 2–3 inches.
- Note: Wire stops feeding after **3 seconds** if no arc.
- Wire should bend, not stop — if it stops, tighten tensioner and retry.

**Final Steps:**
- Turn OFF and unplug.
- Close door (securely latched).
- Install Contact Tip matching wire size; thread CW; tighten.
- Replace Nozzle.
- Cut wire to **1/2" stickout**.

#### Spool Gun Setup (Page 17)

For aluminum welding (Spool Gun sold separately):
- Polarity: DCEP (same as solid core MIG).
- Cable Connector inserts into Wire Feed mechanism socket.
- Gas Hose connects to dedicated **Spool Gun Gas Outlet** on front panel.
- Wire Feed Control Cable connects to interior Wire Feed Control Socket.

#### Basic Wire Welding — Duty Cycle (Page 19)

**Definition:** Number of minutes per 10-minute period at which a given current can be maintained without overheating.

| Mode | Voltage | Rated % | At Amps | Continuous 100% At |
|---|---|---|---|---|
| MIG | 120 VAC | 40% | 100 A | 75 A |
| MIG | 240 VAC | 25% | 200 A | 115 A |

**Overheat protection:** Warning screen appears on LCD → auto-shutdown → auto-restart after cooling. Leave **Power Switch ON** during cooldown so internal fan runs.

**Practical example (120 VAC):**
- 40% @ 100 A = **4 minutes welding / 6 minutes resting** per 10 min.

#### Settings Navigation (Pages 20–21)

**Navigation flow:**
```
Home Button → Main Control Knob (scroll to process) → Press to select →
Main Control Knob (next screen) → Left/Right Knobs (adjust) → Back Button (go back)
```

**Process selection screens show:**
- Polarity and gas type diagram
- Wire/Rod diameter (Left Knob)
- Material thickness (Right Knob)
- Auto Weld Settings (wire feed speed / voltage)

**Available Optional Settings (MIG):**

| Setting | Function |
|---|---|
| Run-In WFS | Wire speed before contacting workpiece (% of set WFS) |
| Inductance | Arc length — increase for fluid puddle/flatter bead, decrease for colder puddle |
| Spot Timer | Timer for spot welding |
| Recall Setting | Load saved configuration |
| Save Setting | Save up to **5 configurations** |

#### Shielding Gas Use (Page 21) — DANGER
- Open cylinder valve **all the way**.
- Set flow gauge to SCFH from Settings Chart: **20–30 SCFH** for MIG.
- **Asphyxiation hazard** — shielding gas displaces air.
- Pure Argon-based gas (no CO₂) is especially hazardous — asphyxiation starts without shortness of breath.

#### Welding Technique (Page 22)

**Bead types:**

| Type | Motion | Use Case |
|---|---|---|
| Stringer Bead | Straight, steady line | Narrow welds |
| Weave Bead | Back-and-forth across joint | Wide welds |

**Wire angle by joint type:**

| Joint Type | Angle |
|---|---|
| Butt weld (end to end) | 90° (vertical) |
| Fillet weld (T-shaped) | 45° |

**Travel direction tilt:**

| Process | Technique | Angle |
|---|---|---|
| MIG (solid wire + gas) | Push angle | 0–15° away from travel direction |
| Flux-Cored (no gas) | Drag angle | 0–15° in travel direction |

**CTWD (Contact Tip to Work Distance):** Maximum **1/2"** (12.7 mm).

#### Post-Weld Procedure (Page 23)

1. Examine weld using Welding Tips section.
2. Set MIG Gun on heat-proof, non-conductive surface.
3. Turn Power Switch OFF.
4. Allow welder to cool; unplug.
5. Remove Ground Clamp; disconnect MIG Gun.
6. Respool: clip wire → remove nozzle/contact tip → release Idler Arm → rotate spool CCW. Hold wire end securely during respooling.
7. MIG only: Close gas cylinder valve → remove Regulator → replace cap → disconnect Gas Hose → store/secure cylinder.

---

### 3.6 TIG / Stick Welding (Pages 24–33)

**10 pages** covering both TIG and Stick, which share the same hardware interface but differ in cables, gas, and consumables.

#### TIG Setup — Cable Connections (Page 24)

| Cable | Socket |
|---|---|
| Ground Clamp Cable | **Positive (+)** |
| TIG Torch Cable (sold separately) | **Negative (–)** |
| Foot Pedal Cable (sold separately) | Foot Pedal Socket (interior) |

> Note: TIG polarity is **opposite** from Stick.

#### TIG Shielding Gas (Page 25)

- **Gas type: 100% Argon** (cylinder not included).
- Setup procedure identical to MIG gas: crack valve, attach regulator, wrench-tighten, connect hose.
- **SCFH for TIG: 10–25** (lower than MIG's 20–30).

#### Tungsten Electrode Preparation (Page 26)

**WARNING:** Some electrodes contain hazardous materials — wear respirator and ANSI goggles when grinding.

**Sharpening procedure:**
1. Shut off welder; wait for electrode to cool.
2. Remove Back Cap; pull electrode from **front** of torch (pulling from rear damages Collet).
3. If contaminated: snap off tip with pliers.
4. Lightly press tip against grinding wheel at angle; rotate until blunt point forms.
5. Grinding direction must be **parallel to the electrode length**.
6. Ideal tip: conical portion = **2.5× electrode diameter**.
7. Reinstall with **1/8"–1/4"** protruding beyond Ceramic Nozzle.

**TIG Torch Assembly order:**
1. Collet Body → thread into front of Torch
2. Ceramic Nozzle → thread onto Collet Body
3. Collet → insert into back of Torch and into Collet Body
4. Tungsten Electrode → insert into Collet from front
5. Back Cap → lock Electrode in place

#### Stick Setup — Cable Connections (Page 27)

| Cable | Socket |
|---|---|
| Ground Clamp Cable | **Negative (–)** |
| Electrode Holder Cable | **Positive (+)** |

> Note: Stick polarity is opposite to TIG.

#### Basic TIG/Stick — Duty Cycles (Page 29)

**TIG Duty Cycles:**

| Voltage | Rated % | At Amps | 100% Continuous At |
|---|---|---|---|
| 120 VAC | 40% | 125 A | 90 A |
| 240 VAC | 30% | 175 A | 105 A |

**Stick Duty Cycles:**

| Voltage | Rated % | At Amps | 100% Continuous At |
|---|---|---|---|
| 120 VAC | 40% | 80 A | 60 A |
| 240 VAC | 25% | 175 A | 100 A |

#### TIG Welding Settings (Page 30)

Navigation: Home → TIG → (polarity/gas screen) → (rod diameter/material thickness) → (Auto Weld Settings)

- Left Knob: output amperage
- Right Knob: ON/OFF to energize TIG Torch

> **WARNING:** When Right Knob is turned to ON, welder is energized and Open Circuit Voltage is present.

**SCFH for TIG: 10–25.**

**TIG Optional Settings:** Recall Setting and Save Setting only (no Run-In WFS, Inductance, or Spot Timer available in TIG mode).

#### TIG Welding Technique (Page 31)

1. Open gas valve all the way.
2. Set Torch on non-conductive surface.
3. Power ON; select TIG; energize torch.
4. Hold TIG Rod in gloved hand; hold Torch in other gloved hand.
5. Maintain electrode-to-work distance: **1–1.5× electrode diameter**.
6. Open Torch valve to start gas flow.
7. Initiate arc: push Foot Pedal (or touch-and-lift if no pedal).
8. When puddle is hot: tilt Torch **10–15°** backward from vertical.
9. Alternate: push torch/puddle forward → add TIG Rod to front of puddle.
10. Remove TIG Rod when advancing electrode — **do not remove from gas shield** (prevents oxidation).
11. Finish: release foot pedal but keep Torch on puddle until it solidifies.
12. Post-weld: turn Right Knob to OFF → set torch on non-conductive surface → Power OFF.

> **WARNING:** Metal work bench must be grounded when TIG welding.

#### Stick Welding Settings (Page 32)

Navigation: Home → Stick → (polarity screen — No Gas Required) → (electrode type, e.g. 60xx) → (diameter/thickness) → (Auto Weld Settings)

**Stick Optional Settings:**

| Setting | Function |
|---|---|
| Hot Start | Adjusts amperage at start of weld |
| Arc Force | Adjusts weld penetration and smoothness |
| Recall Setting | Load saved configuration |
| Save Setting | Up to 5 configurations |

#### Stick Welding Technique (Page 33)

1. Place bare metal end of Stick Electrode inside jaws of Electrode Holder.
2. Ignite arc by: tapping, stroking, or striking surface like a match.
3. After arc ignites:
   - Lift electrode = distance equal to bare metal end diameter.
   - Tilt electrode **10–20°**.
   - Drag to back end of weld puddle.
4. Finish: lift electrode → set Electrode Holder on non-conductive surface.
5. Power OFF; unplug; remove Ground Clamp; disconnect cables.

---

### 3.7 Welding Tips & Diagnosis (Pages 34–40)

This section serves as a **visual diagnostic reference** — the most image-dense part of the manual.

#### Strike Test (Page 34)

A physical test for weld quality on scrap metal:
1. Weld two scrap pieces together; let cool.
2. Clamp one in a vise.
3. Strike the other with a dead-blow hammer.
4. **Good weld:** deforms but does not break.
5. **Poor weld:** brittle — snaps at the weld.

> CAUTION: This test damages the weld and is only for evaluation of technique, not testing production welds.

#### Wire Weld Heat Control Matrix (Page 35)

| To Increase Penetration (thicker stock) | To Decrease Penetration (thinner stock) |
|---|---|
| Increase weld current | Decrease weld current |
| Decrease travel speed | Increase travel speed |
| Use faster wire feed | Use slower wire feed |
| Use shorter CTWD | Use longer CTWD |

#### Wire Weld Example Diagram Interpretations (Page 35)

| Visual Appearance | Cause | Correction |
|---|---|---|
| Narrow, tall, underfilled bead | Voltage too low OR wire feed too slow | Increase output voltage OR increase wire feed speed |
| Wide, flat, spattered bead | Voltage too high OR wire feed too fast | Decrease output voltage OR decrease wire feed speed |
| Thin line, poor fusion | Travel speed too fast | Travel slower |
| Wide, irregular, high bead | Travel speed too slow | Travel faster |
| Scattered spatter, poor fusion | CTWD too long OR wrong polarity | Maintain CTWD ≤ 1/2" and check polarity |

#### Wire Weld Penetration Profiles (Page 36)

| Profile | Description |
|---|---|
| Inadequate | Weld does not penetrate joint fully — only on surface |
| Proper | Weld visible underneath, bulges slightly on top |
| Excess / Burn-Through | Weld droops on top and bottom or falls through entirely |

Causes for excess penetration: overheating, slow travel, excessive wire feed.
Causes for inadequate penetration: incorrect technique, insufficient heat, thick/close workpieces, insufficient filler.

#### Wire Weld Defect Catalog (Pages 36–37)

| Defect | Primary Causes |
|---|---|
| Weld not adhering | Wrong technique, insufficient heat, dirty workpiece, insufficient filler, gap too narrow |
| Bend at joint | Improper clamping, excessive heat |
| Slag coat | Normal for flux-cored wire; clean with chipping hammer and wire brush |
| Burn-through | Overheating, travel too slow, excessive filler |
| Crooked/wavy bead | Inaccurate welding, inconsistent speed, CTWD too long |
| Porosity | Wrong polarity, insufficient/incorrect shielding gas, dirty parts, inconsistent speed, CTWD too long |
| Excessive spatter | Dirty parts, wrong polarity, insufficient gas, wire feed too fast, CTWD too long |

#### Stick Weld Heat Control Matrix (Page 38)

| To Increase Penetration | To Decrease Penetration |
|---|---|
| Increase current | Decrease current |
| Weld more slowly | Weld more quickly |

#### Stick Weld Example Photos (Page 38)

Seven photographic examples shown with corrections:

| Visual Appearance | Cause | Correction |
|---|---|---|
| Flat, underfused | Current too low | Increase current |
| Burned, spattered | Current too high | Decrease current |
| Narrow, skipped | Weld speed too fast | Weld slower |
| Wide, piled | Weld speed too slow | Weld faster |
| Uneven, narrow | Arc length too short | Increase distance |
| Scattered, loose | Arc length too long | Decrease distance |

#### Stick Weld Defect Catalog (Pages 39–40)

| Defect | Primary Causes |
|---|---|
| Inadequate penetration | Wrong technique, insufficient heat, thick/close workpieces, insufficient filler |
| Excess penetration | Overheating, too-slow welding |
| Weld not adhering | Wrong technique, insufficient heat, dirty workpiece, insufficient filler, gap too large |
| Bend at joint | Improper clamping, excessive heat |
| Slag coat | Normal — clean with chipping hammer |
| Porosity | Dirty workpiece or fill material, inconsistent speed |
| Crooked/wavy bead | Inaccurate welding, inconsistent speed |
| Excessive spatter | Dirty workpiece or fill material |
| Burn-through | Overheating, speed too slow, excessive filler |

---

### 3.8 Maintenance & Troubleshooting (Pages 41–44)

#### General Maintenance Schedule (Page 41)

| Frequency | Action |
|---|---|
| Before each use | Inspect for loose hardware, misalignment, damaged cord, frayed cables, cracked parts |
| Periodically | Have qualified technician remove Rear Panel; blow out interior dust with compressed air |
| After every use | Store in clean, dry location |
| Before each MIG use | Clean and inspect Contact Tip and Nozzle |

#### MIG Gun Nozzle & Contact Tip Cleaning (Page 41)

1. Ensure gun fully cooled; unplug power cord.
2. Pull Nozzle to remove.
3. Scrub Nozzle interior with wire brush.
4. Inspect Nozzle end: must be flat and even — replace if chipped, melted, or cracked.
5. Unscrew Contact Tip CCW; slide off wire.
6. Scrub outside with wire brush; clean inside with tip cleaner.
7. Inspect hole: must be an even circle, not oblong or bulged.
8. Replace if deformed. Select correct size for wire diameter.
9. Reinstall Tip; reinstall Nozzle.

#### LCD Screen Cover Replacement (Page 41)

1. Pry frame off Display (Part #22) using flathead screwdriver in side slot.
2. Insert new Screen Cover (Part #17) into Screen Frame (Part #18) with gap facing downward.
3. Insert frame back into Display slot — top end first.

#### Troubleshooting Tables (Pages 42–44)

**MIG Troubleshooting — 7 problem categories:**

| Problem | # of Causes Listed |
|---|---|
| Wire feed motor runs but wire does not feed | 4 |
| Wire creates a bird's nest | 4 |
| Wire stops during welding | 6 |
| Welding arc not stable | 8 |
| Weak arc strength | 3 |
| Welder does not function when switched on | 5 |
| LCD display does not light | 5 |
| Wire feeds but arc does not ignite | 4 |
| Porosity in weld metal | 6 |

**TIG/Stick Troubleshooting — 4 problem categories:**

| Problem | # of Causes Listed |
|---|---|
| Welder does not function when switched on | 4 |
| LCD display does not light | 2 |
| Weak arc strength | 2 |
| Welding arc not stable | 4 |

---

### 3.9 Wiring Schematic & Parts (Pages 45–47)

#### Wiring Schematic (Page 45)

Full electrical schematic. Key components identified in diagram:
- IGBT power stage
- PFC (Power Factor Correction) inductance
- Bridge rectifier
- MCU board
- LCD screen
- Wire feeder motor (M)
- Solenoid valve(s)
- Aviation plug (multi-pin connectors: CN1–CN8)
- Fan(s) (FAN, FAN2)
- Transformer (T1T60×30×28)
- Hall sensor

> **Chunking note:** This page is diagram-only with minimal extractable text labels. Best processed via visual/OCR pipeline.

#### Parts List (Page 46)

61 total parts numbered sequentially. Notable parts:

| Part # | Description | Qty |
|---|---|---|
| 16 | Display PCB | 1 |
| 17 | Screen Cover | 1 |
| 18 | Screen Frame | 1 |
| 19 | MIG Welding Torch | 1 |
| 22 | Display | 1 |
| 30 | Grounding Clamp Assembly | 1 |
| 31 | Welding Clamp Assembly | 1 |
| 38 | Main PCB | 1 |
| 39 | Control PCB | 1 |
| 44 | Fan | 1 |
| 45 | Transformer | 1 |
| 46 | IGBT | 6 |
| 55 | 120 VAC Power Cord | 1 |
| 59 | Overload Protector | 1 |
| 61 | 240 VAC Power Cord | 1 |

#### Assembly Diagram (Page 47)

Exploded-view diagram showing all 61 parts in spatial relationship. All parts numbered, matching the Parts List on p.46.

---

### 3.10 Warranty (Page 48)

| Field | Detail |
|---|---|
| Type | Limited Warranty |
| Duration | 90 days from date of purchase |
| Covered | Defects in materials and workmanship |
| Not covered | Misuse, abuse, negligence, accidents, unauthorized repairs, criminal activity, improper installation, normal wear, lack of maintenance |
| Remedy | Repair, replace, or refund at Harbor Freight's election |
| Liability limit | No liability for death, injury, or consequential/special damages |
| Contact for warranty | Return with prepaid shipping + proof of purchase |

---

## 4. Content Modality Inventory

### 4.1 Text Content

The majority of the manual is extractable structured text:
- Numbered procedural lists (setup, operation, teardown)
- Warning/caution/danger blocks with headings
- Specification tables
- Troubleshooting tables (4-column: Problem / Possible Causes / Likely Solutions)
- Descriptive prose (safety explanations, technique guidance)

### 4.2 Diagram Content

Visual diagrams requiring image/OCR processing:

| Page(s) | Diagram Type | Key Information |
|---|---|---|
| 8 | Front panel labeled photograph | Component names, positions |
| 9 | Interior labeled photograph | Component names, positions |
| 10–11 | Wire spool mounting diagrams | Component relationships, spool orientation arrow |
| 12 | Feed roller groove diagram | 4 groove configurations (A/B/C/D sides) |
| 13–14 | Polarity wiring diagrams | Cable routing to +/– sockets |
| 15 | Wire threading path diagram | Wire routing from spool to gun |
| 19 | Duty cycle pie charts (2) | 40%/25% at specific amperages |
| 22 | MIG gun angle diagrams | Push/drag angles, butt/fillet joint angles, CTWD |
| 24 | TIG cable wiring diagram | Ground/Torch/Foot Pedal cable routing |
| 26 | TIG torch exploded assembly | Component order (Back Cap, Collet, Body, Nozzle) |
| 27 | Stick cable wiring diagram | Ground/Electrode Holder routing |
| 29 | Four duty cycle pie charts | TIG and Stick, 120/240 VAC |
| 34 | Strike test illustration | Vise, hammer, scrap setup |
| 35 | Weld bead cross-sections + photos | 3 penetration types, 6 weld photos |
| 36 | Wire weld profile views | 3 penetration profiles |
| 37 | Weld defect photos | Burn, crooked, porosity, spatter |
| 38 | Stick weld photos | 7 comparative photos |
| 45 | Full wiring schematic | IGBT, PCB, fan, motor, valve connections |
| 47 | Assembly exploded view | 61 numbered parts |

### 4.3 LCD Screenshots

The manual contains numerous LCD screen mockups embedded as images, representing the machine's menu system:

| Screen | Content |
|---|---|
| Process selection | MIG Steel, MIG Stainless, TIG, Stick |
| Polarity/Gas screen | Cable diagrams (DCEP/DCEN/No Gas/100% Argon) |
| Wire/Rod diameter + thickness | Left/Right knob values |
| Auto Weld Settings | WFS in IPM, Amperage, Voltage |
| Optional Settings: Run-In WFS, Inductance, Spot Timer, Recall, Save |
| Warning screen | Problem/Remedy table for Duty Cycle, Low Voltage, High Voltage |

### 4.4 Data Tables

Machine-parseable tables:

| Table | Pages | Columns |
|---|---|---|
| Symbol definitions | 6 | Symbol / Abbreviation / Meaning |
| MIG Specifications | 7 | Parameter / 120 VAC / 240 VAC |
| TIG Specifications | 7 | Parameter / 120 VAC / 240 VAC |
| Stick Specifications | 7 | Parameter / 120 VAC / 240 VAC |
| MIG Troubleshooting | 42–43 | Problem / Possible Causes / Likely Solutions |
| TIG/Stick Troubleshooting | 44 | Problem / Possible Causes / Likely Solutions |
| Parts List | 46 | Part # / Description / Qty |

---

## 5. Key Technical Facts Extracted

These are the highest-value precise facts a RAG system must retrieve accurately:

### 5.1 Critical Safety Numbers

| Fact | Value | Source Page |
|---|---|---|
| Minimum lens shade for welding | No. 10 | 3 |
| Combustible material clearance | 35 ft / 10 m | 4 |
| Fire watch duration after cutting | ≥30 minutes | 4 |
| Maximum OCV (all modes) | 86 VDC | 7 |
| Extension cord use | PROHIBITED | 6 |
| Outdoor use | PROHIBITED | 4 |

### 5.2 Critical Setup Values

| Fact | Value | Source Page |
|---|---|---|
| Spool unwind direction | Clockwise | 10, 11 |
| Feed tension — solid wire | 3–5 | 15 |
| Feed tension — flux-cored | 2–3 | 15 |
| Wire stickout after setup | 1/2" | 17 |
| MIG SCFH range | 20–30 | 20 |
| TIG SCFH range | 10–25 | 30 |
| Max CTWD | 1/2" (12.7 mm) | 22 |
| TIG electrode protrusion | 1/8"–1/4" | 26 |
| TIG electrode tip length | 2.5× diameter | 26 |
| TIG electrode distance from workpiece | 1–1.5× diameter | 31 |
| TIG torch tilt angle | 10–15° backward | 31 |
| Stick electrode tilt after arc | 10–20° | 33 |

### 5.3 Polarity Reference Table

| Process | Ground Clamp | Wire/Torch/Electrode Cable | Socket |
|---|---|---|---|
| MIG / Solid Core (DCEP) | Negative (–) | Wire Feed Power | Positive (+) |
| Flux-Cored Gasless (DCEN) | Positive (+) | Wire Feed Power | Negative (–) |
| TIG | Positive (+) | TIG Torch | Negative (–) |
| Stick | Negative (–) | Electrode Holder | Positive (+) |
| Spool Gun | Negative (–) | Spool Gun Cable | Positive (+) |

### 5.4 Duty Cycle Quick Reference

| Process | Voltage | Rated Duty Cycle | At Amps | 100% Continuous At |
|---|---|---|---|---|
| MIG | 120 VAC | 40% | 100 A | 75 A |
| MIG | 240 VAC | 25% | 200 A | 115 A |
| TIG | 120 VAC | 40% | 125 A | 90 A |
| TIG | 240 VAC | 30% | 175 A | 105 A |
| Stick | 120 VAC | 40% | 80 A | 60 A |
| Stick | 240 VAC | 25% | 175 A | 100 A |

### 5.5 Materials Weldable by Process

| Process | Mild Steel | Stainless Steel | Aluminum | Chrome Moly |
|---|---|---|---|---|
| MIG (solid wire) | ✅ | ✅ | With Spool Gun | ❌ |
| Flux-Cored | ✅ | ✅ | ❌ | ❌ |
| TIG (DC) | ✅ | ✅ | ❌ | ✅ |
| TIG (AC) | ❌ | ❌ | ✅ | ❌ |
| Stick | ✅ | ✅ | ❌ | ❌ |

---

## 6. Evaluation Dataset Summary

The `omnipro220_eval_dataset.json` was constructed using only content from this manual. All answers map directly to specific page numbers.

### 6.1 Dataset Statistics

| Metric | Value |
|---|---|
| Total questions | 100 |
| Unique IDs | 100 (no duplicates) |
| Questions with validated page references | 100 |
| Questions with empty answers | 0 |
| Questions missing required fields | 0 |
| Pages referenced | 1–48 (all substantive pages) |

### 6.2 Modality Distribution

| Modality | Count | % | Description |
|---|---|---|---|
| `text` | 87 | 87% | Answer fully derivable from text extraction |
| `mixed` | 6 | 6% | Text + diagram required (e.g. polarity wiring + label) |
| `image` | 7 | 7% | Answer only visible in diagram/photo |

### 6.3 Category Distribution

| Category | Count | % | Description |
|---|---|---|---|
| `factual` | 65 | 65% | Single-fact lookup (spec value, safety rule, component name) |
| `procedural` | 28 | 28% | Ordered multi-step process |
| `diagram-based` | 7 | 7% | Requires reading a labeled figure or weld photo |

### 6.4 Section Coverage

| Section | Question Count | Page Range |
|---|---|---|
| Safety | 12 | 2–6 |
| Specifications | 11 | 7 |
| Controls | 6 | 8–9, 20 |
| MIG/Wire Setup & Operation | 30 | 10–23 |
| TIG/Stick Setup & Operation | 17 | 24–33 |
| Welding Tips & Diagnosis | 14 | 34–40 |
| Maintenance & Troubleshooting | 7 | 41–44 |
| Cover & Warranty | 2 | 1, 48 |

### 6.5 Cross-Page Questions

Questions that require information from multiple pages — these stress-test chunking strategies:

| ID | Pages Spanned | Topic |
|---|---|---|
| Q031 | 10, 11 | Wingnut tightness warning (both spool sizes) |
| Q032 | 10, 11 | 1–2 lb vs 10–12 lb spool difference |
| Q035 | 13 | DCEN polarity (cable + socket labels) |
| Q036 | 13, 14 | DCEP polarity (cable + socket labels) |
| Q045 | 19 | Duty cycle with practical interpretation |
| Q047 | 19, 23 | Overheat behavior (two pages describe same system) |
| Q056 | 19, 29 | Vehicle battery disconnect (appears in both MIG and TIG sections) |
| Q083 | 36, 40 | Slag explanation (wire and stick sections) |
| Q085 | 36, 39 | Bend at joint (wire and stick sections) |
| Q100 | 13, 17 | Gas leak from non-fully-inserted connector |

---

## 7. Chunking & Retrieval Implications

### 7.1 Recommended Chunking Strategy

Based on the document structure, the following chunking boundaries are recommended:

| Chunk Type | Rationale |
|---|---|
| **By subsection heading** | Most subsections are 0.5–2 pages, self-contained, and semantically coherent. The two-column layout means mid-page breaks should follow heading boundaries, not character/token counts. |
| **Keep tables intact** | Specification tables (p.7), troubleshooting tables (p.42–44), and polarity reference material should never be split across chunks. |
| **Preserve warning blocks** | DANGER/WARNING/CAUTION blocks contain operationally critical information. They should always co-reside with the procedural step they modify. |
| **Keep step sequences together** | Numbered installation sequences (e.g. wire threading, pp.15–17) should be one chunk, even if they cross a page boundary. |
| **Separate diagram metadata** | Images/diagrams should be indexed with their caption/label text as metadata, not embedded raw in text chunks. |

### 7.2 Chunk Size Estimate

| Chunk Level | Avg Size | Example |
|---|---|---|
| Full section | ~3–4 pages | "MIG Wire Setup" |
| Subsection | ~0.5–1.5 pages | "Feed Roller Instructions" |
| Procedural step group | ~150–400 tokens | Steps 18–24 (wire threading) |
| Single troubleshooting row | ~80–200 tokens | One problem/cause/solution entry |

### 7.3 Overlapping Content

These topics appear in **multiple sections** and must be cross-linked or deduplicated:

| Topic | Appears In | Pages |
|---|---|---|
| Duty cycle explanation | MIG section, TIG/Stick section | 19, 29 |
| Vehicle battery disconnect warning | MIG setup, TIG/Stick setup | 19, 29 |
| Weld surface preparation | MIG setup, TIG/Stick setup | 19, 29 |
| Post-weld safety steps | MIG completion, TIG completion, Stick completion | 23, 31, 33 |
| Non-conductive surface warning | Multiple sections | 18, 20, 24, 28, 30, 32 |
| Gas connector insertion warning | MIG gun setup, Spool Gun setup | 13, 17 |
| 100% continuous use amperage values | Specs table, duty cycle diagrams | 7, 19, 29 |

### 7.4 Diagram-Dependent Answers

These questions in the evaluation dataset **cannot be answered from text extraction alone** — they require multimodal or OCR-based image processing:

| ID | Topic | Diagram Type |
|---|---|---|
| Q024 | Front panel component layout | Labeled photograph |
| Q025 | Interior component layout | Labeled photograph |
| Q034 | Feed roller groove configurations | Technical diagram |
| Q076 | Weld bead appearance for low voltage | Weld cross-section + photo |
| Q080 | Proper penetration profile view | Cross-section diagram |
| Q082 | Stick weld with arc length too long | Comparative weld photos |
| Q098 | Three wire weld penetration profiles | Profile view diagrams |

---

## 8. Risk Areas for AI Query Systems

These are specific content characteristics that are likely to cause retrieval errors, hallucination, or incorrect answers in a naive RAG pipeline:

### 8.1 Polarity Confusion (High Risk)

The polarity connections **differ by process** and are easily confused:

- MIG and Stick both use Electrode Holder or Wire in Positive — but Stick uses Ground in Negative (same as MIG), while TIG uses Ground in Positive.
- Flux-Cored is the **opposite** of MIG solid core.
- A system that retrieves the wrong polarity section will give a confidently wrong and potentially dangerous answer.

**Mitigation:** Tag all polarity chunks with process metadata (MIG/FCAW/TIG/Stick) and ensure retrieval is process-scoped.

### 8.2 Duplicate Procedure Entries (Medium Risk)

Setup steps for MIG (p.14) and TIG/Stick (p.25) both describe the same gas cylinder connection procedure in almost identical language. Without proper metadata, a retrieval system may return the wrong section's steps for a given process query.

### 8.3 Sold Separately Items (Medium Risk)

Multiple components are listed as "sold separately" — if a user asks how to use them, the manual provides partial information only:

- TIG Torch (sold separately) — setup described, but not torch-specific internal specs
- Foot Pedal (sold separately) — connection only
- Spool Gun (sold separately) — setup described, but user referred to Spool Gun manual for operation
- Tip Cleaner (sold separately) — mentioned in maintenance
- Angle Grinder (sold separately) — mentioned in surface prep

### 8.4 Process-Gated Settings (Medium Risk)

Some optional settings are only available for certain processes:

| Setting | MIG | TIG | Stick |
|---|---|---|---|
| Run-In WFS | ✅ | ❌ | ❌ |
| Inductance | ✅ | ❌ | ❌ |
| Spot Timer | ✅ | ❌ | ❌ |
| Hot Start | ❌ | ❌ | ✅ |
| Arc Force | ❌ | ❌ | ✅ |
| Recall Setting | ✅ | ✅ | ✅ |
| Save Setting | ✅ | ✅ | ✅ |

A query about "Arc Force setting" must not retrieve MIG optional settings pages.

### 8.5 Numeric Similarity Traps (High Risk)

Multiple numeric values appear in close proximity and are easily confused by embedding-based retrieval:

| Value | Meaning |
|---|---|
| 1/2" stickout | Wire length after contact tip |
| 1/2" CTWD | Max contact tip to work distance |
| 1/8"–1/4" | Tungsten protrusion beyond ceramic nozzle |
| 1–1.5× diameter | TIG electrode to workpiece distance |
| 2.5× diameter | TIG ideal conical tip length |
| 10–25 SCFH | TIG gas flow |
| 20–30 SCFH | MIG gas flow |
| 3–5 tension | Solid wire tensioner setting |
| 2–3 tension | Flux-cored wire tensioner setting |
| 10–20° | Stick electrode tilt after arc ignites |
| 10–15° | TIG torch backward tilt during welding |
| 0–15° push | MIG solid wire gun angle |
| 0–15° drag | Flux-cored gun angle |

### 8.6 Warranty Specificity (Low Risk)

The 90-day warranty period is unusually short for welding equipment. If a user asks "what is the warranty?", a system trained on general knowledge may assume a longer period.

### 8.7 Safety Claims That Sound Absolute but Have Conditions

- "Do not use outdoors" — stated as absolute, but the underlying reason is rain/moisture ingress. This is a retrieval correctness risk if a user asks about "outdoor" use without context.
- "Do not use an extension cord" — users commonly ask for workarounds; the manual has no exception.
- "People with pacemakers should consult their physician(s) before use" — stated as consult, not prohibition. A RAG system must not upgrade this to a prohibition.

---

*Document analysis completed for `owner-manual.pdf`.*
*All content verified against source PDF pages. Dataset: `omnipro220_eval_dataset.json` (100 questions, validated).*