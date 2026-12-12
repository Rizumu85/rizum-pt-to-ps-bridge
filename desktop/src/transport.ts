import { t } from "./i18n"
import { existsSync } from "node:fs"
import { mkdir, mkdtemp, readFile, readdir, rename, rm, stat, writeFile } from "node:fs/promises"
import path from "node:path"
import type { Readable } from "node:stream"

import {
  emptyBridgeState,
  findNode,
  type BridgeState,
  type HostLayerRef,
  type LayerNode,
} from "./model"
import {
  readPhotoshopDocument,
  renderPhotoshopTransfer,
  type PhotoshopDocument,
} from "./psd"

type JsonObject = Record<string, unknown>

export type SessionOptions = {
  /** A document to open; null opens none; left out, the Painter target's own PSD. */
  photoshopDocument?: string | null
  painterSnapshot?: string
  /** Painter's map of which PSD each texture set or channel uses. */
  documents?: string
  output?: string
  /** The Bridge window's starting render scale, from Painter's Settings. */
  renderScale?: RenderScale
}

type UvTile = { u: number; v: number; udim: number }

export type PainterContext = {
  id: string
  textureSet: string
  stack: string
  channel: string
  channelLabel: string
  uvTile?: UvTile
  subtitle: string
  nodes: LayerNode[]
  /** The PSD Painter remembers for this target, if any. */
  photoshopDocument: string | null
}

export type BridgeSession = {
  state: BridgeState
  photoshop: PhotoshopDocument | null
  /** Normalized Photoshop blend modes Painter imports as-is; null for older snapshots. */
  importBlendModes: Set<string> | null
  targetSnapshotPath: string
  documentsPath?: string
  outputPath: string
  photoshopSubtitle: string
  painterContexts: PainterContext[]
  initialPainterContextId: string
  status: string
  failed?: boolean
  sourceDocument: JsonObject
  targetDocument: JsonObject
}

export function parseSessionOptions(
  argv: string[],
  env: Record<string, string | undefined> = process.env,
): SessionOptions {
  const values: Partial<SessionOptions> = {
    photoshopDocument: env.PT_BRIDGE_PHOTOSHOP_DOCUMENT,
    painterSnapshot: env.PT_BRIDGE_PAINTER_SNAPSHOT,
    output: env.PT_BRIDGE_TRANSFER_OUTPUT,
  }

  for (let index = 0; index < argv.length; index += 1) {
    const flag = argv[index]
    const value = argv[index + 1]
    // --language is read by i18n.ts as it loads; it is only accepted here.
    if (!["--psd", "--painter", "--documents", "--output", "--render-scale", "--language"].includes(flag)) {
      throw new Error(`Unknown desktop argument: ${flag}`)
    }
    if (!value || value.startsWith("--")) {
      throw new Error(`Desktop argument ${flag} requires a path`)
    }

    if (flag === "--psd") values.photoshopDocument = value
    if (flag === "--painter") values.painterSnapshot = value
    if (flag === "--documents") values.documents = value
    if (flag === "--output") values.output = value
    if (flag === "--render-scale") values.renderScale = renderScales.find(scale => String(scale) === value) ?? 1
    index += 1
  }

  if (!values.painterSnapshot) {
    throw new Error("Pass --painter <painter_snapshot.json> to open PT Bridge")
  }
  return values
}

/** Painter renders a transfer at this many times the PSD's size, then scales it down. */
export const renderScales = [1, 2, 4] as const
export type RenderScale = typeof renderScales[number]
/** Painter's largest render; a PSD this size or bigger cannot supersample. */
export const renderLimit = 8192

export function renderScalesFor(photoshop: { width: number; height: number } | null): RenderScale[] {
  if (!photoshop) return [1]
  return renderScales.filter(scale => Math.max(photoshop.width, photoshop.height) * scale <= renderLimit)
}

