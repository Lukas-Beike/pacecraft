function analysisValue(value, unit) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "unbekannt";
  if (unit === "s/km") return formatPace(value);
  if (unit === "s") return formatDuration(Math.round(Number(value)));
  if (unit === "h") {
    const minutes = Math.round(Math.abs(Number(value)) * 60);
    return `${Number(value) < 0 && minutes > 0 ? "−" : ""}${AppFormat.duration(minutes * 60)}`;
  }
  if (unit === "Einheiten") return AppFormat.plural(value, "Einheit", "Einheiten");
  const suffix = unit ? ` ${unit}` : "";
  return `${analysisNumber(value, unit)}${suffix}`;
}

function analysisRatioUnit(unit) {
  return String(unit || "").endsWith("/bpm");
}

function analysisMinimumPadding(unit, high) {
  if (unit === "s/km") return 5;
  return analysisRatioUnit(unit) ? Math.abs(high) * .02 : 1;
}

function analysisCountUnit(unit) {
  return unit === "Schritte/Tag" || unit === "Stockwerke/Tag";
}

// Ratio units such as W/bpm keep three significant digits so small efficiencies are not rounded to zero.
function analysisNumber(value, unit) {
  const numeric = Number(value);
  if (analysisCountUnit(unit)) return AppFormat.number(Math.round(numeric), { digits: 0 });
  // Mass, speed and percentages always show one decimal; VO₂max keeps the source's own (#2263, #3933).
  if (["kg", "km/h", "%"].includes(unit)) return AppFormat.number(numeric, { digits: 1, minDigits: 1 });
  if (!analysisRatioUnit(unit) || !numeric) return AppFormat.number(numeric);
  return AppFormat.number(numeric, { digits: Math.max(1, 2 - Math.floor(Math.log10(Math.abs(numeric)))) });
}

function analysisLegendText(item, latest, unit) {
  if (!latest) return `${item.label}: keine Werte`;
  return `${item.label}: ${analysisPointValue(item, latest, unit)} · ${dateLabel(latest.observedDate || latest.date)}`;
}

function analysisPointValue(item, point, unit) {
  if (point.actual == null) return analysisValue(point.value, item.unit || unit);
  return `${analysisValue(point.actual, item.unit)} (${analysisValue(point.value, "%")})`;
}

function analysisLatestPoint(item) {
  return item.currentPoint || item.points.findLast(analysisValidPoint);
}

function analysisCoverageText(count, total, unitWord) {
  return `Daten für ${count} von ${total} ${unitWord} vorhanden.`;
}

let analysisInfoId = 0;

// An explanation opens in place under its button and pushes the rest down, so it covers nothing and needs no
// positioning (athlete decision, #3929 A-08). Escape closes it again.
function bindAnalysisPopover(button, info) {
  info.removeAttribute("popover");
  info.hidden = true;
  info.setAttribute("role", "note");
  button.removeAttribute("popovertarget");
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-controls", info.id);
  const set = (open) => {
    info.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  };
  button.addEventListener("click", () => set(info.hidden));
  info.addEventListener("keydown", (event) => { if (event.key === "Escape") { set(false); button.focus(); } });
  button.addEventListener("keydown", (event) => { if (event.key === "Escape" && !info.hidden) set(false); });
}

// Value, date and source stand once, in the first line of the explanation (#3929 A-08); then its context, coverage and change.
function appendAnalysisInfoMeta(info, item, latest, unit, periodCount) {
  if (item.referenceLabel) info.append(h("span", "analysis-metric-context", item.referenceLabel));
  const readings = item.points.filter(analysisValidPoint);
  info.append(h("span", "analysis-metric-meta", item.coverageShort || analysisCoverageText(readings.length, item.cadenceDays === 7 ? periodCount[7] : item.points.length, item.cadenceDays === 7 ? "Wochen" : "Tagen")));
  const changeText = analysisChangeText(item, latest, readings, item.unit || unit);
  if (changeText) info.append(h("span", "analysis-metric-change", changeText));
}

// A legend entry: a button that opens its own explanation, or, in a merged legend, a plain label.
function analysisLegendEntry(merged, item, index, label, info) {
  const attributes = { dataset: { color: String(item.color ?? index), line: analysisLineStyle(item, index) } };
  if (merged) return h("li", attributes, h("span", "analysis-legend-label", label));
  const button = h("button", { className: "analysis-legend-info", type: "button", "aria-label": `Erklärung zu ${label}`, "aria-describedby": info.id }, label);
  bindAnalysisPopover(button, info);
  return h("li", attributes, button, info);
}

// The shared explanation of a merged legend; its parts by series index stay on the section for the notes added later.
function analysisMergedParts(section) {
  const element = h("div", { className: "analysis-info-tooltip", id: `analysis-info-${++analysisInfoId}` });
  section.analysisInfoParts = {};
  return { element, add(index, info) { element.append(info); section.analysisInfoParts[index] = info; } };
}

// The one info icon of a merged legend, at the chart heading.
function analysisMergedInfo(heading, combined, title) {
  const help = h("button", { className: "analysis-legend-info analysis-info-icon", type: "button", "aria-label": `${title}: Informationen` }, "i");
  bindAnalysisPopover(help, combined);
  heading.append(help, combined);
}

// The legend of a chart: one entry per drawn series, each with its explanation (shared by the entries of a merged legend).
function analysisLegend(section, { series, shown, merged, unit, note, periodCount }) {
  const legend = h("ul", `analysis-chart-legend${merged ? " is-merged" : ""}`);
  const combined = merged ? analysisMergedParts(section) : null;
  series.forEach((item, index) => {
    if (!shown.includes(item)) return;
    const latest = analysisLatestPoint(item);
    const label = item.legendLabel || item.label;
    const sourceInfo = item.source ? " · Quelle: " + item.source : "";
    const info = h("div", { className: merged ? "analysis-info-part" : "analysis-info-tooltip", id: `analysis-info-${++analysisInfoId}`, dataset: { series: String(index) } }, `${analysisLegendText(item, latest, unit)}${sourceInfo}. ${item.explanation || note}`);
    const entry = analysisLegendEntry(merged, item, index, label, info);
    combined?.add(index, info);
    appendAnalysisInfoMeta(info, item, latest, unit, periodCount);
    legend.append(entry);
  });
  return { legend, combined };
}

function analysisChart(title, series, unit, start, end, note, {
  sparse = false, zeroCentered = false, showLegend = true, calendarWeeks = false, caption = analysisAxisCaption(unit), domain = null, wide = false,
} = {}) {
  if (!analysisHasData(series)) return null;
  const heading = h("h3", null, title);
  const section = h("section", "analysis-chart-card", heading);
  const valid = analysisValidPoint;

  // A series without a drawn line (a single reading, or none) names no legend entry and sets no axis; the table still lists it.
  const shown = series.some(analysisPlottable) ? series.filter(analysisPlottable) : series;
  // One denominator for every series of a cadence: the days or the week starts of the chart's own period.
  const periodCount = { 1: analysisTickDates(start, end, false).length, 7: analysisTickDates(start, end, true).length };
  // A wide chart with several legend entries has one info icon at its heading instead of one per entry.
  const merged = wide && showLegend && shown.length > 1;
  const { legend, combined } = analysisLegend(section, { series, shown, merged, unit, note, periodCount });
  if (showLegend && analysisLegendRepeatsTitle(shown, title)) analysisLegendInfoToHeading(heading, legend, title);
  else if (showLegend) {
    section.append(legend);
    if (merged) analysisMergedInfo(heading, combined.element, title);
  }

  if (!series.some(analysisPlottable)) {
    section.append(h("p", "empty", "Ein einzelner Messwert zeigt noch keinen Verlauf; mindestens zwei datierte Werte sind erforderlich."));
    appendAnalysisTable(section, title, series, unit, caption);
    return section;
  }
  const fewReadings = sparse && series.every((item) => item.points.filter(valid).length < 3);
  if (fewReadings) section.querySelectorAll(".analysis-info-tooltip").forEach((info) => info.append(h("p", "analysis-sparse-note", "Wenige Messungen · kein belastbarer Trend.")));
  const weekTicks = calendarWeeks && series.length > 0 && series.every((item) => item.cadenceDays === 7);
  // A week's mark sits on its week start; half a week of room keeps the first mark off the value axis.
  const scales = analysisPlotScales(shown, weekTicks ? addDateKey(start, -3) : start, end, { unit, zeroCentered, domain, wide });
  const svg = svgNode("svg", { viewBox: `0 0 ${scales.chartWidth} 200`, ...(wide ? { "data-wide-plot": "true" } : {}), role: "group", "aria-label": `${title}: datierter Verlauf. Tageswerte auswählen oder Werte ansehen öffnen.` });
  svg.append(svgNode("title", {}, `${title} · ${dateLabel(start)} bis ${dateLabel(end)}`));
  svg.append(svgNode("desc", {}, `Eigene Skala: ${caption}. Fehlende Messungen bleiben unbekannt.`));
  appendAnalysisAxes(svg, unit, scales, caption);
  appendAnalysisSeries(svg, series, unit, scales, zeroCentered, caption, weekTicks);
  appendAnalysisDateTicks(svg, start, end, scales, weekTicks ? analysisWeekTickLabel : analysisDayTickLabel);
  appendAnalysisPointInspectors(section, svg, series, unit, scales);
  section.append(svg);
  appendAnalysisDataStart(section, shown, start, end);
  appendAnalysisReferenceNotes(section, series, unit);
  appendAnalysisTable(section, title, series, unit, caption);
  return section;
}

// Data that begins in the last part of the period says so, instead of leaving the first part of the axis unexplained.
function appendAnalysisDataStart(section, series, start, end) {
  const first = series.flatMap((item) => item.points.filter(analysisValidPoint).map((point) => point.date)).sort()[0];
  if (!first || (Date.parse(first) - Date.parse(start)) / Math.max(86400000, Date.parse(end) - Date.parse(start)) <= 0.3) return;
  section.append(h("p", "muted", `Daten ab ${dateLabel(first)}.`));
}

// A single series named like the chart only repeats the heading in its legend; its info button joins the heading instead.
function analysisLegendRepeatsTitle(series, title) {
  return series.length === 1 && (series[0].legendLabel || series[0].label) === title;
}

function analysisLegendInfoToHeading(heading, legend, title) {
  const button = legend.querySelector(".analysis-legend-info");
  button.textContent = "i";
  button.className = "analysis-legend-info analysis-info-icon";
  button.setAttribute("aria-label", `${title}: Informationen`);
  heading.append(button, legend.querySelector(".analysis-info-tooltip"));
}

// A bar series is solid; a line is dashed when the series says so or by its position (see appendAnalysisSeries).
function analysisLineStyle(item, index) {
  if (item.bars) return "solid";
  return item.line || (index ? "dashed" : "solid");
}

// A body series (``edgeMeans`` null or set) names its change by the edge means only, and none while an edge
// is empty: never last minus first, the second definition (#4037). Every other series keeps "Seit".
function analysisChangeText(item, latest, readings, unit) {
  if (item.edgeMeans !== undefined) return item.edgeMeans ? analysisEdgeChangeText(item.edgeMeans, unit) : null;
  if (readings.length < 2) return null;
  const first = readings[0];
  return `Seit ${dateLabel(first.observedDate || first.date)}: ${analysisChange(Number(latest.value) - Number(first.value), unit)}`;
}

