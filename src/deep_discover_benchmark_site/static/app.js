const NS = "http://www.w3.org/2000/svg";
const COLORS = { ink: "#13201d", zero: "#13201d", partial: "#c8841c", full: "#315eb5", teal: "#0b7169", line: "#d8d6cc", muted: "#60706b" };
const NAMES = {
  "claude-haiku-4-5-20251001": "Claude Haiku 4.5",
  "deepseek-v3-0324": "DeepSeek V3-0324",
  "gemini-2.5-flash-lite": "Gemini 2.5 Flash-Lite",
  "glm-4.7": "GLM-4.7",
  "gpt-4o-mini": "GPT-4o mini",
  "hy3-preview": "Hunyuan 3 Preview",
  "kimi-k2.5": "Kimi K2.5",
  "llama-4-scout-17b-16e-instruct": "Llama 4 Scout",
  "qwen3.5-flash-2026-02-23": "Qwen 3.5 Flash"
};

const modelName = id => NAMES[id] || id;
const percent = value => `${(Number(value) * 100).toFixed(1)}%`;
const signedPP = value => `${Number(value) >= 0 ? "+" : ""}${(Number(value) * 100).toFixed(1)} pp`;
const money = value => `¥${Number(value).toFixed(2)}`;
const svg = (name, attrs = {}) => {
  const node = document.createElementNS(NS, name);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
};
const text = (x, y, value, attrs = {}) => {
  const node = svg("text", {x, y, ...attrs});
  node.textContent = value;
  return node;
};
const clear = node => { while (node.firstChild) node.firstChild.remove(); };

async function fetchJSON(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error?.message || `HTTP ${response.status}`);
  return payload;
}

function metric(label, value) {
  const wrapper = document.createElement("div");
  const dt = document.createElement("dt");
  const dd = document.createElement("dd");
  dt.textContent = label;
  dd.textContent = value;
  wrapper.append(dt, dd);
  return wrapper;
}

function renderHeadline(snapshot) {
  const h = snapshot.headline;
  document.getElementById("snapshot-label").textContent = `${snapshot.protocol_version} · ${snapshot.snapshot_id}`;
  const effect = h.overall_full_vs_zero;
  document.getElementById("hero-answer").textContent =
    `No—not on average. Full knowledge changed semantic match by ${signedPP(effect.paired_match_rate_difference)} (${percent(effect.bootstrap_ci_low)} to ${percent(effect.bootstrap_ci_high)}), while individual models moved in opposite directions.`;
  const grid = document.getElementById("headline-metrics");
  clear(grid);
  [
    ["Models", h.models],
    ["Held-out targets", h.heldout_targets],
    ["Model answers", h.answers.toLocaleString()],
    ["Independent judgments", h.independent_judgments.toLocaleString()],
    ["New API spend", money(h.new_api_spend_cny)]
  ].forEach(([label, value]) => grid.append(metric(label, value)));
  document.getElementById("claim-boundary").textContent = snapshot.claim_boundary;
}

function renderModelChart(snapshot) {
  const container = document.getElementById("model-chart");
  clear(container);
  const byModel = new Map();
  snapshot.models.conditions.forEach(row => {
    if (!byModel.has(row.model_id)) byModel.set(row.model_id, {});
    byModel.get(row.model_id)[row.paper_count] = row;
  });
  const ordered = [...byModel.entries()].sort((a, b) => (b[1][200]?.match_rate || 0) - (a[1][200]?.match_rate || 0));
  const width = 940, left = 190, right = 62, top = 42, rowHeight = 48, height = top + ordered.length * rowHeight + 55;
  const chart = svg("svg", {viewBox: `0 0 ${width} ${height}`, role: "img", "aria-labelledby": "model-chart-title model-chart-desc"});
  const title = svg("title", {id: "model-chart-title"}); title.textContent = "Knowledge utilization across nine models";
  const desc = svg("desc", {id: "model-chart-desc"}); desc.textContent = "Horizontal dot plot of semantic match rates at zero, 160, and 200 visible papers.";
  chart.append(title, desc);
  const x = value => left + Number(value) / 0.9 * (width - left - right);
  [0, .2, .4, .6, .8].forEach(tick => {
    chart.append(svg("line", {x1: x(tick), y1: top - 15, x2: x(tick), y2: height - 35, stroke: COLORS.line, "stroke-width": 1}));
    chart.append(text(x(tick), height - 12, `${tick * 100}%`, {"text-anchor": "middle", fill: COLORS.muted, "font-size": 12}));
  });
  ordered.forEach(([id, cells], index) => {
    const y = top + index * rowHeight + 12;
    chart.append(text(left - 16, y + 4, modelName(id), {"text-anchor": "end", fill: COLORS.ink, "font-size": 13, "font-weight": 650}));
    const values = [cells[0], cells[160], cells[200]].filter(Boolean);
    chart.append(svg("line", {x1: x(values[0].match_rate), y1: y, x2: x(values.at(-1).match_rate), y2: y, stroke: "#b8bcb5", "stroke-width": 2}));
    [[0, COLORS.zero], [160, COLORS.partial], [200, COLORS.full]].forEach(([count, color]) => {
      const row = cells[count]; if (!row) return;
      const circle = svg("circle", {cx: x(row.match_rate), cy: y, r: 6.5, fill: color, stroke: "#fffdf7", "stroke-width": 2});
      const tip = svg("title"); tip.textContent = `${modelName(id)}, ${count} papers: ${percent(row.match_rate)} (95% CI ${percent(row.bootstrap_ci_low)}–${percent(row.bootstrap_ci_high)})`;
      circle.append(tip); chart.append(circle);
    });
  });
  container.append(chart);
}

