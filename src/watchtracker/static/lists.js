/* Lists UI; shared application helpers are resolved at call time. */
function renderMediaLists(lists) {
  const container = $("#media-lists");
  if (!lists.length) {
    container.innerHTML = state.listScope === "shared"
      ? `<div class="empty-state"><span class="empty-monogram" aria-hidden="true">PMT</span><h3>${esc(translatedText("No shared lists yet"))}</h3><p>${esc(translatedText("Import a PMT shared-list file here. It never imports another person’s ratings, notes, or history."))}</p></div>`
      : `<div class="empty-state"><span class="empty-monogram" aria-hidden="true">PMT</span><h3>${esc(translatedText("Create your first list"))}</h3><p>${esc(translatedText("Use a list for a watch night, a theme, or anything else you want to group."))}</p></div>`;
    return;
  }
  container.innerHTML = lists.map(mediaList => {
    const date = new Date(mediaList.created_at).toLocaleDateString(interfaceLocale(), {year: "numeric", month: "short", day: "numeric"});
    const ownership = mediaList.current_user_role === "owner" ? "" : ` · ${mediaList.current_user_role}`;
    const origin = mediaList.source_kind === "portable" ? mediaList.source_label : null;
    return `<button type="button" class="media-list-summary" data-open-list="${mediaList.id}"><span><small>${origin ? `${esc(origin)} · ` : ""}${esc(translatedText(mediaList.pinned_to_navigation ? "Pinned to navigation" : `Created ${date}`))}${esc(ownership)}</small><strong translate="no">${esc(mediaList.name)}</strong></span><span class="media-list-summary-tail">${state.listScope === "shared" || mediaList.visibility === "shared" ? `<span class="chip">${esc(translatedText("Shared"))}</span>` : ""}<span class="chip">${countText(mediaList.item_count ?? mediaList.items.length, "title", "titles", "titre", "titres")}</span><svg aria-hidden="true"><use href="#icon-chevron"></use></svg></span></button>`;
  }).join("");
  $$('[data-open-list]', container).forEach(button => button.addEventListener("click", () => openList(button.dataset.openList)));
}

function renderPinnedListNavigation(lists) {
  const container = $("#custom-list-navigation");
  if (!container) return;
  const pinned = lists.filter(mediaList => mediaList.pinned_to_navigation).slice(0, 5);
  container.innerHTML = pinned.map(mediaList => `<button type="button" class="nav-button custom-list-nav-button" data-view="list_detail" data-list-nav="${mediaList.id}" title="${esc(mediaList.name)}"><svg aria-hidden="true"><use href="#icon-list"></use></svg><span class="nav-label" translate="no">${esc(mediaList.name)}</span></button>`).join("");
  $$("[data-list-nav]", container).forEach(button => button.addEventListener("click", () => openList(button.dataset.listNav)));
}

function openList(listId) {
  state.activeListId = listId;
  state.activeList = null;
  switchView("list_detail", {push: true, scrollTop: true});
}

async function loadLists() {
  const container = $("#media-lists");
  container.setAttribute("aria-busy", "true");
  showMessage($("#lists-state"), "Loading lists…");
  try {
    const lists = await api(`/api/list-summaries?sort=${encodeURIComponent(state.listSort)}&direction=${state.listSortDirection}`);
    state.listsLoaded = true;
    const visible = lists.filter(mediaList => state.listScope === "own"
      ? mediaList.source_kind !== "portable" && mediaList.current_user_role === "owner"
      : mediaList.source_kind === "portable" || mediaList.current_user_role !== "owner");
    $$("[data-list-scope]").forEach(button => {
      const active = button.dataset.listScope === state.listScope;
      button.setAttribute("aria-pressed", String(active));
      button.classList.toggle("active", active);
    });
    $("#owned-list-actions").hidden = state.listScope !== "own";
    $("#import-shared-list-form").hidden = state.listScope !== "shared";
    $("#lists-eyebrow").textContent = translatedText(state.listScope === "shared" ? "Shared collections" : "Your own collections");
    $("#lists-hint").textContent = translatedText(state.listScope === "shared"
      ? "Shared lists are portable snapshots or lists another server user shared with you. Importing one never changes your Library."
      : "Lists organize titles already in your Library. Removing a title from a list never deletes it from PMT.");
    renderMediaLists(visible);
    renderPinnedListNavigation(lists);
    await loadListNotifications();
    showMessage($("#lists-state"), "");
  } catch (error) {
    state.listsLoaded = false;
    container.innerHTML = "";
    showMessage($("#lists-state"), error.message, true);
  } finally { container.setAttribute("aria-busy", "false"); }
}

