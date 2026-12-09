const formatter = new Intl.NumberFormat("ru");
const params = new URLSearchParams(location.search);
params.delete("scope");
const make = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
};

async function get(path, signal) {
  const response = await fetch(path, {signal});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function cover(card) {
  const block = make("div", undefined, "cover");
  block.append(make("span", card.kind === "movie" ? "▶" : "▤"));
  if (card.image_url) {
    const image = make("img");
    image.alt = "";
    image.loading = "lazy";
    image.src = card.image_url;
    image.addEventListener("error", () => image.remove(), {once: true});
    block.append(image);
  }
  return block;
}

function meta(card) {
  return [card.kind === "movie" ? "Фильм" : "Сериал", card.release_year].filter(Boolean).join(" · ");
}

function price(value) {
  return new Intl.NumberFormat("ru", {style: "currency", currency: "RUB"}).format(value / 100);
}

function duration(minutes, kind) {
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  const value = [hours ? `${hours} ч` : "", remainder ? `${remainder} мин` : ""].filter(Boolean).join(" ");
  return kind === "series" ? `${value} (серия)` : value;
}

function pageLink(label, page) {
  const link = make("a", label, "page-link");
  const target = new URLSearchParams(params);
  target.set("page", page);
  link.href = "?" + target;
  return link;
}

async function showCatalog() {
  const filters = document.querySelector("#filters");
  const status = document.querySelector("#status");
  const sourceList = document.querySelector("#source");
  const query = filters.elements.q;
  const cards = document.querySelector("#results");
  const nav = document.querySelector("#pagination");
  const sources = document.querySelector("#sources");
  let timer;
  let request;
  query.value = params.get("q") || "";
  filters.elements.kind.value = params.get("kind") || "";
  filters.addEventListener("change", (event) => {
    if (event.target === filters.elements.kind || event.target === sourceList) {
      filters.requestSubmit();
    }
  });
  if (params.get("source")) {
    const selected = make("option", params.get("source"));
    selected.value = params.get("source");
    sourceList.append(selected);
    selected.selected = true;
  }
  const statsReady = get("/stats").then(stats => {
    sourceList.replaceChildren(sourceList.options[0]);
    for (const source of stats.sources) {
      const option = make("option", source.name);
      option.value = source.slug;
      sourceList.append(option);
      const sourceLink = make("a", source.name);
      sourceLink.dataset.source = source.slug;
      sourceLink.append(make("strong", formatter.format(source.count)));
      sources.append(sourceLink);
    }
    updateSourceLinks();
    sourceList.value = stats.sources.some(source => source.slug === params.get("source"))
      ? params.get("source") : "";
  }).catch(() => {});

  function updateSourceLinks() {
    for (const link of sources.querySelectorAll("a")) {
      const target = new URLSearchParams(params);
      target.set("source", link.dataset.source);
      target.delete("page");
      link.href = "/?" + target;
    }
  }

  async function loadResults() {
    const controller = new AbortController();
    request = controller;
    try {
      const requestParams = new URLSearchParams(params);
      requestParams.set("scope", "title");
      const data = await get("/search?" + requestParams, controller.signal);
      if (controller.signal.aborted) return;
      status.textContent = data.total
        ? `Найдено: ${formatter.format(data.total)}` : "По этому запросу ничего не найдено.";
      cards.replaceChildren();
      nav.replaceChildren();
      for (const title of data.results) {
        const card = make("a", undefined, "card");
        card.href = "/film/" + title.id + (params.size ? "?" + params : "");
        const body = make("div", undefined, "card-body");
        const facts = [title.release_year, title.genre, title.runtime_min && duration(title.runtime_min, title.kind)];
        body.append(make("h2", title.name), make("p", facts.filter(Boolean).join(" · "), "muted"));
        
        if (title.minimum_price_minor != null) body.append(make("p", price(title.minimum_price_minor), "muted"));
        body.append(make("p", title.platforms, "count"));
        card.append(cover(title), body);
        cards.append(card);
      }
      if (data.pages > 1) {
        if (data.page > 1) nav.append(pageLink("Назад", data.page - 1));
        nav.append(make("span", `${data.page} / ${data.pages}`, "muted"));
        if (data.page < data.pages) nav.append(pageLink("Далее", data.page + 1));
      }
    } catch (error) {
      if (!controller.signal.aborted) status.textContent = error.message;
    }
  }

  function updateSearch() {
    clearTimeout(timer);
    request?.abort();
    const value = query.value.trim();
    if (value) params.set("q", value);
    else params.delete("q");
    params.delete("page");
    updateSourceLinks();
    const search = params.toString();
    history.replaceState(null, "", search ? "/?" + search : "/");
    status.textContent = "Ищем…";
    cards.replaceChildren();
    nav.replaceChildren();
    timer = setTimeout(loadResults, 250);
  }

  query.addEventListener("input", updateSearch);
  await Promise.all([statsReady, loadResults()]);
}

async function showDetail(id) {
  const detail = document.querySelector("#detail");
  document.querySelector("#catalog").hidden = true;
  detail.hidden = false;
  const back = make("a", "← К каталогу", "back");
  back.href = "/" + (params.size ? "?" + params : "");
  detail.append(back);
  try {
    const title = await get("/product/" + id);
    document.title = title.name + " — Кинополка";
    const layout = make("div", undefined, "detail-content");
    const body = make("div");
    body.append(make("p", meta(title), "muted"), make("h1", title.name));
    const facts = make("dl", undefined, "facts");
    const fields = [
      ["Год выхода", title.release_year],
      ["Рейтинг", title.rating == null ? null : `${formatter.format(title.rating)} / 10`],
      ["Режиссёр", title.directors?.join(", ")],
      ["Жанр", title.genres.join(", ")],
      ["Длительность", title.runtime_min == null ? null : duration(title.runtime_min, title.kind)],
    ];
    for (const [label, value] of fields) {
      facts.append(make("dt", label), make("dd", value || "Нет данных"));
    }
    body.append(facts);
    body.append(make("h2", "Описание"),
                make("p", title.description || "Сюжет пока не найден.",
                     title.description ? undefined : "muted"));
    body.append(make("h2", "Источники"));
    const listings = make("ul", undefined, "listings");
    for (const listing of title.listings) {
      const row = make("li");
      const info = make("div");
      const link = make("a", listing.source);
      link.href = listing.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      info.append(link);
      if (listing.rating != null) info.append(make("div", "Оценка " + formatter.format(listing.rating), "muted"));
      row.append(info);
      if (listing.price_minor != null) row.append(make("span", price(listing.price_minor), "muted"));
      listings.append(row);
    }
    body.append(listings);
    layout.append(cover(title), body);
    detail.append(layout);
  } catch (error) {
    detail.append(make("p", error.message));
  }
}

const film = location.pathname.match(/^\/film\/([0-9]+)$/);
if (film) showDetail(film[1]);
else showCatalog();