export async function loadBridgeSession(options: SessionOptions): Promise<BridgeSession> {
  if (!options.painterSnapshot) throw new Error("Pass --painter <painter_snapshot.json> to open PT Bridge")
  const targetSnapshotPath = path.resolve(options.painterSnapshot)
  const target = await readJsonObject(targetSnapshotPath)
  const contexts = painterContexts(target, options.documents ? await readDocumentMap(options.documents) : new Map())
  const active = objectValue(target.active_context)
  const activeContexts = contexts.filter(context =>
    context.textureSet === textValue(active.texture_set) && context.stack === textValue(active.stack))
  const working = activeContexts.length ? activeContexts : contexts
  // Painter's current working stack comes first. Opening without a named
  // document takes that target's remembered PSD.
  const documentPath = options.photoshopDocument === undefined
    ? working[0]?.photoshopDocument ?? null
    : options.photoshopDocument
  let photoshop: PhotoshopDocument | null = null
  let documentError: string | undefined
  if (documentPath) {
    try {
      photoshop = await readPhotoshopDocument(documentPath)
    } catch (error) {
      // Painter remembers the choice before we can decode it. Keep the snapshot
      // available for Connect if that choice prevents the next startup.
      if (options.photoshopDocument !== undefined) throw error
      documentError = error instanceof Error ? error.message : String(error)
    }
  }
  const initialContext = working[0]
  if (!initialContext) throw new Error("Painter snapshot has no addressable contexts")

  const outputPath = path.resolve(
    options.output ?? path.join(path.dirname(targetSnapshotPath), "desktop_transfer.json"),
  )

  return {
    state: { photoshop: photoshop?.nodes ?? [], painter: initialContext.nodes, mappings: [] },
    photoshop,
    importBlendModes: Array.isArray(target.photoshop_blend_modes)
      ? new Set(target.photoshop_blend_modes.map((mode) => normalizedBlendMode(String(mode))))
      : null,
    targetSnapshotPath,
    documentsPath: options.documents ? path.resolve(options.documents) : undefined,
    outputPath,
    photoshopSubtitle: photoshop ? photoshop.name : t("No document connected"),
    painterContexts: contexts,
    initialPainterContextId: initialContext.id,
    ...(documentError !== undefined ? { failed: true } : {}),
    status: documentError ?? (photoshop
      ? t("Drag layers between Photoshop and Painter to map a transfer")
      : t("Connect Photoshop to start mapping layers")),
    // Painter renders transfers for this size instead of its own.
    sourceDocument: photoshop ? { name: photoshop.name, path: photoshop.path, width: photoshop.width, height: photoshop.height } : {},
    targetDocument: objectValue(target.project),
  }
}

export function failedBridgeSession(error: unknown): BridgeSession {
  const message = error instanceof Error ? error.message : String(error)
  return {
    state: structuredClone(emptyBridgeState),
    photoshop: null,
    importBlendModes: null,
    targetSnapshotPath: "",
    outputPath: "",
    photoshopSubtitle: t("No document connected"),
    painterContexts: [],
    initialPainterContextId: "",
    status: message,
    failed: true,
    sourceDocument: {},
    targetDocument: {},
  }
}

// Painter owns the file picker and Photoshop automation, but the mapper stays
// open while Painter works so a connection never costs the user their window.
// The link shares stdio with GPUiX: GPUiX serves SSE automation whenever stdin
// is a pipe. Painter replies are single-line JSON, which the SSE parser ignores
// (they never start with "data:"), and the link listens on the same
// process.stdin stream because a second reader on fd 0 would split its bytes.
// Requests share stdout with SSE replies and console output, hence the marker.
export const PAINTER_REQUEST_MARKER = "@ptbridge "

export type PainterReply =
  | ({ type: "apply_progress" } & ApplyProgress)
  | { type: "photoshop_connected"; psd: string }
  | { type: "photoshop_connect_cancelled" }
  | { type: "photoshop_connect_failed"; message: string }
  | { type: "applied" | "apply_failed" | "apply_cancelled"; message: string; snapshot: string | null }
  /** Sent unasked when Painter's Bridge button is pressed with this window open. */
  | { type: "refresh" }

export type PainterLink = {
  request: (type: "connect_photoshop" | "apply", fields?: Record<string, string | UvTile>, onProgress?: (progress: ApplyProgress) => void) => Promise<PainterReply>
  /** Asks Painter to stop the pending Apply; it answers that Apply, not this. */
  cancelApply: () => void
}

