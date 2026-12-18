# Rizum PT-to-PS Bridge — Design Decisions

## Project Goal

Build a bridge between Substance 3D Painter and Photoshop that turns
Painter texture stacks into editable PSDs while preserving as much layer
structure, blend behavior, channel context, UDIM layout, and color fidelity as
the two hosts allow. Returning work between the hosts is explicit: the native
desktop mapper shows both layer trees, the user maps selected layers to target
positions, and nothing changes in either host until the user presses Apply.

Source of truth for design choices agreed in the pre-implementation discussion.
Subject to revision only if `analysis.md` later reveals an API constraint that
makes one of these infeasible — otherwise these are locked.

This document owns user-facing behavior, workflow shape, UI expectations, and
design tradeoffs. Low-level API findings belong in `analysis.md`; implementation
directions and concrete steps belong in `plan.md`.

API-doc status: revised against the local SP Python and legacy SP JS docs
listed in `analysis.md §0`. What remains open is live host validation
(`plan.md`), not missing documentation in the repo.

Local development note: this repository is placed directly in Painter's Python
plugin directory as `rizum-pt-to-ps-bridge`. The root therefore contains
Painter loader shims that delegate to `sp_plugin/rizum_sp_to_ps/`, because the
hyphenated project folder is not a valid Python module name by itself.

Painter startup must stay project-agnostic. The plugin can be enabled when
Painter has no open project, so startup should only create/register UI. Any
texture-set, stack, layer, or export-path query belongs behind a user action or
project-ready check, and the panel should show a no-project state until
`substance_painter.project.is_open()` is true.

The Painter panel must not run periodic timers, inbox watchers, automatic
project scans, or background refresh while the user paints. User host feedback
showed that even lightweight UI polling can correlate with brush-time freezes
or crashes. Button state and project readiness should be checked only when the
user clicks an action.

The Painter dock now exposes three action buttons only: **Export**, **Bridge**,
and **Settings**. The dock title comes from Painter's native dock title bar. A
no-project message such as "Open a Painter project to export." appears only
when no project is open; when a project is ready, the dock avoids extra status
clutter. **Bridge** opens the desktop mapper for the active texture set and the
last connected Photoshop document.

The **Export** action opens a focused export dialog. The scope selector has two
display scopes only: the currently edited texture set/stack, or all stacks.
This selector controls what the dialog shows, not a separate hidden export
mode. The implementation resolves **Current Texture Set** with
`substance_painter.textureset.get_active_stack()` and shows an explicit empty
state when the host cannot report an active stack; it must not silently export
the first available target. Current Texture Set starts with its exportable channels
selected, parent rows show selected/total counts, and the Export action stays
disabled while nothing is selected. The dialog keeps group/channel checkboxes,
explicit **All** and **None** actions,
and footer buttons with large rounded proportions matching Photoshop-style
inner panels. **All** means "click to select all"; **None** means "click to
deselect all". Do not include extra eye/filter icons until those actions have
real behavior.

Export dialog groups should not auto-expand on hover; expansion is an explicit
row/arrow action. Bridge app layer rows are visually quiet by default. Hover
highlights only the row under the pointer, never its parent folders: the
multi-level folder hover was tried and read as noise in real trees. The remove
control appears on hover in neutral colours. A row's second line is reserved
for what the user must know: "Pending" (with any pre-Apply warning such as a
blend mode that becomes Normal or skipped layers), why a row is locked, or what
changes on transfer (clipping masks, dropped styles, colour fill). Masked
layers show a mask badge; Painter layers without a thumbnail show a paint or
fill glyph.
The export dialog uses the same hover hierarchy: hovering a stack shows the
larger stack container, while hovering an individual channel also shows that
channel's smaller row container.

The desktop bridge app should not require one large outer card around both
hosts. A transparent shell with two independent host cards is preferred because
the Photoshop source list may be short while the Substance Painter target tree
may be much taller. The insertion target should be a clear horizontal drop line
inside the Painter card. Photoshop and Painter may therefore use different card
heights in the same transfer view: the Photoshop source side can shrink after
layers are moved, while the Painter target side can remain tall enough for a
larger layer tree. Each host card header has two text lines: host name first,
then the active PSD or texture-set/channel context.
Mapped rows use a quiet raised surface. This keeps
the established white/gray accent system while making mapped state visible;
blue is not introduced as a second global accent. A short faint drop hint may
follow the current Target content, but it should not become a boxed empty state.

