/* GEO Intelligence Platform - Admin Portal Chart.js helpers */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    const payloadEl = document.getElementById("adminChartPayload");
    if (!payloadEl || !window.Chart) return;
    const data = JSON.parse(payloadEl.textContent || "{}");

    const regCanvas = document.getElementById("adminRegistrationsChart");
    if (regCanvas && data.months) {
      new Chart(regCanvas, {
        type: "line",
        data: {
          labels: data.months,
          datasets: [{
            label: "New Customers",
            data: data.registrations || [],
            borderColor: "#1d4ed8",
            backgroundColor: "rgba(29, 78, 216, 0.08)",
            tension: 0.25,
            fill: true,
          }],
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } }, plugins: { legend: { position: "bottom" } } },
      });
    }

    const revCanvas = document.getElementById("adminRevenueChart");
    if (revCanvas && data.months) {
      new Chart(revCanvas, {
        type: "bar",
        data: {
          labels: data.months,
          datasets: [{
            label: "Collected Revenue (Received Payments)",
            data: data.revenue || [],
            backgroundColor: "#059669",
            borderRadius: 4,
          }],
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } }, plugins: { legend: { position: "bottom" } } },
      });
    }

    const subCanvas = document.getElementById("adminSubDistChart");
    if (subCanvas && data.sub_dist_labels && data.sub_dist_labels.length) {
      new Chart(subCanvas, {
        type: "doughnut",
        data: {
          labels: data.sub_dist_labels,
          datasets: [{ data: data.sub_dist_values || [], backgroundColor: ["#059669", "#f59e0b", "#64748b", "#dc2626"] }],
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "bottom" } } },
      });
    }

    const planCanvas = document.getElementById("adminPlanDistChart");
    if (planCanvas && data.plan_dist_labels && data.plan_dist_labels.length) {
      new Chart(planCanvas, {
        type: "bar",
        data: {
          labels: data.plan_dist_labels,
          datasets: [{ label: "Current Subscriptions", data: data.plan_dist_values || [], backgroundColor: "#2563eb", borderRadius: 4 }],
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } }, plugins: { legend: { position: "bottom" } } },
      });
    }

    const execCanvas = document.getElementById("adminExecutionsChart");
    if (execCanvas && data.months) {
      new Chart(execCanvas, {
        type: "bar",
        data: {
          labels: data.months,
          datasets: [
            { label: "Total Executions", data: data.executions_total || [], backgroundColor: "#2563eb", borderRadius: 4 },
            { label: "Failed Executions", data: data.executions_failed || [], backgroundColor: "#dc2626", borderRadius: 4 },
          ],
        },
        options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } }, plugins: { legend: { position: "bottom" } } },
      });
    }
  });
})();
