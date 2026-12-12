import { mkdir, mkdtemp, readFile, readdir, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { PassThrough } from "node:stream"

import { describe, expect, it, vi } from "vitest"

import { inflateSync } from "node:zlib"
import { writePsdBuffer } from "ag-psd"

import { findNode, PAINTER_STACK_TOP, transferBetweenHosts, transferSelection } from "./model"
import { readPhotoshopDocument, renderPhotoshopTransfer } from "./psd"
import { writeFeaturePsd } from "./test-psd"
import {
  PAINTER_REQUEST_MARKER,
  applyTransfer,
  clearPreviousApplies,
  connectPhotoshop,
  createPainterLink,
  failedBridgeSession,
  loadBridgeSession,
  parseSessionOptions,
  renderScalesFor,
  writeTransferManifest,
} from "./transport"

const fixtureDir = path.resolve(import.meta.dirname, "../test-fixtures")

vi.mock("node:fs/promises", async importOriginal => {
  const actual = await importOriginal<typeof import("node:fs/promises")>()
  return { ...actual, mkdir: vi.fn(actual.mkdir) }
})

describe("desktop file transport", () => {
  it("streams Apply progress without settling the request until a final receipt", async () => {
    const input = new PassThrough()
    const progress = vi.fn()
    const link = createPainterLink(input, () => {})
    let settled = false
    const pending = link.request("apply", {}, progress).then(reply => { settled = true; return reply })
    input.write('{"type":"apply_progress","message":"Inserting","completed":1,"total":4}\n')
    await Promise.resolve()
    expect(progress).toHaveBeenCalledWith({ type: "apply_progress", message: "Inserting", completed: 1, total: 4 })
    expect(settled).toBe(false)
    input.write('{"type":"apply_progress","message":"Saving"}\n')
    expect(progress.mock.calls.at(-1)?.[0].total).toBeUndefined()
    input.write('{"type":"apply_failed","message":"Partial import","snapshot":null}\n')
    expect(await pending).toMatchObject({ type: "apply_failed", message: "Partial import" })
    input.destroy()
  })

  it("ends an Apply that Painter finished although the refreshed lists cannot be read", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-refresh-"))
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output: path.join(directory, "request.json"),
    })
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    const link = {
      request: async () => ({ type: "applied", message: "Inserted", snapshot: path.join(directory, "gone.json") }),
      cancelApply: () => {},
    } as unknown as Parameters<typeof applyTransfer>[3]
    const outcome = await applyTransfer(session, mapped, session.initialPainterContextId, link)
    expect(outcome).toMatchObject({ session: null, message: "Inserted", failed: false })
  })

  it("writes apply when mkdir reports EEXIST for a verified directory", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-existing-"))
    const output = path.join(directory, "request.json")
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output,
    })
    // Reproduce Bun's cloud-directory error, but verify against the real filesystem.
    vi.mocked(mkdir).mockRejectedValueOnce(Object.assign(new Error("Directory already exists"), { code: "EEXIST" }))
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    await writeTransferManifest(session, mapped, session.initialPainterContextId)
    const request = JSON.parse(await readFile(output, "utf8"))
    expect(request.request_type).toBe("desktop_transfer")
  })

  it("rejects a real file blocking the output directory without modifying it", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-conflict-"))
    const conflict = path.join(directory, "not-a-directory")
    await writeFile(conflict, "keep this file")
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output: path.join(conflict, "request.json"),
    })
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    await expect(writeTransferManifest(session, mapped, session.initialPainterContextId))
      .rejects.toMatchObject({ code: "EEXIST" })
    expect(await readFile(conflict, "utf8")).toBe("keep this file")
  })

  it("does not suppress access errors just because the directory exists", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-denied-"))
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output: path.join(directory, "request.json"),
    })
    const denied = Object.assign(new Error("Access denied"), { code: "EACCES" })
    vi.mocked(mkdir).mockRejectedValueOnce(denied)
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    await expect(writeTransferManifest(session, mapped, session.initialPainterContextId)).rejects.toBe(denied)
  })

  it("opens Painter's active texture set instead of the PSD's original texture set", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-active-"))
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    snapshot.active_context = { texture_set: "M_clothes", stack: "" }
    const snapshotPath = path.join(directory, "painter_snapshot.json")
    await writeFile(snapshotPath, JSON.stringify(snapshot))
    const session = await loadBridgeSession({
      painterSnapshot: snapshotPath,
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
    })
    const selected = session.painterContexts.find(context => context.id === session.initialPainterContextId)
    expect(selected?.textureSet).toBe("M_clothes")
    expect(session.state.painter).toEqual(selected?.nodes)
  })
  it("loads a project with an empty texture set and keeps its other texture sets", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-empty-"))
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    snapshot.contexts.find((context: { texture_set: string }) => context.texture_set === "M_clothes").layers = []
    const snapshotPath = path.join(directory, "painter_snapshot.json")
    await writeFile(snapshotPath, JSON.stringify(snapshot))
    const session = await loadBridgeSession({ painterSnapshot: snapshotPath })
    expect(session.painterContexts.map(context => context.nodes.length > 0)).toEqual([true, true, false])
    expect(session.state.painter.length).toBeGreaterThan(0)
  })

  it("writes a drop into an empty texture set as the top of its stack", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-stack-top-"))
    const output = path.join(directory, "request.json")
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output,
    })
    const mapped = transferSelection({ ...session.state, painter: [] }, new Set(["photoshop:ps:100"]), PAINTER_STACK_TOP)
    await writeTransferManifest(session, mapped, session.initialPainterContextId)
    const [transfer] = JSON.parse(await readFile(output, "utf8")).transfers
    expect(transfer).toMatchObject({ direction: "photoshop_to_painter", insertion: "inside", replace: false })
    expect(transfer.target).toMatchObject({ host: "substance_painter", kind: "stack", id: "" })
  })

  it("loads every Painter snapshot context into the domain model", async () => {
    const session = await loadBridgeSession({
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
    })

    expect(session.photoshopSubtitle).toBe("photoshop_document.psd")
    expect(session.painterContexts.map((context) => context.subtitle)).toEqual([
      "M_body · Base Color",
      "M_body · Normal",
      "M_clothes · Base Color",
    ])
    expect(session.initialPainterContextId).toBe(session.painterContexts[0].id)
    expect(session.state.photoshop.map((node) => node.name)).toEqual([
      "Paint edit",
      "Color pass",
      "Mask cleanup",
      "Retouch group",
    ])
    expect(session.state.painter[2].children?.map((node) => node.name)).toEqual([
      "Lighten",
      "Recolor",
    ])
  })

  it("writes an atomic transfer manifest with explicit insertion intent", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-desktop-"))
    const session = await loadBridgeSession({
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const mapped = transferBetweenHosts(
      session.state,
      "photoshop:ps:101",
      "substance_painter:sp-working",
    )

    const output = await writeTransferManifest(session, mapped, session.initialPainterContextId)
    const manifest = JSON.parse(await readFile(output, "utf8"))

    expect(manifest.schema_version).toBe(3)
    expect(manifest.request_type).toBe("desktop_transfer")
    expect(manifest.transfers[0].insertion).toBe("inside")
    expect(manifest.transfers[0].direction).toBe("photoshop_to_painter")
    expect(manifest.transfers[0].source.png).toMatch(/Color_pass_ps_101\.png$/)
    expect(manifest.transfers[0].source.mask_png).toMatch(/Color_pass_ps_101_mask\.png$/)
    expect(manifest.photoshop.document.path).toBe(path.join(fixtureDir, "photoshop_document.psd"))
    expect(manifest.transfers[0].source).toMatchObject({
      blend_mode: "overlay",
      opacity: 65,
      visible: true,
    })
    expect(manifest.transfers[0].target.id).toBe("sp-working")
    expect(manifest.painter.context).toMatchObject({
      texture_set: "M_body",
      stack: "",
      channel: "BaseColor",
    })
  })

  it("reads a PSD directly, locking what Painter cannot represent", async () => {
    const session = await loadBridgeSession({
      photoshopDocument: await writeFeaturePsd(),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
    })
    const [folder, levels] = session.state.photoshop
    expect(folder.name).toBe("Paint")
    const [clipped, base] = folder.children ?? []
    expect(clipped.locked).toBe("Clipped to Base · goes with it")
    expect(base.note).toBe("Brings 1 clipped · Styles not transferred")
    expect(levels.locked).toBe("Adjustment layer · not supported")
    const [, , tint, , ramp] = session.state.photoshop
    expect(tint.locked).toBeUndefined()
    expect(tint.note).toBe("Colour fill")
    expect(ramp.locked).toBe("Gradient or pattern fill · not supported")
    expect(transferBetweenHosts(session.state, clipped.id, "substance_painter:sp-working")).toBe(session.state)
  })

  it("shows a PSD's file order top-down and addresses rows the way Photoshop's layers do", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-order-"))
    const file = path.join(directory, "order.psd")
    const pixels = { width: 2, height: 2, data: new Uint8ClampedArray(16).fill(255) }
    // Raw file order, bottom first, exactly as Photoshop saves siblings.
    await writeFile(file, writePsdBuffer({
      width: 2, height: 2, children: [
        { name: "Bottom", top: 0, left: 0, imageData: pixels },
        { name: "Shade", clipping: true, top: 0, left: 0, imageData: pixels },
        { name: "Top", top: 0, left: 0, imageData: pixels },
      ],
    }, { generateThumbnail: false, noBackground: true }))
    const session = await loadBridgeSession({
      photoshopDocument: file,
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
    })
    expect(session.state.photoshop.map(node => node.name)).toEqual(["Top", "Shade", "Bottom"])
    expect(session.state.photoshop.map(node => node.ref.indexPath)).toEqual([[0], [1], [2]])
    expect(session.state.photoshop[1].locked).toBe("Clipped to Bottom · goes with it")
  })

  it("sends a colour fill as its colour and mask instead of a bitmap", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-fill-"))
    const session = await loadBridgeSession({
      photoshopDocument: await writeFeaturePsd(),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const tint = session.state.photoshop[2]
    const mapped = transferBetweenHosts(session.state, tint.id, "substance_painter:sp-working")
    const manifest = JSON.parse(await readFile(
      await writeTransferManifest(session, mapped, session.initialPainterContextId), "utf8",
    ))
    const source = manifest.transfers[0].source
    expect(source.png).toBeNull()
    expect(source.color).toEqual([1, 128 / 255, 0])
    expect(source.mask_png).toMatch(/Tint_ps_30_mask\.png$/)
  })

  it("preserves the base's pixel alpha and separate mask and sends each clipped layer once", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-psd-"))
    const session = await loadBridgeSession({
      photoshopDocument: await writeFeaturePsd(),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const folder = session.state.photoshop[0]
    const mapped = transferBetweenHosts(session.state, folder.id, "substance_painter:sp-working")
    expect(findNode(mapped.painter, folder.id)?.children).toHaveLength(2)

    const manifest = JSON.parse(await readFile(
      await writeTransferManifest(session, mapped, session.initialPainterContextId), "utf8",
    ))
    const source = manifest.transfers[0].source
    expect(source).toMatchObject({ kind: "group", png: null, blend_mode: "pass through" })
    expect(source.children.map((child: { path: string }) => child.path)).toEqual(["Paint/Base"])
    const [base] = source.children
    const png = await readFile(base.png)
    const mask = await readFile(base.mask_png)
    expect(pixel8(png, 1, 1)).toEqual([255, 0, 0, 128])
    expect(pixel8(mask, 1, 1)).toEqual([64])
    expect(pixel8(png, 0, 1)).toEqual([0, 0, 0, 0])
    expect(pixel8(mask, 0, 1)).toEqual([64])
    expect(base.opacity).toBe(80)
    expect(base.clipped).toMatchObject([{ name: "Shade", opacity: 40, visible: false, blend_mode: "multiply" }])
    expect(pixel8(await readFile(base.clipped[0].png), 1, 1)).toEqual([128, 128, 128, 96])
    expect(pixel8(await readFile(base.clipped[0].mask_png), 1, 1)).toEqual([192])
    expect(manifest.warnings).toEqual([])
  })

  it("keeps clipped colour fills editable and reports unsupported members when only the base is mapped", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-clipping-"))
    const file = path.join(directory, "colors.psd")
    const vectorFill = { type: "color" as const, color: { r: 0, g: 128, b: 255 } }
    await writeFile(file, writePsdBuffer({
      width: 2, height: 2, children: [
        { name: "Base", vectorFill, blendMode: "overlay" },
        { name: "Lower", clipping: true, vectorFill },
        { name: "Levels", clipping: true, adjustment: { type: "levels" } },
        { name: "Upper", clipping: true, vectorFill },
      ],
    }, { generateThumbnail: false, noBackground: true }))
    const session = await loadBridgeSession({
      photoshopDocument: file, painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(directory, "request.json"),
    })
    const base = session.state.photoshop[3]
    const mapped = transferBetweenHosts(session.state, base.id, "substance_painter:sp-working")
    const manifest = JSON.parse(await readFile(
      await writeTransferManifest(session, mapped, session.initialPainterContextId), "utf8",
    ))
    const source = manifest.transfers[0].source
    const fill = { color: [0, 128 / 255, 1], png: null }
    expect(source).toMatchObject(fill)
    expect(source.mask_png).toBeNull()
    expect(source.clipped).toMatchObject([{ name: "Lower", ...fill }, { name: "Upper", ...fill }])
    expect(manifest.warnings).toEqual([
      "Levels: Adjustment layer · not supported, skipped.",
      "Base: in Painter its clipped layers blend on their own.",
    ])
  })

  it("writes Painter-to-Photoshop intent with the native Photoshop layer id", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-desktop-"))
    const session = await loadBridgeSession({
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const mapped = transferBetweenHosts(
      session.state,
      "substance_painter:sp-lighten",
      "photoshop:ps:103",
    )

    const output = await writeTransferManifest(session, mapped, session.initialPainterContextId)
    const manifest = JSON.parse(await readFile(output, "utf8"))

    expect(manifest.transfers[0]).toMatchObject({
      direction: "painter_to_photoshop",
      insertion: "inside",
      source: {
        host: "substance_painter",
        id: "sp-lighten",
        has_mask: true,
      },
      target: {
        host: "photoshop",
        id: "103",
        kind: "group",
        index_path: [3],
      },
    })
  })

  it("sends each layer's own name, since a name may hold the path separator", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-names-"))
    const pixels = { width: 2, height: 2, data: new Uint8ClampedArray(16).fill(255) }
    const psd = path.join(directory, "names.psd")
    // No layer ids, as in production PSDs: Photoshop then checks the target by name.
    await writeFile(psd, writePsdBuffer({
      width: 2, height: 2, children: [
        { name: "Dirt/Scratches", top: 0, left: 0, imageData: pixels },
        { name: "Hue/Saturation 1", adjustment: { type: "levels" } },
      ],
    }, { generateThumbnail: false, noBackground: true }))
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    snapshot.contexts[0].layers[0].name = "Edge/Wear"
    const snapshotPath = path.join(directory, "painter_snapshot.json")
    await writeFile(snapshotPath, JSON.stringify(snapshot))
    const session = await loadBridgeSession({
      photoshopDocument: psd, painterSnapshot: snapshotPath, output: path.join(directory, "desktop_transfer.json"),
    })
    const [adjustment, scratches] = session.state.photoshop
    let mapped = transferBetweenHosts(session.state, "substance_painter:sp-locator", adjustment.id, "after")
    mapped = transferBetweenHosts(mapped, scratches.id, "substance_painter:sp-working")
    const { transfers } = JSON.parse(await readFile(
      await writeTransferManifest(session, mapped, session.initialPainterContextId), "utf8",
    ))
    expect(transfers[0].source).toMatchObject({ name: "Edge/Wear", path: "Edge/Wear" })
    expect(transfers[0].target).toMatchObject({ id: null, name: "Hue/Saturation 1", path: "Hue/Saturation 1", index_path: [0] })
    expect(transfers[1].source).toMatchObject({ name: "Dirt/Scratches", path: "Dirt/Scratches" })
    expect(transfers[1].target).toMatchObject({ name: "Working", path: "Working" })
  })

  it("writes the Apply's render scale and the PSD's size, for Painter to render the PSD's pixels", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-desktop-"))
    const session = await loadBridgeSession({
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    const manifest = JSON.parse(await readFile(
      await writeTransferManifest(session, mapped, session.initialPainterContextId, undefined, 2), "utf8",
    ))
    expect(manifest.render_scale).toBe(2)
    expect(manifest.photoshop.document).toMatchObject({ width: session.photoshop!.width, height: session.photoshop!.height })
  })

  it("offers only the render scales Painter can reach for the PSD", () => {
    expect(renderScalesFor({ width: 2048, height: 2048 })).toEqual([1, 2, 4])
    expect(renderScalesFor({ width: 4096, height: 4096 })).toEqual([1, 2])
    expect(renderScalesFor({ width: 8192, height: 8192 })).toEqual([1])
    expect(parseSessionOptions(["--painter", "a.json", "--render-scale", "4"], {}).renderScale).toBe(4)
    expect(parseSessionOptions(["--painter", "a.json", "--render-scale", "3"], {}).renderScale).toBe(1)
    // Painter also names its language; the window reads that as it loads.
    expect(parseSessionOptions(["--painter", "a.json", "--language", "zh"], {}).painterSnapshot).toBe("a.json")
  })

  it("accepts environment paths without hidden discovery", () => {
    expect(
      parseSessionOptions([], {
        PT_BRIDGE_PHOTOSHOP_DOCUMENT: "document.psd",
        PT_BRIDGE_PAINTER_SNAPSHOT: "target.json",
      }),
    ).toEqual({
      photoshopDocument: "document.psd",
      painterSnapshot: "target.json",
      output: undefined,
    })
  })

  it("opens with Painter only until Photoshop is connected", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-desktop-"))
    const output = path.join(outputDir, "desktop_transfer.json")
    const options = parseSessionOptions([
      "--painter",
      path.join(fixtureDir, "painter_snapshot.json"),
      "--output",
      output,
    ])
    const session = await loadBridgeSession(options)

    expect(session.photoshop).toBeNull()
    expect(session.photoshopSubtitle).toBe("No document connected")
    expect(session.state.photoshop).toEqual([])
    expect(session.state.painter.length).toBeGreaterThan(0)
    expect(session.outputPath).toBe(output)
  })
})