The settings panel should be quieter than the current draft: use section
separators and compact controls rather than many nested outlined cards. If
padding is set to Infinite, the dilation control should disappear because it is
not applicable. Automatic Photoshop build should remain the default behavior
for Workflow A when the Photoshop path is configured; it does not need a
prominent visible setting in the first mockup.
The first implemented Painter settings dialog stores machine-level settings via
Qt `QSettings`: Photoshop executable path, infinite padding, and an optional
8/16-bit export override. When bit depth is left as **Texture Set**, exports use
the channel's native bit depth from Painter.
**Apply layer masks** (off by default) merges each layer's mask into its pixels
in Photoshop, for Export and for Bridge inserts alike. The user prefers PSDs
without layer masks, but most workflows keep them editable. Photoshop's own
Apply All Masks opens every folder, so it is done while each layer is placed;
folder masks stay, as Photoshop applies none to a folder. Export reads it from
the export list's `settings.apply_layer_masks`, Bridge from the transfer
request's `apply_layer_masks`.
**File format** (PSD by default, or TIFF) names and saves what Export builds.
The user asked for TIFF beside PSD. A TIFF keeps its layers, with ZIP
compression and the IBM (little-endian) byte order Photoshop on Windows
writes; Bridge inserts into a TIFF are saved the same way, since a plain
save could flatten them. The mapper reads a layered TIFF by rebuilding a
big-endian PSD from Photoshop's layer data in tag 37724 (`desktop/src/tiff.ts`);
a TIFF saved without layers reads as a document with no layers.
Painter-wide UI scaling belongs in a separate helper plugin, not the PT Bridge
settings panel. The bridge may coexist with that helper, but should not own
global Painter UI scale experiments.

The desktop mapper bundles MiSans and registers it for its own process, so
its text does not depend on the user's installed fonts: 13px primary and
11px secondary text, both at weight 400 (`desktop/src/theme.ts`). MiSans has
no Hangul, so Korean uses the system's Malgun Gothic.

Painter writes build bundles to the working folder
`<temp>/rizum-pt-bridge/<project>/photoshop_export/`, plus `_last_export.json`
listing the exact requests of that run. Painter's project export path is
resolved through the JS `alg.mapexport.exportPath()` fallback. The PSDs
themselves are saved straight into `<exportPath>` (see section 3). The plugin is an automation bridge, so every
successful export continues straight into Photoshop: Painter writes a JSX
launcher for the export list and starts the configured Photoshop executable
with it. There is no auto-open setting and no manual handoff dialog. An invalid
executable path reports a focused error instead of pretending the build
started.

Painter build requests should include channel semantics in addition to the raw
channel enum: a display label, a role (`color`, `data`, `opacity`, `normal`, or
`user`), format, bit depth, and color/data flag.

The Painter target picker should show user channel labels when Painter exposes
them, while keeping the raw enum channel as the internal export key. Layer PNGs
that export as fully transparent should be pruned from the request, and a
channel with no remaining layer PNGs should not write a build bundle. The
target picker and request generator should first ask Painter's legacy JS
`alg.mapexport.channelIdentifiers(stackPath)` for stack-level used channels so
entire unused channels can be hidden/skipped before per-layer PNG export.
The same resolved identifier should be written into `build_request.json`;
for user channels this may be the Painter label
(`SCol`, `TNrm`, `SDF`) rather than the Python enum name (`User0`, `User1`).
For user-channel exports, Painter may try several known identifier spellings
and keep the first non-transparent result. Python `active_channels` should be
used as a pre-export filter so layers that are not active on the requested
channel do not produce misleading empty PNGs.
The preferred channel identifier source is the same one used by the old plugin:
`alg.mapexport.documentStructure().materials[].stacks[].channels`.
User channel labels should also be used in generated bundle and PSD filenames
so names such as `SCol`, `TNrm`, or `SDF` match the Painter UI.
Because Painter can under-report used channels for Fill layers that reference
external maps, `active_channels` from Python traversal is also treated as a
positive target-discovery signal. JS used-channel data can hide clearly unused
channels, but it should not suppress a channel that a layer explicitly marks
active.
For per-layer user-channel PNG export, the request-level engine identifier is
the primary export string, and documented fallbacks such as `user1`, `user 1`,
and the custom channel label are tried only if the primary string produces an
empty result or fails. This keeps old-plugin-compatible strings first without
making the exporter depend on one user-channel spelling.

