import { test } from "node:test";
import assert from "node:assert";
import { renderKeyedList } from "../../petri/static/keyed-list.js";

// Just enough of a <ul> for the list: `children` is one array, mutated in
// place — live, as the DOM's is.
function fakeList() {
  const children = [];
  const make = () => {
    const li = {
      dataset: {},
      remove() { children.splice(children.indexOf(li), 1); },
      after(other) { children.splice(children.indexOf(li) + 1, 0, other); },
    };
    return li;
  };
  return {
    children,
    ownerDocument: { createElement: make },
    prepend(li) { children.unshift(li); },
  };
}

const ids = (ul) => ul.children.map(li => li.dataset.listId);
const render = (ul, keys) => renderKeyedList(ul, keys, k => k, () => {}, () => {});

test("every row whose item is gone is removed, neighbours included", () => {
  const ul = fakeList();
  render(ul, ["a", "b", "c", "d", "e"]);
  render(ul, ["e"]);
  assert.deepEqual(ids(ul), ["e"]);
});

test("rows follow the items' order; a kept row is updated, not rebuilt", () => {
  const ul = fakeList();
  const created = [], updated = [];
  const run = (keys) => renderKeyedList(ul, keys, k => k,
    (li, k) => created.push(k), (li, k) => updated.push(k));
  run(["a", "b"]);
  run(["x", "a", "b", "y"]);
  assert.deepEqual(ids(ul), ["x", "a", "b", "y"]);
  assert.deepEqual(created, ["a", "b", "x", "y"]);
  assert.deepEqual(updated, ["a", "b"]);
});