function painterPipe() {
  const input = new PassThrough()
  return {
    input,
    send: (text: string) => { input.write(text) },
    end: () => { input.end() },
  }
}

describe("Painter link", () => {
  it("marks requests and resolves the reply even when it arrives in pieces", async () => {
    const pipe = painterPipe()
    const written: string[] = []
    const link = createPainterLink(pipe.input, line => written.push(line))
    const reply = link.request("connect_photoshop")
    expect(written).toEqual([`${PAINTER_REQUEST_MARKER}{"type":"connect_photoshop"}\n`])
    pipe.send('{"type":"photoshop_connect_')
    pipe.send('failed","message":"Photoshop is busy"}\n')
    await expect(reply).resolves.toEqual({ type: "photoshop_connect_failed", message: "Photoshop is busy" })
  })

  it("hands on Painter's refresh without answering a pending request with it", async () => {
    const pipe = painterPipe()
    const refresh = vi.fn()
    const link = createPainterLink(pipe.input, () => {}, undefined, refresh)
    const reply = link.request("connect_photoshop")
    pipe.send('{"type": "refresh"}\n{"type":"photoshop_connect_cancelled"}\n')
    await expect(reply).resolves.toEqual({ type: "photoshop_connect_cancelled" })
    expect(refresh).toHaveBeenCalledOnce()
  })

  it("rejects pending and later requests once Painter closes stdin, and reports the close once", async () => {
    const pipe = painterPipe()
    const closed = vi.fn()
    const link = createPainterLink(pipe.input, () => {}, closed)
    const pending = link.request("connect_photoshop")
    pipe.end()
    await expect(pending).rejects.toThrow("Painter closed the Bridge connection")
    await expect(link.request("connect_photoshop")).rejects.toThrow("Painter closed the Bridge connection")
    expect(closed).toHaveBeenCalledOnce()
  })

  it("reloads both trees and retains imported pixels until the next Apply", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-apply-"))
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const mapped = transferBetweenHosts(session.state, "photoshop:ps:101", "substance_painter:sp-working")
    const requests: string[] = []
    const pixels: string[] = []
    const reply = (type: "applied" | "apply_failed") => ({
      request: async (kind: string, fields?: Record<string, unknown>) => {
        expect(kind).toBe("apply")
        const manifest = String(fields?.manifest)
        requests.push(manifest)
        const payload = JSON.parse(await readFile(manifest, "utf8"))
        const { png, mask_png } = payload.transfers[0].source
        expect(png).toContain(path.dirname(manifest))
        pixels.push(png, mask_png)
        if (requests.length === 2) await expect(readFile(requests[0])).rejects.toMatchObject({ code: "ENOENT" })
        return { type, message: `${type} message`, snapshot: path.join(fixtureDir, "painter_snapshot.json") }
      },
      cancelApply: () => {},
    })

    const done = await applyTransfer(session, mapped, session.initialPainterContextId, reply("applied"))
    for (const png of pixels) expect((await readFile(png)).length).toBeGreaterThan(0)
    expect(done).toMatchObject({ message: "applied message", failed: false })
    expect(done.session?.state.mappings).toEqual([])
    expect(done.session?.photoshop?.path).toBe(session.photoshop?.path)

    const failed = await applyTransfer(session, mapped, session.initialPainterContextId, reply("apply_failed"))
    expect(failed).toMatchObject({ message: "apply_failed message", failed: true })
    expect(failed.session).not.toBeNull()
    expect(path.dirname(requests[0])).not.toBe(path.dirname(requests[1]))
    for (const png of pixels.slice(0, 2)) await expect(readFile(png)).rejects.toMatchObject({ code: "ENOENT" })
    // A failed Photoshop insert can follow a successful Painter import.
    for (const png of pixels.slice(2)) expect((await readFile(png)).length).toBeGreaterThan(0)
    expect(await readdir(outputDir)).toEqual([path.basename(path.dirname(requests[1]))])
  })

  it("cleans only earlier Apply folders for this output when the mapper starts", async () => {
    const parent = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-start-"))
    const previous = await mkdtemp(path.join(parent, "apply-"))
    const unrelated = await mkdtemp(path.join(parent, "apply-"))
    await writeFile(path.join(previous, "desktop_transfer.json"), "{}")
    await writeFile(path.join(unrelated, "other.json"), "{}")
    await clearPreviousApplies(path.join(parent, "desktop_transfer.json"))
    expect(await readdir(parent)).toEqual([path.basename(unrelated)])
  })

  it("cancels an Apply: before Painter is asked, and while Painter renders", async () => {
    const outputDir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-cancel-"))
    const session = await loadBridgeSession({
      photoshopDocument: path.join(fixtureDir, "photoshop_document.psd"),
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(outputDir, "desktop_transfer.json"),
    })
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    const request = vi.fn()
    const early = new AbortController()
    early.abort()
    const before = await applyTransfer(session, mapped, session.initialPainterContextId, { request, cancelApply: () => {} }, undefined, 1, early.signal)
    expect(before).toMatchObject({ cancelled: true, failed: false, session: null })
    expect(request).not.toHaveBeenCalled()

    const during = new AbortController()
    const cancelApply = vi.fn()
    const link = {
      cancelApply,
      request: async () => {
        during.abort()
        return { type: "apply_cancelled" as const, message: "Stopped", snapshot: null }
      },
    }
    const stopped = await applyTransfer(session, mapped, session.initialPainterContextId, link, undefined, 1, during.signal)
    expect(cancelApply).toHaveBeenCalledOnce()
    expect(await readdir(outputDir)).toEqual([])
    // The mappings stay pending: nothing was written, so the tree is not reloaded.
    expect(stopped).toMatchObject({ cancelled: true, failed: false, session: null, message: "Stopped" })
  })

  it("writes Cancel as the exact line Painter's pipe thread looks for, only while a request waits", async () => {
    const input = new PassThrough()
    const lines: string[] = []
    const link = createPainterLink(input, line => lines.push(line))
    link.cancelApply()
    expect(lines).toEqual([])
    const pending = link.request("apply", { manifest: "m.json" })
    link.cancelApply()
    expect(lines[1]).toBe(`${PAINTER_REQUEST_MARKER}{"type":"cancel_apply"}\n`)
    input.write(JSON.stringify({ type: "apply_cancelled", message: "Stopped", snapshot: null }) + "\n")
    await expect(pending).resolves.toMatchObject({ type: "apply_cancelled" })
  })

  it("rejects a request Painter reports as failed", async () => {
    const pipe = painterPipe()
    const link = createPainterLink(pipe.input, () => {})
    const pending = link.request("apply", { manifest: "m.json" })
    pipe.send('{"type":"failed","message":"Painter is still busy with the last request."}\n')
    await expect(pending).rejects.toThrow("Painter is still busy")
  })

  it("reloads the session from the connected PSD and keeps Painter paths", async () => {
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"),
      output: path.join(os.tmpdir(), "pt-bridge-link.json"),
    })
    const psd = path.join(fixtureDir, "photoshop_document.psd")
    const request = vi.fn(async () => ({ type: "photoshop_connected" as const, psd }))
    const context = session.painterContexts[0]
    const connected = await connectPhotoshop(session, { request, cancelApply: () => {} }, context)
    // Painter remembers the PSD for the target the mapper shows.
    expect(request).toHaveBeenCalledWith("connect_photoshop", {
      texture_set: context.textureSet, stack: context.stack, channel: context.channel,
    })
    expect(connected?.photoshop?.path).toBe(psd)
    expect(connected?.targetSnapshotPath).toBe(session.targetSnapshotPath)
    expect(connected?.outputPath).toBe(session.outputPath)
    await expect(connectPhotoshop(session, {
      request: async () => ({ type: "photoshop_connect_cancelled" }),
      cancelApply: () => {},
    }, context)).resolves.toBeNull()
  })

  it("marks a failed startup as an error", () => {
    expect(failedBridgeSession(new Error("Invalid snapshot")).failed).toBe(true)
  })

  it("keeps the Painter session usable after an unreadable remembered document", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-reconnect-"))
    const painterSnapshot = path.join(fixtureDir, "painter_snapshot.json")
    const snapshot = JSON.parse(await readFile(painterSnapshot, "utf8"))
    const documents = path.join(directory, "documents.json")
    const psd = path.join(directory, "broken.psd")
    await writeFile(psd, "incomplete")
    await writeFile(documents, JSON.stringify({ documents: snapshot.contexts.map((context: object) => ({ ...context, psd })) }))
    const session = await loadBridgeSession({ painterSnapshot, documents })
    expect(session.failed).toBe(true)
    expect(session.photoshop).toBeNull()
    expect(session.painterContexts.length).toBeGreaterThan(0)
    const connected = await connectPhotoshop(session, {
      request: async () => ({ type: "photoshop_connected", psd: path.join(fixtureDir, "photoshop_document.psd") }),
      cancelApply: () => {},
    }, session.painterContexts[0])
    expect(connected?.photoshop?.name).toBe("photoshop_document.psd")
    expect(connected).not.toHaveProperty("failed")
    await expect(loadBridgeSession({ painterSnapshot, photoshopDocument: psd })).rejects.toThrow()
  })

  it("keeps tile ids and documents stable across reordering, Connect and Apply", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-tiles-"))
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    const painterSnapshot = path.join(dir, "snapshot.json")
    const documents = path.join(dir, "documents.json")
    const psd = path.join(fixtureDir, "photoshop_document.psd")
    const tiles = [{ u: 0, v: 0, udim: 1001 }, { u: 2, v: 1, udim: 1013 }]
    const first = snapshot.contexts[0]
    snapshot.contexts = tiles.map(uv_tile => ({ ...first, uv_tile }))
    await writeFile(painterSnapshot, JSON.stringify(snapshot))
    await writeFile(documents, JSON.stringify({ documents: [
      { ...first, uv_tile: tiles[0], psd }, { ...first, uv_tile: tiles[1], psd: "other.psd" },
    ] }))
    const session = await loadBridgeSession({ painterSnapshot, documents })
    const [a, b] = session.painterContexts
    expect(a.id).not.toBe(b.id)
    expect(a.photoshopDocument).toBe(psd)
    expect(b.photoshopDocument).toBe("other.psd")
    expect(b.uvTile).toEqual(tiles[1])
    const request = vi.fn().mockResolvedValue({ type: "photoshop_connect_cancelled" })
    await connectPhotoshop(session, { request, cancelApply: () => {} }, b)
    expect(request).toHaveBeenCalledWith("connect_photoshop", expect.objectContaining({ uv_tile: tiles[1] }))
    const mapped = transferBetweenHosts(session.state, "substance_painter:sp-lighten", "photoshop:ps:103")
    const manifest = JSON.parse(await readFile(await writeTransferManifest(session, mapped, b.id), "utf8"))
    expect(manifest.painter.context.uv_tile).toEqual(tiles[1])
    snapshot.contexts.reverse()
    await writeFile(painterSnapshot, JSON.stringify(snapshot))
    const next = await loadBridgeSession({ painterSnapshot })
    expect(next.painterContexts.map(context => context.id)).toEqual([b.id, a.id])
  })

  it("rejects a tile that disagrees with its coordinates", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-tiles-"))
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    const painterSnapshot = path.join(dir, "snapshot.json")
    snapshot.contexts[0].uv_tile = { u: 0, v: 1, udim: 1001 }
    await writeFile(painterSnapshot, JSON.stringify(snapshot))
    await expect(loadBridgeSession({ painterSnapshot })).rejects.toThrow(/uv_tile/)
  })

  it("opens each target's remembered PSD, and none where Painter has none", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-documents-"))
    const psd = path.join(fixtureDir, "photoshop_document.psd")
    const snapshot = JSON.parse(await readFile(path.join(fixtureDir, "painter_snapshot.json"), "utf8"))
    const [first] = snapshot.contexts
    const documents = path.join(directory, "photoshop_documents.json")
    await writeFile(documents, JSON.stringify({ schema_version: 1, documents: [
      { texture_set: first.texture_set, stack: first.stack ?? "", channel: first.channel, psd },
    ] }))
    const session = await loadBridgeSession({
      painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"), documents,
    })
    const remembered = session.painterContexts.find(context => context.channel === first.channel && context.textureSet === first.texture_set)!
    expect(remembered.photoshopDocument).toBe(psd)
    expect(session.painterContexts.filter(context => context !== remembered).every(context => context.photoshopDocument === null)).toBe(true)
    expect(session.documentsPath).toBe(path.resolve(documents))
    const none = await loadBridgeSession({ painterSnapshot: path.join(fixtureDir, "painter_snapshot.json"), documents, photoshopDocument: null })
    expect(none.photoshop).toBeNull()
  })
})

