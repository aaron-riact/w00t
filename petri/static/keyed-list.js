// Diff-based list rendering — creates a row only for a brand new item.
// Existing rows are updated in place without touching their buttons, so
// nothing flickers; a row whose item is gone is removed, every time.
//
// `ul.children` is live: removing from it while walking it skips the row
// after each one removed — so the walk is over a copy.
export function renderKeyedList(ul, items, getId, createItem, updateItem) {
  const ids = new Set(items.map(getId));
  for (const li of [...ul.children]) {
    if (!ids.has(li.dataset.listId)) li.remove();
  }
  let prev = null;
  for (const item of items) {
    const id = getId(item);
    let li = [...ul.children].find(c => c.dataset.listId === id);
    if (!li) {
      li = ul.ownerDocument.createElement("li");
      li.dataset.listId = id;
      createItem(li, item);
      if (prev) prev.after(li); else ul.prepend(li);
    } else {
      updateItem(li, item);
    }
    prev = li;
  }
}
