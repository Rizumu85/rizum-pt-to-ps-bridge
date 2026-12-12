import { render } from "@gpuix/react"

import { BridgeApp, initialWindowHeight } from "./bridge-app"
import { registerBundledFonts } from "./fonts"
import { allowPainterForeground } from "./foreground"
import { metrics } from "./theme"
import {
  applyTransfer,
  clearPreviousApplies,
  connectPhotoshop,
  createPainterLink,
  failedBridgeSession,
  loadBridgeSession,
  parseSessionOptions,
  type BridgeSession,
  type RenderScale,
} from "./transport"

registerBundledFonts()

let session: BridgeSession
let defaultRenderScale: RenderScale = 1
try {
  const options = parseSessionOptions(Bun.argv.slice(2))
  defaultRenderScale = options.renderScale ?? 1
  session = await loadBridgeSession(options)
  await clearPreviousApplies(session.outputPath)
} catch (error) {
  session = failedBridgeSession(error)
}

// Keep stdin buffered during asynchronous file loading. Starting its flow
// earlier loses the automation handshake before GPUiX subscribes in render().
// The mapper can do nothing once Painter's end of the pipe is gone, and an
// orphan kept its window and files open after Painter quit or crashed.
let refreshWindow: (() => void) | null = null
const painterLink = createPainterLink(
  process.stdin, (line) => process.stdout.write(line), () => process.exit(0), () => refreshWindow?.(),
)

// Painter releases the dock action on process exit, not window disappearance.
// Keep GPUiX's native last-window-close shutdown (on Windows since GPUiX 0.9.0).
render(
  <BridgeApp
    session={session}
    defaultRenderScale={defaultRenderScale}
    onApply={(state, contextId, current, onProgress, renderScale, signal) =>
      applyTransfer(current, state, contextId, painterLink, onProgress, renderScale, signal)}
    onConnectPhotoshop={(current, context) => {
      allowPainterForeground()
      return connectPhotoshop(current, painterLink, context)
    }}
    onPainterRefresh={(listener) => {
      refreshWindow = listener
      return () => { refreshWindow = null }
    }}
    onLoadPhotoshop={(current, document) => loadBridgeSession({
      photoshopDocument: document,
      painterSnapshot: current.targetSnapshotPath,
      documents: current.documentsPath,
      output: current.outputPath,
    })}
  />,
  {
    title: "PT Bridge",
    width: metrics.windowWidth,
    height: initialWindowHeight(session.state),
    minWidth: 560,
    minHeight: metrics.minWindowHeight,
    windowBackground: "opaque",
    focus: process.env.GPUIX_BACKGROUND !== "1",
  },
)
