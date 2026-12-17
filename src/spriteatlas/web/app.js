import { api, createI18n, el, toast } from "./ui.js";
import { STRINGS } from "./strings.js";

const i18n = await createI18n(STRINGS);
const { t } = i18n;
const token = new URLSearchParams(location.search).get("t") ?? "";
const mediaUrl = (id) => `/media/${id}?t=${token}&v=${serverState?.revision ?? 0}`;
const fmt = (n) => new Intl.NumberFormat(i18n.lang === "ru" ? "ru-RU" : "en-US").format(n);

let serverState = null;
let settings = {
  page_size: 1024, padding: 4, extrude: 1, trim: true, rotate: true,
  pow2_only: true, format: "json", godot_path: "res://art/atlas/",
};
let zoomScale = 1;
let selectedPage = 0;
let selectedName = "";
let hoverText = "";
let busy = false;
let jobProgress = 0;
let repackTimer = null;

function errorText(error) {
  const code = String(error?.message ?? "");
  const text = t(code);
  return text === code ? t("job_failed") : text;
}

async function waitJob() {
  for (;;) {
    const status = await api("job");
    jobProgress = status.progress ?? 0;
    render();
    if (status.done) {
      if (status.error_code) throw new Error(status.error_code);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
}

async function refresh() {
  serverState = await api("state");
  settings = { ...settings, ...(serverState.settings ?? {}) };
  if (selectedPage >= (serverState.pages?.length ?? 0)) selectedPage = 0;
  render();
}

async function runJob(start) {
  if (busy) return;
  busy = true;
  try {
    await start();
    await waitJob();
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
    busy = false;
    render();
  }
  busy = false;
}

function collectSettings() {
  const pageSize = Number(document.querySelector("#page-size")?.value ?? settings.page_size);
  const padding = Number(document.querySelector("#padding")?.value ?? settings.padding);
  const extrude = Number(document.querySelector("#extrude")?.value ?? settings.extrude);
  const trim = document.querySelector("#trim")?.checked ?? settings.trim;
  const rotateNow = document.querySelector("#rotate")?.checked ?? settings.rotate;
  const pow2 = document.querySelector("#pow2")?.checked ?? settings.pow2_only;
  const format = document.querySelector("#format")?.value ?? settings.format;
  const godotPath = document.querySelector("#godot-path")?.value ?? settings.godot_path;
  settings = { page_size: pageSize, padding, extrude, trim, rotate: rotateNow, pow2_only: pow2, format, godot_path: godotPath };
  return settings;
}

function scheduleRepack() {
  collectSettings();
  clearTimeout(repackTimer);
  repackTimer = setTimeout(() => {
    runJob(() => api("repack", { settings }));
  }, 250);
}

async function addFolder() {
  const picked = await api("pick_folder", { title: t("select_folder_title") }).catch((e) => { toast(errorText(e), true); return null; });
  if (!picked?.path) return;
  collectSettings();
  await runJob(() => api("load_folder", { path: picked.path, settings }));
}

async function addFiles() {
  const picked = await api("pick_files", { title: t("select_files_title") }).catch((e) => { toast(errorText(e), true); return null; });
  if (!picked?.paths?.length) return;
  collectSettings();
  await runJob(() => api("load_files", { paths: picked.paths, settings }));
}

async function saveAtlas() {
  const picked = await api("pick_folder", { title: t("select_output_title") }).catch((e) => { toast(errorText(e), true); return null; });
  if (!picked?.path) return;
  collectSettings();
  try {
    const result = await api("save", { path: picked.path, settings });
    toast(t("saved", { files: result.files.join(", ") }));
    if (result.rotate_note) toast(t("godot_no_rotate"), true);
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
  }
}

function spriteBadge(sprite) {
  if (sprite.status === "error") return el("span", { class: "badge bad" }, t("status_error"));
  if (sprite.status === "unsupported") return el("span", { class: "badge warn" }, t("status_unsupported"));
  if (sprite.too_large) return el("span", { class: "badge bad" }, t("status_too_large"));
  return null;
}

function renderSidebar() {
  const items = (serverState?.sprites ?? []).map((sprite) => {
    const badge = spriteBadge(sprite);
    return el("button", {
      class: "sprite-item" + (sprite.name === selectedName ? " on" : ""),
      onclick: () => {
        selectedName = sprite.name;
        const page = serverState?.pages ?? [];
        const found = page.findIndex((p) => p.rects.some((r) => r.name === sprite.name));
        if (found >= 0) selectedPage = found;
        render();
      },
    },
      sprite.thumb ? el("img", { src: mediaUrl(sprite.thumb), alt: "" }) : el("span", { class: "sprite-size" }, "?"),
      el("span", { class: "sprite-meta" },
        el("span", { class: "sprite-name", title: sprite.name }, sprite.name),
        el("span", { class: "sprite-size" }, `${fmt(sprite.width)} x ${fmt(sprite.height)}`)),
      badge ?? "");
  });
  return el("aside", { class: "side" },
    el("div", { class: "brand" }, el("i", {}, "A"), t("app_title")),
    el("div", { class: "side-actions" },
      el("button", { class: "btn", onclick: addFolder, disabled: busy || null }, t("add_folder")),
      el("button", { class: "btn", onclick: addFiles, disabled: busy || null }, t("add_files"))),
    el("div", { class: "side-title" }, `${t("sprites")} (${serverState?.sprites?.length ?? 0})`),
    el("div", { class: "side-list" }, el("div", { class: "sprite-list" }, items)),
    i18n.switcher(async () => { serverState = await api("state").catch(() => serverState); render(); }),
    el("div", { class: "promo" },
      el("small", {}, t("promo_title")),
      el("a", { href: "https://modvault.space", target: "_blank", rel: "noopener" },
        el("b", {}, "ModVault"), el("span", {}, t("promo_modvault"))),
      el("a", { href: "https://vault3d.app", target: "_blank", rel: "noopener" },
        el("b", {}, "Vault 3D"), el("span", {}, t("promo_vault")))));
}

function previewCard() {
  const pages = serverState?.pages ?? [];
  const page = pages[selectedPage];
  const children = [];
  if (busy) {
    children.push(el("div", { class: "progress-wrap" },
      el("span", {}, t("packing")),
      el("div", { class: "progress", role: "progressbar" }, el("i", { style: `width:${jobProgress}%` }))));
  }
  if (pages.length > 1) {
    children.push(el("div", { class: "page-tabs" },
      pages.map((p, index) => el("button", {
        class: "btn" + (index === selectedPage ? " on" : ""),
        onclick: () => { selectedPage = index; render(); },
      }, t("page", { n: index + 1 })))));
  }
  children.push(el("div", { class: "zoom-row" },
    el("span", {}, t("zoom")),
    el("input", {
      type: "range", min: "25", max: "300", value: String(Math.round(zoomScale * 100)),
      oninput: (event) => {
        zoomScale = Number(event.target.value) / 100;
        const box = document.querySelector(".checker");
        const img = document.querySelector(".checker img");
        if (box && img && page) {
          const width = Math.round(page.width * zoomScale * fitScale(page));
          img.style.width = `${width}px`;
          box.style.width = `${width}px`;
        }
      },
    })));
  if (!page) {
    children.push(el("p", { class: "preview-caption" }, t("no_folder")));
  } else {
    const hits = page.rects.map((rect) => el("div", {
      class: "hit" + (rect.name === selectedName ? " on" : ""),
      style: `left:${(100 * rect.x) / page.width}%;top:${(100 * rect.y) / page.height}%;width:${(100 * rect.w) / page.width}%;height:${(100 * rect.h) / page.height}%`,
      onmouseenter: () => {
        const sprite = serverState.sprites.find((s) => s.name === rect.name);
        hoverText = t("placed_at", {
          name: rect.name,
          w: fmt(sprite?.width ?? rect.w), h: fmt(sprite?.height ?? rect.h),
          x: fmt(rect.x), y: fmt(rect.y), page: rect.page + 1,
        });
        const caption = document.querySelector(".preview-caption");
        if (caption) caption.textContent = hoverText;
      },
      onclick: () => { selectedName = rect.name; hoverText = ""; render(); },
    }));
    const img = el("img", { src: mediaUrl(page.media), alt: t("preview") });
    img.style.width = `${Math.round(page.width * zoomScale * fitScale(page))}px`;
    children.push(
      el("div", { class: "preview-scroll" },
        el("span", { class: "checker" }, img, ...hits)),
      el("p", { class: "preview-caption" }, hoverText || (selectedName ? t("placed_at", {
        name: selectedName,
        w: fmt(serverState.sprites.find((s) => s.name === selectedName)?.width ?? 0),
        h: fmt(serverState.sprites.find((s) => s.name === selectedName)?.height ?? 0),
        x: fmt(page.rects.find((r) => r.name === selectedName)?.x ?? 0),
        y: fmt(page.rects.find((r) => r.name === selectedName)?.y ?? 0),
        page: selectedPage + 1,
      }) : "")));
  }
  return el("section", { class: "card" }, el("h2", {}, t("preview")), children);
}

function atlasSizeText(sizes) {
  if (!sizes?.length) return "-";
  const unique = [...new Set(sizes)];
  if (unique.length === 1 && sizes.length > 1) return `${unique[0]} x${sizes.length}`;
  return sizes.join(", ");
}

function fitScale(page) {
  // Show the whole page inside the preview card at zoom 100%.
  return Math.min(560 / Math.max(1, page.width), 330 / Math.max(1, page.height));
}

function settingsCard() {
  const isGodot = settings.format === "godot";
  const pageOptions = (serverState?.page_sizes ?? [256, 512, 1024, 2048, 4096, 8192]).map((size) =>
    el("option", { value: String(size), selected: size === settings.page_size || null }, String(size)));
  const numberField = (id, label, value, min, max) => el("label", { class: "field" },
    el("span", {}, label),
    el("input", { type: "number", id, value: String(value), min: String(min), max: String(max), onchange: scheduleRepack }));
  const checkField = (id, label, checked, disabled) => el("label", { class: "field check" },
    el("input", { type: "checkbox", id, checked: checked || null, disabled: disabled || null, onchange: scheduleRepack }),
    label);
  const children = [
    el("label", { class: "field" }, el("span", {}, t("page_size")),
      el("select", { id: "page-size", onchange: scheduleRepack }, pageOptions)),
    numberField("padding", t("padding"), settings.padding, 0, 16),
    numberField("extrude", t("extrude"), settings.extrude, 0, 4),
    checkField("trim", t("trim"), settings.trim, false),
    checkField("rotate", t("rotate"), settings.rotate, isGodot),
  ];
  if (isGodot) children.push(el("p", { class: "hint" }, t("godot_no_rotate")));
  children.push(
    checkField("pow2", t("pow2_only"), settings.pow2_only, false),
    el("label", { class: "field" }, el("span", {}, t("format")),
      el("select", {
        id: "format",
        onchange: (event) => { settings.format = event.target.value; render(); scheduleRepack(); },
      },
        el("option", { value: "json", selected: settings.format === "json" || null }, t("format_json")),
        el("option", { value: "godot", selected: settings.format === "godot" || null }, t("format_godot")),
        el("option", { value: "csv", selected: settings.format === "csv" || null }, t("format_csv")))));
  if (isGodot) {
    children.push(el("label", { class: "field" }, el("span", {}, t("godot_path")),
      el("input", { type: "text", id: "godot-path", value: settings.godot_path, onchange: scheduleRepack })));
  }
  children.push(el("p", { class: "hint" }, t("exists_note")));
  return el("section", { class: "card settings-card" },
    el("h2", {}, t("settings")), children);
}

function render() {
  document.title = t("app_title");
  const stats = serverState?.stats ?? { sprites: 0, pages: 0, fill: 0, page_sizes: [] };
  const head = el("header", { class: "head" },
    el("div", {},
      el("h1", {}, t("app_title")),
      el("p", {}, serverState?.folder
        ? (serverState.folder === "demo-sprites" ? t("demo_folder") : t("source_folder", { name: serverState.folder }))
        : t("no_folder"))),
    el("div", { class: "row" },
      el("button", { class: "btn", onclick: addFolder, disabled: busy || null }, t("add_folder"))));
  const statRow = el("div", { class: "stats" },
    el("div", { class: "stat" }, el("b", {}, fmt(stats.sprites)), el("span", {}, t("stat_sprites"))),
    el("div", { class: "stat" }, el("b", {}, atlasSizeText(stats.page_sizes)), el("span", {}, t("stat_atlas"))),
    el("div", { class: "stat" }, el("b", {}, `${fmt(stats.fill)}%`), el("span", {}, t("stat_fill"))),
    el("div", { class: "stat" }, el("b", {}, fmt(stats.pages)), el("span", {}, t("stat_pages"))));
  let body;
  if (!serverState?.sprites?.length) {
    body = el("div", { class: "empty" },
      el("b", {}, t("empty_title")),
      el("p", {}, t("empty_text")),
      el("button", { class: "btn primary big", onclick: addFolder }, t("empty_button")));
  } else {
    body = el("div", { class: "layout" }, previewCard(), settingsCard());
  }
  const foot = el("footer", { class: "foot" },
    el("span", {}, t("unique_note")),
    el("button", { class: "btn primary big", onclick: saveAtlas, disabled: busy || !(serverState?.sprites?.length) || null }, t("save_atlas")));
  const app = el("div", { class: "app" },
    renderSidebar(),
    el("main", { class: "main" }, head, el("div", { class: "content" }, statRow, body), foot));
  const root = document.querySelector("#root");
  root.replaceChildren(app);
}

await refresh();
