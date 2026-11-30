"use strict";

const byId = (id) => document.getElementById(id);
const regions = [
  "North America",
  "Europe",
  "South America",
  "Asia",
  "Oceania",
  "Africa",
  "Antarctica",
];
const selectionKey = "enc.atlas.selection.v1";
let sources = [];
let continent = "";
let selected = new Set();

function element(tag, text, className) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function link(text, url) {
  const item = element("a", text);
  item.href = url;
  item.target = "_blank";
  item.rel = "noopener noreferrer";
  return item;
}

function support(source) {
  if (source.builtin) return "Built in";
  return source.packages ? "Add to manager" : "Reference only";
}

function changeSelection(source) {
  if (selected.has(source.id)) selected.delete(source.id);
  else selected.add(source.id);
  try {
    localStorage.setItem(selectionKey, JSON.stringify([...selected]));
  } catch {}
  updateSelection();
}

function updateSelection() {
  byId("picked").textContent = selected.size;
  byId("shortlist").replaceChildren();
  for (const source of sources.filter((s) => selected.has(s.id))) {
    const li = element("li");
    const remove = element("button", "Remove", "inline-remove");
    remove.setAttribute("aria-label", "Remove " + source.name);
    remove.onclick = () => changeSelection(source);
    li.append(element("span", source.name), remove);
    byId("shortlist").append(li);
  }
  byId("export").disabled = !selected.size;
  byId("selection-status").textContent = selected.size
    ? ""
    : "Choose a source marked “Select source” in the directory.";
  for (const button of document.querySelectorAll(".pick")) {
    const on = selected.has(button.dataset.id);
    button.textContent = on ? "✓ Selected" : "+ Select source";
    button.setAttribute("aria-pressed", String(on));
    button.closest("article").classList.toggle("chosen", on);
  }
}

function card(source) {
  const box = element("article", "", "card");
  box.append(
    element("p", source.country, "kicker"),
    element("h4", source.name),
    element("p", source.publisher, "publisher"),
    element("p", source.coverage, "description"),
    element("p", source.format + " · " + source.license, "meta"),
  );
  const details = element("details");
  const links = element("div", "", "card-links");
  links.append(
    link("Publisher access", source.access),
    link("Terms or access notice", source.terms),
  );
  details.append(
    element("summary", "Access and reuse"),
    element("p", source.notes),
    links,
  );
  const foot = element("div", "", "card-foot");
  foot.append(link("Dataset description", source.description));
  if (source.packages) {
    const pick = element("button", "", "pick");
    pick.dataset.id = source.id;
    pick.setAttribute("aria-label", "Select " + source.name);
    pick.onclick = () => changeSelection(source);
    foot.append(pick);
  } else foot.append(element("span", support(source), "flag"));
  box.append(details, foot);
  return box;
}

function render() {
  const query = byId("search").value.trim().toLocaleLowerCase();
  const filtered = sources.filter(
    (s) =>
      (!byId("type").value || s.product === byId("type").value) &&
      (!byId("rights").value || s.rights === byId("rights").value) &&
      (!byId("support").value || support(s) === byId("support").value) &&
      [
        s.name,
        s.country,
        s.publisher,
        s.coverage,
        s.license,
        s.format,
        ...s.continents,
      ]
        .join(" ")
        .toLocaleLowerCase()
        .includes(query),
  );
  const visible = filtered.filter(
    (s) => !continent || s.continents.includes(continent),
  );
  byId("count").textContent =
    visible.length + (visible.length === 1 ? " source" : " sources");
  for (const button of byId("continents").children) {
    const region = button.dataset.region;
    button.setAttribute("aria-pressed", String(region === continent));
    button.lastChild.textContent = region
      ? filtered.filter((s) => s.continents.includes(region)).length
      : filtered.length;
  }
  const records = byId("records");
  records.replaceChildren();
  for (const region of continent ? [continent] : regions) {
    const matches = visible.filter((s) => s.continents.includes(region));
    if (!matches.length) continue;
    const section = element("section", "", "region");
    const cards = element("div", "", "cards");
    cards.append(...matches.map(card));
    section.append(element("h3", region), cards);
    records.append(section);
  }
  if (!visible.length)
    records.append(
      element(
        "p",
        "No matching sources. Change a filter or reset your search.",
        "empty",
      ),
    );
  updateSelection();
}

async function init() {
  const response = await fetch("sources.json");
  if (!response.ok) throw Error("Directory unavailable");
  sources = await response.json();
  try {
    const saved = JSON.parse(localStorage.getItem(selectionKey));
    if (Array.isArray(saved))
      selected = new Set(
        saved.filter((id) => sources.some((s) => s.id === id && s.packages)),
      );
  } catch {}
  for (const [filter, key] of [
    ["type", "product"],
    ["rights", "rights"],
  ]) {
    for (const value of new Set(sources.map((source) => source[key])))
      byId(filter).add(new Option(value, value));
  }
  for (const region of ["", ...regions]) {
    const button = element("button", "", "region-btn");
    button.dataset.region = region;
    button.append(element("span", region || "All continents"), element("span"));
    button.onclick = () => {
      continent = region;
      render();
    };
    byId("continents").append(button);
  }
  byId("search").oninput = render;
  for (const id of ["type", "rights", "support"]) byId(id).onchange = render;
  byId("reset").onclick = () => {
    for (const id of ["search", "type", "rights", "support"])
      byId(id).value = "";
    continent = "";
    render();
  };
  byId("review").onclick = () => {
    updateSelection();
    byId("selection").showModal();
  };
  byId("close").onclick = () => byId("selection").close();
  byId("export").onclick = () => {
    const data = { format: "enc-source-selection-1", sources: [...selected] };
    const file = new Blob([JSON.stringify(data, null, 2) + "\n"], {
      type: "application/json",
    });
    const url = URL.createObjectURL(file);
    const a = document.createElement("a");
    a.href = url;
    a.download = "enc-source-selection.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    byId("selection-status").textContent =
      "Selection exported for the local catalog manager.";
  };
  render();
}

init().catch(() => {
  byId("records").textContent =
    "The source directory could not be loaded. Reload the page to try again.";
});