The desktop mapper (`desktop/`) is the transfer queue between the hosts. It
shows Photoshop and Painter layer trees side by side and lets the user drag
selected layers onto a target group or insertion position: a framed folder row
means "inside", a thin insertion line means above or below (§6.2). Staged
transfers are selectable, retargetable, and undoable. **Apply** is a labelled
primary button; the pending count is in the status line, because in the label
it made the button's width jump with every drop. The mapper stays open after
Apply: Painter applies the
manifest, runs any Photoshop insert, and returns a fresh snapshot, so both
trees refresh in place and the outcome appears in the status line.

Connecting another Photoshop document keeps the mapper open. Painter shows the
system file dialog and hands the path back; the mapper reads the PSD itself
and the user keeps their Painter target. A reload action re-reads the saved
PSD after Photoshop edits. The mapper never hides background sync behind the
UI.

The Painter dock panel must also keep a module-level strong reference to its
Python panel object. Painter owns the dock widget after `sp.ui.add_dock_widget`,
but the Python object still owns timers, slots, and child-widget references; if
that object is garbage-collected, the dock can remain while its contents or
handlers disappear.

---

## 1. Architecture split

| Side | Language | Framework |
|---|---|---|
| Substance Painter plugin | **Python** (SP Python API) | PySide6 for UI |
| Photoshop automation | **ExtendScript** launched by Painter (`photoshop_*.jsx`) | Photoshop DOM + Action Manager |
| Desktop mapper | **TypeScript** on Bun (`desktop/`) | React 19 + GPUiX |
| Transport | **File-based** PNG + JSON contracts, plus the mapper's stdio link to Painter | — |

**Rule**: Python first on SP side. Fall back to the legacy SP JS API (`alg.*`)
only if a specific capability is genuinely absent from Python. JS fallback will
be invoked via `substance_painter.js.evaluate` (or equivalent) and the list of
such calls kept explicit in `analysis.md §2`.

**No sockets, no daemons, and no background polling in the active Phase 1
workflow.** The user triggers every cross-boundary action.

Painter exports should show an application-modal progress dialog while work is
running. The dialog blocks normal Painter interaction to reduce brush/viewport
operations during export, but keeps a Cancel button. Cancellation is checked
between build requests and between PNG asset writes; an in-flight host export
call may finish before cancellation takes effect.
Export actions should only start when Painter reports the project is in edition
state, not merely open. If the project is still loading or non-editable, the
panel should report that state and wait for a later user retry.

Per-layer and per-mask PNGs, including per-UV-tile payloads, come from
Painter 12.1's native stack-node texture export. It does not mutate the layer
stack, so no visibility isolation or temporary modification is needed.

Project-level bridge choices should be stored in Painter `project.Metadata`
when they belong to the current `.spp`, for example normal-map-format override,
last export preset, and last scoped target. Machine-level choices, such as the
Photoshop executable path, remain global.

`TextureStateEvent.cache_key` is a future integrity signal, not an active sync
requirement. If the bridge later needs to warn that a Painter stack changed
after PSD export, it should store cache keys per stack/channel/tile instead of
inventing a parallel dirty-state mechanism.

Normal-map orientation should be treated as unknown until it can be inferred or
set. Preferred future order: direct host setting if `alg.project.settings`
exposes it, normal-source `SourceBitmap.get_color_space()` inference when
available, then a user choice persisted in `project.Metadata`.

---

## 2. Photoshop automation

No Photoshop plugin is installed. Painter drives every Photoshop step by
starting the configured Photoshop executable with a generated JSX launcher:
building PSDs after export (`photoshop_build.jsx`) and inserting mapped
Painter layers (`photoshop_transfer.jsx`). Connecting a PSD needs no
Photoshop at all (see §6.1). This keeps the plugin zero-install and fully
automatic; a UXP panel was removed because UXP panels cannot receive a reliable
external launch event and duplicated the ExtendScript builder.

Each launched job publishes progress and a result receipt atomically, and
Painter treats the job as started only after the script's first receipt.

