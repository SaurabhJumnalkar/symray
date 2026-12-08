/* RepoGraph UI Shell — Phase 3A (Layout, Theme, Drawer Tabs & Status Hydration) */

(function () {
  "use strict";

  const THEME_STORAGE_KEY = "repograph_theme";

  const els = {
    root: document.documentElement,
    themeToggle: document.getElementById("theme-toggle"),
    leftSidebar: document.getElementById("left-sidebar"),
    toggleLeftSidebar: document.getElementById("toggle-left-sidebar"),
    rightDrawer: document.getElementById("right-drawer"),
    toggleRightDrawer: document.getElementById("toggle-right-drawer"),
    tabButtons: Array.from(document.querySelectorAll(".drawer-tab[data-tab]")),
    tabPanels: {
      inspector: document.getElementById("panel-inspector"),
      health: document.getElementById("panel-health"),
      rag: document.getElementById("panel-rag"),
    },
    exportMenuBtn: document.getElementById("export-menu-btn"),
    exportDropdown: document.getElementById("export-dropdown"),
    legendToggleBtn: document.getElementById("toggle-legend-btn"),
    legendItems: document.getElementById("legend-items"),
    symbolSearch: document.getElementById("symbol-search"),
    repoBadge: document.getElementById("repo-badge"),
    nodeCount: document.getElementById("status-node-count"),
    edgeCount: document.getElementById("status-edge-count"),
    purgeCacheBtn: document.getElementById("purge-cache-btn"),
    ragLocalCommands: document.getElementById("rag-local-commands"),
  };

  function getTheme() {
    return els.root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function applyTheme(theme) {
    const resolved = theme === "dark" ? "dark" : "light";
    els.root.setAttribute("data-theme", resolved);
    if (els.themeToggle) {
      els.themeToggle.setAttribute("aria-pressed", String(resolved === "dark"));
      els.themeToggle.title = resolved === "dark" ? "Switch to light theme" : "Switch to dark theme";
    }
    try {
      localStorage.setItem(THEME_STORAGE_KEY, resolved);
    } catch (_err) {
      // Ignore storage errors in restricted contexts
    }
  }

  function toggleTheme() {
    applyTheme(getTheme() === "dark" ? "light" : "dark");
  }

  function setLeftSidebarOpen(isOpen) {
    if (!els.leftSidebar || !els.toggleLeftSidebar) return;
    els.leftSidebar.classList.toggle("is-collapsed", !isOpen);
    els.toggleLeftSidebar.setAttribute("aria-expanded", String(isOpen));
  }

  function setRightDrawerOpen(isOpen) {
    if (!els.rightDrawer || !els.toggleRightDrawer) return;
    els.rightDrawer.classList.toggle("is-collapsed", !isOpen);
    els.toggleRightDrawer.setAttribute("aria-expanded", String(isOpen));
  }

  function activateDrawerTab(tabName) {
    els.tabButtons.forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    Object.entries(els.tabPanels).forEach(([key, panel]) => {
      if (!panel) return;
      const active = key === tabName;
      panel.classList.toggle("is-active", active);
      panel.hidden = !active;
    });
  }

  function setExportMenuOpen(isOpen) {
    if (!els.exportMenuBtn || !els.exportDropdown) return;
    els.exportDropdown.hidden = !isOpen;
    els.exportMenuBtn.setAttribute("aria-expanded", String(isOpen));
  }

  function toggleLegend() {
    if (!els.legendToggleBtn || !els.legendItems) return;
    const expanded = els.legendToggleBtn.getAttribute("aria-expanded") === "true";
    const next = !expanded;
    els.legendToggleBtn.setAttribute("aria-expanded", String(next));
    els.legendItems.hidden = !next;
  }

  async function hydrateStatus() {
    try {
      const response = await fetch("/api/status", { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      const data = await response.json();

      if (els.nodeCount && typeof data.node_count === "number") {
        els.nodeCount.textContent = String(data.node_count);
      }
      if (els.edgeCount && typeof data.edge_count === "number") {
        els.edgeCount.textContent = String(data.edge_count);
      }

      const meta = data.repo_meta || {};
      if (els.repoBadge) {
        const repoName = (meta.repo_name || "").trim();
        els.repoBadge.textContent = repoName || "Unindexed";
        els.repoBadge.title = meta.source_url || repoName || "No repository indexed";
      }

      if (els.purgeCacheBtn) {
        els.purgeCacheBtn.hidden = !Boolean(data.public_mode);
      }
      if (els.ragLocalCommands) {
        els.ragLocalCommands.hidden = !Boolean(data.public_mode);
      }
    } catch (_err) {
      // Keep neutral shell defaults if status endpoint is unreachable
    }
  }

  function bindShellEvents() {
    applyTheme(getTheme());

    if (els.themeToggle) {
      els.themeToggle.addEventListener("click", toggleTheme);
    }

    if (els.toggleLeftSidebar) {
      els.toggleLeftSidebar.addEventListener("click", () => {
        const isOpen = els.toggleLeftSidebar.getAttribute("aria-expanded") === "true";
        setLeftSidebarOpen(!isOpen);
      });
    }

    if (els.toggleRightDrawer) {
      els.toggleRightDrawer.addEventListener("click", () => {
        const isOpen = els.toggleRightDrawer.getAttribute("aria-expanded") === "true";
        setRightDrawerOpen(!isOpen);
      });
    }

    els.tabButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.tab) {
          activateDrawerTab(btn.dataset.tab);
        }
      });
    });

    if (els.exportMenuBtn) {
      els.exportMenuBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        const isOpen = els.exportMenuBtn.getAttribute("aria-expanded") === "true";
        setExportMenuOpen(!isOpen);
      });
    }

    document.addEventListener("click", (event) => {
      if (
        els.exportDropdown &&
        !els.exportDropdown.hidden &&
        !els.exportDropdown.contains(event.target) &&
        event.target !== els.exportMenuBtn
      ) {
        setExportMenuOpen(false);
      }
    });

    if (els.legendToggleBtn) {
      els.legendToggleBtn.addEventListener("click", toggleLegend);
    }

    document.addEventListener("keydown", (event) => {
      const target = event.target;
      const isEditable =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        (target instanceof HTMLElement && target.isContentEditable);

      if (event.key === "/" && !isEditable) {
        event.preventDefault();
        setLeftSidebarOpen(true);
        if (els.symbolSearch) {
          els.symbolSearch.focus();
        }
      } else if (event.key === "Escape") {
        setExportMenuOpen(false);
        if (els.symbolSearch && document.activeElement === els.symbolSearch) {
          els.symbolSearch.value = "";
          els.symbolSearch.blur();
        }
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindShellEvents();
    hydrateStatus();
  });
})();
