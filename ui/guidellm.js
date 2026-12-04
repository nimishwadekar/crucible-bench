export const inputs = ["exports/dashboard.json", "reports/point.json"];

const axes = [
  { value: "mc", label: "MC", title: "Maximum concurrency (MC)" },
  { value: "isl", label: "ISL", title: "Input sequence length (ISL)" },
];

const metrics = [
  { value: "tokens_per_second", label: "Total tokens/s" },
  { value: "output_tokens_per_second", label: "Output tokens/s" },
  { value: "requests_per_second", label: "Requests/s" },
  { value: "time_to_first_token_ms", label: "Mean TTFT (ms)" },
  { value: "request_latency", label: "Mean request latency (s)" },
];

function note(headline, detail) {
  return { note: { headline, detail } };
}

function control(id, label, value, options) {
  return { select: { id, label, value, options } };
}

function sweepGroups(points, axis) {
  const fixedAxis = axis === "mc" ? "isl" : "mc";
  const groups = new Map();
  const multipleBenchmarks = points.some(point => point.measurements.length > 1);
  for (const point of points) {
    point.measurements.forEach((metrics, benchmark) => {
      const label = `${fixedAxis.toUpperCase()} ${point[fixedAxis]} · OSL ${point.osl}`
        + (multipleBenchmarks ? ` · Benchmark ${benchmark + 1}` : "");
      const group = groups.get(label) ?? [];
      group.push({ point, benchmark, metrics });
      groups.set(label, group);
    });
  }
  // A sweep varies x while all other workload settings stay fixed.
  return [...groups].filter(([, group]) => new Set(group.map(row => row.point[axis])).size >= 2);
}

function table(groups, metric, pointTasks) {
  const columns = ["ISL", "OSL", "MC", metric.label, "Report"]
    .map((title, i) => ({ id: `column-${i}`, title, kind: i < 4 ? "number" : "text" }));
  const rows = groups.flatMap(([, group]) => group.map(({ point, benchmark, metrics }) => {
    const task = point.point === 1 ? "bench" : `bench_${point.point}`;
    const values = [point.isl, point.osl, point.mc, metrics[metric.value]];
    return {
      id: `${point.point}-${benchmark}`,
      cells: [
        ...values.map(value => ({ value, text: String(Number(value.toPrecision(6))) })),
        pointTasks.has(task)
          ? { text: "Full JSON", href: `run:file/${task}/reports/benchmarks.json` }
          : { text: "Summary JSON", href: "run:file/verify/exports/dashboard.json" },
      ],
    };
  }));
  return { table: { id: "sweep-points", columns, rows } };
}

export function view({ files, params = {} }) {
  const title = "GuideLLM sweeps";
  const dashboard = files.find(file => file.task === "verify" && file.path === inputs[0]);
  if (!dashboard) {
    return { title, body: note("Waiting for benchmark results", "The plots appear when verification exports the sweep.") };
  }
  let points;
  try {
    points = JSON.parse(dashboard.text).points;
    if (!Array.isArray(points)) throw new Error();
  } catch {
    return { title, body: note("Could not read benchmark results", "Check verify/exports/dashboard.json in Files.") };
  }
  points = points.filter(point => point?.status !== "failed" && point?.counts?.successful > 0
    && [point.point, point.isl, point.osl, point.mc].every(n => Number.isSafeInteger(n) && n > 0)
    && Array.isArray(point.measurements));
  const mcGroups = sweepGroups(points, "mc");
  const axis = axes.find(option => option.value === params.x) ?? axes[mcGroups.length ? 0 : 1];
  const groups = axis.value === "mc" ? mcGroups : sweepGroups(points, axis.value);
  const metric = metrics.find(option => option.value === params.y) ?? metrics[0];
  const controls = [control("x", "X axis", axis.value, axes.map(({ value, label }) => ({ value, label }))),
    control("y", "Y axis", metric.value, metrics)];
  const measured = groups.map(([label, group]) => [label, group.filter(row => {
    const value = row.metrics?.[metric.value];
    return Number.isFinite(value) && value >= 0 && value <= 1e15;
  }).sort((a, b) => a.point[axis.value] - b.point[axis.value])]).filter(([, group]) => group.length);
  if (!measured.length) {
    const detail = groups.length
      ? "The selected metric is absent from this run. Choose another Y axis."
      : (axis.value === "mc"
        ? "Record at least two MC values with the same ISL and OSL."
        : "Record at least two ISL values with the same MC and OSL.");
    return { title, controls, body: note("No points to plot", detail) };
  }
  const series = measured.map(([label, group]) => ({
    label,
    points: group.map(row => [row.point[axis.value], row.metrics[metric.value]]),
  }));
  const repeats = series.some(group => new Set(group.points.map(([x]) => x)).size < group.points.length);
  const plot = { plot: { kind: repeats ? "scatter" : "line", x: axis.title, y: metric.label, series } };
  const pointTasks = new Set(files.filter(file => file.path === inputs[1]).map(file => file.task));
  return {
    title,
    controls,
    body: { stack: { children: [
      plot,
      { text: { text: metric.value === "tokens_per_second"
        ? "Input and output tokens per second from successful requests."
        : "GuideLLM measurements for successful requests." } },
      table(measured, metric, pointTasks),
    ] } },
  };
}
