# Image Extraction Refactor — Multi-Image Strategy

## Problem

### What the old code did

```
Per page:
  get_images() returns 1+ embedded images?
    → Extract each individually as page_NNN_img_MMM.png
    → screenshot_path = null              ← never taken
    → page_structurer gets image_paths[0] only

  get_images() returns 0 images?
    → Take full-page screenshot            ← only fallback
    → image_paths = []
```

This caused three bugs:

1. **Claude only saw one extracted image, never the full page.**
   When a page had 3 embedded images, the structurer fell back to
   `image_paths[0]` — images 2 and 3 were saved to disk but never
   sent to Claude.

2. **Embedded images lose all spatial context.**
   `doc.extract_image(xref)` pulls raw bytes out of the PDF's object
   stream. The image arrives in isolation — no surrounding text, no
   layout, no indication of where on the page it sits. Claude cannot
   relate a diagram to the steps beside it.

3. **Junk images blocked the screenshot.**
   PDFs embed bullets, border rules, and logos as image objects.
   Even one 8×8 px icon made `image_paths` non-empty, preventing
   the screenshot from being taken. Claude received a bullet point
   instead of the actual page.

---

## The New Rule

```
For every page:

  ALWAYS → take a full-page screenshot
              Purpose: spatial context, text layout, image positioning

  IF page has large embedded image(s):
    ALSO → keep each large crop
              Purpose: high-res detail, readable labels, fine specifications

  Discard → small/junk images (bullets, borders, logos, icons)
              Threshold: width < 100px OR height < 100px

Claude message order:
  [1] Screenshot      ← "use this for context"
  [2] Crop 1          ← "use this for detail"  (if any large crops)
  [3] Crop 2          ← "use this for detail"  (if any large crops)
  [N] Raw text block  ← always last
```

---

## Files Changed

### 1. `app/services/ingestion/image_extractor.py`

**Change 1 — Add `_is_large_image(w, h)` helper**

Returns `True` when `width >= 100 AND height >= 100`.
`doc.extract_image(xref)` already returns `"width"` and `"height"`
in the dict — no extra Pixmap needed.

| Image | W | H | Decision |
|---|---|---|---|
| Wiring diagram | 800 | 600 | ✅ Keep |
| Parts schematic | 500 | 400 | ✅ Keep |
| Bullet icon | 8 | 8 | ❌ Discard |
| Horizontal rule | 600 | 3 | ❌ Discard |
| Header logo | 120 | 40 | ❌ Discard |

**Change 2 — Junk filter in embedded image loop**

After `doc.extract_image(xref)`, read `base_image["width"]` and
`base_image["height"]`. Skip (continue) if `_is_large_image()` is
False. Only large images are saved and added to `image_paths`.

**Change 3 — Screenshot always runs**

Remove the `if not image_paths:` guard. Screenshot is taken
unconditionally for every page regardless of whether large crops
were found.

**Change 4 — `PageImages.screenshot_path` type**

`Path | None` → `Path`. It is always populated after a successful
extraction. Only `extraction_failed=True` pages can have it absent.

---

### 2. `app/services/ingestion/orchestrator.py`

**Change 1 — Remove null guard around `screenshot_url`**

```python
# Before:
if img_info.screenshot_path:
    screenshot_url = asset_url_path(img_info.screenshot_path)
    total_screenshots += 1

# After:
screenshot_url = asset_url_path(img_info.screenshot_path)
total_screenshots += 1
```

**Change 2 — Update docstring**

`screenshot_path` in the page JSON changes from `null` when images
exist to always a string. Update the header docstring example.

**Change 3 — `total_screenshots` meaning**

Will now equal `total_pages` (minus extraction failures). This is a
useful health check — if `total_screenshots < total_pages` something
failed silently.

---

### 3. `app/services/ingestion/page_structurer.py`

**Change 1 — Replace `_pick_image_path` with `_gather_images`**

Old function returns `Path | None` (single image).
New function returns `list[Path]`:
- Index 0: screenshot (always, if available)
- Index 1+: large crop paths from `image_paths`

**Change 2 — `_build_user_message` loops over image list**

Each path becomes its own `{"type": "image", ...}` content block.
Screenshot block always first. Claude receives all images in one
message, attending to them before the text block.

**Change 3 — Add `## Image inputs` to `SYSTEM_PROMPT`**

```
## Image inputs

You may receive one or more images per page:

- The FIRST image is always a full-page screenshot at 96 DPI.
  Use it to understand the complete layout: heading positions,
  text flow, where diagrams sit relative to steps and captions.

- Any SUBSEQUENT images are high-resolution crops extracted
  directly from the PDF's embedded image objects.
  Use them to read fine detail: pin labels, wire gauges, part
  numbers, dimension tolerances, and small text inside diagrams.

When completing the "figures" array, combine both sources:
- Use the screenshot to determine figure placement and context.
- Use the crops to capture exact labels too small in the screenshot.
```

**Change 4 — Update `figures` decision rule in `SYSTEM_PROMPT`**

Remove "If the page image is a full-page screenshot…" line (now
always true) and replace with the combined-source instruction.

---

## What Does NOT Change

| Component | Reason |
|---|---|
| `text_extractor.py` | No image handling |
| `chunker.py` | Reads `image_paths` from Claude's structured output, not raw extraction |
| `section_reconstructor.py` | Text only |
| `embedding_orchestrator.py` | Vectors only |
| Page JSON field names | Same fields — `image_paths` and `screenshot_path` |
| Frontend / API asset routes | Serve files from disk by URL path |

---

## Execution Order

```
Step 1  image_extractor.py
  ├─ Add _is_large_image(w, h) → bool
  ├─ Apply junk filter in embedded image loop (check before save)
  ├─ Move screenshot block: always execute, remove if-guard
  └─ Update PageImages.screenshot_path annotation: Path | None → Path

Step 2  orchestrator.py
  ├─ Remove null guard around screenshot_url assignment
  └─ Update header docstring (screenshot_path always present)

Step 3  page_structurer.py
  ├─ Replace _pick_image_path → _gather_images (returns list[Path])
  ├─ Update _build_user_message to loop over image list
  ├─ Add ## Image inputs section to SYSTEM_PROMPT
  └─ Update figures section of SYSTEM_PROMPT

Step 4  verify
  ├─ Re-process a document that has diagram pages
  ├─ Check page JSON: screenshot_path always non-null
  ├─ Check page JSON: image_paths contains only real diagrams
  ├─ Check Claude input: 2+ image blocks on diagram pages
  └─ Check structured output: figures array captures detail from crops
```

---

## Risk Assessment

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| More images per page → more tokens → slightly higher cost | Medium | Low (~$0.002/extra crop) | Only large crops sent; most pages have 0–1 real diagrams |
| Threshold 100px too low — small logos still sneak in | Medium | Low | Raise to 150px if needed |
| Threshold 100px too high — small real diagrams filtered | Low | Medium | Lower to 80px if needed |
| Existing docs processed under old strategy | High (all existing) | Low — old behaviour preserved | Re-process via reset button |
| Claude confused by many images with no labels | Low | Medium | Explicit `## Image inputs` prompt section prevents this |
