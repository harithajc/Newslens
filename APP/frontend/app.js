const state = {
  stories: [],
  selectedSection: "",
  search: "",
  activeStory: null,
};

const elements = {
  serverStatus: document.querySelector("#server-status"),
  storyGrid: document.querySelector("#story-grid"),
  storyCount: document.querySelector("#story-count"),
  newsMessage: document.querySelector("#news-message"),
  emptyState: document.querySelector("#empty-state"),
  refreshButton: document.querySelector("#refresh-button"),
  search: document.querySelector("#story-search"),
  comicDialog: document.querySelector("#comic-dialog"),
  dialogResult: document.querySelector("#dialog-result"),
  dialogTitle: document.querySelector("#dialog-title"),
  dialogStyle: document.querySelector("#dialog-style"),
  settingsDialog: document.querySelector("#settings-dialog"),
  serverAddress: document.querySelector("#server-address"),
};

const examples = [
  {
    label: "Money",
    headline: "Central bank holds interest rates as inflation eases",
    summary: "The bank kept its benchmark rate unchanged. Officials said price growth is slowing.",
  },
  {
    label: "Weather",
    headline: "Heavy rain floods roads, schools close for two days",
    summary: "Authorities closed schools in the city on Monday. More rain is expected.",
  },
  {
    label: "Sports",
    headline: "India wins cricket series after close final",
    summary: "The team secured the series with a late wicket. The next tournament begins in June.",
  },
];

function getBaseUrl() {
  const custom = elements.serverAddress.value.trim().replace(/\/+$/, "");
  return custom || window.location.origin;
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(getBaseUrl() + path, options);
  } catch (error) {
    throw new Error("Cannot reach the NewsLens server. Check the server address and try again.");
  }

  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }

  if (!response.ok) {
    const detail = data && data.detail ? ` ${JSON.stringify(data.detail)}` : "";
    throw new Error(`The server returned HTTP ${response.status}.${detail}`);
  }
  return data;
}

function setServerStatus(online) {
  elements.serverStatus.className = `server-status ${online ? "online" : "offline"}`;
  elements.serverStatus.lastChild.textContent = online ? " Server connected" : " Server offline";
}

async function checkServer() {
  try {
    await api("/health");
    setServerStatus(true);
  } catch (error) {
    setServerStatus(false);
  }
}

function formatDate(value) {
  if (!value) return "Today";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Today";
  return date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
  });
}