// Weight and body fat: the mean of the last days minus the mean of the first, the one definition of the
// Körper charts, the Verlauf card and the Coach (#4037).
function analysisEdgeChangeText(edges, unit) {
  const span = edges.span_days === 7 ? "Wochenmittel" : `Mittel von ${edges.span_days / 7} Wochen`;
  return `Änderung (${span}): ${analysisChange(edges.change, unit)} · Ø ${analysisValue(edges.first_mean, unit)} → Ø ${analysisValue(edges.last_mean, unit)}`;
}

// A change that rounds to zero carries no sign.
function analysisChange(delta, unit) {
  const text = unit === "s/km" ? formatPace(Math.abs(delta)) : analysisValue(delta, unit);
  if (/^[−+]?0([,:]0+)?(\s|$)/.test(text)) return text;
  // A pace is the absolute time and needs its own minus; a value carries it already.
  let sign = delta < 0 ? "" : "+";
  if (unit === "s/km") sign = delta < 0 ? "−" : "+";
  return `${sign}${text}`;
}

function appendAnalysisReferenceNotes(section, series, unit) {
  series.forEach((item, index) => {
    const info = section.analysisInfoParts
      ? section.analysisInfoParts[index]
      : section.querySelector(`.analysis-legend-info + .analysis-info-tooltip[data-series="${index}"]`);
    if (item.points.some((point) => point.lower != null)) info?.append(h("p", "analysis-reference-note", "Wochenmedian mit Streuung (25.–75. Perzentil) · nur vorhandene Messungen"));
    if (item.range) info?.append(h("p", "analysis-reference-note", "Mittlere Hälfte deiner früheren Werte (Quartile) · 42 Tage vor der letzten Messung" + (item.range.status === "provisional" ? " · vorläufig" : "")));
    if (item.target != null) info?.append(h("p", "analysis-reference-note", `Ziellinie: ${analysisValue(item.target, item.unit || unit)} · persönliches Schlafziel`));
    if (item.average && item.bars) {
      info?.append(h("p", "analysis-reference-note", "Gestrichelte Linie: Durchschnitt der angezeigten Werte."));
    }
  });
}

function analysisReadingDetails(point, unit) {
  let details = point.count ? ` · ${AppFormat.plural(point.count, "Messung", "Messungen")}` : "";
  if (point.weekReadings > 1) details += ` · ${point.weekReadings} Messungen in der Woche`;
  if (point.observedDate && point.observedDate !== point.date) details += ` · letzter Messwert ${dateLabel(point.observedDate)}`;
  if (point.lower != null) details += ` · Streuung ${analysisValue(point.lower, unit)} bis ${analysisValue(point.upper, unit)}`;
  if (point.readout) details += ` · ${point.readout}`;
  return details;
}

function analysisValidPoint(point) {
  return point?.value != null && Number.isFinite(Number(point.value));
}

// A series may lower the default two-point minimum with minPoints.
function analysisPlottable(item) {
  return item.bars || item.points.filter(analysisValidPoint).length >= (item.minPoints ?? 2);
}

function analysisHasData(series) {
  return series.some((item) => item.points.some(analysisValidPoint));
}

// One value per week or day, newest first: the last rows show, the rest opens on request (#3928).
const ANALYSIS_TABLE_ROWS = 6;

// The week's own date and the count have their columns; a later reading date is only worth naming on a daily row.
function analysisTableValue(item, point, unit, { weekly, counted }) {
  if (!analysisValidPoint(point)) return "–";
  const shown = { ...point, observedDate: weekly ? point.date : point.observedDate, ...(counted ? { count: 0, weekReadings: 0 } : {}) };
  return analysisPointValue(item, point, unit) + analysisReadingDetails(shown, item.unit || unit);
}

function appendAnalysisTable(section, title, series, unit, caption = analysisAxisCaption(unit)) {
  const scroll = makeScrollRegionFocusable(h("div", "analysis-chart-table analysis-series-table"), `${title}: Einzelwerte`);
  const weekly = series.every((item) => item.cadenceDays === 7);
  const dates = [...new Set(series.flatMap((item) => item.points.filter(analysisValidPoint).map((point) => point.date)))].sort((a, b) => b.localeCompare(a));
  const single = series.length === 1;
  const known = series.flatMap((item) => item.points.filter(analysisValidPoint));
  const counted = single && known.some((point) => point.count || point.weekReadings);
  const sourced = single && Boolean(series[0].source || known.some((point) => point.source_label));
  const columns = [weekly ? "Woche ab" : "Tag", ...(single ? ["Wert"] : series.map((item) => item.label)), ...(counted ? ["Messungen"] : []), ...(sourced ? ["Quelle"] : [])];
  const rows = dates.map((date) => {
    const points = series.map((item) => item.points.find((candidate) => candidate.date === date));
    const values = series.map((item, index) => analysisTableValue(item, points[index], unit, { weekly, counted }));
    const point = points.find(analysisValidPoint);
    const count = point?.count || point?.weekReadings;
    return [h("th", { scope: "row" }, dateLabel(date)), ...values,
      ...(counted ? [count ? String(count) : "–"] : []), ...(sourced ? [point?.source_label || series[0].source || "–"] : [])];
  });
  const grid = table(columns, rows, { caption: `${title} · ${caption} · nur vorhandene Werte` });
  const hidden = [...[...grid.children].at(-1).children].slice(ANALYSIS_TABLE_ROWS);
  hidden.forEach((row) => { row.hidden = true; });
  scroll.append(grid);
  if (hidden.length) {
    const more = h("button", { type: "button", className: "secondary-button" }, `Alle ${rows.length} ${weekly ? "Wochen" : "Tage"} anzeigen`);
    more.addEventListener("click", () => {
      hidden.forEach((row) => { row.hidden = false; });
      more.remove();
      // The button had the focus: it moves to the first row that appeared, so a keyboard user keeps their place.
      const first = hidden[0].children[0];
      first.tabIndex = -1;
      first.focus();
    });
    scroll.append(more);
  }
  section.append(h("details", null, h("summary", null, "Werte ansehen"), scroll));
}

// `domain` is a scale with fixed ends, such as 0 to 100 points: { min, max, step }.
function analysisPlotScales(series, start, end, { unit = "", zeroCentered = false, domain = null, wide = false } = {}) {
  const values = series.flatMap((item) => [
    ...(analysisPlottable(item) ? item.points.filter(analysisValidPoint) : []).flatMap((point) => [Number(point.value), point.lower, point.upper].filter((v) => v != null && Number.isFinite(Number(v))).map(Number)),
    ...(item.range ? [item.range.lower, item.range.upper] : []),
    ...(item.target != null ? [item.target] : []),
  ]);
  let low = Math.min(...values), high = Math.max(...values);
  if (zeroCentered) { const extent = Math.max(Math.abs(low), Math.abs(high), 1); low = -extent; high = extent; }
  if (series.some((item) => item.bars)) low = Math.min(0, low);
  // A pulse that varies by two beats does not fill the axis: the range is at least ten beats wide.
  if (unit === "bpm" && high - low < 10) { const middle = (high + low) / 2; low = middle - 5; high = middle + 5; }
  const padding = Math.max((high - low) * .12, analysisMinimumPadding(unit, high));
  const rawStep = (high - low + padding * 2) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  let step = [1, 2, 5, 10].find((factor) => factor * magnitude >= rawStep) * magnitude;
  if (unit === "s/km") step = Math.max(5, Math.ceil(step / 5) * 5);
  if (analysisCountUnit(unit)) step = Math.max(1, step);
  if (domain) step = domain.step;
  const fitted = series.some((item) => item.bars) ? 0 : Math.floor((low - padding) / step) * step;
  const min = domain ? domain.min : fitted;
  const max = domain ? domain.max : Math.ceil((high + padding) / step) * step;
  // Wide screens place two charts per row, so the plot is drawn at the column width and keeps its text size.
  let chartWidth = 680;
  if (globalThis.innerWidth < 600) chartWidth = Math.max(220, globalThis.innerWidth - 80);
  else if (globalThis.innerWidth >= 1100) chartWidth = wide ? Math.max(460, Math.min(800, globalThis.innerWidth - 480)) : 460;
  const chartRight = chartWidth - 24;
  const x = (date) => 60 + ((Date.parse(date) - Date.parse(start)) / Math.max(86400000, Date.parse(end) - Date.parse(start))) * (chartRight - 60);
  const y = unit === "s/km" ? (value) => 30 + (Number(value) - min) / (max - min) * 130 : (value) => 160 - (Number(value) - min) / (max - min) * 130;
  return { min, max, step, chartWidth, chartRight, x, y };
}

function analysisAxisLabel(value, unit) {
  if (unit === "s/km") return formatPace(value).split(" ")[0];
  if (unit === "s") return formatDuration(Math.round(value));
  return analysisNumber(analysisRatioUnit(unit) ? value : Number(value.toFixed(3)), unit);
}

function analysisAxisCaption(unit) {
  if (unit === "s/km") return "min/km · schneller oben";
  return unit || "Belastungspunkte";
}

function appendAnalysisAxes(svg, unit, { min, max, step, chartRight, y }, caption = analysisAxisCaption(unit)) {
  for (let value = min; value <= max + step / 100; value += step) {
    svg.append(svgNode("line", { x1: 60, x2: chartRight, y1: y(value), y2: y(value), class: Math.abs(value) < step / 100 ? "analysis-zero-line" : "analysis-grid-line" }));
    const label = analysisAxisLabel(value, unit);
    svg.append(svgNode("text", { x: 52, y: y(value) + 4, "text-anchor": "end", class: "analysis-value-tick" }, label));
  }
  svg.append(svgNode("text", { x: 4, y: 15, class: "analysis-axis-unit" }, caption));
}

function appendAnalysisReferenceLines(svg, item, index, unit, scales, obstacles = []) {
  const { chartRight, y } = scales;
  const lineBox = (value) => ({ left: 60, right: chartRight, top: y(value) - 1.5, bottom: y(value) + 1.5 });
  const labelAttributes = { "text-anchor": "end", class: "analysis-point-value analysis-average-value", stroke: "var(--surface)", "stroke-width": 4, "paint-order": "stroke", "stroke-linejoin": "round" };
  const readings = item.average ? item.points.filter(analysisValidPoint).map((point) => Number(point.value)) : [];
  const average = readings.length ? readings.reduce((sum, value) => sum + value, 0) / readings.length : null;
  if (item.range) {
    const top = Math.min(y(item.range.lower), y(item.range.upper));
    const bottom = Math.max(y(item.range.lower), y(item.range.upper));
    svg.append(svgNode("rect", { x: 60, y: top, width: chartRight - 60, height: Math.max(1, bottom - top), class: "analysis-baseline-band" }));
    // The band is named at its right edge, above it, or below when the average's label sits there (#4025).
    const above = average == null || Math.abs(top - 4 - (y(average) - 8)) >= 14;
    const labelY = above ? top - 4 : bottom + 12;
    svg.append(svgNode("text", { x: chartRight, y: labelY, ...labelAttributes }, "Mittlere Hälfte"));
    obstacles.push({ left: chartRight - 15 * 7.5, right: chartRight, top: labelY - 15, bottom: labelY });
  }
  if (item.target != null) {
    svg.append(svgNode("line", { x1: 60, x2: chartRight, y1: y(item.target), y2: y(item.target), class: "analysis-target-line" }));
    obstacles.push(lineBox(item.target));
  }
  if (average != null) {
    const line = svgNode("line", { x1: 60, x2: chartRight, y1: y(average), y2: y(average), class: "analysis-average-line" });
    line.append(svgNode("title", {}, `${item.label}: Durchschnitt ${analysisValue(average, item.unit || unit)}`));
    svg.append(line);
    obstacles.push(lineBox(average));
    // The line carries its name, also where the heading names the average (#4025).
    const text = `\u00d8 ${analysisValue(average, item.unit || unit)}`;
    obstacles.push({ left: chartRight - text.length * 7.5, right: chartRight, top: y(average) - 20, bottom: y(average) - 5 });
    svg.append(svgNode("text", { x: chartRight, y: y(average) - 8, ...labelAttributes }, text));
  }
}

