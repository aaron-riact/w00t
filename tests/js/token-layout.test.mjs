import { test } from "node:test";
import assert from "node:assert";
import { tokenLayout } from "../../petri/static/token-layout.js";

const R = 25;   // the region a 28px place gives its tokens

test("tokenLayout: tokens stay inside the place, age ring included, and never touch", () => {
  for (let n = 1; n <= 4; n++) {
    const spots = tokenLayout(n, R);
    assert.equal(spots.length, n);
    for (const t of spots) assert.ok(Math.hypot(t.x, t.y) + t.r + 2.5 <= R + 1e-9, `n=${n} spills`);
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
      const a = spots[i], b = spots[j];
      assert.ok(Math.hypot(a.x - b.x, a.y - b.y) >= a.r + b.r + 2 - 1e-9, `n=${n} overlaps`);
    }
  }
});

test("tokenLayout: a lone token is drawn big; more tokens, smaller", () => {
  const r = (n) => tokenLayout(n, R)[0].r;
  assert.equal(r(1), 15);                      // was 9
  assert.ok(r(2) > 10 && r(2) < r(1));         // was 9, touching
  assert.ok(r(3) < r(2) && r(4) < r(3));
  assert.ok(r(4) > 8.5);                       // the tightest still reads
});

test("tokenLayout: nothing to place, nothing placed", () => {
  assert.deepEqual(tokenLayout(0, R), []);
});
