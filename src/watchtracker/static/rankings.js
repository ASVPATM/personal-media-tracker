/* Bounded ranking pages; shared app helpers are resolved when called. */
function rankingHtml(row) {
  rememberDisplayEntry(row.entry);
  const entry = row.entry;
  const item = entry.catalog_item;
  const title = item.canonical_title;
  const technical = row.technical_score != null;
  const delta = technical ? Number(row.technical_score) - Number(row.personal_rating) : 0;
  const direction = delta > 0.045 ? "higher" : delta < -0.045 ? "lower" : "same";
  const evidenceLabels = {base: "Not refined", developing: "Developing evidence", supported: "Supported", well_supported: "Well supported"};
  const evidence = row.refined ? (evidenceLabels[row.evidence_level] || row.evidence_level) : "Not refined";
  const mediaArtwork = safeImageUrl(entryPoster(item));
  return `<article class="ranking-tile" data-entry="${entry.id}" data-media-hue="${titleHue(title)}"${mediaArtwork ? ` data-media-art="${esc(mediaArtwork)}"` : ""} style="--media-hue:${titleHue(title)}" aria-label="${esc(translatedText(`Rank ${row.rank}, ${title}`))}">
    <span class="ranking-position" aria-hidden="true">${row.rank}</span>
    ${imageHtml(entryPoster(item), title, "poster", interfaceCopy(`Poster for ${title}`, `Affiche de ${title}`))}
    <div class="ranking-copy"><h3 translate="no">${esc(title)}</h3><p class="entry-meta">${esc(item.release_year || translatedText("Year unknown"))} · ${esc(mediaLabel(item.media_type))}</p></div>
    <div class="ranking-scores ${technical ? direction : "personal"}">${technical ? `<span><small>${esc(translatedText("Your rating"))}</small><strong>${formatRating(row.personal_rating)}</strong></span><span class="technical-score"><small>${esc(translatedText("Technical"))}</small><strong>${formatRating(row.technical_score)}</strong><em>${direction === "same" ? esc(translatedText("No change")) : `${delta > 0 ? "▲" : "▼"} ${formatRating(Math.abs(delta))}`}</em></span>` : `<span><small>${esc(translatedText("Your rating"))}</small><strong>${formatRating(row.personal_rating)}</strong></span>`}</div>
    <div class="ranking-footer">${technical ? `<div class="ranking-evidence"><span class="chip evidence-chip ${row.refined ? "" : "unrefined"}">${esc(translatedText(evidence))}</span>${row.comparison_count ? `<span class="muted">${esc(countText(row.comparison_count, "comparison", "comparisons", "comparaison", "comparaisons"))}</span>` : ""}</div>` : `<span></span>`}<button type="button" class="quiet media-info-button" data-ranking-details aria-label="${esc(interfaceCopy(`Information about ${title}`, `Informations sur ${title}`))}" title="${esc(interfaceCopy("More information", "Plus d’informations"))}"><svg aria-hidden="true"><use href="#icon-info"></use></svg></button></div>
  </article>`;
}

let rankingsRequest = null;
async function loadRankings() {
  rankingsRequest?.abort();
  const work = new AbortController();
  rankingsRequest = work;
  const container = $("#rankings-list");
  container.setAttribute("aria-busy", "true");
  container.innerHTML = librarySkeletons();
  showMessage($("#rankings-state"), interfaceCopy("Loading rankings…", "Chargement des classements…"));
  try {
    const settings = await api("/api/settings/general");
    state.advancedRatingsEnabled = Boolean(settings.advanced_ratings_enabled);
    if (!state.advancedRatingsEnabled) state.rankingMode = "personal";
    const modeControl = $("#rankings-mode-control");
    modeControl.hidden = !state.advancedRatingsEnabled;
    $("#refine-rankings").hidden = !state.advancedRatingsEnabled;
    $("#technical-score-help").hidden = !state.advancedRatingsEnabled || state.rankingMode !== "technical";
    $("#rankings-technical-mode").checked = state.rankingMode === "technical";
    if (work.signal.aborted) return;
    const params = new URLSearchParams({mode: state.rankingMode, page: state.rankingPage || 1, page_size: 24});
    const form = new FormData($("#rankings-filter-form"));
    for (const [key, value] of form.entries()) if (String(value).trim()) params.set(key, String(value).trim());
    const data = await api(`/api/rankings?${params}`, {signal: work.signal});
    if (work.signal.aborted) return;
    state.rankingPage = data.page;
    renderPagination(data.page, data.pages, data.total, {nav: $("#rankings-pagination"), navigate: async page => {
      state.rankingPage = page; await loadRankings(); $("#rankings-heading").focus({preventScroll: true});
    }});
    state.rankingsLoaded = true;
    container.innerHTML = data.items.length ? data.items.map(rankingHtml).join("") : `<div class="empty-state"><span class="empty-monogram" aria-hidden="true">PMT</span><h3>${interfaceCopy("No rated titles yet", "Aucun titre noté")}</h3><p>${interfaceCopy("Add a personal rating to any Library title to begin your ranking.", "Ajoutez une note personnelle à un titre de la bibliothèque pour commencer votre classement.")}</p></div>`;
    $("#rankings-help").textContent = state.rankingMode === "technical"
      ? interfaceCopy("Technical order stays anchored to your 1–10 ratings, then applies small bounded adjustments from completed assessments and comparisons.", "L’ordre technique reste ancré à vos notes de 1 à 10, puis applique de petits ajustements limités issus des questionnaires et comparaisons terminés.")
      : interfaceCopy("Ranked directly by your personal 1–10 rating. Ties use a stable title order.", "Classement direct selon votre note personnelle de 1 à 10. Les égalités utilisent un ordre stable par titre.");
    showMessage($("#rankings-state"), countText(data.total, "rated title", "rated titles", "titre noté", "titres notés"));
    $$("[data-ranking-details]", container).forEach(button => button.addEventListener("click", () => openEntry(button.closest("[data-entry]").dataset.entry)));
    bindPosterFallbacks(container);
  } catch (error) {
    if (error.name === "AbortError" || work.signal.aborted) return;
    container.innerHTML = "";
    showMessage($("#rankings-state"), error.message, true);
  } finally { !work.signal.aborted && container.setAttribute("aria-busy", "false"); }
}
