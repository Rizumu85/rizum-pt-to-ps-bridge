import { describe, expect, it } from "vitest"

import {
  canReplace,
  clipStackDrop,
  cloneState,
  findNode,
  PAINTER_STACK_TOP,
  replacedTargets,
  toggleReplace,
  indexLayerTrees,
  removeFromHost,
  transferBetweenHosts,
  transferSelection,
  selectLayerIds,
  visibleSourceIds,
  type BridgeState,
  type HostId,
  type LayerNode,
} from "./model"

function layer(host: HostId, id: string, kind: "group" | "layer", children?: LayerNode[]): LayerNode {
  return {
    id: `${host}:${id}`,
    kind,
    name: id,
    ref: { host, externalId: id, kind, name: id, path: id },
    children,
  }
}

function fixture(): BridgeState {
  return {
    photoshop: [
      layer("photoshop", "group", "group", [
        layer("photoshop", "paint", "layer"),
        layer("photoshop", "color", "layer"),
      ]),
      layer("photoshop", "cleanup", "layer"),
    ],
    painter: [
      layer("substance_painter", "maskout", "layer"),
      layer("substance_painter", "working", "group", [
        layer("substance_painter", "recolor", "layer"),
      ]),
    ],
    mappings: [],
  }
}

/**
 * Replays mappings the way Painter and Photoshop insert them at the top level:
 * in mapping order, directly above, directly below, or appended inside a target.
 */
function applied(natives: LayerNode[], mappings: BridgeState["mappings"]): string[] {
  const order = natives.map(node => node.id)
  for (const mapping of mappings) {
    const at = order.indexOf(mapping.targetId)
    order.splice(mapping.placement === "before" ? at : at + 1, 0, mapping.sourceId)
  }
  return order
}

describe("drops into a folder", () => {
  it("land at its top and keep a selection's order", () => {
    const state = fixture()
    state.photoshop.push(layer("photoshop", "extra", "layer"))
    const next = transferSelection(state, new Set(["photoshop:cleanup", "photoshop:extra"]), "substance_painter:working")
    expect(next.painter[1].children?.map(node => node.id)).toEqual([
      "photoshop:cleanup", "photoshop:extra", "substance_painter:recolor",
    ])
  })

  it("order a later drop above an earlier one, as the hosts will insert them", () => {
    const first = transferBetweenHosts(fixture(), "photoshop:cleanup", "substance_painter:working")
    const second = transferBetweenHosts(first, "photoshop:paint", "substance_painter:working")
    expect(second.painter[1].children?.map(node => node.id)).toEqual([
      "photoshop:paint", "photoshop:cleanup", "substance_painter:recolor",
    ])
    // Dropped just above the first staged row, the third must be inserted
    // after it for the folder's top-first inserts to leave it there.
    const third = transferBetweenHosts(second, "photoshop:color", "photoshop:cleanup", "before")
    expect(third.painter[1].children?.map(node => node.id)).toEqual([
      "photoshop:paint", "photoshop:color", "photoshop:cleanup", "substance_painter:recolor",
    ])
    expect(third.mappings.map(mapping => mapping.sourceId)).toEqual([
      "photoshop:cleanup", "photoshop:color", "photoshop:paint",
    ])
  })
})

describe("drops beside a Photoshop clipping stack", () => {
  // Top first: two layers clipped to "base", then an unrelated layer.
  const stack = () => {
    const nodes = [
      layer("photoshop", "shine", "layer"), layer("photoshop", "shade", "layer"),
      layer("photoshop", "base", "layer"), layer("photoshop", "other", "layer"),
    ]
    nodes[0].clipped = nodes[1].clipped = "layer"
    return nodes
  }

  it("go above the whole stack, never between a base and its clipped layers", () => {
    for (const row of ["base", "shade", "shine"]) {
      expect(clipStackDrop(stack(), `photoshop:${row}`, "before")).toEqual({ targetId: "photoshop:shine", placement: "before" })
    }
  })

  it("go below the base when aimed below a clipped layer", () => {
    expect(clipStackDrop(stack(), "photoshop:shine", "after")).toEqual({ targetId: "photoshop:base", placement: "after" })
    expect(clipStackDrop(stack(), "photoshop:base", "after")).toEqual({ targetId: "photoshop:base", placement: "after" })
  })

  it("leave ordinary rows alone", () => {
    expect(clipStackDrop(stack(), "photoshop:other", "before")).toEqual({ targetId: "photoshop:other", placement: "before" })
  })
})