async function loadListNotifications() {
  let inbox;
  try { inbox = await api("/api/v1/notifications?limit=100"); }
  catch (error) { showMessage($("#notifications-state"), error.message, true); return; }
  const releases = (inbox.items || []).filter(item => item.source_kind === "release" || item.event_type.startsWith("release."));
  const lists = (inbox.items || []).filter(item => !releases.includes(item));
  const unread = Number(inbox.unread || 0);
  $("#navigation-notification-count").textContent = String(unread);
  $("#navigation-notification-count").hidden = unread === 0;
  $("#release-notification-count").textContent = String(releases.length);
  $("#list-notification-count").textContent = String(lists.length);
  $("#release-notifications").innerHTML = releases.length
    ? releases.map(item => {
      const label = translatedText(item.event_type.split(".").pop().replaceAll("_", " ").replace(/\b\w/g, part => part.toUpperCase()));
      const when = item.effective_date ? formatDate(item.effective_date) : translatedText("Date not announced");
      return `<article class="integration-card ${item.read ? "" : "notification-unread"}"><div><strong translate="no">${esc(item.title)}</strong><p>${esc(label)} · ${esc(when)}</p><p class="muted">${esc(new Date(item.created_at).toLocaleString(interfaceLocale()))}</p></div><div class="metadata-actions">${item.resource_id ? `<button type="button" class="quiet" data-open-release-entry="${esc(item.resource_id)}">Open title</button>` : ""}${!item.read ? `<button type="button" class="quiet" data-notification-action="read" data-notification-source="${esc(item.source_kind)}" data-notification-id="${esc(item.id)}">Mark read</button>` : ""}<button type="button" class="quiet-danger" data-notification-action="dismiss" data-notification-source="${esc(item.source_kind)}" data-notification-id="${esc(item.id)}">Dismiss</button></div></article>`;
    }).join("")
    : `<p class="muted">No release alerts yet. Apprise is not required. Follow a verified series and choose Sync now; PMT will show the nearest upcoming episode here and alert you to later schedule changes.</p>`;
  $("#list-notifications").innerHTML = lists.length ? lists.map(item => `<article class="integration-card ${item.read ? "" : "notification-unread"}"><div><strong>${esc(item.title)}</strong><p>${esc(item.message)}</p><p class="muted">${esc(new Date(item.created_at).toLocaleString(interfaceLocale()))}</p></div><div class="metadata-actions">${item.resource_type === "media_list" ? `<button type="button" class="quiet" data-open-notification-list="${esc(item.resource_id)}">Open list</button>` : ""}${!item.read ? `<button type="button" class="quiet" data-notification-action="read" data-notification-source="${esc(item.source_kind)}" data-notification-id="${esc(item.id)}">Mark read</button>` : ""}<button type="button" class="quiet-danger" data-notification-action="dismiss" data-notification-source="${esc(item.source_kind)}" data-notification-id="${esc(item.id)}">Dismiss</button></div></article>`).join("") : `<p class="muted">No shared-list or integration notifications.</p>`;
  $("#collaboration-notification-section").hidden = false;
  showMessage($("#notifications-state"), "");
  await loadNotificationSettings();
}