/**
 * One Apply runs these steps in this order, each only when a mapping needs it.
 * Each step counts its own work once from zero, so the dialog numbers the
 * steps instead of letting one bar restart under an unchanged title.
 */
// "match" reads what the PSD shows below each insert and rewrites the
// rendered layers to look there as they do in Painter; it writes nothing.
export const applyStages = ["read", "render", "match", "import", "photoshop"] as const
export type ApplyStage = typeof applyStages[number]
/** A step's own work; a progress without a stage continues the current step. */
export type ApplyProgress = { stage?: ApplyStage; message: string; completed?: number; total?: number }

export function stagesFor(mappings: readonly { direction: string }[]): ApplyStage[] {
  const imports = mappings.some(mapping => mapping.direction === "photoshop_to_painter")
  const exports = mappings.some(mapping => mapping.direction === "painter_to_photoshop")
  return applyStages.filter(stage => stage === "read" || stage === "import" ? imports : exports)
}

export type ApplyOutcome = {
  /** The refreshed session, or null when Painter could not report its layers. */
  session: BridgeSession | null
  message: string
  failed: boolean
  /** Stopped before either document changed; the mappings are still pending. */
  cancelled?: boolean
}

const cancelledOutcome = (message = t("Apply cancelled. Nothing was changed in Painter or Photoshop.")): ApplyOutcome =>
  ({ session: null, message, failed: false, cancelled: true })

class ApplyCancelled extends Error {}

export function createPainterLink(
  input: Readable,
  write: (line: string) => void,
  onClosed?: () => void,
  /** Painter's Bridge button was pressed with this window open; its snapshot is rewritten. */
  onRefresh?: () => void,
): PainterLink {
  let waiting: { resolve: (reply: PainterReply) => void; reject: (error: Error) => void; onProgress?: (progress: ApplyProgress) => void } | null = null
  let closed = false
  let buffer = ""

  const settle = (outcome: PainterReply | Error) => {
    const current = waiting
    waiting = null
    if (!current) return
    if (outcome instanceof Error) current.reject(outcome)
    else current.resolve(outcome)
  }
  const close = () => {
    if (closed) return
    closed = true
    settle(new Error(t("Painter closed the Bridge connection")))
    onClosed?.()
  }

  input.on("data", (chunk: string | Uint8Array) => {
    buffer += typeof chunk === "string" ? chunk : Buffer.from(chunk).toString("utf8")
    for (let newline = buffer.indexOf("\n"); newline >= 0; newline = buffer.indexOf("\n")) {
      const line = buffer.slice(0, newline).trim()
      buffer = buffer.slice(newline + 1)
      if (line.startsWith("{")) {
        const reply = parsePainterReply(line)
        // Progress is not an acknowledgement: keep Apply pending until the
        // host reports its final outcome, including partial failures.
        if (!(reply instanceof Error) && reply.type === "apply_progress") waiting?.onProgress?.(reply)
        // Nor is a refresh: it answers no request, so a pending one keeps
        // waiting for its own reply.
        else if (!(reply instanceof Error) && reply.type === "refresh") onRefresh?.()
        else settle(reply)
      }
    }
  })
  input.on("end", close)
  input.on("error", close)

  return {
    cancelApply() {
      // Painter reads this on its pipe thread, since its UI thread is busy
      // rendering; the line must match what Painter looks for exactly.
      if (!closed && waiting) write(`${PAINTER_REQUEST_MARKER}${JSON.stringify({ type: "cancel_apply" })}\n`)
    },
    request(type, fields = {}, onProgress) {
      if (closed) return Promise.reject(new Error(t("Painter closed the Bridge connection")))
      if (waiting) return Promise.reject(new Error("A Painter request is already pending"))
      return new Promise((resolve, reject) => {
        waiting = { resolve, reject, onProgress }
        write(`${PAINTER_REQUEST_MARKER}${JSON.stringify({ type, ...fields })}\n`)
      })
    },
  }
}