describe("replacing the layer a row was dropped beside", () => {
  const beside = () => transferBetweenHosts(fixture(), "photoshop:cleanup", "substance_painter:maskout", "before")

  it("is a switch on the staged row that names what Apply deletes", () => {
    const staged = beside()
    expect(canReplace(staged, "photoshop:cleanup")).toBe(true)
    expect(replacedTargets(staged).size).toBe(0)
    const replacing = toggleReplace(staged, "photoshop:cleanup")
    expect(replacing.mappings[0].replace).toBe(true)
    const [entry] = [...replacedTargets(replacing).values()]
    expect([entry.target.id, entry.by.map(node => node.id)]).toEqual(["substance_painter:maskout", ["photoshop:cleanup"]])
    expect(toggleReplace(replacing, "photoshop:cleanup").mappings[0].replace).toBe(false)
  })

  it("is forgotten when the row is dropped somewhere else", () => {
    const moved = transferBetweenHosts(toggleReplace(beside(), "photoshop:cleanup"), "photoshop:cleanup", "substance_painter:working")
    expect(moved.mappings[0].replace).toBeUndefined()
  })

  it("never deletes a folder containing another pending insert, in either drop order", () => {
    const folder = "substance_painter:working"
    const child = "substance_painter:recolor"
    const staged = transferBetweenHosts(fixture(), "photoshop:cleanup", folder, "after")
    const inside = transferBetweenHosts(staged, "photoshop:paint", child, "before")
    expect(canReplace(inside, "photoshop:cleanup")).toBe(false)
    const replacing = toggleReplace(staged, "photoshop:cleanup")
    expect(transferBetweenHosts(replacing, "photoshop:paint", folder, "inside")).toBe(replacing)
    expect(transferBetweenHosts(replacing, "photoshop:paint", child, "after")).toBe(replacing)
    expect(transferBetweenHosts(replacing, "photoshop:paint", folder, "before").mappings).toHaveLength(2)
    expect(transferBetweenHosts(replacing, "photoshop:cleanup", folder, "inside").mappings[0].replace).toBeUndefined()
  })

  it("is not offered inside a folder, on a locked layer, or on a clipping stack", () => {
    const inside = transferBetweenHosts(fixture(), "photoshop:cleanup", "substance_painter:working")
    expect(canReplace(inside, "photoshop:cleanup")).toBe(false)
    expect(toggleReplace(inside, "photoshop:cleanup")).toBe(inside)

    const state = fixture()
    state.photoshop[1].locked = "Adjustment layer · not supported"
    const locked = transferBetweenHosts(state, "substance_painter:maskout", "photoshop:cleanup", "after")
    expect(canReplace(locked, "substance_painter:maskout")).toBe(false)

    // "cleanup" is the base of a clipping stack: deleting it would hand the
    // clipped layer above it to whatever lies below.
    const clipping = fixture()
    clipping.photoshop.splice(1, 0, { ...layer("photoshop", "shine", "layer"), clipped: "layer" })
    const base = transferBetweenHosts(clipping, "substance_painter:maskout", "photoshop:cleanup", "after")
    expect(canReplace(base, "substance_painter:maskout")).toBe(false)
  })
})

describe("drops beside rows staged by an earlier drop", () => {
  const top = "substance_painter:maskout"
  it.each([
    ["before", "before", ["photoshop:color", "photoshop:paint", top]],
    ["before", "after", ["photoshop:paint", "photoshop:color", top]],
    ["after", "before", [top, "photoshop:color", "photoshop:paint"]],
    ["after", "after", [top, "photoshop:paint", "photoshop:color"]],
  ] as const)("a first drop %s the top layer, then one %s it, apply in the previewed order", (first, second, expected) => {
    const staged = transferBetweenHosts(fixture(), "photoshop:paint", top, first)
    const next = transferBetweenHosts(staged, "photoshop:color", "photoshop:paint", second)
    const previewed = next.painter.map(node => node.id).filter(id => id !== "substance_painter:working")
    expect(previewed).toEqual(expected)
    expect(next.mappings.every(mapping => mapping.targetId === top)).toBe(true)
    expect(applied([findNode(fixture().painter, top)!], next.mappings)).toEqual(expected)
  })

  it("cannot drop inside a staged folder, which the target host does not have yet", () => {
    const staged = transferBetweenHosts(fixture(), "photoshop:group", "substance_painter:maskout", "before")
    expect(transferBetweenHosts(staged, "photoshop:cleanup", "photoshop:group", "inside")).toBe(staged)
  })
})

