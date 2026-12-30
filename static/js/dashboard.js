/* GEO Intelligence Platform - Chart.js & UX Confirmation Helpers */
(function () {
  "use strict";

  // Confirmation modal handler for destructive or expensive actions
  document.addEventListener("DOMContentLoaded", function () {
    const confirmModalEl = document.getElementById("geoConfirmModal");
    if (confirmModalEl) {
      const confirmModal = new bootstrap.Modal(confirmModalEl);
      const msgEl = document.getElementById("geoConfirmMessage");
      const proceedBtn = document.getElementById("geoConfirmProceed");
      let pendingForm = null;

      document.querySelectorAll("form[data-confirm]").forEach(function (form) {
        form.addEventListener("submit", function (e) {
          if (form.dataset.confirmed === "true") {
            return;
          }
          e.preventDefault();
          pendingForm = form;
          msgEl.textContent = form.dataset.confirm || "Are you sure you want to proceed?";
          confirmModal.show();
        });
      });

      proceedBtn.addEventListener("click", function () {
        if (pendingForm) {
          pendingForm.dataset.confirmed = "true";
          confirmModal.hide();
          pendingForm.submit();
        }
      });
    }

    // Sidebar Active Business switcher loading state (preserves current page via ?target=)
    const sidebarSwitchLinks = document.querySelectorAll("[data-sidebar-business-switch='true']");
    if (sidebarSwitchLinks.length) {
      const spinner = document.getElementById("sidebarSwitchSpinner");
      const switchContent = document.getElementById("businessSwitchContent");
      const overlay = switchContent ? switchContent.querySelector(".geo-switch-overlay") : null;

      const resetSidebarSwitchUi = function () {
        if (spinner) spinner.classList.add("d-none");
        if (overlay) overlay.classList.add("d-none");
        if (switchContent) {
          switchContent.classList.remove("is-loading");
          switchContent.removeAttribute("aria-busy");
        }
      };

      sidebarSwitchLinks.forEach(function (link) {
        link.addEventListener("click", function () {
          if (link.classList.contains("active")) {
            return;
          }
          if (spinner) spinner.classList.remove("d-none");
          if (switchContent && overlay) {
            const name = link.dataset.businessName || "";
            const label = overlay.querySelector("span:last-child");
            if (label && name) {
              label.textContent = "Loading " + name + "\u2026";
            }
            overlay.classList.remove("d-none");
            switchContent.classList.add("is-loading");
            switchContent.setAttribute("aria-busy", "true");
          }
        });
      });

      window.addEventListener("pageshow", function (event) {
        if (event.persisted) {
          resetSidebarSwitchUi();
        }
      });
    }

    // Overview Historical Trend Chart
    const trendCanvas = document.getElementById("visibilityTrendChart");
    const payloadScript = document.getElementById("dashboardChartPayload");
    if (trendCanvas && payloadScript && window.Chart) {
      const data = JSON.parse(payloadScript.textContent || "{}");
      if (data.labels && data.labels.length > 0) {
        new Chart(trendCanvas, {
          type: "line",
          data: {
            labels: data.labels,
            datasets: [
              {
                label: "Brand Mention Rate (%)",
                data: data.mention_rate,
                borderColor: "#2563eb",
                backgroundColor: "rgba(37, 99, 235, 0.08)",
                tension: 0.25,
                fill: true,
              },
              {
                label: "Website Citation Rate (%)",
                data: data.citation_rate,
                borderColor: "#059669",
                backgroundColor: "rgba(5, 150, 105, 0.06)",
                tension: 0.25,
                fill: false,
              },
              {
                label: "Recommendation Rate (%)",
                data: data.recommendation_rate,
                borderColor: "#d97706",
                tension: 0.25,
                fill: false,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: { min: 0, max: 100, ticks: { callback: (v) => v + "%" } },
            },
            plugins: { legend: { position: "bottom" } },
          },
        });
      }
    }

    // Platform Trend Chart (OpenAI vs Gemini — hide disabled provider series with no historical data)
    const platCanvas = document.getElementById("platformTrendChart");
    if (platCanvas && payloadScript && window.Chart) {
      const data = JSON.parse(payloadScript.textContent || "{}");
      if (data.labels && data.labels.length > 0) {
        const hasOpenAI = Array.isArray(data.openai_mention) && data.openai_mention.some((v) => v !== null && v !== undefined);
        const hasGemini = Array.isArray(data.gemini_mention) && data.gemini_mention.some((v) => v !== null && v !== undefined);
        const datasets = [];
        if (hasOpenAI) {
          datasets.push({
            label: "OpenAI Mention Rate (%)",
            data: data.openai_mention,
            borderColor: "#10a37f",
            tension: 0.25,
          });
        }
        if (hasGemini || !hasOpenAI) {
          datasets.push({
            label: "Gemini Mention Rate (%)",
            data: data.gemini_mention,
            borderColor: "#2563eb",
            tension: 0.25,
          });
        }
        new Chart(platCanvas, {
          type: "line",
          data: {
            labels: data.labels,
            datasets: datasets,
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: { min: 0, max: 100, ticks: { callback: (v) => v + "%" } },
            },
            plugins: { legend: { position: "bottom" } },
          },
        });
      }
    }

    // Competitor Comparison Bar Chart
    const compCanvas = document.getElementById("competitorComparisonChart");
    const compScript = document.getElementById("competitorChartPayload");
    if (compCanvas && compScript && window.Chart) {
      const cData = JSON.parse(compScript.textContent || "{}");
      if (cData.labels && cData.labels.length > 0) {
        new Chart(compCanvas, {
          type: "bar",
          data: {
            labels: cData.labels,
            datasets: [
              {
                label: "Mention Rate (%)",
                data: cData.mention_rates,
                backgroundColor: "#2563eb",
                borderRadius: 4,
              },
              {
                label: "Recommendation Rate (%)",
                data: cData.recommendation_rates,
                backgroundColor: "#059669",
                borderRadius: 4,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: { y: { min: 0, max: 100, ticks: { callback: (v) => v + "%" } } },
            plugins: { legend: { position: "bottom" } },
          },
        });
      }
    }

    // Citation Platform Trend Chart (hide disabled provider series with zero historical citations)
    const citCanvas = document.getElementById("citationTrendChart");
    const citScript = document.getElementById("citationTrendPayload");
    if (citCanvas && citScript && window.Chart) {
      const tData = JSON.parse(citScript.textContent || "{}");
      if (tData.labels && tData.labels.length > 0) {
        const hasOaCit = Array.isArray(tData.openai_customer) && tData.openai_customer.some((v) => v && v > 0);
        const hasGmCit = Array.isArray(tData.gemini_customer) && tData.gemini_customer.some((v) => v && v > 0);
        const citDatasets = [];
        if (hasOaCit) {
          citDatasets.push({ label: "OpenAI Customer Citations", data: tData.openai_customer, backgroundColor: "#10a37f", borderRadius: 4 });
        }
        if (hasGmCit || !hasOaCit) {
          citDatasets.push({ label: "Gemini Customer Citations", data: tData.gemini_customer, backgroundColor: "#2563eb", borderRadius: 4 });
        }
        new Chart(citCanvas, {
          type: "bar",
          data: {
            labels: tData.labels,
            datasets: citDatasets,
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
            plugins: { legend: { position: "bottom" } },
          },
        });
      }
    }
  });
})();