function flushAnalysisArea(svg, segment, zeroCentered, color, x, y) {
  if (zeroCentered && segment.length > 1) svg.append(svgNode("path", { d: `M${x(segment[0].date)},${y(0)} ` + segment.map((point) => `L${x(point.date)},${y(point.value)}`).join(" ") + ` L${x(segment.at(-1).date)},${y(0)} Z`, class: "analysis-form-area", "data-color": color }));
}

function analysisBarGeometry(item, point, { chartRight, x }) {
  const width = Math.min(24, (chartRight - 60) / Math.max(1, item.points.length) * .55);
  const left = item.connected ? x(point.date) - width / 2 : Math.max(60, Math.min(chartRight - width, x(point.date) - width / 2));
  return { left, width };
}

function appendAnalysisPointMark(svg, item, point, index, unit, scales, obstacles) {
  const { x, y } = scales;
  if (point.lower != null) {
    svg.append(svgNode("line", { x1: x(point.date), x2: x(point.date), y1: y(point.lower), y2: y(point.upper), class: "analysis-range-whisker", "data-color": item.color ?? index }));
    obstacles.push({ left: x(point.date) - 1, right: x(point.date) + 1, top: Math.min(y(point.lower), y(point.upper)), bottom: Math.max(y(point.lower), y(point.upper)) });
  }
  // One mark type per series (#1782): bars for per-day or per-week sums and means, dots on a line otherwise.
  if (item.bars) {
    const { left, width } = analysisBarGeometry(item, point, scales);
    const top = Math.min(y(point.value), y(0));
    const bottom = Math.max(y(point.value), y(0));
    svg.append(svgNode("rect", { x: left, y: top, width, height: bottom - top, rx: 3, class: item.connected ? "analysis-series-bar" : "recovery-sleep-bar", "data-color": item.color ?? index }));
    obstacles.push({ left, right: left + width, top, bottom });
    return;
  }
  const dot = svgNode("circle", { cx: x(point.date), cy: y(point.value), r: 2.5, "data-series": index, "data-color": item.color ?? index });
  dot.append(svgNode("title", {}, `${item.label} · ${dateLabel(point.date)}: ${analysisPointValue(item, point, unit)}`));
  svg.append(dot);
  obstacles.push({ left: x(point.date) - 3, right: x(point.date) + 3, top: y(point.value) - 3, bottom: y(point.value) + 3 });
}

// Only the latest, highest, lowest and first reading carry a value label (#1782); the tap readout shows the rest.
function analysisLabelledPoints(item) {
  const readings = item.points.filter(analysisValidPoint).filter((point) => !(item.hideZeroLabels && Number(point.value) === 0));
  if (!readings.length) return [];
  const byValue = [...readings].sort((a, b) => Number(a.value) - Number(b.value));
  return [...new Set([readings.at(-1), byValue.at(-1), byValue[0], readings[0]])];
}

// The drawn width of a 12px value label plus its 4px halo; 7px per character where no canvas measures,
// which overstates a thousands point and leaves a short bar between taller ones unlabelled (#3839).
let analysisLabelContext;

function analysisLabelWidth(text) {
  analysisLabelContext ??= globalThis.document?.createElement?.("canvas")?.getContext?.("2d") || null;
  if (!analysisLabelContext) return text.length * 7 + 4;
  analysisLabelContext.font = `12px ${getComputedStyle(document.body).fontFamily}`;
  return Math.ceil(analysisLabelContext.measureText(text).width) + 4;
}