async function manageReleaseNotification(event) {
  const open = event.target.closest("[data-open-release-entry]");
  if (open) {
    switchView("library", {push: true, scrollTop: true});
    await openEntry(open.dataset.openReleaseEntry, "releases");
    return;
  }
  const button = event.target.closest("[data-notification-action]");
  if (!button) return;
  try {
    await api(`/api/v1/notifications/${button.dataset.notificationSource}/${button.dataset.notificationId}`, {
      method: "PATCH",
      body: JSON.stringify({action: button.dataset.notificationAction})
    });
    await loadListNotifications();
  } catch (error) { showMessage($("#notifications-state"), error.message, true); }
}

async function manageListNotification(event) {
  const open = event.target.closest("[data-open-notification-list]");
  if (open) return openList(open.dataset.openNotificationList);
  const button = event.target.closest("[data-notification-action]");
  if (!button) return;
  try {
    await api(`/api/v1/notifications/${button.dataset.notificationSource}/${button.dataset.notificationId}`, {method: "PATCH", body: JSON.stringify({action: button.dataset.notificationAction})});
    await loadListNotifications();
  } catch (error) { showMessage($("#notifications-state"), error.message, true); }
}

async function loadNotificationSettings() {
  try {
    const data = await api("/api/v1/notification-settings");
    state.notificationRules = data.rules || [];
    const endpointSelect = $("#notification-rule-endpoint");
    endpointSelect.innerHTML = `<option value="">In-app only</option>${(data.endpoints || []).map(item => `<option value="${esc(item.id)}">${esc(item.label)}</option>`).join("")}`;
    $("#notification-endpoint-list").innerHTML = (data.endpoints || []).length ? data.endpoints.map(item => `<article class="integration-card" data-notification-endpoint="${esc(item.id)}"><div><strong>${esc(item.label)}</strong><p class="muted">${esc(item.redacted_hint)} · ${item.enabled ? "Enabled" : "Paused"}${item.last_success_at ? ` · Last sent ${esc(new Date(item.last_success_at).toLocaleString(interfaceLocale()))}` : ""}</p>${item.last_failure_code ? `<p class="warning-text">Needs attention: ${esc(item.last_failure_code)}</p>` : ""}</div><div class="metadata-actions"><button type="button" class="quiet" data-endpoint-action="test">Send test</button><button type="button" class="quiet" data-endpoint-action="toggle">${item.enabled ? "Pause" : "Resume"}</button><button type="button" class="quiet-danger" data-endpoint-action="delete">Remove</button></div></article>`).join("") : `<p class="muted">No external destinations. In-app notifications still work.</p>`;
    $("#notification-rule-list").innerHTML = state.notificationRules.length ? state.notificationRules.map((item, index) => `<article class="integration-card"><div><strong>${esc(item.event_pattern)}</strong><p class="muted">${item.external_enabled ? "External + in-app" : "In-app only"}${item.lead_time_hours ? ` · ${item.lead_time_hours} hours before` : ""}${item.quiet_start ? ` · Quiet ${esc(item.quiet_start)}–${esc(item.quiet_end)} ${esc(item.timezone)}` : ""}</p></div><button type="button" class="quiet-danger" data-rule-remove="${index}">Remove</button></article>`).join("") : `<p class="muted">No custom rules yet. Existing in-app release and collaboration alerts remain available.</p>`;
    const embedded = (data.capabilities || []).find(item => item.adapter === "apprise");
    const option = $("#notification-endpoint-form [value='apprise']");
    option.disabled = !embedded?.available;
    if (!embedded?.available && $("#notification-endpoint-form [name='adapter']").value === "apprise") $("#notification-endpoint-form [name='adapter']").value = "apprise_api";
    $("#add-managed-apprise").hidden = !data.managed_apprise_api_available;
    showMessage($("#notification-settings-state"), embedded?.available ? "" : "Embedded Apprise is unavailable in this build; a trusted Apprise API remains available.");
  } catch (error) { showMessage($("#notification-settings-state"), error.message, true); }
}