function statusLabel(status) {
  if (status === "significant_positive_gain") return ["Significant gain", "positive"];
  if (status === "significant_harm") return ["Significant harm", "harm"];
  return ["No detectable gain", "neutral"];
}

function renderLeaderboard(snapshot) {
  const body = document.querySelector("#leaderboard-table tbody");
  clear(body);
  snapshot.models.full_knowledge_ranking.forEach(row => {
    const tr = document.createElement("tr");
    const [label, klass] = statusLabel(row.best_nonzero_gain_status);
    const values = [
      row.full_knowledge_rank,
      modelName(row.model_id),
      row.provider,
      percent(row.zero_knowledge_match_rate),
      percent(row.full_200_match_rate),
      signedPP(row.best_nonzero_gain_vs_zero)
    ];
    values.forEach((value, index) => {
      const td = document.createElement("td");
      td.textContent = value;
      if (index === 1) td.className = "model-name";
      tr.append(td);
    });
    const td = document.createElement("td");
    const chip = document.createElement("span");
    chip.className = `status-chip ${klass}`; chip.textContent = label;
    td.append(chip); tr.append(td); body.append(tr);
  });
}

function lineChart(containerId, rows, xKey, yKey, labeler) {
  const container = document.getElementById(containerId); clear(container);
  const width = 680, height = 300, left = 64, right = 28, top = 28, bottom = 52;
  const chart = svg("svg", {viewBox: `0 0 ${width} ${height}`, role: "img"});
  const max = Math.max(.7, ...rows.map(r => Number(r[yKey]))) + .05;
  const x = i => left + i * (width - left - right) / Math.max(1, rows.length - 1);
  const y = value => top + (max - Number(value)) / max * (height - top - bottom);
  [0, .2, .4, .6].forEach(tick => {
    chart.append(svg("line", {x1: left, y1: y(tick), x2: width - right, y2: y(tick), stroke: COLORS.line}));
    chart.append(text(left - 10, y(tick) + 4, `${tick * 100}%`, {"text-anchor": "end", fill: COLORS.muted, "font-size": 11}));
  });
  const points = rows.map((row, i) => `${x(i)},${y(row[yKey])}`).join(" ");
  chart.append(svg("polyline", {points, fill: "none", stroke: COLORS.teal, "stroke-width": 3}));
  rows.forEach((row, i) => {
    const circle = svg("circle", {cx: x(i), cy: y(row[yKey]), r: 6, fill: COLORS.teal, stroke: "white", "stroke-width": 2});
    const tip = svg("title"); tip.textContent = `${labeler(row)}: ${percent(row[yKey])}`; circle.append(tip);
    chart.append(circle);
    chart.append(text(x(i), height - 20, labeler(row), {"text-anchor": "middle", fill: COLORS.muted, "font-size": 11}));
    chart.append(text(x(i), y(row[yKey]) - 12, percent(row[yKey]), {"text-anchor": "middle", fill: COLORS.ink, "font-size": 11, "font-weight": 700}));
  });
  container.append(chart);
}

