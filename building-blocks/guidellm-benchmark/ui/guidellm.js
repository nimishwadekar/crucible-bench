export const inputs = ["exports/dashboard.json", "reports/point.json"];

const title = "GuideLLM benchmark";
const axes = ["ISL", "OSL", "MC"];
const metrics = [
  ["output_tokens_per_second", "Output tok/s"],
  ["time_to_first_token_ms", "TTFT (ms)"],
];

function numberCell(value) {
  if (!Number.isFinite(value) || Math.abs(value) > 1e15) return { text: "—" };
  const text = Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(5)));
  return { text, value };
}

function validPoint(point) {
  return point && [point.point, point.isl, point.osl, point.mc].every(n => Number.isInteger(n) && n > 0)
    && ["successful", "incomplete", "errored"].every(k => Number.isSafeInteger(point.counts?.[k]))
    && Array.isArray(point.measurements) && point.measurements.length > 0
    && point.measurements.every(m => m && typeof m === "object")
    && typeof point.preview === "string" && typeof point.truncated === "boolean"
    && Number.isSafeInteger(point.raw_bytes);
}

function sourceFile(task, point, pointTasks) {
  const bench = point === 1 ? "bench" : "bench_" + point;
  if (task === "verify" && pointTasks.has(bench)) {
    return { text: "Full JSON", href: "run:file/" + bench + "/reports/benchmarks.json" };
  }
  // A parent calling a child can open files exported by the call task.
  return { text: "Sweep ZIP", href: "run:file/" + task + "/exports/sweep.zip" };
}

function jsonDetail(point, source) {
  const location = source.text === "Sweep ZIP"
    ? " · `points/" + String(point.point).padStart(4, "0") + "/benchmarks.json`" : "";
  const label = point.truncated ? "JSON preview (truncated)" : "Complete JSON";
  return "**" + label + "** · " + point.raw_bytes + " bytes in the original · ["
    + source.text + "](" + source.href + ")" + location + "\n\n```json\n" + point.preview + "\n```";
}

function table(id, labels, rows) {
  const columns = labels.map(([title, kind], i) => ({ id: "c" + i, title, kind }));
  return { table: { id, columns, rows } };
}

export function view({ files }) {
  const pointTasks = new Set(files.filter(f => f.path === "reports/point.json").map(f => f.task));
  const results = [];
  const invalid = [];
  for (const file of files) {
    if (file.path !== inputs[0]) continue;
    try {
      const { points } = JSON.parse(file.text);
      if (!Array.isArray(points) || !points.length || !points.every(validPoint)
          || new Set(points.map(p => p.point)).size !== points.length) throw new Error();
      for (const point of points) results.push({ task: file.task, point });
    } catch {
      invalid.push(file.task);
    }
  }
  const children = [];
  if (invalid.length) children.push({ note: { headline: "Could not read the dashboard output",
    detail: invalid.join(", ") + " · exports/dashboard.json", tone: "warn" } });
  if (!results.length) {
    if (!invalid.length) children.push({ note: { headline: "No verified GuideLLM results yet",
      detail: pointTasks.size ? "Individual point reports are available in Files. The dashboard appears after verification."
        : "This view uses exports/dashboard.json, captured after the benchmark points pass verification." } });
    return { title, body: { stack: { children } } };
  }

  const manyTasks = new Set(results.map(r => r.task)).size > 1;
  const statuses = ["successful", "incomplete", "errored"];
  const items = [{ label: "Workload points", value: String(results.length) }];
  for (const status of statuses) {
    const count = results.reduce((sum, r) => sum + r.point.counts[status], 0);
    items.push({ label: status[0].toUpperCase() + status.slice(1), value: String(count) });
  }
  children.push({ stats: { items } });

  const labels = [["Point", manyTasks ? "text" : "number"], ...axes.map(axis => [axis, "number"])];
  const summaryRows = [];
  const jsonRows = [];
  const hasMultipleBenchmarks = results.some(r => r.point.measurements.length > 1);
  for (const { task, point } of results) {
    const id = task + "/" + point.point;
    const settings = [manyTasks ? { text: task + " / " + point.point } : numberCell(point.point),
      numberCell(point.isl), numberCell(point.osl), numberCell(point.mc)];
    const source = sourceFile(task, point.point, pointTasks);
    const detail = jsonDetail(point, source);
    jsonRows.push({ id, cells: [...settings, ...statuses.map(s => numberCell(point.counts[s])), source], detail });
    point.measurements.forEach((means, i) => {
      const cells = [...settings];
      if (hasMultipleBenchmarks) cells.push(numberCell(i + 1));
      summaryRows.push({ id: id + "/" + (i + 1), cells: [...cells,
        ...metrics.map(([key]) => numberCell(means[key])), source] });
    });
  }
  const summary = { stack: { children: [
    { text: { text: "Mean output tokens per second and mean time to first token for successful requests. A dash means no measurement was available." } },
    table("measurements", [...labels, ...(hasMultipleBenchmarks ? [["Benchmark", "number"]] : []),
      ...metrics.map(([, label]) => [label, "number"]), ["File", "text"]], summaryRows),
  ] } };
  const json = results.length === 1 ? { markdown: { text: jsonRows[0].detail } } : { stack: { children: [
    { text: { text: "Select a workload row to read its GuideLLM JSON." } },
    table("json-points", [...labels, ["Successful", "number"], ["Incomplete", "number"],
      ["Errored", "number"], ["File", "text"]], jsonRows),
  ] } };
  const jsonTab = { label: "GuideLLM JSON", body: json };
  const summaryTab = { label: "Measurements", body: summary };
  children.push({ tabs: { id: "guidellm", tabs: results.length === 1 ? [jsonTab, summaryTab] : [summaryTab, jsonTab] } });
  return { title, body: { stack: { children } } };
}