async function createNotificationEndpoint(event) {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.currentTarget));
  try {
    await api("/api/v1/notification-endpoints", {method: "POST", body: JSON.stringify(data)});
    event.currentTarget.reset();
    await loadNotificationSettings();
    toast("Notification destination saved");
  } catch (error) { showMessage($("#notification-settings-state"), error.message, true); }
}

async function addManagedAppriseEndpoint() {
  const button = $("#add-managed-apprise");
  button.disabled = true;
  try {
    await api("/api/v1/notification-endpoints/managed-apprise", {method: "POST", body: "{}"});
    await loadNotificationSettings();
    toast("Docker Apprise API added");
  } catch (error) { showMessage($("#notification-settings-state"), error.message, true); }
  finally { button.disabled = false; }
}

async function saveNotificationRules(rules) {
  await api("/api/v1/notification-settings", {method: "PUT", body: JSON.stringify({rules})});
  await loadNotificationSettings();
}

async function addNotificationRule(event) {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.currentTarget));
  data.enabled = true;
  data.in_app_enabled = true;
  data.external_enabled = data.external_enabled === "on";
  data.lead_time_hours = Number(data.lead_time_hours || 0);
  data.quiet_start ||= null;
  data.quiet_end ||= null;
  data.endpoint_id ||= null;
  try { await saveNotificationRules([...state.notificationRules, data]); event.currentTarget.reset(); }
  catch (error) { showMessage($("#notification-settings-state"), error.message, true); }
}

async function manageNotificationSettings(event) {
  const endpointButton = event.target.closest("[data-endpoint-action]");
  const ruleButton = event.target.closest("[data-rule-remove]");
  try {
    if (ruleButton) {
      await saveNotificationRules(state.notificationRules.filter((_, index) => index !== Number(ruleButton.dataset.ruleRemove)));
      return;
    }
    if (!endpointButton) return;
    const card = endpointButton.closest("[data-notification-endpoint]");
    const endpointId = card.dataset.notificationEndpoint;
    const action = endpointButton.dataset.endpointAction;
    const settings = await api("/api/v1/notification-settings");
    const endpoint = (settings.endpoints || []).find(item => item.id === endpointId);
    if (action === "test") await api(`/api/v1/notification-endpoints/${endpointId}/test`, {method: "POST", body: "{}"});
    if (action === "toggle") await api(`/api/v1/notification-endpoints/${endpointId}`, {method: "PATCH", body: JSON.stringify({enabled: !endpoint.enabled, expected_version: endpoint.version})});
    if (action === "delete") {
      if (!await confirmAction("Remove this destination?", "Pending deliveries for it will be cancelled and its protected credential deleted.", "Remove")) return;
      await api(`/api/v1/notification-endpoints/${endpointId}`, {method: "DELETE"});
    }
    await loadNotificationSettings();
  } catch (error) { showMessage($("#notification-settings-state"), error.message, true); }
}

async function loadListNavigation() {
  try {
    const lists = await api("/api/list-summaries?sort=name&direction=asc");
    renderPinnedListNavigation(lists);
  } catch (_) { /* Custom navigation is optional; the Lists page remains available. */ }
}

function listEntryLabel(entry) {
  const catalog = entry.catalog_item;
  return `${catalog.canonical_title}${catalog.release_year ? ` (${catalog.release_year})` : ""} · ${mediaLabel(catalog.media_type)}`;
}

function closeListTitleOptions() {
  const input = $("#list-detail-title-search");
  const options = $("#list-detail-title-options");
  if (!input || !options) return;
  clearTimeout(listPickerTimer);
  listPickerRequest?.abort();
  options.hidden = true;
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
  state.listPickerIndex = -1;
}