The release is the repository folder itself: the root Painter loader shims,
`sp_plugin/`, the vendored `rizum_ui/` and `icons/`, and the built desktop
mapper in `desktop/dist/`.

---

## 3. UDIM handling & file naming

**One PSD per UDIM tile.** Each tile's PSD has an identical layer structure
across tiles. Export progress UI reports per tile.

### 3.1 Filename pattern — follow user's SP export preset

The plugin does **not** invent its own `MatName_Channel.psd` naming scheme.
Instead it reads the export preset stored on the project
(`alg.mapexport.getProjectExportPreset()`, matched against
`sp.export.list_resource_export_presets()`) and reuses the preset map's
`fileName` pattern, replacing only the file extension with `.psd`.

The export dialog has no naming choice of its own: PSD names follow the
preset the user's texture export uses. Tokens resolved: `$project`, `$mesh`,
`$textureSet`, `$sceneMaterial`, `$udim`.

### 3.2 UDIM token insertion

If the selected preset's `fileName` pattern:
- **already contains `$udim`** → use as-is; each tile writes to the tile-
  resolved filename (e.g. `MetalDoor_BaseColor.1001.psd`,
  `MetalDoor_BaseColor.1002.psd`)
- **does not contain `$udim`** and the stack has UV tiles → plugin
  auto-appends `.$udim` immediately before the extension
  (`MetalDoor_BaseColor` → `MetalDoor_BaseColor.$udim`)
- **does not contain `$udim`** and the stack has no UV tiles → use as-is

This matches the convention Mari / Painter users already follow and keeps
generated files predictable for manual inspection and future automation.

Non-UDIM Painter projects still map internally to the default UV tile/UDIM
`1001`, but generated user-facing names should not include `1001` in that case.
The request keeps `udim: 1001` for compatibility and sets
`uv_tile.is_udim: false`; bundle folders, PSD filenames, and panel summaries use
that flag to omit the tile suffix.

### 3.3 Export path — follow SP project default

The plugin uses SP's **project-level** export path, fetched fresh at the
moment of each export via `alg.mapexport.exportPath()` (JS bridge, see
`analysis.md §2`). This path tracks whatever the user has configured in
Painter's Export Textures dialog and updates dynamically if they change it.
PSDs are written straight into `<exportPath>`, beside the textures Painter
exports there: the PSD is the deliverable, and the user asked that an export
leave nothing else behind. The bundles Photoshop builds from go to the working
folder in the system temp folder, not beside the PSDs: an export path in
OneDrive locked freshly written layer PNGs while syncing them and failed the
export. A fully successful build deletes what the export wrote there and then
the folder itself if it is empty. A failed build keeps everything.
There is no setting to keep the layer PNGs: the user dropped it once the PSDs
left the folder.
Because the export path also holds the PSDs the user works in, Painter asks
before a build replaces a PSD of the same name. Bridge sessions and build
receipts live in the system temp folder (`rizum-pt-bridge/<project>/`), not in
the export path.

The Python-side `sp.export.get_default_export_path()` returns the
**application** default, not the project-specific path — not suitable here.

No UI option to override the export path. If the user wants a different
destination they change it in Painter's normal export dialog.

### 3.4 Padding & dilation

UI exposes two knobs (same semantics as v1.1.8 but expanded range):

| Knob | UI | Export setting |
|---|---|---|
| **Padding** | Checkbox "Infinite padding" (default off for PSD layer payloads) | `padding: "Infinite"` when on, `padding: "Transparent"` when off |
| **Dilation** | Slider 0-64 px, enabled only when padding is off | `dilation: <n>` |

Dilation hint in UI, right below the slider: *"Suggested: 2px for 512, 4px for 1K, 8px for 2K, 16px for 4K, 32px for 8K."*

Range rationale: v1.1.8 capped at 10 which is insufficient for 4K+ work.
64 covers 8K comfortably with headroom. Formula that matches the hints:
`suggested_dilation ~= resolution / 256`.

Bit depth stays at whatever the channel format declares
(`Channel.bit_depth()`) unless user explicitly forces 8/16 via a dropdown —
same logic as v1.1.8.