function analysisHoursLabel(value) {
  const minutes = Math.round(Math.abs(Number(value)) * 60);
  return `${Number(value) < 0 && minutes > 0 ? "−" : ""}${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;
}

function analysisPointValueLabel(item, point, { index, unit, scales }) {
  // An hours value is labelled compactly as h:mm on the chart; its unit stands in the axis caption.
  const label = (item.unit || unit) === "h" ? analysisHoursLabel(point.value) : analysisValue(point.value, item.unit || unit).split(" ")[0];
  const { x, y } = scales;
  let pointX = x(point.date);
  if (item.bars) {
    const { left, width } = analysisBarGeometry(item, point, scales);
    pointX = left + width / 2;
  }
  return { label, x: pointX, width: analysisLabelWidth(label), index, bars: Boolean(item.bars), pointY: item.bars ? Math.min(y(point.value), y(0)) : y(point.value) };
}

// The closest free box for a label that still spans its point: above or below it, centred or slid sideways.
// A line label tries both slots on the side with more room before the next mark or line, away from another series.
function analysisLabelSlot(label, clear, chartWidth, obstacles) {
  const { x, width, pointY } = label;
  const lefts = [x - width / 2, x - 4, x - width + 4, chartWidth - width, 56].filter((left) => left <= x - 2 && left + width >= x + 2);
  const room = (side) => Math.min(200, ...obstacles.filter((box) => box.left <= x && box.right >= x)
    .map((box) => (side < 0 ? pointY - box.bottom : box.top - pointY)).filter((distance) => distance > 3));
  let offsets = [-10, -20, 18, 28];
  if (label.bars) offsets = [-10, -20];
  else if (room(1) > room(-1)) offsets = [18, 28, -10, -20];
  for (const offset of offsets) {
    const box = lefts.map((left) => ({ left, right: left + width, top: pointY + offset - 12, bottom: pointY + offset + 3 })).find((candidate) => clear(candidate));
    if (box) return box;
  }
  return null;
}

function analysisTextBox(x, y, text, charWidth) {
  return { left: x, right: x + String(text).length * charWidth, top: y - 12, bottom: y + 3 };
}

function analysisLineObstacles(points, { x, y }) {
  const boxes = [];
  for (let index = 1; index < points.length; index++) {
    const [x1, y1, x2, y2] = [x(points[index - 1].date), y(points[index - 1].value), x(points[index].date), y(points[index].value)];
    const steps = Math.max(1, Math.ceil(Math.hypot(x2 - x1, y2 - y1) / 3));
    for (let step = 0; step <= steps; step++) {
      const px = x1 + (x2 - x1) * step / steps;
      const py = y1 + (y2 - y1) * step / steps;
      boxes.push({ left: px - 1, right: px + 1, top: py - 1, bottom: py + 1 });
    }
  }
  return boxes;
}

function appendAnalysisSeriesPoints(svg, item, { index, unit, scales, zeroCentered, labels, obstacles }) {
  const { x, y } = scales;
  const color = item.color ?? index;
  let path = "", previous = null, segment = [], hasLinePoint = false;
  if (!analysisPlottable(item)) return path;
  item.points.forEach((point) => {
    if (!analysisValidPoint(point)) {
      flushAnalysisArea(svg, segment, zeroCentered, color, x, y);
      segment = [];
      return;
    }
    const continuous = previous && Date.parse(point.date) - Date.parse(previous.date) <= (item.cadenceDays || 1) * 86400000;
    if (!continuous) {
      flushAnalysisArea(svg, segment, zeroCentered, color, x, y);
      segment = [];
    }
    segment.push(point);
    path += `${hasLinePoint ? "L" : "M"}${x(point.date).toFixed(2)},${y(point.value).toFixed(2)} `;
    hasLinePoint = true;
    appendAnalysisPointMark(svg, item, point, index, unit, scales, obstacles);
    previous = point;
  });
  flushAnalysisArea(svg, segment, zeroCentered, color, x, y);
  analysisLabelledPoints(item).forEach((point, order) => labels.push({ ...analysisPointValueLabel(item, point, { index, unit, scales }), newest: order === 0 }));
  return path;
}

function analysisBoxesOverlap(box, other, gapX, gapY) {
  return box.left < other.right + gapX && box.right > other.left - gapX && box.top < other.bottom + gapY && box.bottom > other.top - gapY;
}

// Labels avoid marks, lines, the caption and each other and stay inside the plot; a label without a free slot
// next to its point is dropped. Every series' newest value is placed first (#3450).
function appendAnalysisPointLabels(svg, labels, obstacles, { chartWidth }) {
  const occupied = [];
  const accepted = [];
  const clear = (box) => box.left >= 56 && box.right <= chartWidth && box.top >= 2 && box.bottom <= 176
    && !obstacles.some((other) => analysisBoxesOverlap(box, other, 1, 1))
    && !occupied.some((other) => analysisBoxesOverlap(box, other, 6, 4));
  const seen = new Set();
  [...labels].sort((a, b) => Number(b.newest) - Number(a.newest)).forEach((label) => {
    const key = `${label.index}:${label.label}`;
    if (seen.has(key)) return;
    const box = analysisLabelSlot(label, clear, chartWidth, obstacles);
    if (!box) return;
    seen.add(key);
    occupied.push(box);
    accepted.push({ ...label, box });
  });
  accepted.sort((a, b) => a.index - b.index || a.x - b.x);
  accepted.forEach(({ box, index, label }) => svg.append(svgNode("text", { x: (box.left + box.right) / 2, y: box.bottom - 3, "text-anchor": "middle", class: "analysis-point-value", "data-value-series": index }, label)));
}

function appendAnalysisSeries(svg, series, unit, scales, zeroCentered, caption, weeklyCaption = false) {
  const labels = [];
  const obstacles = [analysisTextBox(4, 15, caption, 6.4)];
  // The week caption sits at the top right: no value label may overprint it.
  if (weeklyCaption) obstacles.push(analysisTextBox(scales.chartWidth - 8 - "Woche ab".length * 6.4, 15, "Woche ab", 6.4));
  // A dashed zero line beside a label reads as a minus sign (#3450).
  if (scales.min < 0 && scales.max > 0) obstacles.push({ left: 60, right: scales.chartRight, top: scales.y(0) - 1, bottom: scales.y(0) + 1 });
  series.forEach((item, index) => {
    const color = item.color ?? index;
    appendAnalysisReferenceLines(svg, item, index, unit, scales, obstacles);
    const path = appendAnalysisSeriesPoints(svg, item, { index, unit, scales, zeroCentered, labels, obstacles });
    const readings = item.points.filter(analysisValidPoint);
    if (!item.bars && readings.length >= 2) {
      svg.append(svgNode("path", { d: path, fill: "none", "data-series": index, "data-color": color, "data-line": analysisLineStyle(item, index) }));
      obstacles.push(...analysisLineObstacles(readings, scales));
    }
  });
  appendAnalysisPointLabels(svg, labels, obstacles, scales);
}

function analysisWeekTickLabel(dateKey) {
  return analysisDayTickLabel(dateKey);
}

function analysisDayTickLabel(dateKey) {
  return dateKey.slice(5).split("-").reverse().join(".");
}

// The label step in ticks: a round step (days of a week, a few weeks) when one fits, else the even step for the labels that fit.
function analysisTickStep(tickCount, maxLabels) {
  const fits = (step) => Math.floor((tickCount - 1) / step) + 1 <= maxLabels;
  return [1, 2, 3, 4, 7, 14, 28, 56, 91].find(fits) || Math.ceil((tickCount - 1) / (maxLabels - 1));
}

// Tick marks sit on every day (or every week start of a weekly chart); the first and the last tick are always labelled,
// the labels between repeat at an even step counted back from the latest tick and keep clear of the two ends (#4025).
const TICK_LABEL_GAP = 40;

function appendAnalysisDateTicks(svg, start, end, { chartWidth, x }, tickLabel = analysisDayTickLabel) {
  const weekly = tickLabel === analysisWeekTickLabel;
  const dates = analysisTickDates(start, end, weekly);
  const maxLabels = chartWidth < 600 ? 4 : 7;
  const step = analysisTickStep(dates.length, maxLabels);
  const last = dates.length - 1;
  const clearOfEnds = (index) => Math.abs(x(dates[index]) - x(dates[0])) >= TICK_LABEL_GAP && Math.abs(x(dates[index]) - x(dates[last])) >= TICK_LABEL_GAP;
  dates.forEach((date, index) => {
    const labelled = index === 0 || index === last || ((last - index) % step === 0 && clearOfEnds(index));
    if (!labelled && dates.length > 31) return;
    svg.append(svgNode("line", { x1: x(date), x2: x(date), y1: 160, y2: labelled ? 168 : 164, class: "analysis-tick-mark" }));
    // A label at the right end stays inside the drawing instead of being clipped.
    const clipped = x(date) + 18 > chartWidth;
    if (labelled) svg.append(svgNode("text", { x: clipped ? chartWidth - 2 : x(date), y: 188, "text-anchor": clipped ? "end" : "middle", class: "analysis-date-tick" }, tickLabel(date)));
  });
  // At the top right, clear of the first tick label.
  if (weekly) svg.append(svgNode("text", { x: chartWidth - 8, y: 15, "text-anchor": "end", class: "analysis-week-caption" }, "Woche ab"));
}

function analysisTickDates(start, end, weekly) {
  const dates = [];
  for (let date = start; date <= end && dates.length < 400; date = addDateKey(date, weekly ? 7 : 1)) dates.push(date);
  return dates.length ? dates : [start];
}

function analysisPointTooltip(section, marker, title, lines) {
  const tooltip = h("div", { className: "analysis-info-tooltip", id: `point-info-${++analysisInfoId}` }, h("strong", null, title), lines.map((line) => h("p", null, line)));
  tooltip.setAttribute("popover", "auto");
  tooltip.setAttribute("role", "tooltip");
  marker.setAttribute("role", "button");
  marker.setAttribute("tabindex", "0");
  marker.setAttribute("aria-label", title);
  marker.setAttribute("aria-describedby", tooltip.id);
  marker.setAttribute("aria-expanded", "false");
  marker.addEventListener("click", () => tooltip.togglePopover());
  marker.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault(); tooltip.togglePopover();
  });
  tooltip.addEventListener("toggle", (event) => {
    marker.setAttribute("aria-expanded", String(event.newState === "open"));
    if (event.newState !== "open") return;
    const rect = marker.getBoundingClientRect();
    tooltip.style.left = `${Math.max(12, Math.min(rect.left, innerWidth - tooltip.offsetWidth - 12))}px`;
    tooltip.style.top = `${Math.max(12, Math.min(rect.bottom + 8, innerHeight - tooltip.offsetHeight - 12))}px`;
  });
  section.append(tooltip);
}

function appendAnalysisPointInspectors(section, svg, series, unit, { x, y, chartRight }) {
  const dates = [...new Set(series.flatMap((item) => item.points.map((point) => point.date)))].sort((a, b) => a.localeCompare(b));
  const hitWidth = Math.min(44, (chartRight - 60) / Math.max(1, dates.length - 1));
  const candidates = [];
  dates.forEach((date) => {
    const readings = series.map((item) => ({ item, point: item.points.find((point) => point.date === date) })).filter(({ point }) => analysisValidPoint(point));
    if (!readings.length) return;
    const marker = svgNode("g", { class: "analysis-day-marker", "data-date": date });
    marker.append(svgNode("rect", { x: Math.max(60, x(date) - hitWidth / 2), y: 26, width: Math.min(hitWidth, chartRight - Math.max(60, x(date) - hitWidth / 2)), height: 137, fill: "transparent" }));
    const lines = readings.map(({item, point}) => {
      const source = item.source ? " · " + item.source : "";
      return `${item.legendLabel || item.label}: ${analysisPointValue(item, point, unit)}${source}${analysisReadingDetails(point, item.unit || unit)}`;
    });
    analysisPointTooltip(section, marker, dateLabel(date), lines);
    const tooltip = section.lastElementChild;
    candidates.push({ date, marker, tooltip });
    marker.addEventListener("mouseenter", () => { if (matchMedia("(hover: hover)").matches && !tooltip.matches(":popover-open")) tooltip.showPopover(); });
    marker.addEventListener("mouseleave", () => { if (tooltip.matches(":popover-open") && document.activeElement !== marker) tooltip.hidePopover(); });
    marker.addEventListener("focus", () => {
      const root = section.closest(".analysis-history-charts");
      root?.querySelectorAll(".analysis-day-marker").forEach((node) => node.classList.toggle("is-selected", node.dataset.date === date));
      // The keyboard focus ring sits on the day's points, not around the tall hit column (#4025).
      svg.querySelectorAll(".analysis-focus-ring").forEach((ring) => ring.remove());
      // Only series that are drawn get a ring (Gitar, #4204).
      if (marker.matches(":focus-visible")) readings.filter(({ item }) => analysisPlottable(item)).forEach(({ point }) => svg.append(svgNode("circle", { cx: x(date), cy: y(point.value), r: 8, class: "analysis-focus-ring" })));
    });
    marker.addEventListener("blur", () => svg.querySelectorAll(".analysis-focus-ring").forEach((ring) => ring.remove()));
    svg.append(marker);
  });
  if (!candidates.length) return;
  // Roving tabindex: one tab stop per chart (the latest day); arrows move between days.
  const markers = candidates.map((candidate) => candidate.marker);
  const rove = (target) => markers.forEach((node) => node.setAttribute("tabindex", node === target ? "0" : "-1"));
  rove(markers.at(-1));
  markers.forEach((marker, index) => {
    marker.addEventListener("focus", () => rove(marker));
    marker.addEventListener("keydown", (event) => {
      const target = { ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(markers.length - 1, index + 1), Home: 0, End: markers.length - 1 }[event.key];
      if (target === undefined) return;
      event.preventDefault();
      markers[target].focus();
    });
  });
  const overlay = svgNode("rect", { x: 60, y: 26, width: chartRight - 60, height: 137, fill: "transparent", class: "analysis-plot-hit", "aria-hidden": "true" });
  const nearest = (event) => {
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return candidates.reduce((best, candidate) => Math.abs(x(candidate.date) - point.x) < Math.abs(x(best.date) - point.x) ? candidate : best, candidates[0]);
  };
  overlay.addEventListener("click", (event) => {
    const candidate = nearest(event); candidate.marker.focus();
    if (!candidate.tooltip.matches(":popover-open")) candidate.tooltip.showPopover();
  });
  overlay.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse" || !matchMedia("(hover: hover)").matches) return;
    const candidate = nearest(event); if (!candidate.tooltip.matches(":popover-open")) candidate.tooltip.showPopover();
  });
  overlay.addEventListener("pointerleave", () => {
    candidates.forEach(({ marker, tooltip }) => { if (tooltip.matches(":popover-open") && document.activeElement !== marker) tooltip.hidePopover(); });
  });
  svg.append(overlay);
}

// The one period table of Analyse and Ernährung (athlete decision, #3839): the key of the energy
// read's fit_scale, the days, the calendar weeks a weekly view draws, the label of every button and
// the span the cards name. 4 Wochen draw days; every longer period draws calendar weeks.
const ANALYSIS_PERIODS = [
  { key: "28d", days: 28, weeks: 4, label: "4 Wochen", span: "den letzten 4 Wochen" },
  { key: "91d", days: 91, weeks: 13, label: "3 Monate", span: "den letzten 3 Monaten" },
  { key: "182d", days: 182, weeks: 26, label: "6 Monate", span: "den letzten 6 Monaten" },
  { key: "365d", days: 365, weeks: 52, label: "12 Monate", span: "den letzten 12 Monaten" },
];

// The body history of /api/body/history serves up to 3 Monate; a longer period reads ?days=N on demand.
const BASE_PERIOD_DAYS = 91;

// Each tab starts on its remembered period; called once when the app starts, before any view renders.
function restoreAnalysisPeriods() {
  bodyHistoryPeriod = storedAnalysisPeriod("body", bodyHistoryPeriod);
  restoreNutritionPeriod();
}

function analysisPeriod(key) {
  return ANALYSIS_PERIODS.find((item) => item.key === key) || ANALYSIS_PERIODS[0];
}

function analysisPeriodWeekly(key) {
  return analysisPeriod(key).days > 28;
}

// `trend` adds the line under the buttons that names a failed longer read; `remember` names the tab
// whose choice is kept on this device. Each text stays on one line.
function analysisPeriodControls(label, value, change, { trend = false, remember = null } = {}) {
  const controls = h("div", { className: "analysis-period-controls", "aria-label": label });
  controls.setAttribute("role", "group");
  for (const { key, label: text } of ANALYSIS_PERIODS) {
    const button = h("button", { className: "secondary-button", type: "button", "aria-pressed": String(key === value) }, text);
    button.addEventListener("click", () => {
      if (remember) rememberAnalysisPeriod(remember, key);
      // A choice retries a failed longer read.
      for (const [days, entry] of trendHistories) if (entry.failed) trendHistories.delete(days);
      change(key);
    });
    controls.append(button);
  }
  return trend ? h("div", "analysis-trend-controls", controls, trendHistoryNote(value)) : controls;
}

const trendHistories = new Map();

// The stored long read of `days`, or null while it loads; `rerender` runs once it arrives.
// A newer data version reloads it in the background while the older read stays drawn; a failed read is
// kept as failed (no automatic retry) until the athlete picks a period again.
function trendHistory(days, rerender) {
  const cached = trendHistories.get(days);
  const version = analysisReportVersionKey();
  if (cached?.failed || cached?.loading || cached?.version === version) return cached?.report || null;
  trendHistories.set(days, { ...cached, loading: true });
  requestAnalysisReport(`/api/body/history?days=${days}`)
    .then((report) => { trendHistories.set(days, { report, version }); rerender(); })
    .catch(() => { trendHistories.set(days, { failed: true }); rerender(); });
  return cached?.report || null;
}

// The long read of a period longer than the view's own `base` days, else null.
function trendHistoryFor(period, base, rerender) {
  const { days } = analysisPeriod(period);
  return days > base ? trendHistory(days, rerender) : null;
}

// A short line under the selector when the longer read failed.
function trendHistoryNote(period) {
  return trendHistories.get(analysisPeriod(period).days)?.failed ? h("p", "muted", "Der längere Zeitraum konnte nicht geladen werden.") : null;
}

// Report responses are reused per content version (state_versions) and in-flight requests are shared.
const analysisReportCache = new Map();

function analysisReportVersionKey() {
  const versions = state.data?.state_versions || {};
  return JSON.stringify(Object.keys(versions).sort((left, right) => left.localeCompare(right)).map((key) => [key, versions[key]]));
}

function requestAnalysisReport(path) {
  const version = analysisReportVersionKey();
  const cached = analysisReportCache.get(path);
  if (cached?.version === version) return cached.request;
  const request = api(path, { timeoutMs: DATA_LOAD_TIMEOUT_MS }).catch((error) => {
    if (analysisReportCache.get(path)?.request === request) analysisReportCache.delete(path);
    throw error;
  });
  analysisReportCache.set(path, { version, request });
  return request;
}

function clearAnalysisReportCache() {
  analysisReportCache.clear();
  trendHistories.clear();
}

let bodyHistoryPeriod = "91d";

// The athlete's own weigh-ins (no provider, "Lokal") show beside the preferred source (#3252).
function bodySourceShown(item, preferredProvider) {
  return isPreferredSource(item, preferredProvider) || item?.source_provider === null;
}

function bodyWeeklyPoints(points, start, end) {
  return analysisWeeklyPoints(points, start, end, (readings) => {
    const latest = readings.at(-1);
    return { ...latest, weekReadings: readings.length, observedDate: latest.observed_at || latest.date };
  }, { weekReadings: 0 });
}

// A weekly view draws whole weeks: the window starts at the period's last 13, 26 or 52 weeks.
function bodyWindowStart(window, period) {
  const weeks = analysisPeriodWeekly(period) ? analysisPeriod(period).weeks : 0;
  const first = weeks ? addDateKey(window.end, -(weeks * 7 - 1)) : window.start;
  return [first, window.start].sort((a, b) => a.localeCompare(b)).at(-1);
}

function bodySeriesPoints(item, window, period = bodyHistoryPeriod) {
  const start = bodyWindowStart(window, period);
  const points = (item.points || []).filter((point) => point.date >= start && point.date <= window.end)
    .map((point) => ({ ...point, observedDate: point.observed_at || point.date }));
  return analysisPeriodWeekly(period) ? bodyWeeklyPoints(points, start, window.end) : points;
}

function bodyMetricChart(metric, title, unit, window, period, preferred = {}) {
  const weekly = analysisPeriodWeekly(period);
  const entries = (window.metrics?.[metric] || []).filter((item) => bodySourceShown(item, preferred[metric]));
  const series = entries.map((item, index) => ({
    label: [title, entries.length > 1 && item.source].filter(Boolean).join(" \u00b7 "),
    legendLabel: entries.length > 1 ? item.source : title,
    source: "",
    unit,
    color: index,
    noCurrentLine: true,
    sparse: true,
    // A single measured week is still drawn as a point.
    minPoints: weekly ? 1 : 2,
    cadenceDays: weekly ? 7 : 1,
    edgeMeans: item.edge_means ?? null,
    explanation: "Nur gemessene Tageswerte; fehlende Tage bleiben Lücken.",
    points: bodySeriesPoints(item, window, period),
  }));
  const chart = analysisChart(title, series, unit, bodyWindowStart(window, period), window.end,
    "Gemessene Verlaufswerte. Fehlende Messungen werden nicht ergänzt.",
    // A weekly reading sits on its rolling week's start, so the axis reads in weeks (#3450).
    { sparse: true, calendarWeeks: weekly });
  if (!chart) return null;
  chart.dataset.bodyMetric = metric;
  if (weekly) chart.querySelectorAll(".analysis-info-tooltip").forEach((info) => {
    info.append(h("p", "analysis-reference-note", `${analysisPeriod(period).weeks} rollierende Wochen: letzter Messwert je Woche.`));
  });
  return chart;
}

// The newest shown reading of a metric (``local`` only the athlete's own); on its day the
// athlete's own entry wins over a measurement, as in the current weight (#3252).
function bodyOverviewLatest(metric, body, preferred, local = false) {
  const readings = Object.values(body?.windows || {}).flatMap((window) => (window.metrics?.[metric] || [])
    .filter((item) => bodySourceShown(item, preferred[metric]))
    .flatMap((item) => (item.points || []).filter((point) => point.date >= window.start && point.date <= window.end && analysisValidPoint(point))
      // One series per metric (#3464): each day names its own source.
      .map((point) => {
        // A profile body fat is the athlete's own skinfold (#3569).
        const own = point.source_label ? ["eingetragen", "Hautfalten"].includes(point.source_label) : item.source_provider === null;
        return { ...point, local: own, source: own ? "Eingetragen" : item.source };
      })
      .filter((point) => !local || point.local)));
  const preview = bodyEntryPreview[metric];
  if (preview) {
    readings.splice(0, readings.length, ...readings.filter((point) => !(point.local && point.date === preview.date)));
    if (preview.value != null) readings.push({ date: preview.date, value: preview.value, local: true, source: "Eingetragen" });
  }
  readings.sort((a, b) => a.date.localeCompare(b.date) || Number(a.local) - Number(b.local)
    || (a.observed_at || a.date).localeCompare(b.observed_at || b.date));
  return readings.at(-1) || null;
}

// KFA (#3402): the newest of the folds' body fat and an entered percentage, the folds winning a
// shared day; a scale's or the profile's value is not KFA (#3336). Null while the folds load.
function bodyFoldFat(read, entered) {
  if (!read) return null;
  // A failed skinfold read shows the failure, never an older own value as the current KFA (#4455).
  if (read.failed) return { text: "nicht geladen", failed: true };
  const newest = read.measurements?.[0];
  const fold = newest?.body_fat_pct == null ? null : newest;
  if (entered && !(fold && fold.date >= entered.date)) {
    const method = entered.source_label === "Hautfalten" ? "Eingetragen (Hautfalten)" : "Eingetragen";
    return { value: entered.value, date: entered.date, note: `${method} · ${dateLabel(entered.date)}` };
  }
  if (fold) return { value: fold.body_fat_pct, date: fold.date, note: `Eingetragen (Hautfalten) · ${dateLabel(fold.date)}` };
  return newest ? { text: "unbekannt", note: "ohne Geburtsjahr" } : null;
}

// The fat-free mass of the KFA row: the energy view's own (the reading's weight carried by the
// lean share, #3617) when it rests on the same body fat, else weight x (1 - KFA) (#4455).
function bodyLeanMass(weight, fat, body) {
  if (body?.lean_mass_kg != null && body.date === fat.date && body.body_fat_pct === Math.round(fat.value * 10) / 10) return body.lean_mass_kg;
  return weight.value * (1 - fat.value / 100);
}

function bodyOverviewReading(metric, body, preferred) {
  if (metric === "body_fat_pct") {
    const own = bodyFoldFat(skinfoldRead, bodyOverviewLatest(metric, body, preferred, true));
    if (own) return own;
    // Nothing entered: the value the chart and the energy formulas use is shown with its source, as for the weight (#3930).
    const device = skinfoldRead ? bodyOverviewLatest(metric, body, preferred) : null;
    return device ? { value: device.value, note: `${device.source} · ${dateLabel(device.observed_at || device.date)}`, device: true } : { text: "—" };
  }
  const latest = bodyOverviewLatest(metric, body, preferred);
  return latest ? { value: latest.value, date: latest.date, note: `${latest.source} · ${dateLabel(latest.observed_at || latest.date)}` } : { text: "—" };
}

// A marked weigh-in step the server reads as probable water: a hint, no figure, only for the shown weigh-in (#4047).
const WATER_HINT_CAUSES = { salt: "Salz", carbs: "Kohlenhydrate" };

function waterHintText(hint, reading) {
  if (!hint || hint.date !== reading.date) return null;
  // Loading water around a race is left out of the weight trend (#4913).
  if (hint.causes?.includes("carb_loading")) return "Wasser vom Kohlenhydrat-Laden: zählt nicht im Gewichtstrend";
  if (hint.direction === "down") return "Wahrscheinlich Wasser: gestern wenig Kohlenhydrate nach langer Einheit";
  const named = hint.causes.filter((cause) => WATER_HINT_CAUSES[cause]);
  if (named.length === 1) return `Wahrscheinlich Wasser: gestern ${named[0] === "carbs" ? "viele" : "viel"} ${WATER_HINT_CAUSES[named[0]]}`;
  return named.length ? "Wahrscheinlich Wasser: gestern viel Salz und Kohlenhydrate" : null;
}

// "Hautfalten-Summe" (#4928): the newest site sum, its change since the previous measurement and
// whether it lies beyond the athlete's own measurement error; no row without a measurement.
function skinfoldSumRow(sum) {
  if (!sum) return null;
  const mm = (value) => AppFormat.number(Math.abs(value), { digits: 1, minDigits: 1 });
  let note = `Hautfalten · ${dateLabel(sum.measured_on)}`;
  if (sum.since) {
    const change = `${sum.change_mm < 0 ? "−" : "+"}${mm(sum.change_mm)} mm seit ${dateLabel(sum.since)}`;
    const side = sum.beyond_band ? "über" : "innerhalb";
    const error = sum.band_mm == null ? "Messfehler noch unbekannt" : `${side} deinem Messfehler (± ${mm(sum.band_mm)} mm)`;
    note = `${change} · ${error}`;
  }
  return bodyOverviewRow("skinfold_sum", "Hautfalten-Summe", "mm", { value: sum.mm, note }, null);
}

function bodyOverviewRow(metric, title, unit, reading, edit) {
  return h("tr", { dataset: { metric } }, h("th", { scope: "row" }, title, reading.note && h("small", null, reading.note), reading.hint && h("small", { className: "water-hint" }, reading.hint)),
    h("td", null, reading.value == null ? reading.text : analysisValue(reading.value, unit)), h("td", null, edit));
}

// 3-site skinfolds (#3099) per the profile's sex. The read is kept until a save or a removal.
const SKINFOLD_SITES = { male: ["chest", "abdomen", "thigh"], female: ["triceps", "suprailiac", "thigh"] };

// The skinfold read's list length (backend/athlete/skinfolds.py LIST_LIMIT).
const SKINFOLD_READ_LIMIT = 20;

const SKINFOLD_LABELS = { chest: "Brust", abdomen: "Bauch", thigh: "Oberschenkel", triceps: "Trizeps", suprailiac: "Hüfte" };

// Jackson-Pollock density (a - b*S + c*S² - d*age) as backend/athlete/body_composition.py (M13).
const SKINFOLD_DENSITY = { male: [1.10938, 0.0008267, 0.0000016, 0.0002574], female: [1.0994921, 0.0009929, 0.0000023, 0.0001392] };

let skinfoldRead = null;

// Forgets the read and the energy view built on it, so the next body render reads both again.
function resetSkinfolds() {
  skinfoldRead = null;
  resetEnergy();
}

// A failed read is kept only for the current visit of Körper; the next one reads again (#4455).
function forgetFailedSkinfolds() {
  if (skinfoldRead?.failed) skinfoldRead = null;
}

let skinfoldRequest = null;

// A failed read also re-renders, so the card shows the failure instead of loading forever.
function loadSkinfolds() {
  // One retry first: a busy server can miss one read (#4455).
  skinfoldRequest ||= api("/api/body/skinfolds").catch(() => api("/api/body/skinfolds"))
    .then((read) => { skinfoldRead = read; })
    .catch(() => { skinfoldRead = { failed: true }; })
    .finally(() => {
      skinfoldRequest = null;
      renderBodyAnalysis(state.data?.body_history);
    });
}

function skinfoldDialogSites() {
  return SKINFOLD_SITES[state.data?.profile?.sex === "female" ? "female" : "male"];
}

// Up to three readings per site; the site's value is their median (#3556).
const SKINFOLD_READINGS = 3;

function skinfoldInputs(form, site) {
  return Array.from({ length: SKINFOLD_READINGS }, (_, index) => form.elements[index ? `${site}_${index + 1}` : site]);
}

function skinfoldReadings(form, site) {
  return skinfoldInputs(form, site).map((input) => input.value.trim()).filter(Boolean);
}

function skinfoldMedian(readings) {
  const sorted = readings.map((value) => Number(value.replace(",", "."))).sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// "Deine Messgenauigkeit: ± 0,9 %-Punkte (aus 24 Wiederholungen)" once the repeats suffice (#3556).
function skinfoldRepeatabilityText(read) {
  const found = read?.repeatability;
  if (found?.sd_pct == null) return "";
  return `Deine Messgenauigkeit: ± ${AppFormat.number(found.sd_pct, { digits: 1, minDigits: 1 })} %-Punkte (aus ${found.repeat_sites} Wiederholungen)`;
}

// Siri body fat (%) from the folds in mm, or null outside the accepted folds and ages.
function skinfoldBodyFat(sex, folds, age) {
  if (!(age >= 18 && age <= 80) || folds.some((mm) => !(mm >= 2 && mm <= 80))) return null;
  const total = folds.reduce((sum, mm) => sum + mm, 0);
  const [a, b, c, d] = SKINFOLD_DENSITY[sex];
  return Math.round((495 / (a - b * total + c * total ** 2 - d * age) - 450) * 10) / 10;
}

// Body fat (#3402): one dialog takes a percentage or the folds; a day with an entry of the
// shown mode fills it and offers its removal.
let bodyFatEntries = [];

let bodyFatMode = "pct";

function showSkinfoldResult() {
  const form = document.querySelector("#bodyFatDialogForm");
  const profile = state.data?.profile || {};
  const age = Number(form.elements.date.value.slice(0, 4)) - Number(profile.birth_year);
  const folds = skinfoldDialogSites().map((site) => skinfoldMedian(skinfoldReadings(form, site)));
  const sex = profile.sex === "female" ? "female" : "male";
  const fat = profile.birth_year ? skinfoldBodyFat(sex, folds, age) : null;
  const result = fat == null ? "" : `Ergibt ${analysisValue(fat, "%")} Körperfett`;
  document.querySelector("#bodyFatDialogResult").textContent = [result, skinfoldRepeatabilityText(skinfoldRead)].filter(Boolean).join(" · ");
}

function fillBodyFatDialog() {
  // While editing a queued entry the typed value stays and Löschen stays hidden (review on #3817).
  if (bodyFatOutboxEdit) return;
  const form = document.querySelector("#bodyFatDialogForm");
  const day = form.elements.date.value;
  const entry = bodyFatEntries.find((item) => item.date === day);
  const measured = skinfoldRead?.measurements?.find((item) => item.date === day);
  form.elements.pct.value = entry ? String(entry.pct) : "";
  const values = Object.fromEntries((measured?.folds_mm || []).map((fold) => [fold.site, fold.readings || [fold.mm]]));
  for (const site of skinfoldDialogSites()) skinfoldInputs(form, site).forEach((input, index) => { input.value = values[site]?.[index] ?? ""; });
  document.querySelector("#bodyFatDialogRemove").hidden = !(bodyFatMode === "folds" ? measured : entry);
  showSkinfoldResult();
}

// A hidden field is disabled too, so the form validates only the shown mode.
function setBodyFatMode(mode) {
  bodyFatMode = mode;
  const form = document.querySelector("#bodyFatDialogForm");
  for (const button of form.querySelectorAll("[data-body-fat-mode]")) button.setAttribute("aria-pressed", String(button.dataset.bodyFatMode === mode));
  for (const input of [form.elements.pct, ...skinfoldDialogSites().flatMap((site) => skinfoldInputs(form, site))]) {
    const shown = (input.name === "pct") === (mode === "pct");
    input.disabled = !shown;
    input.closest("label").hidden = !shown;
  }
  document.querySelector("#bodyFatDialogResult").hidden = mode !== "folds";
  fillBodyFatDialog();
}

// The queued entry the open dialog replaces (an edit from the outbox, #3817), else null.
let bodyFatOutboxEdit = null;

async function openBodyFatDialog(edit = null) {
  bindBodyFatDialog();
  bodyFatOutboxEdit = edit;
  const form = document.querySelector("#bodyFatDialogForm");
  // The fold fields sit in the dialog's own form grid, after the percentage, for the profile's sex.
  form.querySelectorAll("[data-skinfold-site]").forEach((label) => label.remove());
  // Each site takes up to three readings in one row; only the first is required (#3556).
  // The label names the first reading; the repeats carry their own name.
  const reading = (site, index) => h("input", { name: index ? `${site}_${index + 1}` : site, type: "number", min: "2", max: "80", step: "0.5", inputMode: "decimal", required: !index,
    ...(index ? { "aria-label": `${SKINFOLD_LABELS[site]}, Messung ${index + 1} (mm)` } : {}) });
  form.elements.pct.closest("label").after(...skinfoldDialogSites().map((site) => h("label", { dataset: { skinfoldSite: site } }, `${SKINFOLD_LABELS[site]} (mm)`,
    h("span", "skinfold-readings", Array.from({ length: SKINFOLD_READINGS }, (_, index) => reading(site, index))))));
  form.elements.date.value = edit?.payload.date || timezoneDateKey(state.data?.profile?.timezone, new Date());
  document.querySelector("#bodyFatDialogStatus").textContent = "";
  for (const button of form.querySelectorAll("button")) setSaving(button, false);
  // Read before opening, so a late answer never overwrites what the athlete typed.
  try { bodyFatEntries = (await api("/api/body/body-fat")).entries; } catch { bodyFatEntries = []; }
  setBodyFatMode("pct");
  // A queued percentage is edited as a percentage: no switch to folds, no removal of a stored day.
  document.querySelector("#bodyFatDialogMode").hidden = Boolean(edit);
  if (edit) {
    form.elements.pct.value = edit.payload.pct;
    document.querySelector("#bodyFatDialogRemove").hidden = true;
  }
  document.querySelector("#bodyFatDialog").showModal();
}

let bodyFatDialogBound = false;

// Bound on the first open, so loading the script touches no dialog.
function bindBodyFatDialog() {
  const form = document.querySelector("#bodyFatDialogForm");
  if (bodyFatDialogBound || !form) return;
  bodyFatDialogBound = true;
  form.elements.date.addEventListener("change", fillBodyFatDialog);
  form.addEventListener("input", (event) => { if (event.target.closest("[data-skinfold-site]")) showSkinfoldResult(); });
  for (const button of form.querySelectorAll("[data-body-fat-mode]")) button.addEventListener("click", () => setBodyFatMode(button.dataset.bodyFatMode));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const day = form.elements.date.value;
    const folds = bodyFatMode === "folds";
    const [path, payload] = folds
      ? ["/api/body/skinfolds", { date: day, folds_mm: Object.fromEntries(skinfoldDialogSites().map((site) => [site, skinfoldReadings(form, site)])) }]
      : ["/api/body/body-fat", { date: day, pct: form.elements.pct.value }];
    await sendBodyEntry("bodyFatDialog", path, payload, document.querySelector("#bodyFatDialogSave"), bodyFatReceipt(day, folds, "gespeichert"), bodyFatOutboxEdit);
  });
  const remove = document.querySelector("#bodyFatDialogRemove");
  remove.addEventListener("click", async () => {
    const day = form.elements.date.value;
    const folds = bodyFatMode === "folds";
    const [name, path] = folds ? ["Messung", "/api/body/skinfolds/remove"] : ["Körperfett", "/api/body/body-fat/remove"];
    if (!await requestConfirmation(`${name} vom ${dateLabel(day)} wird gelöscht.`, { title: `${name} löschen?`, danger: true, confirmLabel: "Löschen" })) return;
    await sendBodyEntry("bodyFatDialog", path, { date: day, confirmed: true }, remove, bodyFatReceipt(day, folds, "gelöscht"));
  });
  document.querySelector("#bodyFatDialogCancel").addEventListener("click", () => document.querySelector("#bodyFatDialog").close());
}

// The athlete's own weigh-ins (#3252): the dialog lists them to fill a day that has one.
let weightRead = null;

function fillWeightDialog() {
  // While editing a queued entry the typed value stays and Löschen stays hidden (review on #3817).
  if (weightOutboxEdit) return;
  const form = document.querySelector("#weightDialogForm");
  const entry = weightRead?.entries.find((item) => item.date === form.elements.date.value);
  form.elements.kg.value = entry ? String(entry.kg) : "";
  document.querySelector("#weightDialogRemove").hidden = !entry;
}

// The queued entry the open dialog replaces (an edit from the outbox, #3817), else null.
let weightOutboxEdit = null;

async function openWeightDialog(edit = null) {
  bindWeightDialog();
  weightOutboxEdit = edit;
  const form = document.querySelector("#weightDialogForm");
  form.elements.date.value = edit?.payload.date || timezoneDateKey(state.data?.profile?.timezone, new Date());
  document.querySelector("#weightDialogStatus").textContent = "";
  for (const button of form.querySelectorAll("button")) setSaving(button, false);
  // Read before opening, so a late answer never overwrites what the athlete typed (#3829).
  try { weightRead = await api("/api/body/weight"); } catch { weightRead = { entries: [] }; }
  fillWeightDialog();
  if (edit) {
    form.elements.kg.value = edit.payload.kg;
    document.querySelector("#weightDialogRemove").hidden = true;
  }
  document.querySelector("#weightDialog").showModal();
}

// The receipt of a body change (#3403): what was done, and the request that puts the day back as it
// was (the day's previous entry, else its removal); sendBodyEntry adds the text and the pushes.
function bodyReceipt(noun, done, undo) {
  return { noun, done, undo };
}

function weightReceipt(day, done) {
  const before = weightRead?.entries.find((item) => item.date === day);
  const undo = before ? ["/api/body/weight", { date: day, kg: before.kg }] : ["/api/body/weight/remove", { date: day, confirmed: true }];
  return bodyReceipt("Gewicht", done, undo);
}

function bodyFatReceipt(day, folds, done) {
  if (folds) {
    // Without the read the earlier measurement is unknown, so no undo is offered.
    if (!skinfoldRead?.measurements) return bodyReceipt("Messung", done, null);
    const before = skinfoldRead.measurements.find((item) => item.date === day);
    // The read lists at most 20 measurements: an older day's earlier state is unknown.
    if (!before && skinfoldRead.measurements.length >= SKINFOLD_READ_LIMIT) return bodyReceipt("Messung", done, null);
    const undo = before ? ["/api/body/skinfolds", { date: day, folds_mm: Object.fromEntries(before.folds_mm.map((fold) => [fold.site, fold.mm])) }] : ["/api/body/skinfolds/remove", { date: day, confirmed: true }];
    return bodyReceipt("Messung", done, undo);
  }
  const before = bodyFatEntries.find((item) => item.date === day);
  const undo = before ? ["/api/body/body-fat", { date: day, pct: before.pct }] : ["/api/body/body-fat/remove", { date: day, confirmed: true }];
  return bodyReceipt("Körperfett", done, undo);
}

// #4267 (option B): the save answers at once; the Garmin and Wahoo pushes run on and the receipt
// follows them through the sync poll for at most two minutes.
// A push's target key is its provider's name in lower case.
const bodyPushName = (key) => key[0].toUpperCase() + key.slice(1);

const BODY_PUSH_FOLLOW_MS = 120_000;

const GARMIN_PUSH_STATES = { running: "running", pending: "failed", needs_weight: "needs_weight", sent: "done", removed: "done", unchanged: "done", restored: "done" };

// How a finished Wahoo push ended (its diagnostics enum); a final refusal is not retried.
const WAHOO_PUSH_STATES = { sent: "done", unchanged: "done", scope_missing: "scope", http_4xx: "refused" };

let bodyPushFollows = [];

// Each push's state from the save's answer: running, done, failed or needs_weight; off is no push.
function bodyPushTargets(garmin, wahoo) {
  const targets = { garmin: GARMIN_PUSH_STATES[garmin], wahoo: { running: "running", pending: "failed" }[wahoo] };
  return Object.fromEntries(Object.entries(targets).filter(([, value]) => value));
}

function bodyPushText(targets, done) {
  const keys = Object.keys(targets);
  const names = (list) => list.map(bodyPushName).join(" und ");
  if (keys.some((key) => targets[key] === "running")) return `An ${names(keys)} senden…`;
  const saved = keys.filter((key) => targets[key] === "done");
  const verb = done === "gespeichert" ? "gespeichert" : "aktualisiert";
  return [
    saved.length ? `✓ In ${names(saved)} ${verb}` : "",
    ...keys.filter((key) => targets[key] === "failed").map((key) => `${bodyPushName(key)}-Sync fehlgeschlagen – wird erneut versucht.`),
    targets.garmin === "needs_weight" ? "Garmin braucht ein Gewicht am selben Tag." : "",
    targets.wahoo === "refused" ? "Wahoo-Sync fehlgeschlagen." : "",
    targets.wahoo === "scope" ? "Wahoo: Berechtigung fehlt – Wahoo neu verbinden." : "",
  ].filter(Boolean).join(" · ");
}

const bodyPushFailed = (targets) => Object.values(targets).some((value) => !["running", "done"].includes(value));

function renderBodyPushLine(line, targets, done) {
  const running = Object.values(targets).includes("running");
  line.classList.toggle("is-loading", running);
  line.replaceChildren(...(running ? [h("span", { className: "button-spinner", "aria-hidden": "true" })] : []), bodyPushText(targets, done));
}

// One followed receipt against a sync status asked for after its save: a push that stopped running
// takes its day's outcome (after a restart: still pending is failed, else done).
function settleBodyPush(follow, pushes) {
  const { wahoo = {}, garmin = {} } = pushes;
  if (follow.targets.garmin === "running" && !garmin.running?.includes(follow.day)) {
    const outcome = garmin.outcomes?.[follow.day] ?? (garmin.pending?.includes(follow.day) ? "pending" : "sent");
    follow.targets.garmin = GARMIN_PUSH_STATES[outcome];
    if (!follow.targets.garmin) delete follow.targets.garmin;
  }
  if (follow.targets.wahoo === "running" && !wahoo.running) follow.targets.wahoo = WAHOO_PUSH_STATES[wahoo.outcome] || (wahoo.pending ? "failed" : "done");
}

// The sync poll's body pushes. A followed receipt ends done or failed; after two minutes its line
// turns neutral; a closed toast gets the end in a second one. A status asked for before a save
// (requestedAt) settles nothing of it. Returns whether to keep polling fast.
function followBodyPush(pushes, requestedAt = Date.now()) {
  const toastNode = document.querySelector("#toast");
  bodyPushFollows = bodyPushFollows.filter((follow) => {
    const shown = follow.line.isConnected && toastNode?.classList.contains("show");
    if (Date.now() > follow.until) {
      if (shown) { follow.line.classList.remove("is-loading"); follow.line.replaceChildren("Wird im Hintergrund weiter übertragen."); }
      return false;
    }
    if (!pushes || requestedAt < follow.since) return true;
    settleBodyPush(follow, pushes);
    if (Object.values(follow.targets).includes("running")) return true;
    const failed = bodyPushFailed(follow.targets);
    if (!shown) toast(bodyPushText(follow.targets, follow.done), failed);
    else {
      renderBodyPushLine(follow.line, follow.targets, follow.done);
      if (failed) toastNode.classList.add("error");
    }
    return false;
  });
  return bodyPushFollows.length > 0;
}

// The receipt stays in the toast with "Rückgängig" and the push line a little longer than a plain message.
function showBodyReceipt(receipt, day) {
  const targets = bodyPushTargets(receipt.garmin, receipt.wahoo);
  toast(receipt.text, bodyPushFailed(targets));
  const node = document.querySelector("#toast");
  if (receipt.undo) {
    const undo = h("button", { type: "button", className: "message-undo" }, "Rückgängig");
    undo.addEventListener("click", async () => {
      setSaving(undo, true);
      const [path, payload] = receipt.undo;
      try {
        const read = await api(path, { method: "PUT", body: JSON.stringify(payload) });
        previewBodyEntry(path, payload);
        showBodyReceipt({ text: "Zurückgenommen.", done: "zurückgenommen", garmin: read?.remote, wahoo: read?.remote_wahoo }, day);
        void bodyEntryChanged();
      } catch (error) {
        setSaving(undo, false);
        toast(error.message, true);
      }
    });
    node?.append(undo);
  }
  if (Object.keys(targets).length) {
    const line = h("span", "body-push");
    renderBodyPushLine(line, targets, receipt.done);
    node?.append(line);
    if (Object.values(targets).includes("running")) {
      const since = Date.now();
      bodyPushFollows.push({ day, targets, done: receipt.done, line, since, until: since + BODY_PUSH_FOLLOW_MS });
      scheduleSyncPoll(SYNC_POLL_ACTIVE_MS);
    }
  }
  if (!receipt.undo && !Object.keys(targets).length) return;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(hideToast, 10000);
}

// A saved or removed body value reaches the body values and the energy table on the next read.
// Only the newest read of overlapping saves is applied, and it ends the previews (#4378).
let bodyReadGeneration = 0;

async function bodyEntryChanged() {
  const generation = ++bodyReadGeneration;
  // The save stands; a failed re-read is reported outside the closed dialog.
  try {
    resetEnergy();
    renderDiaryEnergy();
    const result = await api("/api/body/history");
    if (generation !== bodyReadGeneration) return;
    state.data.body_history = result;
    bodyEntryPreview = {};
    renderBodyAnalysis(state.data.body_history);
  } catch (error) {
    if (generation !== bodyReadGeneration) return;
    bodyEntryPreview = {};
    renderBodyAnalysis(state.data?.body_history);
    // A receipt still on screen keeps its Undo and push line; the failure joins it as a line.
    const node = document.querySelector("#toast");
    if (node?.classList.contains("show") && node.querySelector(".message-undo, .body-push")) {
      node.append(h("span", "body-push", error.message));
      node.classList.add("error");
    } else toast(error.message, true);
  }
}

// The saved or removed weight or body fat, shown in the body values until the re-read replaces it (#4378).
// A skinfold change has no value to show: its read is dropped and loads again with the next render.
let bodyEntryPreview = {};

const BODY_PREVIEW_METRICS = { "/api/body/weight": ["weight_kg", "kg"], "/api/body/body-fat": ["body_fat_pct", "pct"] };

function previewBodyEntry(path, payload) {
  const removed = path.endsWith("/remove");
  const [metric, field] = BODY_PREVIEW_METRICS[removed ? path.slice(0, -"/remove".length) : path] || [];
  if (!metric) return resetSkinfolds();
  const value = Number(String(payload[field]).replace(",", "."));
  if (!removed && !Number.isFinite(value)) return;
  bodyEntryPreview = { ...bodyEntryPreview, [metric]: { date: payload.date, value: removed ? null : value } };
  // The re-read renders again, so a failed render here is not reported.
  try { renderBodyAnalysis(state.data?.body_history); } catch { /* shown by the re-read */ }
}

// The weight, the body fat and the skinfold save wait in the outbox when the server cannot be
// reached (#3761, #4915); a removal and an undo do not. A named entry also names its value in the receipt.
const OUTBOX_BODY_ENTRIES = {
  "/api/body/weight": { kind: "weight", named: true, label: (payload) => `Gewicht ${AppFormat.number(payload.kg, { digits: 1 })} kg` },
  "/api/body/body-fat": { kind: "body-fat", named: true, label: (payload) => `Körperfett ${AppFormat.percent(payload.pct)}` },
  "/api/body/skinfolds": { kind: "skinfolds", label: () => "Hautfalten" },
};

async function sendBodyEntry(dialog, path, payload, button, receipt, replaces = null) {
  const status = document.querySelector(`#${dialog}Status`);
  setSaving(button, true);
  let read;
  try {
    const own = OUTBOX_BODY_ENTRIES[path];
    read = own
      ? await saveOwnEntry({ kind: own.kind, method: "PUT", path, payload, label: `${own.label(payload)} · ${dateLabel(payload.date)}`, replaces })
      : await api(path, { method: "PUT", body: JSON.stringify(payload) });
  } catch (error) {
    // The queued entry is gone meanwhile: the next save goes out as a new one (Gitar on #3830).
    if (error?.reason === "outbox_entry_gone") {
      if (dialog === "weightDialog") weightOutboxEdit = null;
      if (dialog === "bodyFatDialog") bodyFatOutboxEdit = null;
    }
    status.textContent = error.message;
    setSaving(button, false);
    return false;
  }
  document.querySelector(`#${dialog}`).close();
  setSaving(button, false);
  if (read?.outboxEntry) {
    toast(`${read.outboxEntry.label} wartet, noch nicht gesendet.`);
    return true;
  }
  // The value and the receipt show at once; the re-read follows and replaces the value (#4378).
  previewBodyEntry(path, payload);
  // A save names its value and day ("Gewicht 78,4 kg · 27.11. gespeichert."), a removal its kind.
  const own = OUTBOX_BODY_ENTRIES[path];
  const text = own?.named ? `${own.label(payload)} · ${dateLabel(payload.date)} ${receipt.done}.` : `${receipt.noun} ${receipt.done}.`;
  showBodyReceipt({ ...receipt, text, garmin: read?.remote, wahoo: read?.remote_wahoo }, payload.date);
  void bodyEntryChanged();
  return true;
}