function parsePainterReply(line: string): PainterReply | Error {
  let reply: JsonObject
  try {
    reply = objectValue(JSON.parse(line))
  } catch {
    return new Error("Painter sent an unreadable Bridge reply")
  }
  if (reply.type === "apply_progress") {
    const total = typeof reply.total === "number" && Number.isFinite(reply.total) && reply.total > 0 ? reply.total : undefined
    const completed = total && typeof reply.completed === "number" && Number.isFinite(reply.completed)
      ? Math.max(0, Math.min(total, reply.completed)) : undefined
    const stage = applyStages.find(candidate => candidate === reply.stage)
    return { type: "apply_progress", stage, message: textValue(reply.message) || t("Applying changes..."), completed, total }
  }
  if (reply.type === "photoshop_connected" && textValue(reply.psd)) {
    return { type: "photoshop_connected", psd: textValue(reply.psd) }
  }
  if (reply.type === "photoshop_connect_cancelled") return { type: "photoshop_connect_cancelled" }
  if (reply.type === "refresh") return { type: "refresh" }
  if (reply.type === "photoshop_connect_failed") {
    return { type: "photoshop_connect_failed", message: textValue(reply.message) || t("Photoshop connection failed") }
  }
  if (reply.type === "applied" || reply.type === "apply_failed" || reply.type === "apply_cancelled") {
    return {
      type: reply.type,
      message: textValue(reply.message) || (reply.type === "applied" ? t("Applied") : reply.type === "apply_cancelled" ? t("Apply cancelled") : t("Apply failed")),
      snapshot: textValue(reply.snapshot) || null,
    }
  }
  if (reply.type === "failed") return new Error(textValue(reply.message) || "Painter could not handle the request")
  return new Error(`Painter sent an unsupported Bridge reply: ${String(reply.type)}`)
}

// Painter first reads imported PNGs when it computes the fill, which can be
// after its Apply reply. A tree refresh must leave the last import available.
export async function clearPreviousApplies(outputPath: string): Promise<void> {
  const parent = path.dirname(outputPath)
  const entries = await readdir(parent, { withFileTypes: true }).catch(() => [])
  for (const entry of entries) {
    if (!entry.isDirectory() || !/^apply-[a-zA-Z0-9]{6}$/.test(entry.name)) continue
    const directory = path.join(parent, entry.name)
    if (existsSync(path.join(directory, path.basename(outputPath)))) {
      await rm(directory, { recursive: true, force: true }).catch(() => {})
    }
  }
}

/**
 * Hands one Apply to Painter and reloads both trees from what Painter reports,
 * so the mapper stays open for the next mapping instead of closing on Apply.
 */
export async function applyTransfer(
  session: BridgeSession,
  state: BridgeState,
  painterContextId: string,
  link: PainterLink,
  onProgress?: (progress: ApplyProgress) => void,
  renderScale: RenderScale = 1,
  signal?: AbortSignal,
): Promise<ApplyOutcome> {
  if (!session.outputPath) throw new Error("The transfer session has no output path")
  if (signal?.aborted) return cancelledOutcome()
  const parent = path.dirname(session.outputPath)
  await ensureDirectory(parent)
  await clearPreviousApplies(session.outputPath)
  const directory = await mkdtemp(path.join(parent, "apply-"))
  const cancel = () => link.cancelApply()
  let keepFiles = false
  let reply: PainterReply
  try {
    const outputPath = path.join(directory, path.basename(session.outputPath))
    const manifest = await writeTransferManifest({ ...session, outputPath }, state, painterContextId, onProgress, renderScale, signal)
    if (signal?.aborted) return cancelledOutcome()
    onProgress?.({ message: t("Waiting for Painter...") })
    signal?.addEventListener("abort", cancel)
    keepFiles = true
    reply = await link.request("apply", { manifest }, onProgress)
    if (reply.type === "apply_cancelled") keepFiles = false
  } catch (error) {
    if (error instanceof ApplyCancelled) return cancelledOutcome()
    throw error
  } finally {
    signal?.removeEventListener("abort", cancel)
    if (!keepFiles) await rm(directory, { recursive: true, force: true }).catch(() => {})
  }
  // Painter stops only while nothing has been written, so the tree and the
  // mappings stand as they were; the refreshed snapshot is not needed.
  if (reply.type === "apply_cancelled") return cancelledOutcome(reply.message)
  if (reply.type !== "applied" && reply.type !== "apply_failed") {
    throw new Error(`Painter sent an unexpected Apply reply: ${reply.type}`)
  }
  const failed = reply.type === "apply_failed"
  if (!reply.snapshot) return { session: null, message: reply.message, failed }
  onProgress?.({ message: t("Refreshing layer lists...") })
  try {
    const next = await loadBridgeSession({
      // Photoshop inserts are saved into the same file, so it is read again too.
      photoshopDocument: session.photoshop?.path ?? null,
      painterSnapshot: reply.snapshot,
      documents: session.documentsPath,
      output: session.outputPath,
    })
    return { session: next, message: reply.message, failed }
  } catch {
    // Painter has answered: the layers are written. A refresh that cannot
    // be read must not throw past that answer, or the mappings would stay
    // staged and a second Apply would insert the same layers again.
    return { session: null, message: reply.message, failed }
  }
}