describe("transferBetweenHosts", () => {
  it("indexes staged nodes by current panel without changing their source identity", () => {
    const state = transferBetweenHosts(fixture(), "photoshop:paint", "substance_painter:working")
    const entry = indexLayerTrees(state).get("photoshop:paint")!
    expect(entry.host).toBe("substance_painter")
    expect(entry.node.ref.host).toBe("photoshop")
    expect(entry.node).toBe(findNode(state.painter, "photoshop:paint"))
  })

  it("keeps an unchanged selection reference on ordinary pickup", () => {
    const ids = new Set(["photoshop:paint", "photoshop:color"])
    expect(selectLayerIds(ids, null, "photoshop:paint", [...ids], {})).toBe(ids)
  })

  it("retargets pending batches without duplicating transfers or changing their order", () => {
    const ids = new Set(["photoshop:paint", "photoshop:color"])
    const staged = transferSelection(fixture(), ids, "substance_painter:working")
    const next = transferSelection(staged, ids, "substance_painter:maskout")
    expect(next.mappings).toHaveLength(2)
    expect(next.mappings.every(mapping => mapping.targetId === "substance_painter:maskout")).toBe(true)
    expect(next.painter.map(node => node.id)).toEqual([
      "substance_painter:maskout", "photoshop:paint", "photoshop:color", "substance_painter:working",
    ])
    expect(next.painter[3].children?.map(node => node.id)).toEqual(["substance_painter:recolor"])
    expect(visibleSourceIds(staged.painter, "photoshop", new Set(["substance_painter:working"]))).toEqual([...ids])
  })

  it("retargets a Painter group as a folder of its layers and keeps its source reference", () => {
    const working = findNode(fixture().painter, "substance_painter:working")!
    const staged = transferBetweenHosts(fixture(), "substance_painter:working", "photoshop:group")
    const next = transferBetweenHosts(staged, "substance_painter:working", "photoshop:cleanup")
    expect(next.mappings).toHaveLength(1)
    expect(next.mappings[0]).toMatchObject({ targetId: "photoshop:cleanup", source: { kind: "group" } })
    const moved = next.photoshop.at(-1)
    expect(moved?.id).toBe("substance_painter:working")
    expect(moved?.kind).toBe("group")
    expect(moved?.children?.map(node => node.id)).toEqual(working.children?.map(node => node.id))
  })

  it("drops a batch above a layer in selection order and records the placement", () => {
    const first = fixture().painter[0].id
    const next = transferSelection(fixture(), new Set(["photoshop:paint", "photoshop:color"]), first, "before")
    expect(next.painter.map(node => node.id).slice(0, 3)).toEqual(["photoshop:paint", "photoshop:color", first])
    expect(next.mappings.map(mapping => mapping.placement)).toEqual(["before", "before"])
  })

  it("cannot transfer away a destination of another pending transfer", () => {
    const staged = transferBetweenHosts(fixture(), "photoshop:paint", "substance_painter:working")
    expect(transferBetweenHosts(staged, "substance_painter:working", "photoshop:cleanup")).toBe(staged)
  })

  it("keeps a multi-layer drop ordered and records one transfer per selected root", () => {
    const next = transferSelection(fixture(), new Set(["photoshop:paint", "photoshop:color"]), "substance_painter:maskout")
    expect(next.painter.map(node => node.id).slice(0, 3)).toEqual([
      "substance_painter:maskout", "photoshop:paint", "photoshop:color",
    ])
    expect(next.mappings).toHaveLength(2)
  })

  it("previews a Photoshop group as the Painter folder of layers Apply creates", () => {
    const next = transferSelection(fixture(), new Set(["photoshop:group", "photoshop:paint"]), "substance_painter:working")
    expect(next.mappings).toHaveLength(1)
    const pending = next.painter[1].children?.[0]
    expect(pending?.kind).toBe("group")
    expect(pending?.children?.map(node => node.id)).toEqual(["photoshop:paint", "photoshop:color"])
  })

  it("never transfers locked Photoshop rows", () => {
    const state = fixture()
    state.photoshop[1].locked = "Adjustment layer · not supported"
    expect(transferBetweenHosts(state, "photoshop:cleanup", "substance_painter:maskout")).toBe(state)
  })

  it("cannot hide a destination that contains pending transfers", () => {
    const mapped = transferBetweenHosts(fixture(), "photoshop:paint", "substance_painter:working")
    expect(removeFromHost(mapped, "substance_painter", "substance_painter:working")).toBe(mapped)
  })

  it("selects ranges, toggles membership, and preserves a selected batch on drag", () => {
    const visible = ["a", "b", "c", "d"]
    const range = selectLayerIds(new Set(["a"]), "a", "c", visible, { range: true })
    expect([...range]).toEqual(["a", "b", "c"])
    expect([...selectLayerIds(range, "a", "b", visible, { toggle: true })]).toEqual(["a", "c"])
    expect(selectLayerIds(range, "a", "b", visible, {})).toEqual(range)
  })

  it("moves a nested Photoshop layer into a Painter group and records intent", () => {
    const original = fixture()
    const next = transferBetweenHosts(original, "photoshop:color", "substance_painter:working")

    expect(next.photoshop[0].children?.map((node) => node.id)).toEqual(["photoshop:paint"])
    // A drop into a folder lands at its top, as in Painter and Photoshop.
    expect(next.painter[1].children?.[0]?.id).toBe("photoshop:color")
    expect(next.mappings[0]).toMatchObject({
      sourceId: "photoshop:color",
      targetId: "substance_painter:working",
      placement: "inside",
      direction: "photoshop_to_painter",
    })
  })

  it("records after placement when the target is a layer", () => {
    const next = transferBetweenHosts(
      fixture(),
      "photoshop:cleanup",
      "substance_painter:maskout",
    )

    expect(next.mappings[0].placement).toBe("after")
    expect(next.painter.map((node) => node.id)).toEqual([
      "substance_painter:maskout",
      "photoshop:cleanup",
      "substance_painter:working",
    ])
  })

  it("does not mutate the current bridge state", () => {
    const original = fixture()
    const snapshot = cloneState(original)
    transferBetweenHosts(original, "photoshop:cleanup", "substance_painter:maskout")

    expect(original).toEqual(snapshot)
  })

  it("moves a Painter layer into Photoshop and records the reverse direction", () => {
    const next = transferBetweenHosts(
      fixture(),
      "substance_painter:recolor",
      "photoshop:group",
    )

    expect(next.painter[1].children).toEqual([])
    expect(next.photoshop[0].children?.[0]?.id).toBe("substance_painter:recolor")
    expect(next.mappings[0]).toMatchObject({
      direction: "painter_to_photoshop",
      sourceId: "substance_painter:recolor",
      targetId: "photoshop:group",
      placement: "inside",
    })
  })

  it("removes a native row from either host without creating a mapping", () => {
    const original = fixture()
    const withoutPhotoshop = removeFromHost(original, "photoshop", "photoshop:cleanup")
    const withoutPainter = removeFromHost(
      withoutPhotoshop,
      "substance_painter",
      "substance_painter:maskout",
    )

    expect(withoutPainter.photoshop.map((node) => node.id)).not.toContain("photoshop:cleanup")
    expect(withoutPainter.painter.map((node) => node.id)).not.toContain(
      "substance_painter:maskout",
    )
    expect(withoutPainter.mappings).toEqual([])
  })
})