let weightDialogBound = false;

function bindWeightDialog() {
  const form = document.querySelector("#weightDialogForm");
  if (weightDialogBound || !form) return;
  weightDialogBound = true;
  form.elements.date.addEventListener("change", fillWeightDialog);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const day = form.elements.date.value;
    await sendBodyEntry("weightDialog", "/api/body/weight", { date: day, kg: form.elements.kg.value }, document.querySelector("#weightDialogSave"), weightReceipt(day, "gespeichert"), weightOutboxEdit);
  });
  const remove = document.querySelector("#weightDialogRemove");
  remove.addEventListener("click", async () => {
    const day = form.elements.date.value;
    if (!await requestConfirmation(`Das Gewicht vom ${dateLabel(day)} wird gelöscht.`, { title: "Gewicht löschen?", danger: true, confirmLabel: "Löschen" })) return;
    await sendBodyEntry("weightDialog", "/api/body/weight/remove", { date: day, confirmed: true }, remove, weightReceipt(day, "gelöscht"));
  });
  document.querySelector("#weightDialogCancel").addEventListener("click", () => document.querySelector("#weightDialog").close());
}

// Reads the skinfolds again after a failed read (#4455).
function bodyRetryButton() {
  const button = messageActionButton("refresh", "Erneut laden");
  button.addEventListener("click", () => {
    button.disabled = true;
    resetSkinfolds();
    renderBodyAnalysis(state.data?.body_history);
  }, { once: true });
  return button;
}

