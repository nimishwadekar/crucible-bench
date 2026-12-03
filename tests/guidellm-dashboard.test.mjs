import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const moduleText = await readFile(new URL("../building-blocks/guidellm-benchmark/ui/guidellm.js", import.meta.url));
const { inputs, view } = await import("data:text/javascript;base64," + moduleText.toString("base64"));
const point = { point: 1, isl: 256, osl: 128, mc: 4, counts: { successful: 6, incomplete: 1, errored: 0 },
  measurements: [{ output_tokens_per_second: 84.5, time_to_first_token_ms: 0 }],
  truncated: false, raw_bytes: 34, preview: '{"benchmarks":[{"requests":[]}]}' };
const file = (points, task = "verify") => ({ task, path: inputs[0], text: JSON.stringify({ points }) });
const pointFile = task => ({ task, path: "reports/point.json", text: "{}" });
const render = files => view({ files }).body.stack.children;
const tabs = body => Object.fromEntries(body.at(-1).tabs.tabs.map(t => [t.label, t.body]));

test("scalar shows native JSON immediately and preserves measured zeros", () => {
  assert.deepEqual(inputs, ["exports/dashboard.json", "reports/point.json"]);
  const body = render([file([point]), pointFile("bench")]);
  const panels = tabs(body);
  assert.equal(Object.keys(panels)[0], "GuideLLM JSON");
  assert.ok(panels["GuideLLM JSON"].markdown.text.includes(point.preview));
  assert.match(panels["GuideLLM JSON"].markdown.text, /run:file\/bench\/reports\/benchmarks\.json/);
  const row = panels.Measurements.stack.children[1].table.rows[0];
  assert.deepEqual(row.cells.slice(4, 6).map(c => c.value), [84.5, 0]);
});

test("sweep separates repeated settings, multiple native benchmarks and a truncated point", () => {
  const other = { ...point, point: 2, measurements: [{}, {}], truncated: true };
  const body = render([file([point, other]), pointFile("bench"), pointFile("bench_2")]);
  assert.deepEqual(body[0].stats.items.map(i => i.value), ["2", "12", "2", "0"]);
  const panels = tabs(body);
  assert.equal(Object.keys(panels)[0], "Measurements");
  const rows = panels.Measurements.stack.children[1].table.rows;
  assert.equal(rows.length, 3);
  assert.equal(rows[2].cells[4].value, 2);
  assert.deepEqual(rows[2].cells[5], { text: "—" });
  const jsonRows = panels["GuideLLM JSON"].stack.children[1].table.rows;
  assert.equal(jsonRows.length, 2);
  assert.notEqual(jsonRows[0].id, jsonRows[1].id);
  assert.match(jsonRows[1].detail, /JSON preview \(truncated\)/);
  assert.match(jsonRows[1].cells.at(-1).href, /bench_2\/reports\/benchmarks\.json$/);
});

test("parent opens the called child's archive and missing or damaged captures explain the empty pane", () => {
  const malformed = { task: "bad", path: inputs[0], text: "{" };
  for (const files of [[], [malformed], [file([])], [file([{ ...point, measurements: null }])]]) {
    assert.ok(render(files)[0].note.headline);
  }
  assert.match(render([pointFile("bench")])[0].note.detail, /Individual point reports/);
  assert.match(tabs(render([file([point])]))["GuideLLM JSON"].markdown.text, /run:file\/verify\/exports\/sweep\.zip/);
  const body = render([malformed, file([point], "guidellm")]);
  assert.ok(body[0].note.detail.includes("bad"));
  const json = tabs(body)["GuideLLM JSON"].markdown.text;
  assert.match(json, /run:file\/guidellm\/exports\/sweep\.zip/);
  assert.match(json, /points\/0001\/benchmarks\.json/);
});
