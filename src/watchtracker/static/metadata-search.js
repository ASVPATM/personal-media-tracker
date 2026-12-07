/* Progressive, authenticated fetch; complete search remains available to API clients. */
window.PMTMetadataSearch = async function(query, type, {signal, onUpdate}) {
  const params = new URLSearchParams({q: query});
  if (type) params.set("media_type", type);
  const token = effectiveNativeHostToken();
  const response = await fetch(`/api/search/stream?${params}`, {signal, cache: "no-store", headers: token ? {"X-PMT-Native-Host": token} : {}});
  if (!response.ok) {
    if (response.status === 404) { const data = await api(`/api/search?${params}`, {signal}); onUpdate({...data, complete: true}); return; }
    let body; try { body = await response.json(); } catch (_) {}
    throw new Error(body?.error?.message || `Request failed (${response.status})`);
  }
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = "", order = [], complete = false;
  const deliver = line => {
    if (!line.trim() || signal.aborted) return;
    const data = JSON.parse(line), key = row => `${row.provider}:${row.provider_id}`;
    const current = new Map(data.results.map(row => [key(row), row]));
    // Keep choices in place as slower providers finish; never move a button under
    // the pointer. The complete API retains the final relevance-sorted response.
    order = [...order.filter(id => current.has(id)), ...data.results.map(key).filter(id => !order.includes(id))];
    data.results = order.map(id => current.get(id));
    complete = data.complete;
    onUpdate(data);
  };
  try {
    while (true) {
      const chunk = await reader.read();
      buffer += decoder.decode(chunk.value, {stream: !chunk.done});
      let end;
      while ((end = buffer.indexOf("\n")) >= 0) { deliver(buffer.slice(0, end)); buffer = buffer.slice(end + 1); }
      if (chunk.done) break;
    }
    if (buffer.trim()) deliver(buffer);
    if (!complete && !signal.aborted) throw new Error(translatedText("Search interrupted. Try again."));
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
};