// The kcal field names deficit or surplus, hides for "Halten", and shows its body weight per week.
function updateEnergyGoalDialog() {
  const form = document.querySelector("#energyGoalDialogForm");
  const goal = form.elements.goal.value;
  const kcal = Number(form.elements.kcal.value);
  form.elements.kcal.closest("label").hidden = goal === "hold";
  form.elements.kcal.required = goal !== "hold";
  document.querySelector("#energyGoalDialogKcalLabel").textContent = ENERGY_GOAL_KCAL_LABELS[goal] || "";
  const density = energyRead?.deficit?.kcal_per_kg || PRIOR_KCAL_PER_KG;
  const week = deficitDecimal(kcal * 7 / density);
  document.querySelector("#energyGoalDialogWeek").textContent = goal !== "hold" && kcal > 0 ? `≈ ${week} kg Körpergewicht pro Woche` : "";
}

let energyGoalDialogBound = false;

function bindEnergyGoalDialog() {
  const form = document.querySelector("#energyGoalDialogForm");
  if (energyGoalDialogBound || !form) return;
  energyGoalDialogBound = true;
  form.addEventListener("input", updateEnergyGoalDialog);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const goal = form.elements.goal.value;
    void saveEnergyGoal({ energy_goal: goal, energy_goal_kcal: goal === "hold" ? "" : form.elements.kcal.value }, document.querySelector("#energyGoalDialogSave"));
  });
  const remove = document.querySelector("#energyGoalDialogRemove");
  remove.addEventListener("click", () => void saveEnergyGoal({ energy_goal: "", energy_goal_kcal: "" }, remove));
  document.querySelector("#energyGoalDialogCancel").addEventListener("click", () => document.querySelector("#energyGoalDialog").close());
}