/** Resolves the reconnected session, or null when the user cancelled Painter's picker. */
export async function connectPhotoshop(
  session: BridgeSession,
  link: PainterLink,
  context: PainterContext | null,
): Promise<BridgeSession | null> {
  // Painter remembers the PSD for the target the mapper is showing.
  const reply = await link.request("connect_photoshop", context
    ? {
        texture_set: context.textureSet, stack: context.stack, channel: context.channel,
        ...(context.uvTile && { uv_tile: context.uvTile }),
      }
    : {})
  if (reply.type === "photoshop_connect_cancelled") return null
  if (reply.type === "photoshop_connect_failed") throw new Error(reply.message)
  if (reply.type !== "photoshop_connected") throw new Error(`Painter sent an unexpected connect reply: ${reply.type}`)
  return loadBridgeSession({
    photoshopDocument: reply.psd,
    painterSnapshot: session.targetSnapshotPath,
    documents: session.documentsPath,
    output: session.outputPath,
  })
}

export async function writeTransferManifest(
  session: BridgeSession,
  state: BridgeState,
  painterContextId: string,
  onProgress?: (progress: ApplyProgress) => void,
  renderScale: RenderScale = 1,
  signal?: AbortSignal,
): Promise<string> {
  if (!session.outputPath) throw new Error("The transfer session has no output path")
  if (state.mappings.length === 0) throw new Error(t("Map at least one layer before Apply"))
  const painterContext = session.painterContexts.find((context) => context.id === painterContextId)
  if (!painterContext) throw new Error(t("The selected Painter context is no longer available"))

  // Photoshop pixels are rendered only for what the user mapped, at Apply.
  const assets = path.join(path.dirname(session.outputPath), "photoshop_assets")
  const warnings: string[] = []
  const transfers = []
  const reads = state.mappings.filter(mapping => mapping.direction === "photoshop_to_painter").length
  let read = 0
  for (const [order, mapping] of state.mappings.entries()) {
    let source: unknown = manifestRef(mapping.source)
    if (mapping.direction === "photoshop_to_painter") {
      const node = findNode(state.painter, mapping.sourceId)
      if (!node || !session.photoshop) throw new Error(t("A mapped Photoshop layer is no longer available"))
      if (signal?.aborted) throw new ApplyCancelled()
      onProgress?.({ stage: "read", message: t("Layer “{name}”", { name: node.name }), completed: read, total: reads })
      source = await renderPhotoshopTransfer(session.photoshop, node, assets, warnings)
      read += 1
      onProgress?.({ stage: "read", message: t("Layer “{name}”", { name: node.name }), completed: read, total: reads })
    }
    transfers.push({
      order,
      direction: mapping.direction,
      source,
      target: manifestRef(mapping.target),
      insertion: mapping.placement,
      replace: mapping.replace === true,
    })
  }

  const payload = {
    schema_version: 3,
    request_type: "desktop_transfer",
    created_at: new Date().toISOString(),
    photoshop: {
      document: session.sourceDocument,
    },
    painter: {
      snapshot: session.targetSnapshotPath,
      document: session.targetDocument,
      context: {
        id: painterContext.id,
        texture_set: painterContext.textureSet,
        stack: painterContext.stack,
        channel: painterContext.channel,
        channel_label: painterContext.channelLabel,
        uv_tile: painterContext.uvTile,
      },
    },
    transfers,
    warnings,
    render_scale: renderScale,
  }

  await writeAtomicJson(session.outputPath, payload)
  return session.outputPath
}