describe("an empty Painter texture set", () => {
  const empty = (): BridgeState => ({ ...fixture(), painter: [], mappings: [] })

  it("takes a drop at the top of its stack, and later drops beside it share that place", () => {
    const first = transferSelection(empty(), new Set(["photoshop:cleanup"]), PAINTER_STACK_TOP)
    expect(first.painter.map(node => node.id)).toEqual(["photoshop:cleanup"])
    expect(first.mappings[0]).toMatchObject({ targetId: PAINTER_STACK_TOP, placement: "inside", target: { kind: "stack" } })

    // Below the first row it goes in first; Painter puts each one on top.
    const second = transferBetweenHosts(first, "photoshop:group", "photoshop:cleanup", "after")
    expect(second.painter.map(node => node.id)).toEqual(["photoshop:cleanup", "photoshop:group"])
    expect(second.mappings.map(mapping => [mapping.sourceId, mapping.targetId])).toEqual([
      ["photoshop:group", PAINTER_STACK_TOP],
      ["photoshop:cleanup", PAINTER_STACK_TOP],
    ])
  })

  it("is not a target once the texture set has layers", () => {
    const state = fixture()
    expect(transferSelection(state, new Set(["photoshop:cleanup"]), PAINTER_STACK_TOP)).toBe(state)
  })
})
