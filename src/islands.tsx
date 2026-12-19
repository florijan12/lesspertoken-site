import "./index.css";
import * as React from "react";
import { createRoot } from "react-dom/client";
import { readLptDataset } from "@/lib/pricing";
import { initCalcStore } from "@/lib/calc-store";
import { HeaderActions } from "@/components/lpt/CommandMenu";
import { HeroChart } from "@/components/lpt/HeroChart";
import { PriceExplorer } from "@/components/lpt/PriceExplorer";
import { CostCalculator } from "@/components/lpt/CostCalculator";

function mountIslands() {
  const headerMount = document.getElementById("lpt-header-actions");
  if (headerMount) {
    const base = headerMount.dataset.base || "";
    createRoot(headerMount).render(
      <React.StrictMode>
        <HeaderActions base={base} />
      </React.StrictMode>
    );
  }

  const dataset = readLptDataset();
  if (!dataset) return;

  initCalcStore(dataset);

  const heroChartMount = document.getElementById("lpt-hero-chart");
  if (heroChartMount) {
    createRoot(heroChartMount).render(
      <React.StrictMode>
        <HeroChart dataset={dataset} />
      </React.StrictMode>
    );
  }

  const explorerMount = document.getElementById("lpt-price-explorer");
  if (explorerMount) {
    const checkedHuman = explorerMount.dataset.checkedHuman || "";
    const checkedAt = explorerMount.dataset.checkedAt || "";
    createRoot(explorerMount).render(
      <React.StrictMode>
        <PriceExplorer
          dataset={dataset}
          checkedHuman={checkedHuman}
          checkedAt={checkedAt}
        />
      </React.StrictMode>
    );
  }

  const calcMount = document.getElementById("lpt-calculator");
  if (calcMount) {
    createRoot(calcMount).render(
      <React.StrictMode>
        <CostCalculator dataset={dataset} />
      </React.StrictMode>
    );
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mountIslands, { once: true });
} else {
  mountIslands();
}