function openEnergyGoalDialog() {
  bindEnergyGoalDialog();
  const form = document.querySelector("#energyGoalDialogForm");
  const profile = state.data?.profile || {};
  form.elements.goal.value = ENERGY_GOAL_NAMES[profile.energy_goal] ? profile.energy_goal : "lose";
  form.elements.kcal.value = profile.energy_goal_kcal || "500";
  document.querySelector("#energyGoalDialogRemove").hidden = !ENERGY_GOAL_NAMES[profile.energy_goal];
  document.querySelector("#energyGoalDialogStatus").textContent = "";
  for (const button of form.querySelectorAll("button")) setSaving(button, false);
  updateEnergyGoalDialog();
  document.querySelector("#energyGoalDialog").showModal();
}

// The goal is a profile patch; the diary's energy read is priced again with it.
async function saveEnergyGoal(patch, button) {
  setSaving(button, true);
  try {
    const change = await saveProfilePatch(patch);
    document.querySelector("#energyGoalDialog").close();
    const redraw = () => {
      resetEnergy();
      renderBodyAnalysis(state.data?.body_history);
      renderDiaryEnergy();
    };
    redraw();
    // A receipt with "Rückgängig" like every other write (#5024).
    showProfileReceipt(patch.energy_goal ? "Energieziel gespeichert." : "Energieziel entfernt.", change, redraw);
  } catch (error) {
    document.querySelector("#energyGoalDialogStatus").textContent = error.message;
    setSaving(button, false);
  }
}

