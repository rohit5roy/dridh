// Copy-to-clipboard with a toast. Plain ES module; no build step.

const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/* Toasts: one polite live region, newest at the bottom, gone after 3.2 s. */
let region;
export function toast(title, description = "") {
  if (!region) {
    region = document.createElement("ol");
    region.className = "toasts";
    region.setAttribute("aria-live", "polite");
    document.body.append(region);
  }
  const item = document.createElement("li");
  item.className = "toast";
  item.innerHTML = `<strong class="toast-title"></strong><span class="toast-text"></span>`;
  item.querySelector(".toast-title").textContent = title;
  item.querySelector(".toast-text").textContent = description;
  region.append(item);
  requestAnimationFrame(() => item.classList.add("is-in"));
  setTimeout(() => {
    item.classList.remove("is-in");
    item.addEventListener("transitionend", () => item.remove(), { once: true });
    if (reduce) item.remove();
  }, 3200);
}

for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      toast("Install command copied", "Paste it into a terminal on Linux or macOS.");
    } catch {
      toast("Could not copy", "Select the command and copy it by hand.");
    }
  });
}

/* The latest stable release, read from GitHub when the page loads; "pre-1.0" stays if GitHub cannot be reached. */
const release = document.querySelector("[data-release]");
if (release) {
  fetch("https://api.github.com/repos/rohit5roy/dridh/releases/latest", { headers: { Accept: "application/vnd.github+json" } })
    .then((response) => (response.ok ? response.json() : null))
    .then((latest) => { if (latest && /^v\d+\.\d+\.\d+/.test(latest.tag_name || "")) release.textContent = latest.tag_name; })
    .catch(() => {});
}

/* "Your documents": the tree appears line by line, top to bottom, the first time it comes into view. */
for (const tree of document.querySelectorAll("[data-doctree]")) {
  if (reduce || !("IntersectionObserver" in window)) continue;
  const lines = [...tree.children];
  lines.forEach((line, index) => { line.style.transitionDelay = `${index * 70}ms`; });
  tree.classList.add("is-ready");
  const watch = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    tree.classList.add("is-in");
    watch.disconnect();
  }, { threshold: 0.3 });
  watch.observe(tree);
}

/* Watch it work: tabs (arrow keys move between them). A recording loads only when its tab is shown and the section
   is near the screen, so the page does not fetch every animation up front. The tabs move on by themselves every
   10 s (1 → 2 → 3 → 4 → 1) while the section is on screen, until the person picks one; never with reduced motion,
   and not while the image viewer is open. */
