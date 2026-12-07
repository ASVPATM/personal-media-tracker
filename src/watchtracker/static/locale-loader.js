/* Load one language on demand; retry failed loads without blocking English. */
window.PMTLocaleLoader = (() => {
  const pending = new Map(), loaded = new Set(["en"]);
  const load = language => {
    if (loaded.has(language)) return Promise.resolve();
    if (pending.has(language)) return pending.get(language);
    const promise = new Promise((resolve, reject) => {
      const source = document.querySelector(`meta[name="pmt-locale-${language}"]`)?.dataset.src;
      if (!source) { reject(new Error("Language pack unavailable")); return; }
      const script = document.createElement("script"); script.src = source;
      const extra = {...window.PMT_LOCALES?.[language]};
      script.onload = () => { Object.assign(window.PMT_LOCALES[language], extra); loaded.add(language); resolve(); };
      script.onerror = () => { pending.delete(language); script.remove(); reject(new Error("Language pack unavailable")); };
      document.head.append(script);
    });
    pending.set(language, promise);
    return promise;
  };
  load.loaded = language => loaded.has(language);
  return load;
})();