function barChart(containerId, rows, labelKey, valueKey, formatter = percent) {
  const container = document.getElementById(containerId); clear(container);
  const width = 680, left = 165, right = 60, top = 18, rowHeight = 34, height = top + rows.length * rowHeight + 35;
  const chart = svg("svg", {viewBox: `0 0 ${width} ${height}`, role: "img"});
  const max = Math.max(...rows.map(r => Number(r[valueKey]))) * 1.12;
  const x = value => left + Number(value) / max * (width - left - right);
  rows.forEach((row, i) => {
    const y = top + i * rowHeight;
    chart.append(text(left - 10, y + 16, String(row[labelKey]).replaceAll("_", " "), {"text-anchor": "end", fill: COLORS.ink, "font-size": 12}));
    chart.append(svg("rect", {x: left, y: y + 4, width: Math.max(1, x(row[valueKey]) - left), height: 17, rx: 2, fill: i === 0 ? COLORS.ink : COLORS.teal}));
    chart.append(text(x(row[valueKey]) + 8, y + 17, formatter(row[valueKey]), {fill: COLORS.muted, "font-size": 11, "font-weight": 700}));
  });
  container.append(chart);
}

function renderKnowledge(snapshot) {
  lineChart("quantity-chart", snapshot.knowledge_quantity.curve, "paper_count", "semantic_match_rate", row => `${row.paper_count} papers`);
  const structures = [...snapshot.knowledge_structure.summary].sort((a, b) => Number(b.semantic_match_rate) - Number(a.semantic_match_rate));
  barChart("structure-chart", structures, "structure", "semantic_match_rate");
}

function renderDomains(snapshot) {
  const select = document.getElementById("domain-model");
  const ids = [...new Set(snapshot.models.domain_conditions.map(row => row.model_id))].sort((a, b) => modelName(a).localeCompare(modelName(b)));
  ids.forEach(id => { const option = document.createElement("option"); option.value = id; option.textContent = modelName(id); select.append(option); });
  select.value = "claude-haiku-4-5-20251001";
  const render = () => {
    const root = document.getElementById("domain-cards"); clear(root);
    const modelRows = snapshot.models.domain_conditions.filter(row => row.model_id === select.value);
    const domains = [...new Set(modelRows.map(row => row.group_name))];
    domains.forEach(domain => {
      const article = document.createElement("article"); article.className = "domain-card";
      const kicker = document.createElement("span"); kicker.className = "section-kicker"; kicker.textContent = modelName(select.value);
      const h3 = document.createElement("h3"); h3.textContent = domain;
      article.append(kicker, h3);
      [0, 160, 200].forEach(count => {
        const row = modelRows.find(item => item.group_name === domain && item.paper_count === count);
        const line = document.createElement("div"); line.className = "domain-rate";
        const label = document.createElement("span"); label.textContent = `${count} papers`;
        const value = document.createElement("strong"); value.textContent = row ? percent(row.match_rate) : "—";
        line.append(label, value); article.append(line);
      });
      root.append(article);
    });
  };
  select.addEventListener("change", render); render();
}

function renderBaseline(snapshot) {
  const ordered = [...snapshot.deep_discover_comparison.rows].sort((a, b) => Number(b.eligible_records) - Number(a.eligible_records));
  barChart("baseline-chart", ordered, "workflow_label", "eligible_records", value => Number(value).toLocaleString());
}

function renderOperations(snapshot) {
  const judgeBody = document.querySelector("#judge-table tbody"); clear(judgeBody);
  snapshot.operations.judge_agreement.forEach(row => {
    const tr = document.createElement("tr");
    [`${row.judge_family_a} + ${row.judge_family_b}`, row.answers, percent(row.semantic_observed_agreement), Number(row.semantic_cohen_kappa).toFixed(3), Number(row.score_quadratic_weighted_cohen_kappa).toFixed(3)].forEach(value => {
      const td = document.createElement("td"); td.textContent = value; tr.append(td);
    });
    judgeBody.append(tr);
  });
  const versions = document.getElementById("version-list"); clear(versions);
  const versionRows = [
    ["Protocol", snapshot.protocol_version],
    ["Split seed", snapshot.versions.split.seed],
    ["Corpus", `${snapshot.versions.split.corpus_total} = ${snapshot.versions.split.visible_total} + ${snapshot.versions.split.heldout_total}`],
    ["Gold targets", snapshot.versions.gold.gold_targets],
    ["Wiki/Graph", `${snapshot.versions.wiki_graph.node_count} nodes / ${snapshot.versions.wiki_graph.edge_count} edges`],
    ["Snapshot", snapshot.snapshot_id]
  ];
  versionRows.forEach(([label, value]) => {
    const div = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label; dd.textContent = value; div.append(dt, dd); versions.append(div);
  });
  const body = document.querySelector("#operations-table tbody"); clear(body);
  snapshot.operations.reliability.forEach(row => {
    const tr = document.createElement("tr");
    [modelName(row.model_id), row.measurement_protocol, row.successful_api_calls ?? "n/a", row.recovery_successful_calls ?? "n/a", row.median_successful_call_latency_seconds == null ? "not comparable" : `${row.median_successful_call_latency_seconds.toFixed(1)} s`, row.actual_estimated_cost_cny == null ? "not comparable" : money(row.actual_estimated_cost_cny)].forEach(value => {
      const td = document.createElement("td"); td.textContent = value; tr.append(td);
    });
    body.append(tr);
  });
}