function selectListTitle(entry) {
  const input = $("#list-detail-title-search");
  const hidden = $("#list-detail-add-form [name='entry_id']");
  input.value = listEntryLabel(entry);
  hidden.value = entry.id;
  $("#list-detail-add-form button[type='submit']").disabled = false;
  closeListTitleOptions();
}

let listPickerRequest = null, listPickerTimer = null;
async function renderListTitleOptions(query = "", {open = true, page = 1} = {}) {
  clearTimeout(listPickerTimer);
  listPickerRequest?.abort();
  const input = $("#list-detail-title-search"), options = $("#list-detail-title-options");
  if (!open) { closeListTitleOptions(); options.replaceChildren(); return; }
  const listId = state.activeListId, work = new AbortController();
  listPickerRequest = work;
  options.hidden = false;
  input.setAttribute("aria-expanded", "true");
  input.removeAttribute("aria-activedescendant");
  state.listPickerIndex = -1;
  options.innerHTML = `<p class="muted" role="status">${esc(translatedText("Loading…"))}</p>`;
  try {
    const params = new URLSearchParams({q: query, page, page_size: 20});
    const data = await api(`/api/lists/${listId}/candidates?${params}`, {signal: work.signal});
    if (work.signal.aborted || state.activeListId !== listId) return;
    state.listAvailableEntries = data.items;
    options.innerHTML = data.items.length ? data.items.map((entry, index) =>
      `<button id="list-title-option-${index}" type="button" role="option" aria-selected="false" data-list-title-option="${entry.id}"><span translate="no">${esc(entry.catalog_item.canonical_title)}</span><small>${entry.catalog_item.release_year || translatedText("Year unknown")} · ${esc(mediaLabel(entry.catalog_item.media_type))}</small></button>`).join("")
      : `<p class="muted">${esc(translatedText(query ? "No matching Library titles" : "No more Library titles"))}</p>`;
    if (page > 1) options.insertAdjacentHTML("beforeend", `<button type="button" data-candidate-page="${page - 1}">${esc(translatedText("Previous page"))}</button>`);
    if (data.has_more) options.insertAdjacentHTML("beforeend", `<button type="button" data-candidate-page="${page + 1}">${esc(translatedText("Next page"))}</button>`);
    $$('[data-list-title-option]', options).forEach(button => button.addEventListener("click", () => {
      const entry = data.items.find(item => item.id === button.dataset.listTitleOption);
      if (entry) selectListTitle(entry);
    }));
    $$('[data-candidate-page]', options).forEach(button => button.addEventListener("click", event => {
      event.stopPropagation();
      renderListTitleOptions(query, {page: Number(button.dataset.candidatePage)});
    }));
  } catch (error) {
    if (error.name !== "AbortError") options.innerHTML = `<p class="error" role="status">${esc(error.message)}</p>`;
  }
}

function moveListTitlePicker(direction) {
  const input = $("#list-detail-title-search");
  const buttons = $$('[data-list-title-option]', $("#list-detail-title-options"));
  if (!buttons.length) return;
  state.listPickerIndex = (state.listPickerIndex + direction + buttons.length) % buttons.length;
  buttons.forEach((button, index) => button.setAttribute("aria-selected", String(index === state.listPickerIndex)));
  const active = buttons[state.listPickerIndex];
  input.setAttribute("aria-activedescendant", active.id);
  active.scrollIntoView({block: "nearest"});
}

