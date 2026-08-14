// Write an attribute only when its value actually changed.
//
// The update pass runs on every snapshot, but most of what it writes is
// geometry — node transforms, arc endpoints, group bounds — which only
// changes in edit mode. Re-writing identical attributes is wasted DOM
// work on every tick, so each element remembers the last value written
// and setAttribute only fires on a real change.
//
// The cache is keyed by element and attribute name. An element whose
// geometry is fully rebuilt (build-time) starts with an empty cache, so
// the first update always writes.

const lastWritten = new WeakMap();

export function setAttrIfChanged(el, name, value) {
  let cache = lastWritten.get(el);
  if (!cache) {
    cache = new Map();
    lastWritten.set(el, cache);
  }
  if (cache.get(name) === value) return false;
  cache.set(name, value);
  el.setAttribute(name, value);
  return true;
}