function formatTime(value) {
  if (!value) return "Latest";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Latest";
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function storyMatchesSearch(story) {
  if (!state.search) return true;
  const haystack = `${story.title} ${story.summary} ${story.section}`.toLowerCase();
  return haystack.includes(state.search);
}

function renderStories() {
  elements.storyGrid.textContent = "";
  const visibleStories = state.stories.filter(storyMatchesSearch);

  elements.emptyState.hidden = visibleStories.length > 0;
  elements.storyGrid.hidden = visibleStories.length === 0;

  visibleStories.forEach((story, index) => {
    const card = makeElement("article", `story-card ${index === 0 ? "featured" : ""}`);
    const meta = makeElement("div", "story-meta");
    const tag = makeElement("span", "story-tag", story.section || "Top");
    const time = makeElement("time", "", formatTime(story.published));
    meta.append(tag, time);

    const title = makeElement("h3", "", story.title || "Untitled story");
    const summary = makeElement(
      "p",
      "story-summary",
      story.summary ? story.summary.slice(0, 245) : "The feed did not provide a summary for this story.",
    );

    const actions = makeElement("div", "story-actions");
    const sourceLink = makeElement("a", "story-link", "Read on Times of India");
    sourceLink.href = story.link || "#";
    sourceLink.target = "_blank";
    sourceLink.rel = "noopener noreferrer";
    actions.append(sourceLink);

    if (story.comic_available && !story.sensitive) {
      const comicButton = makeElement("button", "comic-button", "See it as a comic");
      comicButton.type = "button";
      comicButton.addEventListener("click", () => openComic(story));
      actions.append(comicButton);
    }

    card.append(meta, title, summary, actions);
    elements.storyGrid.append(card);
  });

  elements.storyCount.textContent = state.stories.length;
}

async function loadStories() {
  const params = new URLSearchParams({ limit: "30" });
  if (state.selectedSection) params.set("section", state.selectedSection);

  elements.newsMessage.textContent = "Loading the latest brief...";
  try {
    const data = await api(`/api/stories?${params.toString()}`);
    state.stories = Array.isArray(data) ? data : [];
    renderStories();
    elements.newsMessage.textContent = state.stories.length
      ? `${state.stories.length} stories ready. Updated ${formatTime(new Date())}.`
      : "No saved stories yet. Refresh to collect the latest headlines.";
  } catch (error) {
    elements.storyGrid.textContent = "";
    elements.emptyState.hidden = false;
    elements.emptyState.querySelector("h3").textContent = "Could not load stories";
    elements.emptyState.querySelector("p").textContent = error.message;
    elements.newsMessage.textContent = "The server could not be reached.";
  }
}

async function refreshStories() {
  elements.refreshButton.disabled = true;
  elements.refreshButton.lastChild.textContent = " Refreshing...";
  elements.newsMessage.textContent = "Fetching fresh stories...";

  try {
    const result = await api("/api/refresh", { method: "POST" });
    elements.newsMessage.textContent = `Fetched ${result.fetched} stories, saved ${result.saved} new.`;
  } catch (error) {
    elements.newsMessage.textContent = "Could not fetch new stories. Showing saved stories.";
  }

  await loadStories();
  elements.refreshButton.disabled = false;
  elements.refreshButton.lastChild.textContent = " Refresh today's news";
}

function showLoading(container) {
  container.textContent = "";
  const loading = makeElement("div", "loading-state");
  loading.append(makeElement("div", "spinner"), makeElement("p", "", "Building your four-panel comic..."));
  container.append(loading);
}

function showError(container, message) {
  container.textContent = "";
  const error = makeElement("div", "error-state");
  error.append(makeElement("h3", "", "The comic could not be made"), makeElement("p", "", message));
  container.append(error);
}

function renderComic(container, data) {
  container.textContent = "";

  if (data.sensitive) {
    const note = makeElement("p", "comic-note", "This story is marked sensitive.");
    container.append(note);
  }

  const image = makeElement("img", "comic-image");
  image.src = getBaseUrl() + data.comic_url + `?v=${Date.now()}`;
  image.alt = "AI-assisted four-panel comic";
  image.addEventListener("error", () => {
    container.textContent = "";
    showError(container, "The comic was made, but its image could not be loaded.");
  });

  const panels = makeElement("div", "comic-panels");
  data.panels.forEach((panel) => {
    const item = makeElement("div", "comic-panel");
    item.append(
      makeElement("strong", "", panel.title),
      makeElement("p", "", panel.caption || panel.dialogue),
    );
    panels.append(item);
  });

  container.append(image, panels);
}

async function makeStoryComic(forceRefresh = false) {
  if (!state.activeStory) return;
  showLoading(elements.dialogResult);
  const params = new URLSearchParams({
    style: elements.dialogStyle.value,
  });
  if (forceRefresh) params.set("force_refresh", "true");

  try {
    const data = await api(
      `/api/v2/stories/${encodeURIComponent(state.activeStory.id)}/comic?${params.toString()}`,
      { method: "POST" },
    );
    renderComic(elements.dialogResult, data);
  } catch (error) {
    showError(elements.dialogResult, error.message);
  }
}

function openComic(story) {
  state.activeStory = story;
  elements.dialogTitle.textContent = story.title;
  elements.comicDialog.showModal();
  makeStoryComic(false);
}

async function makeManualComic(event) {
  event.preventDefault();
  const headline = document.querySelector("#manual-headline").value.trim();
  if (!headline) return;

  const result = document.querySelector("#manual-comic-result");
  const button = document.querySelector("#make-comic-button");
  button.disabled = true;
  showLoading(result);

  try {
    const data = await api("/api/v2/comics", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        headline,
        summary: document.querySelector("#manual-summary").value.trim(),
        source_url: document.querySelector("#manual-source").value.trim(),
        style: document.querySelector("#manual-style").value,
      }),
    });
    renderComic(result, data);
  } catch (error) {
    showError(result, error.message);
  } finally {
    button.disabled = false;
  }
}

function switchView(viewName) {
  document.querySelector("#brief-view").hidden = viewName !== "brief";
  document.querySelector("#lab-view").hidden = viewName !== "lab";
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.view === viewName);
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function setExample(example) {
  document.querySelector("#manual-headline").value = example.headline;
  document.querySelector("#manual-summary").value = example.summary;
}

function setupExamples() {
  const container = document.querySelector("#example-buttons");
  examples.forEach((example) => {
    const button = makeElement("button", "example-chip", example.label);
    button.type = "button";
    button.addEventListener("click", () => setExample(example));
    container.append(button);
  });
}

function setupEvents() {
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });

  document.querySelectorAll(".filter-chip").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".filter-chip").forEach((chip) => chip.classList.remove("active"));
      button.classList.add("active");
      state.selectedSection = button.dataset.section;
      loadStories();
    });
  });

  elements.search.addEventListener("input", () => {
    state.search = elements.search.value.trim().toLowerCase();
    renderStories();
  });

  elements.refreshButton.addEventListener("click", refreshStories);
  document.querySelector("#scroll-to-news").addEventListener("click", () => {
    document.querySelector("#news-section").scrollIntoView({ behavior: "smooth" });
  });
  document.querySelector("#comic-form").addEventListener("submit", makeManualComic);
  document.querySelector("#close-dialog").addEventListener("click", () => elements.comicDialog.close());
  document.querySelector("#regenerate-comic").addEventListener("click", () => makeStoryComic(true));
  document.querySelector("#settings-button").addEventListener("click", () => elements.settingsDialog.showModal());
  document.querySelector("#save-settings").addEventListener("click", () => {
    localStorage.setItem("newslens-server", elements.serverAddress.value.trim());
    checkServer();
    loadStories();
  });
  document.querySelector("#manual-style").addEventListener("change", (event) => {
    document.querySelector("#preview-style").textContent =
      event.target.options[event.target.selectedIndex].text.split(" - ")[0];
  });
}

function initialize() {
  const savedAddress = localStorage.getItem("newslens-server") || "";
  elements.serverAddress.value = savedAddress;
  document.querySelector("#brief-date").textContent = new Date().toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
  setupExamples();
  setupEvents();
  checkServer();
  loadStories();
}

initialize();
