import assert from "node:assert/strict";
import { test } from "node:test";

import imports from "../../src/serve/static/detect-import.js";

function harness(fetchFile) {
  const elements = new Map();
  const document = { getElementById(id) {
    if (!elements.has(id)) {
      elements.set(id, { value: "", textContent: "", files: [], hidden: false, disabled: false,
        attributes: {}, handlers: {},
        addEventListener(name, handler) { this.handlers[name] = handler; },
        setAttribute(name, value) { this.attributes[name] = value; },
        querySelector() { return { value: "test-csrf" }; },
        fire(name, event = {}) { return this.handlers[name](event); }
      });
    }
    return elements.get(id);
  } };
  class FormData {
    fields = [];
    append(name, value) { this.fields.push([name, value]); }
  }
  imports.mount(document, fetchFile, FormData, AbortController);
  const get = (id) => document.getElementById(id);
  const choose = (name = "input.csv") => {
    get("detect-csv").files = [{ name }];
    return get("detect-csv").fire("change");
  };
  return { get, choose };
}

const counts = (total, usable = total, skipped = total - usable) => ({
  ok: true, json: async () => ({ total_records: total, usable_records: usable, skipped_records: skipped })
});

test("file preview shows usable counts and defaults to all, then slider selects a sample", async () => {
  let request;
  const { get, choose } = harness(async (url, options) => { request = { url, options }; return counts(5075, 5073); });
  await choose();
  assert.equal(request.url, "/api/detections/import/preview");
  assert.equal(request.options.body.fields.find(([name]) => name === "csrf")[1], "test-csrf");
  assert.equal(get("detect-sample-range").max, "5073");
  assert.equal(get("detect-sample-size").value, "5073");
  assert.equal(get("detect-new-csv").disabled, false);
  assert.equal(get("detect-import-preview").hidden, false);
  assert.match(get("detect-sample-summary").textContent, /Scan all/);
  get("detect-sample-range").value = "100";
  get("detect-sample-range").fire("input");
  assert.equal(get("detect-sample-size").value, "100");
  assert.match(get("detect-sample-summary").textContent, /Random sample: 100/);
  assert.match(get("detect-new-csv").textContent, /random sample of 100/);
  get("detect-sample-range").value = "1";
  get("detect-sample-range").fire("input");
  assert.match(get("detect-sample-summary").textContent, /<0.1%/);
});

test("exact number stays synchronized and invalid sizes block submission", async () => {
  const { get, choose } = harness(async () => counts(1000));
  await choose();
  get("detect-sample-size").value = "25";
  get("detect-sample-size").fire("input");
  assert.equal(get("detect-sample-range").value, "25");
  for (const invalid of ["", "0", "-1", "1001", "3.5"]) {
    get("detect-sample-size").value = invalid;
    get("detect-sample-size").fire("input");
    assert.equal(get("detect-new-csv").disabled, true);
    let prevented = false;
    get("detect-import-form").fire("submit", { preventDefault() { prevented = true; } });
    assert.equal(prevented, true);
  }
  get("detect-sample-size").value = "1000";
  get("detect-sample-size").fire("input");
  assert.equal(get("detect-new-csv").disabled, false);
  assert.match(get("detect-sample-summary").textContent, /Scan all/);
});

test("a slow older preview cannot overwrite the newly selected file", async () => {
  const responses = [];
  const { get, choose } = harness((_url, options) => new Promise(resolve => responses.push({ resolve, options })));
  const first = choose("old.csv");
  assert.equal(get("detect-new-csv").disabled, true);
  const second = choose("new.csv");
  assert.equal(responses[0].options.signal.aborted, true);
  responses[1].resolve(counts(20));
  await second;
  get("detect-sample-range").value = "5";
  get("detect-sample-range").fire("input");
  responses[0].resolve(counts(5000));
  await first;
  assert.equal(get("detect-sample-range").max, "20");
  assert.equal(get("detect-sample-size").value, "5");
});

test("unreadable files show the error and cannot be imported", async () => {
  const { get, choose } = harness(async () => ({ ok: false, json: async () => ({ error: "The CSV needs a repo column" }) }));
  await choose();
  assert.match(get("detect-import-status").textContent, /repo column/);
  assert.equal(get("detect-import-preview").hidden, true);
  assert.equal(get("detect-new-csv").disabled, true);
});

test("clearing a file cancels pending preview and resets the loading state", async () => {
  let resolve;
  const { get, choose } = harness(() => new Promise(done => { resolve = done; }));
  const pending = choose();
  get("detect-csv").files = [];
  await get("detect-csv").fire("change");
  assert.equal(get("detect-import-form").attributes["aria-busy"], "false");
  assert.equal(get("detect-sample-size").disabled, true);
  resolve(counts(100));
  await pending;
  assert.equal(get("detect-import-preview").hidden, true);
});