async function loadListDetail(listId) {
  const container = $("#list-detail-library");
  container.setAttribute("aria-busy", "true");
  container.innerHTML = librarySkeletons();
  showMessage($("#list-detail-state"), "Loading list…");
  try {
    closeListTitleOptions();
    const mediaList = await api(`/api/lists/${listId}`);
    if (state.activeListId !== listId) return;
    state.activeList = mediaList;
    state.listAvailableEntries = [];
    $("#list-detail-heading").textContent = mediaList.name;
    $("#list-detail-count").textContent = countText(mediaList.item_count ?? mediaList.items.length, "title", "titles", "titre", "titres");
    $("#toggle-list-navigation").textContent = mediaList.pinned_to_navigation ? "Remove from navigation" : "Add to navigation";
    $("#toggle-list-navigation").setAttribute("aria-pressed", String(mediaList.pinned_to_navigation));
    $("#toggle-list-navigation").hidden = mediaList.current_user_role !== "owner" || mediaList.source_kind === "portable";
    $("#delete-current-list").hidden = mediaList.current_user_role !== "owner" && mediaList.source_kind !== "portable";
    $("#delete-current-list").textContent = translatedText(mediaList.source_kind === "portable" ? "Remove shared list" : "Delete list");
    const exportLink = $("#export-current-list");
    exportLink.hidden = mediaList.source_kind === "portable";
    exportLink.href = `/api/exports/lists/${encodeURIComponent(mediaList.id)}.pmt-list.json`;
    $("#list-detail-add-form").hidden = !mediaList.can_edit;
    $("#list-sharing-chip").textContent = mediaList.visibility === "shared" ? `${mediaList.members.length} members` : "Private";
    $("#share-list-form").hidden = !mediaList.can_manage_members;
    $("#list-sharing-panel").hidden = state.accessMode !== "server" || mediaList.source_kind === "portable";
    renderListMembers(mediaList);
    $("#list-detail-title-search").value = "";
    $("#list-detail-title-search").disabled = false;
    $("#list-detail-title-search").placeholder = translatedText("Search Library titles…");
    $("#list-detail-add-form [name='entry_id']").value = "";
    $("#list-detail-add-form button[type='submit']").disabled = true;
    renderListTitleOptions("", {open: false});
    container.innerHTML = mediaList.items.length ? mediaList.items.map(item => sharedListItemHtml(item, mediaList.can_edit)).join("") : `<div class="empty-state"><h3>This list is empty</h3><p>${mediaList.can_edit ? "Add an existing Library title using the control above." : "An editor has not added any titles yet."}</p></div>`;
    bindCards(container, () => loadListDetail(listId));
    $$('[data-remove-current-list-item]', container).forEach(button => button.addEventListener("click", async () => {
      try {
        await api(`/api/v1/lists/${listId}/items/${button.dataset.removeCurrentListItem}`, {method: "DELETE"});
        state.listsLoaded = false;
        await loadListDetail(listId);
      } catch (error) { toast(error.message); }
    }));
    $$('[data-add-shared-title]', container).forEach(button => button.addEventListener("click", async () => {
      try {
        await api(`/api/v1/catalog/${button.dataset.addSharedTitle}/library`, {method: "POST", body: "{}"});
        state.libraryLoaded = false;
        await loadListDetail(listId);
        toast("Added to your library");
      } catch (error) { toast(error.message); }
    }));
    if (mediaList.source_kind !== "portable") await loadListActivity(listId);
    showMessage($("#list-detail-state"), "");
  } catch (error) {
    container.innerHTML = "";
    showMessage($("#list-detail-state"), error.message, true);
  } finally { container.setAttribute("aria-busy", "false"); }
}

function sharedListItemHtml(item, canEdit) {
  const catalog = item.catalog_item;
  const remove = canEdit ? `<button type="button" class="quiet-danger list-remove-button" data-remove-current-list-item="${esc(catalog.id)}">Remove from list</button>` : "";
  if (item.entry) return `<div class="list-detail-tile" data-list-entry="${esc(item.entry.id)}">${cardHtml(item.entry)}${item.shared_note ? `<p class="muted shared-list-note">${esc(item.shared_note)}</p>` : ""}${remove}</div>`;
  const title = catalog.canonical_title;
  const poster = imageHtml(catalog.poster_url, title, "poster", `Poster for ${title}`);
  return `<div class="list-detail-tile"><article class="entry-card shared-catalog-card media-${esc(catalog.media_type)}" data-media-hue="${titleHue(title)}" style="--media-hue:${titleHue(title)}">${poster}<div class="entry-copy"><h3 translate="no">${esc(title)}</h3><p class="entry-meta">${esc(catalog.release_year || "Year unknown")} · ${esc(mediaLabel(catalog.media_type))}</p></div><div class="entry-signals"><span class="chip">Not in your library</span></div><div class="entry-actions"><button type="button" data-add-shared-title="${esc(catalog.id)}">Add to my library</button></div></article>${item.shared_note ? `<p class="muted shared-list-note">${esc(item.shared_note)}</p>` : ""}${remove}</div>`;
}