describe("Photoshop layers filled with one colour", () => {
  async function deepLayer(depth: 16 | 32, red: number[], rle = false) {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-deep-"))
    const file = path.join(directory, "deep.psd")
    const channels = [red, [0, 0], [0, 0]].map((values, id) => {
      const data = Buffer.alloc(2 * depth / 8)
      values.forEach((value, i) => depth === 16 ? data.writeUInt16BE(value, i * 2) : data.writeFloatBE(value, i * 4))
      // A single PackBits literal row with its two-byte PSD row length.
      if (rle) return { id, compression: 1, data: Buffer.from([0, data.length + 1, data.length - 1, ...data]) }
      return { id, compression: 0, data }
    })
    // ag-psd writes only 8-bit headers, but passes raw layer channels through.
    const bytes = writePsdBuffer({ width: 2, height: 1, children: [{
      name: "Deep", left: 0, top: 0, right: 2, bottom: 1,
      rawData: { colorMode: 3, bitsPerChannel: depth, large: false, channels },
    }] })
    bytes.writeUInt16BE(depth, 22)
    await writeFile(file, bytes)
    const document = await readPhotoshopDocument(file)
    return async () => (await renderPhotoshopTransfer(document, document.nodes[0], directory, []))!
  }

  it("keeps uncompressed 16-bit samples in order after thumbnail decoding and a retry", async () => {
    const render = await deepLayer(16, [0x1234, 0xabcd])
    for (let attempt = 0; attempt < 2; attempt++) {
      const png = await readFile((await render()).png!)
      expect(inflateSync(png.subarray(41, 41 + png.readUInt32BE(33))).readUInt16BE(1)).toBe(0x1234)
    }
  })

  it("decodes both bytes of each 16-bit PackBits sample", async () => {
    const render = await deepLayer(16, [0x1234, 0xabcd], true)
    const png = await readFile((await render()).png!)
    const raw = inflateSync(png.subarray(41, 41 + png.readUInt32BE(33)))
    expect([raw.readUInt16BE(1), raw.readUInt16BE(9)]).toEqual([0x1234, 0xabcd])
  })

  it("applies Photoshop mask density to the stored pixels and the area outside the mask", async () => {
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-density-"))
    const file = path.join(directory, "density.psd")
    await writeFile(file, writePsdBuffer({ width: 2, height: 1, children: [{
      name: "Masked", vectorFill: { type: "color", color: { r: 255, g: 0, b: 0 } },
      mask: { left: 0, top: 0, defaultColor: 0, userMaskDensity: 128 / 255,
        imageData: { width: 1, height: 1, data: new Uint8ClampedArray([128, 128, 128, 255]) } },
    }] }))
    const document = await readPhotoshopDocument(file)
    const source = await renderPhotoshopTransfer(document, document.nodes[0], directory, [])
    const png = await readFile(source!.mask_png!)
    expect([pixel8(png, 0, 0), pixel8(png, 1, 0)]).toEqual([[191], [127]])
  })

  it("encodes a uniform linear 32-bit layer as an sRGB fill", async () => {
    const render = await deepLayer(32, [0.5, 0.5])
    expect((await render()).color![0]).toBeCloseTo(0.735357, 5)
  })

  it("clips HDR highlights and negative values to the PNG range", async () => {
    const render = await deepLayer(32, [2, -0.25])
    const png = await readFile((await render()).png!)
    const raw = inflateSync(png.subarray(41, 41 + png.readUInt32BE(33)))
    expect([raw.readUInt16BE(1), raw.readUInt16BE(9)]).toEqual([65535, 0])
  })

  it("go to Painter as colour fills; a flat shape stays pixels", async () => {
    const size = 8
    const plane = (width: number, height: number, rgba: (x: number, y: number) => number[]) => {
      const data = new Uint8ClampedArray(width * height * 4)
      for (let y = 0; y < height; y += 1) for (let x = 0; x < width; x += 1) data.set(rgba(x, y), (y * width + x) * 4)
      return { width, height, data }
    }
    const directory = await mkdtemp(path.join(os.tmpdir(), "pt-bridge-flat-"))
    const psd = path.join(directory, "flat.psd")
    await writeFile(psd, writePsdBuffer({
      width: size, height: size, children: [
        { id: 1, name: "Paint", top: 0, left: 0, imageData: plane(size, size, x => (x < 4 ? [255, 0, 0, 255] : [0, 0, 255, 255])) },
        // A flat shape with a soft edge, as CSP saves one: one colour, alpha varies.
        { id: 2, name: "Blob", top: 2, left: 2, imageData: plane(4, 4, x => [40, 90, 200, x === 0 ? 128 : 255]) },
        { id: 3, name: "Fill", top: 0, left: 0, imageData: plane(size, size, () => [10, 20, 30, 255]) },
      ],
    }, { generateThumbnail: false, noBackground: true }))
    const document = await readPhotoshopDocument(psd)
    const render = (name: string) => renderPhotoshopTransfer(document, document.nodes.find(node => node.name === name)!, directory, [])

    const fill = (await render("Fill"))!
    expect(fill.color).toEqual([10 / 255, 20 / 255, 30 / 255])
    expect([fill.png, fill.mask_png]).toEqual([null, null])

    const blob = (await render("Blob"))!
    expect(blob.color).toBeUndefined()
    expect(blob.png).not.toBeNull()

    const paint = (await render("Paint"))!
    expect(paint.color).toBeUndefined()
    expect(paint.png).not.toBeNull()
  })
})

function pixel8(png: Uint8Array, x: number, y: number): number[] {
  const view = new DataView(png.buffer, png.byteOffset)
  const width = view.getUint32(16)
  const chunks: Uint8Array[] = []
  for (let offset = 8; offset < png.length;) {
    const length = view.getUint32(offset)
    const type = String.fromCharCode(...png.subarray(offset + 4, offset + 8))
    if (type === "IDAT") chunks.push(png.subarray(offset + 8, offset + 8 + length))
    offset += length + 12
  }
  const raw = inflateSync(Buffer.concat(chunks))
  const channels = png[25] === 6 ? 4 : 1
  const start = y * (width * channels + 1) + 1 + x * channels
  return Array.from(raw.subarray(start, start + channels))
}
