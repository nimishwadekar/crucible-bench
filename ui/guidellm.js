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
    const measurements = point.measurements.length ? point.measurements : [null];
    measurements.forEach((metrics, benchmark) => {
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

function table(groups, metric, pointTasks, comparison) {
  const showDuration = comparison && groups.every(([, group]) => group.every(({ point }) => Number.isSafeInteger(point.seconds)));
  const columns = ["ISL", "OSL", "MC", ...(showDuration ? ["Duration (s)"] : []), metric.label, "Report"]
    .map((title, i, names) => ({ id: `column-${i}`, title, kind: i < names.length - 1 ? "number" : "text" }));
  if (comparison) columns.unshift({ id: "experiment", title: "Experiment", kind: "text" });
  const rows = groups.flatMap(([, group]) => group.map(({ point, benchmark, metrics }) => {
    const task = point.point === 1 ? "bench" : `bench_${point.point}`;
    const values = [point.isl, point.osl, point.mc, ...(showDuration ? [point.seconds] : []), metrics[metric.value]];
    return {
      id: `${point.experiment ?? ""}-${point.point}-${benchmark}`,
      cells: [
        ...(comparison ? [{ text: point.experiment }] : []),
        ...values.map(value => ({ value, text: String(Number(value.toPrecision(6))) })),
        comparison
          ? { text: "Raw reports ZIP", href: "run:file/verify/exports/sweep.zip" }
          : pointTasks.has(task)
          ? { text: "Full JSON", href: `run:file/${task}/reports/benchmarks.json` }
          : { text: "Summary JSON", href: "run:file/verify/exports/dashboard.json" },
      ],
    };
  }));
  return { table: { id: "sweep-points", columns, rows } };
}

function experimentsTable(experiments) {
  const columns = [
    { id: "name", title: "Experiment", kind: "text" },
    { id: "status", title: "Status", kind: "text" },
    { id: "reason", title: "Details", kind: "text" },
  ];
  const rows = experiments.map(experiment => ({
    id: experiment.name,
    cells: [
      { text: experiment.name },
      { text: experiment.status.replaceAll("_", " ") },
      { text: [experiment.redeployed ? `Redeployed after OOM · ${experiment.memory_limit_gib} GiB host-memory limit` : null,
        experiment.reason ?? experiment.image].filter(Boolean).join(" · ") },
    ],
  }));
  return { table: { id: "experiments", columns, rows } };
}

export function view({ files, params = {} }) {
  const title = "GuideLLM sweeps";
  const dashboard = files.find(file => file.task === "verify" && file.path === inputs[0]);
  if (!dashboard) {
    return { title, body: note("Waiting for benchmark results", "The plots appear when verification exports the sweep.") };
  }
  let points, experiments;
  try {
    ({ points, experiments } = JSON.parse(dashboard.text));
    if (!Array.isArray(points)) throw new Error();
  } catch {
    return { title, body: note("Could not read benchmark results", "Check verify/exports/dashboard.json in Files.") };
  }
  const comparison = Array.isArray(experiments);
  const measuredPoint = point => point?.status !== "failed" && point?.counts?.successful > 0;
  points = points.filter(point => (comparison || measuredPoint(point))
    && [point?.point, point?.isl, point?.osl, point?.mc].every(n => Number.isSafeInteger(n) && n > 0)
    && Array.isArray(point.measurements) && (!comparison || typeof point.experiment === "string"));
  const mcGroups = sweepGroups(points, "mc");
  const axis = axes.find(option => option.value === params.x) ?? axes[mcGroups.length ? 0 : 1];
  let groups = axis.value === "mc" ? mcGroups : sweepGroups(points, axis.value);
  const metric = metrics.find(option => option.value === params.y) ?? metrics[0];
  const controls = [control("x", "X axis", axis.value, axes.map(({ value, label }) => ({ value, label }))),
    control("y", "Y axis", metric.value, metrics)];
  if (comparison && groups.length) {
    const active = groups.find(([label]) => label === params.workload) ?? groups[0];
    if (groups.length > 1) {
      controls.push(control("workload", "Fixed workload", active[0],
        groups.map(([label]) => ({ value: label, label }))));
    }
    groups = experiments.map(({ name }) => [name, active[1].filter(({ point }) => point.experiment === name)]);
  }
  const measured = groups.map(([label, group]) => [label, group.filter(row => {
    const value = row.metrics?.[metric.value];
    return measuredPoint(row.point) && Number.isFinite(value) && value >= 0 && value <= 1e15;
  }).sort((a, b) => a.point[axis.value] - b.point[axis.value])]).filter(([, group]) => group.length);
  if (!measured.length) {
    const detail = groups.length
      ? "The selected metric is absent from this run. Choose another Y axis."
      : (axis.value === "mc"
        ? "Record at least two MC values with the same ISL and OSL."
        : "Record at least two ISL values with the same MC and OSL.");
    const message = note("No points to plot", detail);
    return { title, controls, body: comparison
      ? { stack: { children: [message, experimentsTable(experiments)] } }
      : message };
  }
  const series = measured.map(([label, group]) => ({
    label,
    points: group.map(row => [row.point[axis.value], row.metrics[metric.value]]),
  }));
  const repeats = series.some(group => new Set(group.points.map(([x]) => x)).size < group.points.length);
  const plot = { plot: { kind: repeats ? "scatter" : "line", x: axis.title, y: metric.label, series } };
  const pointTasks = new Set(files.filter(file => file.path === inputs[1]).map(file => file.task));
  const measurements = table(measured, metric, pointTasks, comparison);
  const details = comparison ? {
    tabs: { id: "comparison-details", tabs: [
      { label: "Measurements", body: measurements },
      { label: "Experiments", body: experimentsTable(experiments) },
    ] },
  } : measurements;
  return {
    title,
    controls,
    body: { stack: { children: [
      plot,
      { text: { text: metric.value === "tokens_per_second"
        ? "Input and output tokens per second from successful requests."
        : "GuideLLM measurements for successful requests." } },
      details,
    ] } },
  };
}