For editable Photoshop build bundles, layer PNG payloads default to transparent
padding and `keepAlpha: true`. Infinite padding remains a useful final texture
export option, but it bakes edge/background pixels into standalone layer PNGs
and is therefore not the default for PSD construction.

---

## 4. Color fidelity strategy

**The PSD is the deliverable.** Painter is where the user previews and paints
in real time; the PSD is what they finish in Photoshop or another 2D painting
app (CSP, etc.) and what the final textures are flattened from. Two user
decisions follow:

- The PSD stays an ordinary sRGB document at the channel's export bit depth,
  so it opens in CSP (which reads PSDs only up to 8-bit), the color picker
  shows normal values, and Save As TGA/PNG gives the right texture.
- What must match Painter is the **look at hand-off**. Later edits follow the
  2D app's own blending rules, which is what the artist sees there.

Painter blends in linear space; Photoshop and CSP blend in sRGB space
(`analysis.md §6.2`). The bridge therefore rewrites pixels, not documents:
every layer's backdrop is known when it is written, so each layer can be given
the color and coverage that reproduce its Painter look under sRGB blending.

Data channels (Roughness, Metallic, Height, ...) blend raw values in both
apps, so they need no color rewrite; only modes whose formula Photoshop lacks
are converted there.

### 4.1 Blend mode setting

One export setting, **Blend modes**, next to the other PSD format settings.
It replaces the unused `preserve_all_layers` switch.

| Option | Behavior |
|---|---|
| **Match Painter look** (default) | The PSD looks like Painter at hand-off. Layers whose look their own mode cannot reproduce become Normal layers. |
| **Keep blend modes** | Every layer keeps a Photoshop blend mode so it can still be tuned; colors shift where sRGB blending differs. |

Per class of Painter mode, for color-managed channels:

| Painter mode | Match Painter look | Keep blend modes |
|---|---|---|
| Normal, Darken, Lighten | Mode kept. Opaque pixels already match; partially covered pixels get the color and coverage that reproduce Painter (§4.2). | Mode kept; color-only correction of partially covered pixels, coverage untouched. |
| Multiply, Divide | Mode kept. Color rewritten per pixel from its coverage; this holds for any backdrop, so later edits below stay correct. | Same. |
| Screen, Overlay, HardLight, LinearDodge, LinearBurn, ColorBurn, ColorDodge, VividLight, LinearLight, PinLight, Difference, Exclusion, Subtract, SignedAddition | Converted to a Normal layer carrying the layer's Painter result over its backdrop. | Mode kept (SignedAddition maps exactly to LinearLight); colors drift. |
| SoftLight, Tint, Saturation, Color, Value, InverseDivide, InverseSubtract, normal-map modes, Replace | Converted to Normal as above. | Also converted: Photoshop has no mode with the same formula. |

A converted layer freezes its backdrop into its pixels: editing layers below
it later does not update the area it covers. That is the price of an exact
hand-off, and the reason Keep blend modes exists.

### 4.2 Coverage and masks

Reproducing a partially covered pixel under sRGB blending often needs more
coverage than Painter used (up to about 3.5x at very soft edges). When Match
Painter look raises coverage it keeps the layer's structure where it can:

- Layer opacity below 100% is folded into the layer's pixel alpha and the
  Photoshop opacity becomes 100%, because one opacity value cannot carry a
  per-pixel correction. The user chose pixel alpha over the mask so the mask
  keeps meaning only what Painter's mask meant.
- Extra coverage goes into pixel alpha first. The mask stays a mask; its
  values change only on soft mask edges where pixel alpha is already full.

Keep blend modes never changes coverage, masks, or opacity.

### 4.3 Backdrop source

- **Export** builds a new PSD from the Painter stack, so each layer's backdrop
  is the Painter composite below it, computed by the bridge from the exported
  layer, mask, and opacity data. The bridge checks its composite against
  Painter's own channel render and names the layers it could not reproduce.
- **Bridge** inserts into a PSD that may have drifted from Painter: layers
  that needed no edits are often never sent back, and the layer order may
  differ. So the backdrop is the PSD's own composite below the insertion
  point, which Photoshop renders in a read-only pass before anything is
  written. Inside an isolated (non Pass Through) Photoshop group the backdrop
  is the group's content below the insertion point.
  - The read is its own Apply step, "Baking color correction", after the
    render; it changes no document, so Cancel still works there.
  - Inserts dropped at one place are rewritten together, each over the ones
    that end up below it. Places are all read from the PSD as it was before
    the Apply, so where inserts at two different places overlap, the upper
    one does not account for the lower one.
  - The normal channel skips the step, as Export does.

