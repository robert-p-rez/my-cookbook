const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(path.join(__dirname, "../docs/javascripts/uploads.js"), "utf8");
const draftUrl = "/admin/api/submissions/sample/recipe.md";

// Exercise the browser entry point with only the DOM and API surface it uses.
class Element {
  constructor(tag) {
    this.tag = tag;
    this.dataset = {};
    this.children = [];
    this.textContent = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener() {}
  *descendants() {
    for (const child of this.children) {
      if (!(child instanceof Element)) continue;
      yield child;
      yield* child.descendants();
    }
  }
}

async function review(generation) {
  const root = new Element("div");
  root.dataset.mode = "admin";
  const queue = new Element("div");
  const panels = {
    "[data-auth-panel]": new Element("section"),
    "[data-private-panel]": new Element("section"),
    "[data-review-queue]": queue,
  };
  root.querySelector = (selector) => panels[selector] || null;
  root.querySelectorAll = () => [];
  const submission = {
    id: "sample", title: "Pie", uploaded_at: "2026-01-01", source_url: "https://example.com/pie",
    ...(generation === undefined ? {} : { generation }),
  };
  const responses = {
    "/admin/api/session": { authenticated: true },
    "/admin/api/submissions": { submissions: [submission] },
  };
  vm.runInNewContext(script, {
    document: { querySelector: () => root, createElement: (tag) => new Element(tag) },
    fetch: async (url) => ({ ok: true, json: async () => responses[url] }),
  });
  await new Promise(setImmediate);
  assert.equal(queue.children[0]?.tag, "article", "submission rendered");
  return [...queue.descendants()];
}

for (const status of ["queued", "processing", "failed"]) {
  test(`shows ${status} draft status without a download`, async () => {
    const nodes = await review({ status });
    assert.ok(nodes.some((node) => /markdown draft/i.test(node.textContent) && node.textContent.includes(status)));
    assert.deepEqual(nodes.filter((node) => node.tag === "a").map((node) => node.href), ["https://example.com/pie"]);
  });
}

test("ready draft offers a private Markdown download", async () => {
  const nodes = await review({ status: "ready", url: draftUrl });
  const link = nodes.find((node) => node.tag === "a" && node.href === draftUrl);
  assert.match(link?.textContent || "", /download markdown draft/i);
  assert.equal(link.download, "recipe.md");
});

test("a ready draft cannot link outside its private submission endpoint", async () => {
  for (const url of [undefined, "https://example.com/recipe.md", "/admin/api/submissions/another/recipe.md"]) {
    const nodes = await review({ status: "ready", url });
    assert.deepEqual(nodes.filter((node) => node.tag === "a").map((node) => node.href), ["https://example.com/pie"]);
  }
});

test("legacy submission keeps the original review controls without a draft notice", async () => {
  const nodes = await review();
  assert.ok(nodes.some((node) => node.tag === "button" && node.textContent === "Delete submission"));
  assert.deepEqual(nodes.filter((node) => node.tag === "a").map((node) => node.href), ["https://example.com/pie"]);
  assert.ok(!nodes.some((node) => /markdown/i.test(node.textContent)));
});