function setFact(root, label, value) {
  const div = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
  dt.textContent = label; dd.textContent = value; div.append(dt, dd); root.append(div);
}

function renderService(status, history) {
  const pill = document.getElementById("service-pill");
  const orb = document.getElementById("status-orb");
  pill.textContent = status.enabled ? "Execution enabled" : "Execution off by default";
  if (status.enabled) { pill.classList.add("enabled"); orb.classList.add("enabled"); }
  document.getElementById("service-state").textContent = status.enabled ? "Benchmark execution is enabled" : "Benchmark execution is disabled";
  document.getElementById("service-detail").textContent = status.enabled
    ? "The scheduler is active and enforces a 24-hour window before a new run."
    : "No scheduler thread is running and trigger requests are rejected before a runner can execute.";
  const facts = document.getElementById("service-facts"); clear(facts);
  setFact(facts, "Scheduler", status.scheduler_active ? "active" : "not running");
  setFact(facts, "Today", `${money(status.cost_today_cny)} / ${money(status.daily_cost_limit_cny)}`);
  setFact(facts, "Next eligible", status.next_eligible_at ? new Date(status.next_eligible_at).toLocaleString() : "on first enable");
  const trigger = document.getElementById("trigger-button");
  trigger.disabled = !status.enabled;
  const key = document.getElementById("idempotency-key");
  key.value = `manual-${new Date().toISOString().slice(0, 10)}`;
  const list = document.getElementById("history-list"); clear(list);
  history.snapshots.forEach(item => {
    const li = document.createElement("li");
    const left = document.createElement("span"); left.textContent = item.snapshot_id;
    const small = document.createElement("small"); small.textContent = `${item.approved_main ? "main" : "diagnostic"} · ${new Date(item.created_at).toLocaleString()}`;
    li.append(left, small); list.append(li);
  });
}

async function triggerRun() {
  const button = document.getElementById("trigger-button");
  const message = document.getElementById("trigger-message");
  button.disabled = true; message.textContent = "Submitting…";
  try {
    const result = await fetchJSON("/api/trigger", {
      method: "POST",
      headers: {"Content-Type": "application/json", "Authorization": `Bearer ${document.getElementById("admin-token").value}`},
      body: JSON.stringify({idempotency_key: document.getElementById("idempotency-key").value})
    });
    message.textContent = result.created ? `Queued ${result.run.run_id}.` : `Idempotent replay: ${result.run.run_id}.`;
  } catch (error) {
    message.textContent = error.message;
  } finally {
    const status = await fetchJSON("/api/status").catch(() => null);
    button.disabled = !status?.enabled;
  }
}

async function main() {
  try {
    const [snapshot, status, history] = await Promise.all([
      fetchJSON("/api/snapshot"),
      fetchJSON("/api/status"),
      fetchJSON("/api/history")
    ]);
    renderHeadline(snapshot);
    renderModelChart(snapshot);
    renderLeaderboard(snapshot);
    renderKnowledge(snapshot);
    renderDomains(snapshot);
    renderBaseline(snapshot);
    renderOperations(snapshot);
    renderService(status, history);
    document.getElementById("admin-form").addEventListener("submit", event => {
      event.preventDefault();
      triggerRun();
    });
  } catch (error) {
    document.getElementById("hero-answer").textContent = `Benchmark data could not be loaded: ${error.message}`;
    document.body.dataset.loadError = "true";
  }
}

main();
