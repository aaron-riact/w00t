import { test } from "node:test";
import assert from "node:assert";
import { setAttrIfChanged } from "../../petri/static/set-attr.js";

// Minimal element stub recording the attributes actually written.
function makeEl() {
  const attrs = new Map();
  return {
    attrs,
    _writes: 0,
    setAttribute(name, value) {
      this.attrs.set(name, value);
      this._writes++;
    },
  };
}

test("setAttrIfChanged writes on first call", () => {
  const el = makeEl();
  assert.equal(setAttrIfChanged(el, "x", 5), true);
  assert.equal(el.attrs.get("x"), 5);
  assert.equal(el._writes, 1);
});

test("setAttrIfChanged skips identical subsequent writes", () => {
  const el = makeEl();
  setAttrIfChanged(el, "x", 5);
  assert.equal(setAttrIfChanged(el, "x", 5), false);
  assert.equal(el._writes, 1);
});

test("setAttrIfChanged writes on a real change", () => {
  const el = makeEl();
  setAttrIfChanged(el, "x", 5);
  assert.equal(setAttrIfChanged(el, "x", 6), true);
  assert.equal(el.attrs.get("x"), 6);
  assert.equal(el._writes, 2);
});

test("setAttrIfChanged keys by attribute, not just element", () => {
  const el = makeEl();
  setAttrIfChanged(el, "x", 5);
  setAttrIfChanged(el, "y", 5);
  assert.equal(el._writes, 2);
});

test("setAttrIfChanged distinguishes unchanged value across distinct elements", () => {
  const a = makeEl();
  const b = makeEl();
  setAttrIfChanged(a, "x", 7);
  assert.equal(setAttrIfChanged(b, "x", 7), true);
  assert.equal(b._writes, 1);
});

test("setAttrIfChanged compares strict values (numbers vs strings)", () => {
  const el = makeEl();
  setAttrIfChanged(el, "x", 5);
  // A different type is a change; setAttribute stringifies to "5".
  assert.equal(setAttrIfChanged(el, "x", "5"), true);
  assert.equal(el.attrs.get("x"), "5");
});
