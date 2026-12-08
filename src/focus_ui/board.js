"use strict";
const el = id => document.getElementById(id);
const tg = window.Telegram?.WebApp;
const labels = ["alto a sinistra","alto al centro","alto a destra","centro a sinistra","centro","centro a destra","basso a sinistra","basso al centro","basso a destra"];
let state, selected = null, pending = false, preview = false;

function render() {
  const s = state;
  el("title").textContent = s.title;
  el("description").textContent = s.description || "";
  el("guide").textContent = s.setup
    ? "Tocca il dettaglio di partenza: solo quel riquadro sarà visibile al primo sguardo. Poi conferma."
    : "Riconosci il gioco? Scrivi il titolo, oppure scopri un riquadro confinante con +.";
  el("board").replaceChildren();
  for (let i=0; i<9; i++) {
    const b = document.createElement("button"), bytes = s.setup && preview && selected !== i ? null : s.tiles[i];
    b.type = "button";
    b.setAttribute("aria-label", labels[i] + (bytes ? ": visibile" : s.choices?.includes(i) ? ": scopri" : ": coperto"));
    if (bytes) {
      const img = document.createElement("img");
      img.alt = "";
      img.onload = () => { if (img.isConnected) el("board").style.aspectRatio = img.naturalWidth + "/" + img.naturalHeight; };
      img.src = "data:image/jpeg;base64," + bytes;
      b.append(img);
    } else {
      const available = s.choices?.includes(i);
      b.textContent = available ? "+" : "·";
      b.className = available ? "choice" : "covered";
    }
    if (s.setup && selected === i) { b.className = "selected"; b.setAttribute("aria-pressed","true"); }
    b.disabled = pending || (s.setup ? preview : !s.choices.includes(i));
    b.onclick = () => {
      if (s.setup) { selected = i; render(); }
      else request("open", {cell:i});
    };
    el("board").append(b);
  }
  el("status").textContent = s.setup ? (selected == null ? "Modalità classica." : "Partenza: " + labels[selected])
    : s.solved ? "Indovinato! Il reveal sarà nel gruppo."
    : !s.left ? "Tentativi esauriti. Ci vediamo al reveal!"
    : "Aperture rimaste: " + s.reveals + " · Tentativi: " + s.left
      + (s.until ? " · Fino alle " + new Date(s.until).toLocaleTimeString("it-IT",{hour:"2-digit",minute:"2-digit"}) : "");
  el("guess").hidden = s.setup || s.solved || !s.left;
  el("admin").hidden = !s.setup;
  el("save").disabled = pending || selected == null;
  el("preview").disabled = pending || selected == null;
  el("preview").textContent = preview ? "Rivedi tutti i dettagli" : "Prova il primo sguardo";
  el("classic").disabled = pending || s.cell == null;
  el("guess").querySelector("button").disabled = pending;
}

async function request(action, more={}) {
  if (pending) return;
  pending = true;
  el("reload").hidden = true;
  if (state) render();
  el("notice").textContent = action === "answer" ? "Alduino sta valutando…" : "Un momento…";
  try {
    const res = await fetch("api", {method:"POST", headers:{"Content-Type":"application/json",
      "X-Telegram-Init-Data":tg.initData}, body:JSON.stringify({action,revision:state?.revision,...more})});
    if (!res.ok) {
      // Only our fixed Italian 4xx messages; never display a proxy's HTML error page.
      const msg = res.status < 500 && res.headers.get("content-type")?.startsWith("text/plain") ? await res.text() : "";
      if ([401,403,410].includes(res.status)) {
        state = null; el("board").replaceChildren(); el("status").textContent = "";
        el("guess").hidden = el("admin").hidden = true; el("guide").textContent = "";
      }
      throw new Error(msg || "Tabellone non disponibile. Riprova tra poco.");
    }
    state = await res.json();
    selected = state.cell ?? null;
    preview = false;
    if (action === "answer") el("answer").value = "";
    el("notice").textContent = state.notice || "";
  } catch (e) {
    el("notice").textContent = e.message || "Connessione interrotta.";
    el("reload").hidden = false;
  } finally { pending = false; if (state) render(); }
}
el("guess").onsubmit = e => {e.preventDefault(); request("answer",{answer:el("answer").value.trim()});};
el("reload").onclick = () => request("view");
el("preview").onclick = () => { preview = !preview; render(); };
el("save").onclick = () => request("save",{cell:selected,previous:state.cell});
el("classic").onclick = () => request("save",{cell:null,previous:state.cell});
if (tg?.initData) { tg.ready(); request("view"); }
else el("notice").textContent = "Apri Fuori campo dal pulsante nel messaggio Telegram della partita.";