No hidden Painter reference layer is added to the PSD.

### 4.4 Rejected approaches

- **Linear (gamma 1.0) PSD.** At 16-bit it matches Painter for every mode but
  SoftLight, yet it only works in Photoshop: CSP cannot open 16-bit PSDs and
  other apps ignore the embedded profile; the color picker and hex values are
  linear; Save As TGA/PNG writes linear values that look dark in engines; and
  8-bit linear documents band in the shadows.
- **Photoshop's "Blend RGB Colors Using Gamma 1.0".** It only moves the
  coverage mix to linear space; blend-mode formulas still run in sRGB, so
  Multiply, Screen, Overlay and the rest are unchanged at 100% and some get
  worse when partially covered. It is also an application-wide setting.
- **Rewriting Painter's viewport shader.** Painter's layer blending happens in
  the Substance Engine, not in a user-controllable shader.

---

## 5. Layer structure mapping

### 5.1 Top-level layers

| SP | PS |
|---|---|
| Paint layer | Raster layer, blend mode mapped, opacity mapped |
| Fill layer | Raster layer (fill baked to PNG), blend mode mapped |
| Group/folder | PS layer group, blend mode mapped; PassThrough folder → PASS THROUGH |
| Layer mask (SP) | PS layer mask on the generated PS layer/group |

Painter layer opacity is stored in the request as the normalized host value
(`1.0` is fully opaque, `0.55` is 55%). Photoshop layer opacity is a
percentage, so the Photoshop builder normalizes `0..1` values to `0..100`
right before assigning layer opacity. Values greater than `1` are preserved as
already-percent values for compatibility. This holds for build requests only:
Painter's snapshot for the mapper and Bridge transfers carry percentages
throughout and are never rescaled (`analysis.md §10.1`).

Blend mode mapping must stay per-channel. A Painter layer can have different
blend settings for BaseColor, Normal, Roughness, and other channels, so a
BaseColor PSD must use that node's BaseColor blend value rather than a generic
layer-level fallback. Group/folder blend modes must also be preserved because a
non-PassThrough group composites its children first and then blends that result
with the stack below.

The current top-level raster placement slice applies per-channel blend mode to
duplicated PNG layers only. `PASSTHROUGH` remains reserved for future group
construction and is not assigned to raster layers.

The current group slice creates Photoshop groups recursively for any group that
contains placeable raster descendants. Group `visible`, `opacity`, masks, and
per-channel blend mode are applied after child placement. This keeps nested
Painter folder hierarchy visible in Photoshop when descendants have exported
PNG payloads.

The Photoshop build places each PNG with Place Embedded and moves the placed
layer directly into its parent group, which avoids temporary anchor layers whose
stale DOM handles trigger unavailable Select commands. Placed PNGs stay smart
objects during assembly and are rasterized in one pass at the end. The new
document's initial layer is renamed to a unique placeholder and removed once
real content exists, so a Painter layer named `Layer 1` is never deleted.

Layer and folder masks are exported as their own PNGs (§5.3) and attached
in Photoshop as layer masks through the Action Manager steps in
`photoshop_masks.jsx`, which the PSD build and Bridge inserts share.

### 5.2 Sub-effects inside a layer's channel

For non-group raster nodes with direct `content_effects`, the desired PSD shape
is still one clipped Photoshop layer per editable SP fill/paint effect above a
base silhouette layer. Host validation showed that effect UIDs cannot be
exported on their own, so this shape requires a future export strategy.

```
PS group "<sp_layer_name>"     (group mask = SP layer's combined mask)
  ├─ effect_n  (clipped to base, blend mode = sub-effect's blend mode)
  ├─ …
  ├─ effect_1  (clipped to base)
  └─ base      (SP layer's underlying content, silhouette source for clipping)
```

Filter/generator/level sub-effects (non-fill/paint) → baked into a static
raster sibling.

