import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const moduleText = await readFile(new URL("../building-blocks/guidellm-benchmark/ui/guidellm.js", import.meta.url));
const { inputs, view } = await import("data:text/javascript;base64," + moduleText.toString("base64"));
const sweepsText = await readFile(new URL("../ui/guidellm.js", import.meta.url));
const { view: sweepView } = await import("data:text/javascript;base64," + sweepsText.toString("base64"));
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

const workload = (number, isl, mc, tokens, ttft) => ({
  point: number, isl, osl: 64, mc, counts: { successful: 4 },
  measurements: [{ tokens_per_second: tokens, time_to_first_token_ms: ttft }],
});

test("root plot switches axes and holds the other workload settings fixed", () => {
  const files = [file([
    workload(1, 256, 1, 310, 20), workload(2, 1024, 1, 960, 40), workload(3, 2048, 1, 1550, 70),
    workload(4, 1024, 4, 2230, 50), workload(5, 1024, 8, 3400, 66),
  ]), pointFile("bench_3")];
  const defaultView = sweepView({ files });
  const plot = defaultView.body.stack.children[0].plot;
  assert.equal(plot.y, "Total tokens/s");
  assert.deepEqual(plot.series, [{ label: "ISL 1024 · OSL 64", points: [[1, 960], [4, 2230], [8, 3400]] }]);
  const changed = sweepView({ files, params: { x: "isl", y: "time_to_first_token_ms" } });
  assert.deepEqual(changed.controls.map(c => c.select.value), ["isl", "time_to_first_token_ms"]);
  assert.deepEqual(changed.body.stack.children[0].plot.series,
    [{ label: "MC 1 · OSL 64", points: [[256, 20], [1024, 40], [2048, 70]] }]);
  assert.equal(changed.body.stack.children[2].table.rows[2].cells.at(-1).href, "run:file/bench_3/reports/benchmarks.json");
});

test("root plot keeps repeat measurements and excludes failed points", () => {
  const files = [file([
    workload(1, 1024, 1, 500, 0), workload(2, 1024, 4, 1900, 0),
    workload(3, 1024, 4, 1910, 0), { ...workload(4, 1024, 8, 8000, 0), status: "failed" },
  ])];
  const plot = sweepView({ files }).body.stack.children[0].plot;
  assert.equal(plot.kind, "scatter");
  assert.deepEqual(plot.series[0].points, [[1, 500], [4, 1900], [4, 1910]]);
  assert.match(sweepView({ files, params: { y: "requests_per_second" } }).body.note.detail, /absent/);
});

test("comparison plots one series per experiment for the selected fixed workload", () => {
  const base = [workload(1, 256, 1, 300, 20), workload(2, 256, 4, 900, 30),
    workload(3, 1024, 1, 1200, 60), workload(4, 1024, 4, 3100, 70)];
  const points = [
    ...base.map(point => ({ ...point, experiment: "stock", seconds: point.point === 4 ? 180 : 60 })),
    ...base.map(point => ({ ...point, experiment: "rebuilt", seconds: point.point === 4 ? 180 : 60,
      status: point.point === 4 ? "failed" : "passed" })),
  ];
  const experiments = [{ name: "stock", status: "passed" }, { name: "rebuilt", status: "partial" }];
  const files = [{ task: "verify", path: inputs[0], text: JSON.stringify({ points, experiments }) }];
  const view = sweepView({ files, params: { workload: "ISL 1024 · OSL 64" } });
  assert.deepEqual(view.controls.map(c => c.select.value), ["mc", "tokens_per_second", "ISL 1024 · OSL 64"]);
  const body = view.body.stack.children;
  assert.deepEqual(body[0].plot.series, [
    { label: "stock", points: [[1, 1200], [4, 3100]] },
    { label: "rebuilt", points: [[1, 1200]] },
  ]);
  assert.equal(body.length, 3);
  const panels = tabs(body);
  assert.deepEqual(Object.keys(panels), ["Measurements", "Experiments"]);
  assert.equal(panels.Measurements.table.rows[0].cells[0].text, "stock");
  const durationColumn = panels.Measurements.table.columns.findIndex(column => column.title === "Duration (s)");
  assert.deepEqual(panels.Measurements.table.rows.map(row => row.cells[durationColumn].value), [60, 180, 60]);
  assert.equal(panels.Experiments.table.rows[1].cells[1].text, "partial");
});
