// Lovelace resource: /local/reolink-archive-card.js (JavaScript module)
(() => {
  const tag = "reolink-archive-card";
  const archive = "reolink_recordings/archive/";
  if (customElements.get(tag)) return;

  function el(tagName, text) {
    const node = document.createElement(tagName);
    if (text != null) node.textContent = text;
    return node;
  }

  function validate(config) {
    if (!config || typeof config !== "object" || Array.isArray(config)) {
      throw new Error("Expected archive card configuration");
    }
    for (const key of ["camera", "event"]) {
      const value = config[key];
      if (value !== undefined && (typeof value !== "string" || !value.trim())) {
        throw new Error(`${key} must be a non-empty string`);
      }
    }
    for (const key of ["days", "columns"]) {
      const value = config[key];
      if (value !== undefined && (!Number.isSafeInteger(value) || value < 1)) {
        throw new Error(`${key} must be a positive integer`);
      }
    }
    if (config.show_filters !== undefined && typeof config.show_filters !== "boolean") {
      throw new Error("show_filters must be true or false");
    }
  }

  // The index contains camera-local calendar dates, not UTC instants.
  function dayKey(daysAgo) {
    const date = new Date();
    date.setDate(date.getDate() - daysAgo);
    return [date.getFullYear(), date.getMonth() + 1, date.getDate()]
      .map(n => String(n).padStart(2, "0")).join("-");
  }

  function dayLabel(day) {
    if (day === dayKey(0)) return "Today";
    if (day === dayKey(1)) return "Yesterday";
    return new Date(`${day}T12:00:00`).toLocaleDateString("en-GB", {
      weekday: "short", day: "numeric", month: "short",
    });
  }

  class ArchiveCard extends HTMLElement {
    static getConfigElement() { return el(`${tag}-editor`); }
    static getStubConfig() { return { columns: 2, show_filters: true }; }
    getCardSize() { return 8; }

    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      const style = el("style", `
        ha-card { display:block; padding:16px; color:var(--primary-text-color) }
        header, h3 { font-weight:500; font-size:1rem; margin:0 0 10px }
        nav, footer { display:flex; flex-wrap:wrap; gap:8px; align-items:center }
        section { max-height:55vh; overflow:auto; overscroll-behavior:contain }
        h3 { margin-top:14px }
        article { display:grid; gap:10px; grid-template-columns:repeat(var(--cols),minmax(0,1fr)) }
        button, select { font:inherit; cursor:pointer; color:inherit; max-width:100%; border:0;
          background:var(--secondary-background-color,#eee); border-radius:10px; padding:8px }
        article button { text-align:left; padding:0; overflow:hidden; position:relative }
        button:hover { box-shadow:inset 0 0 0 2px var(--primary-color) }
        figure { background:#20242a; color:white; display:grid; place-items:center;
          aspect-ratio:16/9; margin:0; font-size:.8rem; overflow:hidden }
        img { width:100%; height:100%; object-fit:cover; min-height:0 }
        b { background:#000b; color:white; position:absolute; top:6px; left:6px;
          max-width:85%; padding:2px 5px; border-radius:5px; font-size:.75rem }
        span, small, b { display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
        span { margin:6px 8px 2px } small { margin:0 8px 8px; color:var(--secondary-text-color) }
        dialog { width:min(680px,82vw); border:none; border-radius:14px;
          background:var(--card-background-color,white); color:var(--primary-text-color) }
        dialog::backdrop { background:#0009 }
        video, dialog img { width:100%; max-height:60vh; object-fit:contain }
        footer { margin-top:12px; justify-content:space-between }
        a { color:var(--primary-color) }
      `);
      const card = el("ha-card");
      this._header = el("header", "Loading archive…");
      this._filters = el("nav");
      this._list = el("section");
      this._dialog = el("dialog");
      this._dialog.onclose = () => this._clearPlayer();
      card.append(this._header, this._filters, this._list, this._dialog);
      this.shadowRoot.append(style, card);
    }

    setConfig(config) {
      validate(config);
      this._config = { columns: 2, show_filters: true, ...config };
      this._camera = config.camera?.trim() || "";
      this._event = config.event?.trim() || "";
      this._list.style.setProperty("--cols", this._config.columns);
      this._dialog.close();
      if (this._index) this._render();
      this._start();
    }

    set hass(hass) {
      if (this._hass?.connection !== hass?.connection) this._stop();
      this._hass = hass;
      this._start();
    }

    connectedCallback() { this._start(); }
    disconnectedCallback() { this._stop(); }

    _start() {
      if (!this.isConnected || !this._hass || !this._config || this._session) return;
      const session = this._session = new AbortController();
      const refresh = () => {
        if (!session.signal.aborted) this._refresh(session.signal);
      };
      refresh();
      this._timer = setInterval(refresh, 300000);
      const connection = this._hass.connection;
      if (connection?.subscribeEvents) {
        Promise.resolve(connection.subscribeEvents(refresh, "reolink_recordings_updated"))
          .then(unsubscribe => {
            if (session.signal.aborted) unsubscribe();
            else this._unsubscribe = unsubscribe;
          }).catch(() => { /* Polling remains available. */ });
      }
    }

    _stop() {
      this._session?.abort();
      this._session = null;
      clearInterval(this._timer);
      this._unsubscribe?.();
      this._unsubscribe = null;
      this._dialog.close();
      this._clearPlayer();
      this._index = null;
      this._list.replaceChildren();
      this._filters.replaceChildren();
      this._header.textContent = "Loading archive…";
    }

    async _refresh(signal) {
      const request = this._request = {};
      const path = `${archive}index.json`;
      try {
        let index;
        if (this._hass.callApi) {
          index = await this._hass.callApi("GET", path);
        } else {
          const response = await fetch(`/api/${path}`, { credentials: "same-origin", signal });
          if (!response.ok) throw new Error("Archive unavailable");
          index = await response.json();
        }
        if (signal.aborted || request !== this._request) return;
        if (index.archive_enabled !== false && !index.cameras) throw new Error("Invalid index");
        this._index = index;
        this._render();
      } catch {
        if (signal.aborted || request !== this._request) return;
        this._header.textContent = "Could not load the recording archive.";
        const retry = el("button", "Retry");
        retry.onclick = () => this._refresh(signal);
        this._header.append(" ", retry);
      }
    }

    _select(label, options, selected, change) {
      const select = el("select");
      select.setAttribute("aria-label", label);
      select.add(new Option(label, ""));
      if (selected && !options.has(selected)) options.set(selected, selected);
      for (const [value, name] of options) select.add(new Option(name, value));
      select.value = selected;
      select.onchange = () => { change(select.value); this._render(); };
      this._filters.append(select);
    }

    _render() {
      const index = this._index;
      this._filters.replaceChildren();
      this._list.replaceChildren();
      if (index.archive_enabled === false) {
        this._header.textContent = "Recording archive is disabled.";
        return;
      }
      this._header.textContent = `${index.total_clips} clips · ${(index.total_bytes / 1048576).toFixed(1)} MB · ${index.retention_days}-day retention`;
      const cameras = new Map();
      const events = new Map();
      const clips = [];
      const cutoff = this._config.days ? dayKey(this._config.days - 1) : "";
      for (const [slug, camera] of Object.entries(index.cameras)) {
        const name = camera.name || slug;
        cameras.set(slug, name);
        if (this._camera === name) this._camera = slug;
        for (const clip of camera.clips || []) {
          if (clip.date < cutoff) continue;
          const event = clip.event_type || "Unknown";
          events.set(event, event);
          if (this._camera && this._camera !== slug) continue;
          if (this._event && this._event.toLowerCase() !== event.toLowerCase()) continue;
          clips.push({ ...clip, name, event });
        }
      }
      if (this._config.show_filters) {
        this._select("All cameras", cameras, this._camera, value => this._camera = value);
        this._select("All events", events, this._event, value => this._event = value);
      }
      if (!clips.length) this._list.append(el("p", "No matching recordings."));
      // One tile per event: a clip archived twice (a re-download before event-keyed
      // naming) keeps the largest copy, matching what the coordinator now stores.
      const unique = new Map();
      for (const clip of clips) {
        const key = `${clip.name}|${clip.date}|${clip.time}|${clip.event}`;
        const kept = unique.get(key);
        if (!kept || (clip.size || 0) > (kept.size || 0)) unique.set(key, clip);
      }
      clips.length = 0;
      clips.push(...unique.values());
      clips.sort((a, b) => `${b.date} ${b.time}`.localeCompare(`${a.date} ${a.time}`));
      let day, grid;
      for (const clip of clips) {
        if (day !== clip.date) {
          day = clip.date;
          grid = el("article");
          this._list.append(el("h3", dayLabel(day)), grid);
        }
        const tile = el("button");
        const preview = el("figure", "No preview");
        tile.append(preview, el("b", clip.event), el("span", clip.name),
          el("small", [clip.time, clip.duration].filter(Boolean).join(" · ")));
        tile.onclick = () => this._open(clip, preview.querySelector("img"));
        grid.append(tile);
        this._preview(preview, clip.gif || clip.jpg);
      }
    }

    // Never sign arbitrary paths from the index or put HA bearer tokens in URLs.
    async _signed(file) {
      if (typeof file !== "string" || !/^[\w-]+\/[\w-]+\.(gif|jpe?g|mp4)$/i.test(file)) {
        throw new Error("Invalid archive path");
      }
      const path = `/api/${archive}${file}`;
      const signed = await this._hass.callWS({ type: "auth/sign_path", path, expires: 600 });
      if (!signed.path?.startsWith(`${path}?authSig=`)) throw new Error("Unsigned media");
      return this._hass.hassUrl ? this._hass.hassUrl(signed.path) : signed.path;
    }

    async _preview(container, file) {
      if (!file) return;
      try {
        const url = await this._signed(file);
        if (!container.isConnected) return;
        const image = el("img");
        image.loading = "lazy";
        image.alt = "Recording preview";
        image.onerror = () => { container.textContent = "No preview"; };
        image.src = url;
        container.replaceChildren(image);
      } catch { /* Keep the placeholder; the clip can still be opened. */ }
    }

    _clearPlayer() {
      const video = this._dialog.querySelector("video");
      if (video) {
        video.onerror = null;
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      this._dialog.replaceChildren();
    }

    async _open(clip, thumbnail) {
      const dialog = this._dialog;
      const video = el("video");
      video.controls = video.autoplay = video.playsInline = true;
      const message = el("p", "Loading recording…");
      const fallback = thumbnail?.cloneNode() || el("div");
      fallback.hidden = true;
      const close = el("button", "Close");
      close.onclick = () => dialog.close();
      const actions = el("footer");
      actions.append(close);
      dialog.replaceChildren(el("h3", `${clip.name} · ${clip.date} ${clip.time}`),
        video, fallback, message, actions);
      dialog.showModal();
      if (!thumbnail) this._preview(fallback, clip.gif || clip.jpg);
      const fail = text => {
        video.hidden = true;
        fallback.hidden = false;
        message.textContent = text;
      };
      try {
        const url = await this._signed(clip.file);
        if (!dialog.open || !video.isConnected) return;
        const link = el("a", "Open recording");
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.href = url;
        actions.prepend(link);
        message.textContent = "";
        video.onerror = () => fail("This browser can't play HEVC — open the file to view it.");
        video.src = url;
      } catch {
        fail("Unable to authorize this recording. Close and try again.");
      }
    }
  }

  class ArchiveEditor extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.shadowRoot.append(el("style", `
        label { display:flex; align-items:center; justify-content:space-between; margin:12px 0 }
        input { max-width:50%; font:inherit; padding:6px }
      `));
      for (const [key, title, type] of [
        ["camera", "Camera name or slug", "text"], ["event", "Event type", "text"],
        ["days", "Days to show", "number"], ["columns", "Columns", "number"],
        ["show_filters", "Show filters", "checkbox"],
      ]) {
        const label = el("label", title);
        const input = el("input");
        input.type = type;
        input.name = key;
        if (type === "number") input.min = "1";
        input.onchange = () => {
          if (!input.reportValidity()) return;
          const config = { ...this._config };
          if (type === "checkbox") config[key] = input.checked;
          else if (!input.value.trim()) delete config[key];
          else config[key] = type === "number" ? input.valueAsNumber : input.value.trim();
          this._config = config;
          this.dispatchEvent(new CustomEvent("config-changed", {
            detail: { config }, bubbles: true, composed: true,
          }));
        };
        label.append(input);
        this.shadowRoot.append(label);
      }
    }

    setConfig(config) {
      this._config = config;
      for (const input of this.shadowRoot.querySelectorAll("input")) {
        if (input.type === "checkbox") input.checked = config.show_filters ?? true;
        else input.value = config[input.name] ?? "";
      }
    }
  }

  customElements.define(`${tag}-editor`, ArchiveEditor);
  customElements.define(tag, ArchiveCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: tag, name: "Reolink Archive", description: "Browse archived camera recordings by day and event." });
})();