async function ensureDirectory(directory: string): Promise<void> {
  try {
    await mkdir(directory, { recursive: true })
  } catch (error) {
    // Bun can report EEXIST for existing OneDrive reparse directories. Verify
    // the directory rather than ignoring real file conflicts or access failures.
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error
    const existing = await stat(directory).catch(() => null)
    if (!existing?.isDirectory()) throw error
  }
}

async function writeAtomicJson(filePath: string, payload: unknown): Promise<void> {
  await ensureDirectory(path.dirname(filePath))
  const temporaryPath = `${filePath}.tmp-${process.pid}`
  await writeFile(temporaryPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8")
  await rename(temporaryPath, filePath)
}

/** Painter and the mapper spell one file's path differently on Windows. */
export function sameDocument(first: string | null, second: string | null): boolean {
  if (!first || !second) return first === second
  const normal = (file: string) => {
    const resolved = path.resolve(file)
    return process.platform === "win32" ? resolved.toLowerCase() : resolved
  }
  return normal(first) === normal(second)
}

/** Painter's per-target PSDs, keyed like the contexts they belong to. */
async function readDocumentMap(file: string): Promise<Map<string, string>> {
  const map = await readJsonObject(path.resolve(file))
  const documents = new Map<string, string>()
  for (const value of arrayValue(map.documents)) {
    const record = objectValue(value)
    const psd = textValue(record.psd)
    if (psd) documents.set(painterContextKey(
      textValue(record.texture_set), textValue(record.stack), textValue(record.channel), readTile(record.uv_tile),
    ), psd)
  }
  return documents
}

function painterContexts(snapshot: JsonObject, documents: Map<string, string>): PainterContext[] {
  if (snapshot.schema_version !== 1 || snapshot.request_type !== "painter_snapshot") {
    throw new Error("Painter snapshot must use the painter_snapshot schema_version 1 contract")
  }

  const contexts = arrayValue(snapshot.contexts).map((value, index) => {
    const record = objectValue(value)
    const textureSet = textValue(record.texture_set)
    const stack = textValue(record.stack)
    const channel = textValue(record.channel)
    const channelLabel = textValue(record.channel_label) || channel
    if (!textureSet || !channel) {
      throw new Error(`Painter snapshot context ${index + 1} is missing texture_set or channel`)
    }

    // An empty texture set or channel is a normal project state. Refusing it
    // here stopped the whole window from opening, for every texture set.
    const nodes = requestNodes(arrayValue(record.layers), "", channel)
    const uvTile = readTile(record.uv_tile)
    const key = painterContextKey(textureSet, stack, channel, uvTile)
    return {
      id: `ctx-${Buffer.from(key, "utf8").toString("base64url")}`,
      ...(uvTile && { uvTile }),
      textureSet,
      stack,
      channel,
      channelLabel,
      subtitle: painterContextSubtitle(textureSet, stack, channelLabel, uvTile),
      nodes,
      photoshopDocument: documents.get(key) ?? null,
    } satisfies PainterContext
  })

  const uniqueContexts = new Set(contexts.map(context => context.id))
  if (uniqueContexts.size !== contexts.length) {
    throw new Error("Painter snapshot contains duplicate texture set / stack / channel contexts")
  }
  return contexts
}

function requestNodes(values: unknown[], parentPath: string, channel: string): LayerNode[] {
  return values.map((value, index) => {
    const node = objectValue(value)
    const name = textValue(node.name) || textValue(node.display_name) || t("Layer {index}", { index: index + 1 })
    const kindText = textValue(node.kind) || "layer"
    const childValues = arrayValue(node.children)
    const isGroup = /group/i.test(kindText) || childValues.length > 0
    const uid = textValue(node.uid_hex) || textValue(node.uid) || `${parentPath}:${index}`
    const nodePath = parentPath ? `${parentPath}/${name}` : name
    const resolvedAsset = assetPath(node.asset)
    return {
      id: `substance_painter:${uid}`,
      kind: isGroup ? "group" : "layer",
      name,
      masked: Boolean(node.mask_asset) || node.has_mask === true,
      thumbnailPath: availableThumbnail(resolvedAsset),
      ref: {
        host: "substance_painter",
        externalId: uid,
        nativeId: uid,
        kind: kindText,
        name,
        path: nodePath,
        assetPath: resolvedAsset,
        maskPath: assetPath(node.mask_asset),
        blendMode: textValue(node.ps_blend_mode) || textValue(node.blend_mode) || "normal",
        opacity: channelNumberValue(node.opacity, channel, 100),
        visible: node.visible !== false,
        hasMask: Boolean(node.mask_asset) || node.has_mask === true,
      },
      children: isGroup ? requestNodes(childValues, nodePath, channel) : undefined,
      ...(isGroup ? { open: node.collapsed !== true } : {}),
    } satisfies LayerNode
  })
}

function painterContextSubtitle(textureSet: string, stack: string, channel: string, tile?: UvTile): string {
  const stackLabel = stack && stack !== textureSet ? `${textureSet} / ${stack}` : textureSet
  return [stackLabel, tile?.udim, channel].filter(part => part !== undefined).join(" · ")
}

function readTile(value: unknown): UvTile | undefined {
  if (value === undefined) return undefined
  const { u, v, udim } = objectValue(value)
  if (typeof u !== "number" || typeof v !== "number" || !Number.isInteger(u) || !Number.isInteger(v)
      || udim !== 1001 + u + 10 * v) {
    throw new Error("Invalid Painter uv_tile coordinates or UDIM")
  }
  return { u, v, udim }
}

function painterContextKey(textureSet: string, stack: string, channel: string, tile?: UvTile): string {
  return JSON.stringify(tile ? [textureSet, stack, channel, tile.udim] : [textureSet, stack, channel])
}

function manifestRef(ref: HostLayerRef) {
  return {
    host: ref.host,
    // A Photoshop layer without a persistent id is addressed by index_path.
    id: ref.host === "photoshop" ? ref.nativeId ?? null : ref.nativeId ?? ref.externalId,
    kind: ref.kind,
    name: ref.name,
    path: ref.path,
    png: ref.assetPath ?? null,
    mask_png: ref.maskPath ?? null,
    blend_mode: ref.blendMode ?? null,
    opacity: ref.opacity ?? null,
    visible: ref.visible ?? null,
    has_mask: ref.hasMask === true,
    index_path: ref.indexPath ?? null,
  }
}

export function normalizedBlendMode(mode: string): string {
  return mode.toLowerCase().replace(/[^a-z0-9]/g, "")
}

function assetPath(value: unknown): string | null {
  return nullableText(objectValue(value).path)
}

function availableThumbnail(value: string | null): string | null {
  // Snapshot-only nodes often have no rendered asset; checking once at the
  // transport boundary prevents the native image host from painting a broken-file glyph.
  return value && existsSync(value) ? value : null
}

async function readJsonObject(filePath: string): Promise<JsonObject> {
  let parsed: unknown
  try {
    parsed = JSON.parse(await readFile(filePath, "utf8"))
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error)
    throw new Error(`Could not read ${filePath}: ${message}`)
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error(`${filePath} must contain a JSON object`)
  }
  return parsed as JsonObject
}

function objectValue(value: unknown): JsonObject {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as JsonObject) : {}
}

function arrayValue(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function textValue(value: unknown): string {
  if (typeof value === "string") return value.trim()
  if (typeof value === "number" && Number.isFinite(value)) return String(value)
  return ""
}

function nullableText(value: unknown): string | null {
  return textValue(value) || null
}

function numberValue(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback
}

function channelNumberValue(value: unknown, channel: string, fallback: number): number {
  if (typeof value === "number" && Number.isFinite(value)) return value
  const values = objectValue(value)
  return numberValue(values[channel], numberValue(values.mask, fallback))
}
