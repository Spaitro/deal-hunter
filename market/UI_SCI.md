---
name: cinematic-fui-builder
description: Builds high-fidelity cinematic fictional interfaces from visual references such as UISpace/SCENESCAPES. Use for immersive sci-fi dashboards, terminals, HUDs, control rooms, ambient web experiences, or reference-driven UI where composition, typography, motion, atmosphere, and interaction need to feel authored rather than generic.
---

# Cinematic FUI Builder

**Goal:** turn a visual reference into a working, original interface that matches its *design grammar* at high fidelity—not a generic approximation.

## Non-negotiables
- Inspect the reference first. Never code from the URL/title alone.
- Recreate the **visual system + interaction model**, not the source's exact copy, artwork, or proprietary assets.
- Treat the page as a **scene**: composition, atmosphere, UI chrome, information layers, motion, and sound/feedback are one system.
- Prefer the project's existing stack; add libraries only when they materially improve fidelity.
- Make real interactions work. Do not ship decorative buttons pretending to be functional.
- Do not introduce generic SaaS patterns, excessive rounded cards, default gradients, “AI purple,” or icon soup unless the reference actually uses them.
- Keep motion intentional, sparse, loop-safe, performant, and disabled/reduced under `prefers-reduced-motion`.

## Workflow

### 1) Recon the reference
When a URL, screenshot, or existing product is provided, inspect it before implementation. Sample multiple representative states/screens. Extract:
`scene purpose · page silhouette · focal point · grid · spacing · typography · palette · borders · depth · texture/noise · data density · component grammar · motion · transitions · interaction states · responsive behavior`.

Write a compact **design fingerprint** before coding: 5–12 layout rules, 5–12 visual tokens, and 5–10 motion/interaction rules.

### 2) Build the scene architecture
Use layered composition, usually:
1. **World** — background, environment, image/video/canvas, vignette.
2. **Atmosphere** — glow, grain, scanlines, bloom, particles, subtle distortion.
3. **Frame** — navigation, title/ID, status, controls, edge chrome.
4. **Information field** — panels, readouts, charts, maps, tables, telemetry, labels.
5. **Transient layer** — drawers, modals, alerts, tooltips, boot states.

Keep the DOM/layout semantic even when the visual surface is experimental.

### 3) Establish design tokens before polishing
Create CSS variables/tokens for:
`backgrounds · surfaces · text levels · accent(s) · danger/success/warning · border opacity · glow strength · spacing scale · type scale · mono/display fonts · radius · shadow/bloom · z-index layers`.

Derive components from those tokens. Do not hand-tune every panel independently.

### 4) Implement the signature composition
Match, in order:
**overall silhouette → focal hierarchy → major geometry → spacing rhythm → typography → color/depth → micro-details**.

For dense interfaces, vary information weight deliberately: primary values are crisp/prominent; labels, IDs, timestamps, and secondary telemetry are quieter. Use empty space as part of the composition.

### 5) Add authored motion
Use a small motion vocabulary:
- boot/initialization sequence;
- slow ambient drift or telemetry refresh;
- hover/focus/selection feedback;
- panel reveal/expand;
- scene-to-scene transition.

Motion should explain state or create atmosphere. Avoid continuous movement on every element.

### 6) Make it feel physical
Use restrained depth cues: hairlines, translucent layers, controlled bloom, perspective, occlusion, textured surfaces, signal flicker, and subtle parallax. Prefer 1–2 strong material cues over many competing effects.

### 7) Make every interaction credible
Provide visible states for `idle · hover · focus · active · disabled · loading · error · selected`. Support keyboard navigation and sensible touch targets. Keep audio off by default.

### 8) Validate like a designer
Render at minimum:
- **desktop:** 1440×900
- **mobile:** 390×844

Compare against the reference and fix in this order: **composition, scale, spacing, type, contrast, effects, microcopy**. Check overflow, contrast, focus, reduced motion, and animation performance.

## Quality bar
The result should look like a **specific authored world** with a consistent visual language. It should not look like a dashboard assembled from a component library.

Before finishing, ask internally: **“Could this screenshot be mistaken for a thoughtful sibling of the reference, or does it look like a template?”** If template-like, remove generic patterns and strengthen the reference's unusual geometry, type, data density, atmosphere, and stateful details.

## Reference notes
For the UISpace/SCENESCAPES visual grammar and concrete examples, read [references/uispace.md](references/uispace.md).
For regression prompts and acceptance criteria, read [references/evals.md](references/evals.md).
