// R10：登录页纯 SVG 图表模块（零依赖；由 app.js 注入 node/emptyNote 助手）。
(() => {
  "use strict";

  function createCharts({ node, emptyNote }) {
  // ------------------------------------------------------------------ 纯 SVG 图表（零依赖）
  const SVG_NS = "http://www.w3.org/2000/svg";

  function svgNode(tag, attrs = {}) {
    const element = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      element.setAttribute(key, String(value));
    }
    return element;
  }

  function chartLegend(series) {
    const legend = node("div", "chart-legend");
    for (const item of series) {
      const entry = node("span");
      const dot = node("i");
      dot.style.background = item.color;
      entry.append(dot, node("span", null, item.name));
      legend.appendChild(entry);
    }
    return legend;
  }

  function lineChart(series, { width = 760, height = 190 } = {}) {
    const points = series.flatMap((item) => item.data || []);
    if (points.length < 2) {
      return emptyNote("历史点还不多（每分钟采样一次），聊几句后再来看。");
    }
    const pad = { left: 34, right: 12, top: 12, bottom: 24 };
    let minAt = Math.min(...points.map((item) => item.at));
    let maxAt = Math.max(...points.map((item) => item.at));
    if (maxAt - minAt < 60000) {
      minAt -= 1800000;
      maxAt += 1800000;
    }
    const x = (at) =>
      pad.left + ((at - minAt) / (maxAt - minAt)) * (width - pad.left - pad.right);
    const y = (value) =>
      pad.top + (1 - value) * (height - pad.top - pad.bottom);

    const chart = svgNode("svg", {
      viewBox: `0 0 ${width} ${height}`,
      class: "chart",
      role: "img",
      "aria-label": "状态曲线",
    });
    for (let step = 0; step <= 4; step += 1) {
      const value = step / 4;
      const lineY = y(value);
      chart.appendChild(
        svgNode("line", {
          x1: pad.left,
          x2: width - pad.right,
          y1: lineY,
          y2: lineY,
          class: "chart-grid",
        })
      );
      const label = svgNode("text", {
        x: pad.left - 6,
        y: lineY + 3,
        class: "chart-label",
        "text-anchor": "end",
      });
      label.textContent = value.toFixed(2);
      chart.appendChild(label);
    }
    const timeLabel = (at, anchor) => {
      const text = svgNode("text", {
        x: x(at),
        y: height - 6,
        class: "chart-label",
        "text-anchor": anchor,
      });
      const date = new Date(at * 1000);
      text.textContent = `${String(date.getHours()).padStart(2, "0")}:${String(
        date.getMinutes()
      ).padStart(2, "0")}`;
      return text;
    };
    chart.append(
      timeLabel(minAt, "start"),
      timeLabel((minAt + maxAt) / 2, "middle"),
      timeLabel(maxAt, "end")
    );

    for (const item of series) {
      const data = (item.data || []).filter((point) => Number.isFinite(point.at));
      if (!data.length) continue;
      if (data.length >= 2) {
        const polyline = svgNode("polyline", {
          points: data.map((point) => `${x(point.at)},${y(point.value)}`).join(" "),
          class: "chart-line",
          stroke: item.color,
        });
        chart.appendChild(polyline);
        const area = svgNode("polygon", {
          points: `${x(data[0].at)},${y(0)} ${data
            .map((point) => `${x(point.at)},${y(point.value)}`)
            .join(" ")} ${x(data[data.length - 1].at)},${y(0)}`,
          fill: item.color,
          opacity: "0.08",
        });
        chart.insertBefore(area, chart.firstChild.nextSibling);
      }
      const last = data[data.length - 1];
      chart.appendChild(
        svgNode("circle", {
          cx: x(last.at),
          cy: y(last.value),
          r: 3,
          fill: item.color,
        })
      );
    }
    return chart;
  }

  function radarChart(items, { size = 230 } = {}) {
    if (items.length < 3) return emptyNote("数据不足，暂不绘制雷达图。");
    const cx = size / 2;
    const cy = size / 2 + 4;
    const radius = size * 0.31;
    const angle = (index) => -Math.PI / 2 + (index * Math.PI * 2) / items.length;
    const point = (index, ratio) => [
      cx + Math.cos(angle(index)) * radius * ratio,
      cy + Math.sin(angle(index)) * radius * ratio,
    ];
    const chart = svgNode("svg", {
      viewBox: `0 0 ${size} ${size}`,
      class: "chart chart-radar",
      role: "img",
      "aria-label": "状态雷达",
    });
    for (const ratio of [0.25, 0.5, 0.75, 1]) {
      const ring = svgNode("polygon", {
        points: items
          .map((_, index) => point(index, ratio).join(","))
          .join(" "),
        class: "chart-grid-ring",
      });
      chart.appendChild(ring);
    }
    items.forEach((item, index) => {
      const [ax, ay] = point(index, 1);
      chart.appendChild(
        svgNode("line", {
          x1: cx,
          y1: cy,
          x2: ax,
          y2: ay,
          class: "chart-grid",
        })
      );
      const [lx, ly] = point(index, 1.2);
      const label = svgNode("text", {
        x: lx,
        y: ly,
        class: "chart-label",
        "text-anchor": lx > cx + 2 ? "start" : lx < cx - 2 ? "end" : "middle",
        "dominant-baseline": "middle",
      });
      label.textContent = item.label;
      chart.appendChild(label);
    });
    const polygon = svgNode("polygon", {
      points: items
        .map((item, index) =>
          point(index, Math.max(0.04, Math.min(1, Number(item.value) || 0))).join(",")
        )
        .join(" "),
      class: "chart-radar-data",
    });
    chart.appendChild(polygon);
    return chart;
  }

  function barChart(items) {
    const box = node("div", "bar-chart");
    const max = Math.max(1, ...items.map((item) => Number(item.value) || 0));
    for (const item of items) {
      const row = node("div", "bar-row");
      row.append(node("span", "bar-label", item.label));
      const track = node("div", "bar-track");
      const fill = node("i");
      fill.style.width = `${Math.round(((Number(item.value) || 0) / max) * 100)}%`;
      if (item.color) fill.style.background = item.color;
      track.appendChild(fill);
      row.append(track, node("span", "bar-value", String(item.value ?? 0)));
      box.appendChild(row);
    }
    return box;
  }

    return { svgNode, chartLegend, lineChart, radarChart, barChart };
  }

  window.CtmCharts = { createCharts };
})();