Implementation scope for Phase 1: do not export effect UIDs as standalone PNG
assets. Keep effect records in `build_request.json`
as provenance/unplaced nodes, while parent layer pixels and masks continue to
use layer UID exports. Editable clipping reconstruction for Painter content
effects is intentionally abandoned for Phase 1; dedicated wrapper groups,
nested content-effect chains, and any future supported per-effect export remain
later fidelity work.

### 5.3 Sub-effects inside a mask

Baked through the native stack-node mask export: Photoshop receives the
lossless rendered mask pixels, but not the editable mask-effect stack, which PS
has no concept of.

### 5.4 Anchor point references

Each anchor reference is **baked in place** as a regular Normal-mode raster
layer. No special locking and no hidden metadata. For return transfers it is
simply another Photoshop layer.

---

## 6. Photoshop selected-layer export (PS to Painter)

**User-initiated.** No live sync and no background Painter mutation. Painter
changes only when the user presses Apply in the desktop mapper.

An earlier automatic inbox design imported 4K PNGs as Painter resources in the
background; host testing showed thumbnail stalls, unusable viewport slowdown,
and crashes, so return transfers must stay explicit (see
`docs/archive/deprecated-sync-inbox-design.md`).

Each Apply owns a fresh `apply-<id>/` under the session folder for its manifest
and Photoshop source PNGs. Painter puts both JSX passes, their receipts and
rendered assets in a private `photoshop-<id>/` there. Removing the backdrop
request ends a cancelled script's wait. The JSX files expire with the Apply.
Painter reads imported PNGs lazily, so the mapper keeps the Apply folder until
the next Apply or mapper startup.

### 6.1 Connecting a Photoshop document

**Connect Photoshop** asks Painter to pick a PSD/PSB, and the mapper reads the
saved file itself, so connecting never opens Photoshop. Because nothing comes
from Photoshop's own renderer, the mapper treats layers this way:

- Raster, text, and smart-object layers transfer as Painter fill layers; their
  user masks transfer as real Painter masks.
- Clipped rows stay locked and travel with their base as separate editable
  layers. The base keeps its pixel alpha and exposes it through a `Clipping Mask`
  content anchor. A base with a Photoshop mask also gets a `Clipping Mask (mask)`
  anchor in its mask stack. Each clipped layer's mask gets same-named fills in
  that order. The content fill extracts alpha and multiplies when the clipped
  layer already has a mask. The optional mask fill always multiplies.
  Both references use clamped levels with `input_max=0.2`, matching the edge
  in `rizum-pt-clipping-mask`. Its Release command recognises these fills.
  Clipped layers inherit the base's opacity at transfer and blend independently.
  Clipping to a folder is unsupported.
- Layer styles are not transferred; the row says so.
- Solid colour fill layers become Painter fill layers with that colour (plus
  their mask), so the colour stays editable. Colour channels receive the sRGB
  value; data channels receive the raw value.
- A raster layer filling the whole canvas with one opaque colour goes over the
  same way. CSP saves such a fill as pixels, and the user wanted its colour
  editable; a flat shape of one colour stays pixels, as the user asked.
- Adjustment layers and gradient or pattern fills are locked, because Painter
  has no equivalent.
- A Photoshop folder arrives in Painter as a folder of its layers. The mapper
  shows no group composite previews.
- A Painter folder arrives in Photoshop as a folder of its layers too, built
  like the regular PSD export: each layer keeps its blend mode, opacity,
  visibility and mask, and a subfolder is flattened only where its channel
  blend decision bakes it. (It used to cross as one flattened bitmap; users
  map folders to keep working on their layers.)

Only mapped layers are rendered to PNG, at Apply. The mapper reads the saved
file, so unsaved Photoshop edits are not seen until the PSD is saved.

### 6.2 Where a drop lands, and replacing a layer

The mapping preview, Painter, and Photoshop must agree on where a mapped row
goes, in both directions. The rules follow what the hosts' own drops do,
because drops that landed elsewhere read as bugs:

- On a layer: above it from the row's upper part, below it from the rest.
- On a folder: above it from the upper edge, otherwise inside, at the folder's
  **top**. A folded folder's lower edge drops below it; an open folder keeps
  its lower part for "inside", since a line there would sit above its children.
- Several rows on one anchor are inserted in mapping order. "Before" stacks in
  that order; "after" and "inside" each land right at the anchor, so they
  stack in reverse, and the mapper orders mappings so the result matches the
  preview.
