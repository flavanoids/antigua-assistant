"""The phone page for "train my voice" (voice_record.py): one self-contained
HTML document that polls the session and drives the kitchen mic.

Design (2026-12-06): the phone is a cue card, the kitchen mic is the studio.
The round tally button mirrors the mic's light, and while the mic records the
whole page dims to studio slate, so it reads from the corner of the eye while
facing the mic. Atkinson Hyperlegible for what's read aloud, Mona Sans for
everything else (both the display's own fonts); the display's amber for the
tally, sage for "got it".
"""

from __future__ import annotations

import json

STRINGS = {
    "en": {
        "title": "Train my voice",
        "hello": "Let's record your voice.",
        "intro": "You'll read short passages out loud, each with a feeling to aim for. "
                 "It takes about 30 minutes for both languages, and you can stop any time.",
        "stand": "Stand facing the kitchen mic, one or two feet away. Hold this phone where you "
                 "can read it without turning your head.",
        "name": "Your name",
        "langs": "Which languages?",
        "en": "English", "es": "Spanish", "both": "Both",
        "consent": "I agree to Antigua using my voice at home. I can ask to remove it any time.",
        "begin": "Start the first passage",
        "need": "Add your name and tick the box to start.",
        "of": "Passage {n} of {t}",
        "recording": "Recording {s}",
        "start": "Start",
        "stop": "Stop when you're done",
        "free": "Talk until the timer passes a minute, then stop.",
        "checking": "Listening back…",
        "ok": "Got it.",
        "ok_line": "Clear, loud enough, and I heard the words.",
        "ok_free": "Clear and loud enough.",
        "next_is": "Next: {tone}.",
        "again": "Record it again",
        "next": "Next passage",
        "finish": "Finish",
        "redo": "One more time.",
        "try": "Try again",
        "keep": "Keep it anyway",
        "done": "All recorded.",
        "done_line": "Thanks, {name}. Antigua is building your voice now. In a few minutes it'll "
                     "ask, in your new voice, whether to switch to it.",
        "close": "Close",
        "gone": "This session has ended. Say “Alexa, train my voice” for a new code.",
        "why": {
            "nothing": "I didn't hear anyone. Check you're facing the mic, then start again.",
            "quiet": "That was a bit quiet. Step a little closer to the mic and speak up.",
            "loud": "That was too loud for the mic. Step back a little.",
            "noisy": "The mic picked up a lot of background noise. Is the TV, music or the "
                     "dishwasher on? Turn it off, then try again.",
            "words": "I missed some of the words. Read it once more, a little slower.",
            "short": "That was short. Keep talking for at least a minute.",
            "no_clip": "The recording didn't reach me. Try again.",
            "error": "Something went wrong checking that one. Try again.",
        },
    },
    "es": {
        "title": "Entrena mi voz",
        "hello": "Vamos a grabar tu voz.",
        "intro": "Vas a leer en voz alta unos pasajes cortos, cada uno con un tono. Toma como 30 "
                 "minutos con los dos idiomas, y puedes parar cuando quieras.",
        "stand": "Párate frente al micrófono de la cocina, a uno o dos pies. Sostén el celular "
                 "donde lo puedas leer sin voltear la cabeza.",
        "name": "Tu nombre",
        "langs": "¿En qué idiomas?",
        "en": "Inglés", "es": "Español", "both": "Los dos",
        "consent": "Acepto que Antigua use mi voz en casa. Puedo pedir que la borre cuando quiera.",
        "begin": "Empezar el primer pasaje",
        "need": "Pon tu nombre y marca la casilla para empezar.",
        "of": "Pasaje {n} de {t}",
        "recording": "Grabando {s}",
        "start": "Empezar",
        "stop": "Para cuando termines",
        "free": "Habla hasta que pase un minuto, y luego para.",
        "checking": "Escuchando…",
        "ok": "Listo.",
        "ok_line": "Clara, con buen volumen, y oí las palabras.",
        "ok_free": "Clara y con buen volumen.",
        "next_is": "Sigue: {tone}.",
        "again": "Grabarlo otra vez",
        "next": "Siguiente pasaje",
        "finish": "Terminar",
        "redo": "Una vez más.",
        "try": "Otra vez",
        "keep": "Dejarlo así",
        "done": "Todo grabado.",
        "done_line": "Gracias, {name}. Antigua ya está armando tu voz. En unos minutos te va a "
                     "preguntar, con tu nueva voz, si quieres cambiarte a ella.",
        "close": "Cerrar",
        "gone": "Esta sesión ya terminó. Di «Alexa, entrena mi voz» para un código nuevo.",
        "why": {
            "nothing": "No oí a nadie. Revisa que estés frente al micrófono y empieza otra vez.",
            "quiet": "Se oyó bajito. Acércate un poco al micrófono y habla más fuerte.",
            "loud": "Se oyó demasiado fuerte. Hazte un poquito para atrás.",
            "noisy": "El micrófono oyó mucho ruido de fondo. ¿Está prendida la tele, la música o "
                     "el lavaplatos? Apágalo y vuelve a intentar.",
            "words": "Se me fueron algunas palabras. Léelo otra vez, un poco más despacio.",
            "short": "Fue muy corto. Sigue hablando por lo menos un minuto.",
            "no_clip": "La grabación no me llegó. Intenta otra vez.",
            "error": "Algo falló al revisarla. Intenta otra vez.",
        },
    },
}

