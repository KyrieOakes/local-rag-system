// Search only visible text nodes. Never inject markup from a document or a query.
export function locate(root, focus, raw) {
  if (!root || !focus.quote) return;
  const needle = focus.quote.replace(/\s/g, "");
  if (!needle) return;
  const nodes = [];
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let text = "";
  while (walk.nextNode()) {
    const node = walk.currentNode;
    const part = node.data.replace(/\s/g, "");
    if (part) nodes.push({ start: text.length, end: text.length + part.length, node });
    text += part;
  }
  let index = text.indexOf(needle);
  if (index < 0) return;
  if (Number.isInteger(focus.offset)) {
    const prefix = Array.from(raw).slice(0, focus.offset).join("").replace(/\s/g, "");
    const skip = prefix.split(needle).length - 1;
    for (let i = 0; i < skip; i++) {
      const next = text.indexOf(needle, index + needle.length);
      if (next < 0) break;
      index = next;
    }
  }
  function position(n, last) {
    const { node, start } = nodes.find(item => item.start <= n && item.end > n);
    let seen = start;
    for (let i = 0; i < node.length; i++) {
      if (!/\s/.test(node.data[i]) && seen++ === n) return [node, i + Number(last)];
    }
  }
  const range = new Range();
  range.setStart(...position(index, false));
  range.setEnd(...position(index + needle.length - 1, true));
  const mark = range.startContainer.parentElement;
  if (globalThis.Highlight && CSS.highlights) CSS.highlights.set("rag-focus", new Highlight(range));
  else mark.classList.add("located");
  const frame = requestAnimationFrame(() => {
    const delta = range.getBoundingClientRect().top - root.getBoundingClientRect().top;
    root.scrollTop += delta - root.clientHeight / 3;
  });
  return () => {
    cancelAnimationFrame(frame);
    CSS.highlights?.delete("rag-focus");
    mark.classList.remove("located");
  };
}