- A Photoshop clipping stack (a base and the layers clipped to it) is one
  unit: a drop above any part of it lands above its top layer, a drop below
  lands below its base. Inserted between them, the new layer would take over
  the clipped layers.
- A Painter texture set with no layers has no row to drop beside, so its
  panel takes Photoshop layers at the **top of its stack**. The manifest
  target is `{"kind": "stack", "id": ""}` with insertion "inside", and Painter
  inserts with `InsertPosition.from_textureset_stack`. Rows dropped beside the
  first one share that anchor. An empty texture set used to stop the whole
  window from opening; the user asked to drop into one directly.

**Replace.** A layer repainted in the other app otherwise leaves its old
version behind to delete by hand. A staged row dropped beside a layer or
folder carries a Replace switch; switched on, Apply deletes that target once
the row is in place. The user's decisions:

- The old layer is deleted, not hidden. Painter's delete shares the Apply's
  one history entry. In Photoshop the whole Apply is one History step
  ("PT Bridge"), since Apply saves and a wrong target had to be undone
  through dozens of steps. Before that save, an Apply that replaces copies
  the file it saves over to `photoshop_backup/` in the Bridge session folder
  (last one per file name) and names it in the result, for a mistake seen
  after the document was closed.
- It is a switch on the staged row, never a drop zone, so a slipped drag
  cannot delete anything. The target row is marked, and an Apply that deletes
  anything first asks, naming every layer.
- Nothing is deleted unless every insert succeeded.
- It is not offered for a drop into a folder, for locked rows, or on a
  clipping stack.

### 6.3 Non-goals for return data

The return path deliberately does not:

- watch folders or apply transfers without an explicit Apply;
- depend on `[rz:<uid>]` suffixes, sidecar matching, hash diffing, or layer
  rename rules;
- attempt conflict detection between Photoshop edits and later Painter edits.

---

## 7. Metadata schema

### 7.1 Photoshop layer names

Plugin-created Photoshop layers and groups use clean user-facing names, without
visible ` [rz:<uid>]` suffixes. Provenance lives in the build request instead.

### 7.2 No sidecar file

The build used to write `<psdname>.rizum.json` next to each PSD so the mapper
could open a connected PSD on the channel it was exported from. It no longer
does: PSDs now sit in the user's export path, where a companion file per PSD
is clutter, and the user's own workflow already moved PSDs without them. A
connected PSD belongs to the Painter target shown when it is connected, which
Painter remembers per project (`photoshop_documents.py`). A PSD that Export
builds is remembered the same way for the texture set and channel it was
exported from, once Photoshop reports it saved, so Bridge opens it there
without a manual connect. A texture set's PSDs are remembered under the mesh's
material name (`TextureSet.original_name`), not its current name, so renaming
a texture set in Painter keeps them.

For a texture set with multiple tiles, each stack/channel has one snapshot
context per tile. `uv_tile: {u, v, udim}` travels unchanged through the document
map, Connect and `painter.context` on Apply. The tile is part of the context ID
and has its own default PSD and channel overrides. Single-tile contexts omit
`uv_tile` and keep their IDs and links. Build requests carry `uv_tile_count`
so an empty tile skipped by Export cannot change how a PSD is linked.

### 7.3 Build request

Painter traverses a stack into a `request_type: "preview"` record, which
names no PNG files, and promotes it to `request_type: "build"` when it writes
the bundle: `build_request.json` beside a `png/` payload directory, with an
`asset` or `mask_asset` record on each node Photoshop consumes
(`analysis.md §9`). Node records include `bake_policy`, `sync_direction`,
`ps_blend_mode`, and `warnings`.

The build request carries both `channel` (Python enum-style display name) and
`channel_identifier` (legacy JS mapexport identifier such as `basecolor`) so
Painter traversal and PNG export do not silently depend on the same spelling.

---

## 8. Remaining validation questions

These are no longer blocked on missing local API docs. They require live host
validation during implementation:

- Decide how the exporter records `normal_map_format`: no direct getter for
  an already-open Painter project's normal orientation was found in the local
  API docs. Prefer storing it when known or asking once in the export UI.
- Warn and defer full fidelity support for OCIO/ACE Painter projects. Phase 1
  assumes legacy color management with a linear sRGB working space.