_CSS = """
@font-face{font-family:Atk;src:url(/rec/font/AtkinsonHyperlegibleNext.woff2) format("woff2");font-weight:200 800;font-display:swap}
@font-face{font-family:Mona;src:url(/rec/font/MonaSans.woff2) format("woff2");font-weight:200 900;font-stretch:75% 125%;font-display:swap}
:root{--paper:#F2ECE2;--ink:#2A2521;--soft:#7A6F64;--slate:#1F2C30;--amber:#E7A34A;--sage:#4E9A86;--line:#DCD3C6;--page:var(--paper);--text:var(--ink)}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{min-height:100dvh;background:var(--page);color:var(--text);font-family:Mona,system-ui,sans-serif;transition:background .6s ease,color .6s ease;-webkit-text-size-adjust:100%}
body.live{--page:var(--slate);--text:#F4EFE7;--soft:#9DB0B3;--line:#33464B}
main{max-width:560px;margin:0 auto;padding:max(28px,env(safe-area-inset-top)) 24px 200px}
.head{display:flex;justify-content:space-between;align-items:baseline;font-size:15px;color:var(--soft)}
.head b{font-weight:650;color:var(--text)}
body.live .head b{color:var(--amber)}
.ticks{display:flex;gap:3px;margin-top:12px}
.ticks i{flex:1;height:5px;border-radius:3px;background:var(--line)}
.ticks i.d{background:var(--sage)}.ticks i.n{background:var(--amber)}
.tone{margin:28px 0 0;font-weight:700;font-size:21px}
.how{margin:4px 0 0;font-family:Atk,system-ui;font-style:italic;font-size:18px;line-height:1.45;color:var(--soft)}
.script{margin:20px 0 0;font-family:Atk,system-ui;font-size:clamp(24px,6.6vw,32px);line-height:1.5;white-space:pre-line}
.big{margin:56px 0 0;font-weight:750;font-size:clamp(32px,9vw,44px);line-height:1.08;font-stretch:90%}
.para{margin:14px 0 0;font-family:Atk,system-ui;font-size:19px;line-height:1.5;color:var(--soft)}
.para.ink{color:var(--text)}
.mark{width:72px;height:72px;border-radius:50%;margin-top:64px;display:grid;place-items:center;font-size:34px}
.mark.ok{background:var(--sage);color:#fff}.mark.re{border:4px solid var(--amber);color:var(--amber)}
.dock{position:fixed;left:0;right:0;bottom:0;padding:48px 24px max(24px,env(safe-area-inset-bottom));background:linear-gradient(transparent,var(--page) 40%);display:flex;flex-direction:column;align-items:center;gap:10px}
.dock .wide{width:100%;max-width:512px}
.tally{width:104px;height:104px;border-radius:50%;border:4px solid var(--amber);background:transparent;display:grid;place-items:center;padding:0;cursor:pointer;transition:background .25s,box-shadow .25s}
.tally span{width:34px;height:34px;border-radius:50%;background:var(--amber);transition:all .25s}
.tally.on{background:var(--amber);box-shadow:0 0 0 10px rgba(231,163,74,.22),0 0 0 22px rgba(231,163,74,.09)}
.tally.on span{width:30px;height:30px;border-radius:6px;background:var(--slate)}
.tally:focus-visible,button:focus-visible,input:focus-visible{outline:3px solid var(--amber);outline-offset:3px}
.cap{font-weight:600;font-size:17px}
.primary,.second{display:block;width:100%;height:60px;border-radius:30px;font:650 19px Mona,system-ui;cursor:pointer}
.primary{border:0;background:var(--ink);color:var(--paper)}
.primary.go{background:var(--sage);color:#fff}
.primary:disabled{opacity:.35}
.second{border:2px solid var(--line);background:none;color:var(--text);height:54px;font-size:17px}
.link{background:none;border:0;color:var(--soft);font:500 16px Mona,system-ui;text-decoration:underline;padding:8px;cursor:pointer}
label.f{display:block;margin-top:22px;font-weight:600;font-size:15px;color:var(--soft)}
input[type=text]{width:100%;margin-top:6px;height:52px;border-radius:12px;border:2px solid var(--line);background:#fff;padding:0 14px;font:500 20px Atk,system-ui;color:var(--ink)}
.seg{display:flex;gap:8px;margin-top:8px}
.seg button{flex:1;height:48px;border-radius:24px;border:2px solid var(--line);background:none;font:600 16px Mona,system-ui;color:var(--text);cursor:pointer}
.seg button[aria-pressed=true]{background:var(--ink);border-color:var(--ink);color:var(--paper)}
.agree{display:flex;gap:12px;margin-top:24px;font-family:Atk,system-ui;font-size:17px;line-height:1.45;align-items:flex-start;cursor:pointer}
.agree input{flex:none;width:26px;height:26px;margin:0;accent-color:var(--ink)}
.dim{opacity:.55}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""

_JS = r"""
const T = @STRINGS@, TOKEN = @TOKEN@;
let S = null, lang = @LANG@, langs = "both", busy = false, timer = null;
const $ = (h) => { const d = document.createElement("div"); d.innerHTML = h; return d; };
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const t = (k, v = {}) => (T[lang][k] || k).replace(/\{(\w+)\}/g, (_, x) => v[x] ?? "");
async function call(action, body) {
  if (busy) return; busy = true;
  try {
    const r = await fetch(`/rec/${TOKEN}/${action}`, {method: "POST", headers: {"Content-Type": "application/json"},
                                                      body: JSON.stringify(body || {})});
    const d = await r.json(); if (r.status === 410) return gone(); if (d.status) { S = d; render(); }
  } catch (e) { /* the next poll catches up */ } finally { busy = false; }
}
async function poll() {
  clearTimeout(timer);
  try {
    const r = await fetch(`/rec/${TOKEN}/state`, {cache: "no-store"});
    if (r.status === 410) return gone();
    const d = await r.json();
    if (!S || JSON.stringify(d) !== JSON.stringify(S)) { S = d; render(); }
  } catch (e) {}
  timer = setTimeout(poll, S && (S.status === "recording" || S.status === "checking") ? 600 : 2500);
}
function gone() { document.body.className = ""; document.querySelector("main").innerHTML = `<p class="big">${esc(t("gone"))}</p>`; document.querySelector(".dock").innerHTML = ""; }
function ticks() {
  let h = ""; for (let i = 0; i < S.total; i++) h += `<i class="${S.done.includes(i) ? "d" : i === S.pos ? "n" : ""}"></i>`;
  return `<div class="ticks" aria-hidden="true">${h}</div>`;
}
function head(left) { return `<div class="head"><b>${left}</b><span>${esc(t("of", {n: Math.min(S.pos + 1, S.total), t: S.total}))}</span></div>${ticks()}`; }
function mmss(s) { s = Math.floor(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }
function render() {
  if (S.lang && !render.langSet) { lang = S.lang; render.langSet = true; }
  const main = document.querySelector("main"), dock = document.querySelector(".dock");
  document.body.className = S.status === "recording" ? "live" : "";
  document.title = t("title");
  if (S.status === "intro") {
    if (main.dataset.view === "intro") return;   // keep what they've typed
    main.dataset.view = "intro";
    main.innerHTML = `<div class="head"><b>Antigua</b><span>${esc(t("title"))}</span></div>
      <p class="big">${esc(t("hello"))}</p><p class="para">${esc(t("intro"))}</p><p class="para ink">${esc(t("stand"))}</p>
      <label class="f" for="nm">${esc(t("name"))}</label><input id="nm" type="text" autocomplete="given-name" value="${esc(S.name)}">
      <label class="f">${esc(t("langs"))}</label>
      <div class="seg" role="group">${["en","es","both"].map((k) => `<button data-l="${k}" aria-pressed="${k === langs}">${esc(t(k))}</button>`).join("")}</div>
      <label class="agree"><input id="ok" type="checkbox"><span>${esc(t("consent"))}</span></label>`;
    main.querySelectorAll(".seg button").forEach((b) => b.onclick = () => { langs = b.dataset.l; main.querySelectorAll(".seg button").forEach((x) => x.setAttribute("aria-pressed", x === b)); });
    dock.innerHTML = `<button class="primary wide" id="go">${esc(t("begin"))}</button>`;
    const go = document.getElementById("go"), nm = document.getElementById("nm"), ok = document.getElementById("ok");
    const upd = () => go.disabled = !(nm.value.trim() && ok.checked); nm.oninput = ok.onchange = upd; upd();
    go.onclick = () => call("begin", {name: nm.value.trim(), langs, consent: ok.checked, ui: lang});
    return;
  }
  main.dataset.view = S.status;
  const p = S.passage;
  if (S.status === "done" || !p) {
    main.innerHTML = `<div class="head"><b>${esc(S.name)}</b><span></span></div>${ticks()}
      <div class="mark ok">✓</div><p class="big" style="margin-top:22px">${esc(t("done"))}</p><p class="para">${esc(t("done_line", {name: S.name}))}</p>`;
    dock.innerHTML = `<button class="second wide" id="cl">${esc(t("close"))}</button>`;
    document.getElementById("cl").onclick = () => call("close").then(gone);
    return;
  }
  const passage = `<p class="tone">${esc(p.tone)}</p><p class="how">${esc(p.how)}</p>` +
    (p.text ? `<div class="script" lang="${p.lang}">${esc(p.text)}</div>` : `<p class="para ink">${esc(t("free"))}</p>`);
  if (S.status === "ready" || S.status === "recording") {
    const live = S.status === "recording";
    main.innerHTML = head(live ? esc(t("recording", {s: mmss(S.elapsed)})) : esc(S.name)) + passage;
    dock.innerHTML = `<button class="tally${live ? " on" : ""}" id="tl" aria-label="${esc(live ? t("stop") : t("start"))}"><span></span></button><div class="cap">${esc(live ? t("stop") : t("start"))}</div>`;
    document.getElementById("tl").onclick = () => call(live ? "stop" : "start");
    return;
  }
  if (S.status === "checking") {
    main.innerHTML = head(esc(S.name)) + `<p class="big dim">${esc(t("checking"))}</p>`;
    dock.innerHTML = "";
    return;
  }
  const r = S.result || {}, good = r.verdict === "ok", last = S.pos + 1 >= S.total;
  if (good) {
    main.innerHTML = head(esc(S.name)) + `<div class="mark ok">✓</div><p class="big" style="margin-top:22px">${esc(t("ok"))}</p>
      <p class="para">${esc(t(p.kind === "free" ? "ok_free" : "ok_line"))}${S.next_tone ? " " + esc(t("next_is", {tone: S.next_tone})) : ""}</p>`;
    dock.innerHTML = `<button class="second wide" id="ag">${esc(t("again"))}</button><button class="primary wide${last ? " go" : ""}" id="nx">${esc(t(last ? "finish" : "next"))}</button>`;
    document.getElementById("ag").onclick = () => call("redo");
    document.getElementById("nx").onclick = () => call("next");
  } else {
    main.innerHTML = head(esc(S.name)) + `<div class="mark re">↺</div><p class="big" style="margin-top:22px">${esc(t("redo"))}</p>
      <p class="para">${esc((T[lang].why || {})[r.verdict] || T[lang].why.error)}</p>`;
    dock.innerHTML = `<button class="primary wide" id="tr">${esc(t("try"))}</button><button class="link" id="kp">${esc(t("keep"))}</button>`;
    document.getElementById("tr").onclick = () => call("redo");
    document.getElementById("kp").onclick = () => call("next");
  }
}
setInterval(() => { if (S && S.status === "recording") { S.elapsed += 1; const b = document.querySelector(".head b"); if (b) b.textContent = t("recording", {s: mmss(S.elapsed)}); } }, 1000);
poll();
"""


def page(token: str, lang: str) -> str:
    lang = "es" if lang == "es" else "en"
    js = (_JS.replace("@STRINGS@", json.dumps(STRINGS, ensure_ascii=False))
          .replace("@TOKEN@", json.dumps(token)).replace("@LANG@", json.dumps(lang)))
    return (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="theme-color" content="#F2ECE2"><meta name="robots" content="noindex">'
            f'<title>{STRINGS[lang]["title"]}</title><style>{_CSS}</style></head>'
            '<body><main></main><div class="dock"></div>'
            f'<script>{js}</script></body></html>')