// Verlauf shows the deficit card of the selected period (#3606, #3704), then the scale above
// "Tagesverlauf" (#3548); any loaded read serves both, as neither depends on the diary's day. The
// Bilanz takes its goal from the same read, so it is drawn again with it.
function renderNutritionFit() {
  const slot = document.querySelector("#nutritionFitScale");
  if (!slot) return;
  const key = verlaufPeriod().key;
  const pending = energyPending(null, longPeriodShown());
  slot.replaceChildren(...(pending ? [pending] : [energyDeficitCard(energyRead, key), energyFitScale(energyRead, key)].filter(Boolean)));
  if (nutritionWeekShown) renderNutritionGoalParts(nutritionWeekShown);
}

function renderDiaryEnergy() {
  // "Tag mit Plan" stands between the two slots (#5069).
  const slot = document.querySelector("#nutritionEnergy");
  const more = document.querySelector("#nutritionEnergyMore");
  if (!slot || !more) return;
  // A diary render with the read already shown keeps the table, so an open "i" stays open (#3379).
  // Another diary day needs its own read (#3395), so only the same day's read is kept; a changed plan row builds it again.
  const plan = JSON.stringify(energyRead?.goal ? energyPlanRow(energyRead) : null);
  if (energyRead && slot.energyShown === energyRead && slot.energyPlan === plan && energyReadDay === energyDay()) return;
  const { head, more: folds } = energyDiaryCards();
  slot.replaceChildren(...head);
  more.replaceChildren(...folds);
  slot.energyShown = energyRead;
  slot.energyPlan = plan;
}

const BODY_COMPOSITION_ROWS = [
  ["muscle_mass", "Muskelmasse", "kg"], ["bone_mass", "Knochenmasse", "kg"], ["body_water", "Körperwasser", "%"],
  ["visceral_fat", "Viszeralfett", ""], ["metabolic_age", "Stoffwechselalter", "Jahre"], ["bmi", "BMI", "kg/m²"], ["physique_rating", "Körperbautyp", ""],
];

function renderBodyAnalysis(body) {
  const root = document.getElementById("bodyAnalysisCharts");
  if (!root) return;
  const openDetails = new Set([...root.querySelectorAll("details[open]")].map((item) => item.querySelector("summary")?.textContent));
  root.replaceChildren();
  if (!skinfoldRead) loadSkinfolds();
  const metrics = [
    ["weight_kg", "Gewicht", "kg"],
    ["body_fat_pct", "Körperfett", "%"],
  ];
  const preferred = body?.preferred_providers || {};
  const weight = bodyOverviewReading("weight_kg", body, preferred);
  // The weight's water hint comes with the energy read; Körper starts it when no view has (#4047).
  if (!energyRead) loadEnergy("");
  weight.hint = waterHintText(energyRead?.water_hint, weight);
  const fat = bodyOverviewReading("body_fat_pct", body, preferred);
  // A failed skinfold read offers a retry instead of the pencil (#4455).
  const fatAction = fat.failed ? bodyRetryButton() : bodyEditButton("Körperfett eintragen", openBodyFatDialog);
  const fatRow = bodyOverviewRow("body_fat_pct", "Körperfett", "%", fat, fatAction);
  fatRow.addEventListener("click", (event) => { if (!event.target.closest("button")) void openBodyFatDialog(); });
  const rows = [bodyOverviewRow("weight_kg", "Gewicht", "kg", weight, bodyEditButton("Gewicht eintragen", openWeightDialog)), fatRow, skinfoldSumRow(skinfoldRead?.sum)].filter(Boolean);
  // The fat-free mass stays derived from the two values, without a pencil (#3402).
  if (weight.value != null && fat.value != null && !fat.device) rows.push(bodyOverviewRow("lean_mass_kg", "Fettfreie Masse", "kg", { value: bodyLeanMass(weight, fat, energyRead?.body) }, null));
  // The scale's other values, Garmin's newest each, read-only (#4799).
  for (const [metric, title, unit] of BODY_COMPOSITION_ROWS) {
    const read = body?.composition?.[metric];
    if (read) rows.push(bodyOverviewRow(metric, title, unit, { value: read.value, note: `${read.source} · ${dateLabel(read.date)}` }, null));
  }
  rows.push(energyGoalRow(), mealCountRow(), mealDraftsRow());
  root.append(h("section", "analysis-chart-card", h("table", { className: "current-performance-table", dataset: { bodyOverview: "" } }, h("caption", null, "Körperwerte"), h("tbody", null, rows))));
  const key = analysisPeriod(bodyHistoryPeriod).key;
  // 6 and 12 Monate read their own body window once; until it arrives the 3 Monate stay drawn.
  const long = trendHistoryFor(bodyHistoryPeriod, BASE_PERIOD_DAYS, () => renderBodyAnalysis(body));
  const window = long?.windows?.[key] || body?.windows?.[key] || body?.windows?.["91d"];
  root.append(analysisPeriodControls("Zeitraum für Körper", bodyHistoryPeriod, (period) => {
    bodyHistoryPeriod = period;
    renderBodyAnalysis(body);
  }, { trend: true, remember: "body" }));
  if (!window?.start || !window?.end) {
    root.append(h("p", "empty", "Noch keine Körper-Historie verfügbar."));
    return;
  }
  for (const [metric, title, unit] of metrics) {
    const chart = bodyMetricChart(metric, title, unit, window, bodyHistoryPeriod, preferred);
    if (chart) root.append(chart);
  }
  root.querySelectorAll("details").forEach((details) => { details.open = openDetails.has(details.querySelector("summary")?.textContent); });
}

// One bucket per seven days from `start`, the last one cut at `end`. `summarize` turns a week's valid
// readings into the fields of its point; a week without any is a gap (value null) carrying `gap`.
// Each point is dated at its week's first day, so the unfinished week keeps its own slot (#3450).
function analysisWeeklyPoints(points, start, end, summarize, gap = {}) {
  const weeks = [];
  for (let weekStart = start; weekStart <= end; weekStart = addDateKey(weekStart, 7)) {
    const last = addDateKey(weekStart, 6);
    const readings = points.filter((point) => point.date >= weekStart && point.date <= last && point.date <= end && analysisValidPoint(point));
    weeks.push(readings.length ? { ...summarize(readings), date: weekStart } : { date: weekStart, value: null, ...gap });
  }
  return weeks;
}