for (const demo of document.querySelectorAll("[data-demo]")) {
  const tabs = [...demo.querySelectorAll('[role="tab"]')];
  let near = !("IntersectionObserver" in window);
  const load = (panel) => {
    const img = panel.querySelector("img[data-src]");
    if (near && img && !img.getAttribute("src")) img.src = img.dataset.src;
  };
  let sliding = 0;
  const panelOf = (tab) => document.getElementById(tab.getAttribute("aria-controls"));
  const settle = () => {
    clearTimeout(sliding);
    for (const tab of tabs) {
      const panel = panelOf(tab);
      panel.classList.remove("is-in", "is-out");
      panel.hidden = tab.getAttribute("aria-selected") !== "true";
    }
  };
  const show = (tab, focus = false) => {
    // like a carousel, the way the tabs move: forward (and from the last tab round to the first) the shown panel slides
    // out to the left as the next slides in from the right; back to an earlier tab, the other way (CSS, 1.4 s)
    settle();
    const leaving = tabs.map(panelOf).find((panel) => !panel.hidden);
    const target = panelOf(tab);
    for (const other of tabs) {
      const selected = other === tab;
      other.setAttribute("aria-selected", String(selected));
      other.tabIndex = selected ? 0 : -1;
    }
    load(target);
    if (focus) tab.focus();
    if (reduce || !leaving || leaving === target) return settle();
    const from = tabs.findIndex((t) => panelOf(t) === leaving);
    const to = tabs.indexOf(tab);
    demo.classList.toggle("is-back", to < from && !(from === tabs.length - 1 && to === 0));
    target.hidden = false;
    leaving.classList.add("is-out");
    target.classList.add("is-in");
    sliding = setTimeout(settle, 1400);
  };
  let chosen = reduce; // a person's own choice (or reduced motion) stops the tabs moving on
  let onScreen = false;
  setInterval(() => {
    if (chosen || !onScreen || document.hidden || document.querySelector("dialog.viewer[open]")) return;
    const at = tabs.findIndex((tab) => tab.getAttribute("aria-selected") === "true");
    show(tabs[(at + 1) % tabs.length]);
  }, 10000);
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((entries) => { onScreen = entries.some((entry) => entry.isIntersecting); }, { threshold: 0.35 }).observe(demo);
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => { chosen = true; show(tab); });
    tab.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (event.key === "Home" || event.key === "End") {
        chosen = true;
        event.preventDefault();
        show(tabs[event.key === "Home" ? 0 : tabs.length - 1], true);
      } else if (step) {
        chosen = true;
        event.preventDefault();
        show(tabs[(index + step + tabs.length) % tabs.length], true);
      }
    });
  });
  const current = () => tabs.find((tab) => tab.getAttribute("aria-selected") === "true") ?? tabs[0];
  if (near) show(current());
  else {
    const watch = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      near = true;
      show(current());
      watch.disconnect();
    }, { rootMargin: "400px 0px" });
    watch.observe(demo);
  }
}

/* Image viewer: a screenshot or recording opens over the page instead of on its own. Arrow keys move between the
   page's images, Escape or a click outside the image closes it; the link still works without JavaScript. */
const viewable = [...document.querySelectorAll('.shots a[href], .desk a[href], a.demo-media[href]')]
  .filter((link) => /\.(png|jpe?g|gif|webp)$/i.test(link.getAttribute("href")));
if (viewable.length && typeof HTMLDialogElement === "function") {
  const viewer = document.createElement("dialog");
  viewer.className = "viewer";
  viewer.setAttribute("aria-label", "Image viewer");
  viewer.innerHTML = `<div class="viewer-bar"><span class="viewer-count" aria-live="polite"></span><span class="viewer-actions">
      <button type="button" data-go="-1" aria-label="Previous image">←</button><button type="button" data-go="1" aria-label="Next image">→</button>
      <button type="button" data-close aria-label="Close">esc</button></span></div>
    <figure><img alt=""></figure><figcaption></figcaption>`;
  document.body.append(viewer);
  const image = viewer.querySelector("img");
  let at = 0;
  const open = (index) => {
    at = (index + viewable.length) % viewable.length;
    const link = viewable[at];
    const thumb = link.querySelector("img");
    image.src = link.getAttribute("href");
    image.alt = thumb?.alt ?? "";
    viewer.querySelector("figcaption").textContent =
      link.dataset.caption ?? link.closest("figure")?.querySelector("figcaption")?.textContent ?? thumb?.alt ?? "";
    viewer.querySelector(".viewer-count").textContent = `${at + 1} / ${viewable.length}`;
    if (!viewer.open) viewer.showModal();
  };
  viewable.forEach((link, index) => link.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return; // a new tab still works
    event.preventDefault();
    open(index);
  }));
  viewer.addEventListener("click", (event) => {
    const go = event.target.closest("[data-go]");
    if (go) open(at + Number(go.dataset.go));
    else if (event.target.closest("[data-close]") || !event.target.closest("img, button")) viewer.close();
  });
  viewer.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight") open(at + 1);
    if (event.key === "ArrowLeft") open(at - 1);
  });
  viewer.addEventListener("close", () => { image.removeAttribute("src"); viewable[at]?.focus(); });
}