function renderListMembers(mediaList) {
  $("#list-members").innerHTML = (mediaList.members || []).map(member => `<article class="integration-card"><div><strong>${esc(member.display_name)}</strong><p class="muted">@${esc(member.username)} · ${esc(member.role)}</p></div>${mediaList.can_manage_members && member.role !== "owner" ? `<div class="metadata-actions"><select data-list-member-role="${esc(member.user_id)}" aria-label="Permission for ${esc(member.display_name)}"><option value="viewer" ${member.role === "viewer" ? "selected" : ""}>Viewer</option><option value="editor" ${member.role === "editor" ? "selected" : ""}>Editor</option></select><button type="button" class="quiet-danger" data-remove-list-member="${esc(member.user_id)}">Remove</button></div>` : `<span class="chip">${esc(member.role)}</span>`}</article>`).join("");
}

async function loadListActivity(listId = state.activeListId) {
  if (!listId) return;
  try {
    const data = await api(`/api/v1/lists/${listId}/activity?limit=20`);
    $("#list-activity").innerHTML = (data.items || []).length ? data.items.map(item => `<article class="integration-card"><div><strong>${esc(String(item.action).replaceAll("_", " "))}</strong><p class="muted">${esc(item.actor_display_name || "Former member")} · ${esc(new Date(item.created_at).toLocaleString(interfaceLocale()))}</p></div></article>`).join("") : `<p class="muted">No collaboration activity yet.</p>`;
  } catch (error) { $("#list-activity").innerHTML = `<p class="error">${esc(error.message)}</p>`; }
}

async function shareActiveList(event) {
  event.preventDefault();
  if (!state.activeListId) return;
  const values = Object.fromEntries(new FormData(event.currentTarget));
  try {
    const mediaList = await api(`/api/v1/lists/${state.activeListId}/members`, {method: "POST", body: JSON.stringify(values)});
    state.activeList = mediaList;
    event.currentTarget.reset();
    await loadListDetail(state.activeListId);
    toast("List shared");
  } catch (error) { showMessage($("#list-detail-state"), error.message, true); }
}

async function importSharedList(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type='submit']");
  button.disabled = true;
  showMessage($("#lists-state"), translatedText("Checking shared-list file…"));
  try {
    const result = await api("/api/lists/import", {method: "POST", body: new FormData(form)});
    form.reset();
    state.listsLoaded = false;
    state.listScope = "shared";
    await loadLists();
    toast(translatedText(result.imported ? "Shared list imported" : "This shared list was already imported"));
  } catch (error) {
    showMessage($("#lists-state"), error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function manageActiveListMember(event) {
  if (!state.activeListId) return;
  const role = event.target.closest("[data-list-member-role]");
  const remove = event.target.closest("[data-remove-list-member]");
  if (!role && !remove) return;
  if (role && event.type !== "change") return;
  const userId = role?.dataset.listMemberRole || remove?.dataset.removeListMember;
  try {
    if (role) await api(`/api/v1/lists/${state.activeListId}/members/${userId}`, {method: "PATCH", body: JSON.stringify({role: role.value})});
    else await api(`/api/v1/lists/${state.activeListId}/members/${userId}`, {method: "DELETE"});
    await loadListDetail(state.activeListId);
  } catch (error) { showMessage($("#list-detail-state"), error.message, true); }
}
