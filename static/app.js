import {TRACKS, clock, groupWords, makePainter, post, request} from "./shared.js";

const get = id => document.getElementById(id);
const player = get("preview");
const render = makePainter(player);
const channel = new BroadcastChannel("karaoke-stage");
const controls = new Map();
const titles = {vocals: "Голос", drums: "Барабаны", bass: "Бас", guitar: "Гитара", piano: "Пианино", other: "Остальное"};
const error = message => { get("notice").textContent = message; };
const twoDigits = value => String(value).padStart(2, "0");
const showTime = seconds => `${Math.floor(seconds / 60)}:${twoDigits(Math.floor(seconds % 60))}`;
let settings = {connected: false, songs: []};
let listSignature = "";
let song;
let selectedId;
let lines = [];
let buffers;
let audio;
let take;
let pausedAt = 0;
let duration = 0;
let loading = null;
let preferId;
let lastPosition = 0;
let exporting = false;

function currentTime() {
  return take ? Math.min(duration, pausedAt + Math.max(0, audio.currentTime - take.start)) : pausedAt;
}

function state() {
  channel.postMessage({
    type: "state", id: song?.id, version: song?.last_update, time: currentTime(),
    sent: clock(), playing: Boolean(take), duration,
  });
}
channel.onmessage = ({data}) => { if (data.type === "hello") state(); };
setInterval(state, 200);

function readyControls() {
  const ready = Boolean(buffers);
  for (const id of ["play", "seek", "instrumental", "minus"]) get(id).disabled = !ready || exporting;
  get("instrumental").disabled = !buffers?.vocals || exporting;
  get("video").disabled = !ready || !lines.length || exporting;
  get("seek").max = duration || 1;
  get("duration").value = showTime(duration);
  get("editor").hidden = !song;
  for (const [track, {slider, mute}] of controls) {
    const available = Boolean(buffers?.[track]);
    slider.disabled = !available || exporting;
    mute.disabled = !available || exporting;
  }
}

function gains(minus = false) {
  return Object.fromEntries([...controls].map(([track, {slider, mute}]) => [
    track, (minus && track === "vocals") || mute.getAttribute("aria-pressed") === "true" ? 0 : Number(slider.value) / 100,
  ]));
}

function setVoice(muted) {
  controls.get("vocals").mute.setAttribute("aria-pressed", String(muted));
  get("instrumental").textContent = muted ? "Добавить голос" : "Без голоса";
  if (take) applyGains();
}

function applyGains() {
  if (!take) return;
  const values = gains();
  for (const [track, node] of Object.entries(take.levels)) {
    node.gain.setTargetAtTime(values[track], audio.currentTime, .015);
  }
}

function mountFaders() {
  const container = get("faders");
  for (const name of TRACKS) {
    const row = document.createElement("div");
    row.className = "fader";
    const label = document.createElement("label");
    label.textContent = titles[name];
    label.htmlFor = `vol-${name}`;
    const slider = document.createElement("input");
    slider.id = label.htmlFor;
    slider.type = "range";
    slider.min = 0;
    slider.max = 100;
    slider.value = name === "vocals" ? 35 : 100;
    slider.title = `${slider.value}%`;
    slider.oninput = () => {
      slider.title = `${slider.value}%`;
      applyGains();
    };
    const mute = document.createElement("button");
    mute.type = "button";
    mute.textContent = "M";
    mute.setAttribute("aria-label", `Отключить: ${titles[name]}`);
    mute.setAttribute("aria-pressed", String(name === "vocals"));
    mute.onclick = () => {
      const next = mute.getAttribute("aria-pressed") !== "true";
      if (name === "vocals") setVoice(next);
      else {
        mute.setAttribute("aria-pressed", String(next));
        applyGains();
      }
    };
    controls.set(name, {slider, mute});
    row.append(label, slider, mute);
    container.append(row);
  }
  setVoice(true);
}

function playSources(context, destination, offset, at, values, sources = buffers) {
  const active = [];
  const levels = {};
  for (const track of TRACKS) {
    const buffer = sources[track];
    if (!buffer || offset >= buffer.duration) continue;
    const source = context.createBufferSource();
    source.buffer = buffer;
    const gain = context.createGain();
    gain.gain.value = values[track];
    source.connect(gain).connect(destination);
    source.start(at, offset);
    active.push(source);
    levels[track] = gain;
  }
  return {active, levels};
}

function openAudio() {
  audio ??= new AudioContext();
  return audio;
}

async function start() {
  if (!buffers || exporting || take) return;
  const ctx = openAudio();
  await ctx.resume();
  if (!buffers || exporting || take) return;
  if (pausedAt >= duration) pausedAt = 0;
  const master = ctx.createGain();
  master.gain.value = .78;
  master.connect(ctx.destination);
  const at = ctx.currentTime + .035;
  const nodes = playSources(ctx, master, pausedAt, at, gains());
  take = {...nodes, start: at, master};
  get("play").textContent = "❚❚";
  get("play").setAttribute("aria-label", "Пауза");
  state();
}

function stop() {
  if (take) {
    pausedAt = currentTime();
    for (const source of take.active) {
      source.stop();
      source.disconnect();
    }
    take.master.disconnect();
    take = null;
  }
  get("play").textContent = "▶";
  get("play").setAttribute("aria-label", "Воспроизвести");
  state();
}

function fillEditor() {
  get("words").value = song.words.map(word => `${word.start} | ${word.end} | ${word.text}`).join("\n");
}

async function selectSong(id) {
  if (exporting) throw new Error("Дождись окончания записи видео.");
  if (id === song?.id && buffers) return;
  loading?.abort();
  const controller = new AbortController();
  loading = controller;
  stop();
  selectedId = id;
  get("downloads").replaceChildren();
  song = null;
  lines = [];
  buffers = null;
  duration = pausedAt = 0;
  get("title").textContent = "Загружаем дорожки…";
  readyControls();
  state();
  renderList();
  try {
    const info = await request(`/api/songs/${id}`, {signal: controller.signal});
    if (info.state !== "ready") throw new Error("Песня ещё обрабатывается.");
    const ctx = openAudio();
    const available = TRACKS.filter(track => info.tracks.includes(track));
    if (!available.length) throw new Error("У песни нет доступных дорожек.");
    const entries = await Promise.all(available.map(async track => {
      const response = await fetch(`/api/songs/${id}/${track}`, {signal: controller.signal});
      if (!response.ok) throw new Error("Одна из дорожек недоступна.");
      return [track, await ctx.decodeAudioData(await response.arrayBuffer())];
    }));
    if (loading !== controller) return;
    song = info;
    lines = groupWords(song.words);
    buffers = Object.fromEntries(entries);
    const links = get("downloads");
    links.append("Скачать отдельно");
    for (const track of available) {
      const link = document.createElement("a");
      link.textContent = titles[track];
      link.href = "/api/songs/" + id + "/" + track;
      link.download = track + (id === "0".repeat(32) ? ".wav" : ".mp3");
      links.append(link);
    }
    duration = Math.max(...entries.map(([, buffer]) => buffer.duration));
    get("title").textContent = song.title;
    fillEditor();
    readyControls();
    state();
  } catch (failure) {
    if (failure.name === "AbortError" || loading !== controller) return;
    selectedId = null;
    loading = null;
    get("title").textContent = "Караоке";
    renderList();
    throw failure;
  }
  loading = null;
}

function renderList() {
  const signature = JSON.stringify([selectedId, settings.songs]);
  if (listSignature === signature) return;
  listSignature = signature;
  const list = get("songs");
  list.replaceChildren();
  for (const item of settings.songs) {
    const row = document.createElement("li");
    row.className = "song";
    const button = document.createElement("button");
    button.textContent = item.title;
    button.type = "button";
    button.disabled = item.state !== "ready";
    if (item.id === selectedId) button.setAttribute("aria-current", "true");
    button.onclick = () => selectSong(item.id).catch(failure => error(failure.message));
    const status = document.createElement("small");
    status.textContent = item.message;
    row.append(button, status);
    if (["error", "interrupted"].includes(item.state)) {
      for (const [label, fresh] of [["Продолжить", false], ["Запустить заново", true]]) {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "retry";
        retry.textContent = label;
        retry.onclick = async () => {
          if (fresh && !window.confirm("Новый запрос может повторно списать средства. Запустить?")) return;
          try {
            await post(`/api/songs/${item.id}/retry`, {fresh});
            await refresh();
          } catch (failure) { error(failure.message); }
        };
        row.append(retry);
      }
    }
    list.append(row);
  }
}

async function refresh() {
  settings = await request("/api/songs");
  get("connect").textContent = settings.connected ? (settings.transcription ? "Дорожки и текст" : "Только дорожки") : "Облачные настройки";
  renderList();
  if (preferId && !song && !loading && !exporting && settings.songs.some(item => item.id === preferId && item.state === "ready")) {
    const chosen = preferId;
    preferId = null;
    await selectSong(chosen);
  }
}

async function addFiles(files) {
  if (!files.length) return;
  if (!settings.connected || (get("lang").value !== "stems" && !settings.transcription)) {
    get("key-dialog").showModal();
    throw new Error("Добавь ключ Disband. Для текста нужен ещё OpenRouter. Затем повтори выбор файлов.");
  }
  let accepted = 0;
  const failures = [];
  const language = get("lang").value;
  const destination = language === "stems" ? "Disband" : "Disband и OpenRouter (вокал)";
  if (!confirm("Отправить файлы на обработку в " + destination + "? Количество файлов — " +
               files.length + ". Сервисы могут списать плату.")) return;
  for (const file of files) {
    try {
      const job = await request("/api/songs", {
        method: "POST",
        headers: {"X-Audio-Name": encodeURIComponent(file.name), "X-Audio-Language": language},
        body: file,
      });
      if (!song && !preferId) preferId = job.id;
      accepted++;
    } catch (failure) {
      failures.push(`${file.name}. ${failure.message}`);
    }
  }
  error([accepted ? `Файлов в очереди: ${accepted}` : "", ...failures].filter(Boolean).join(" "));
  await refresh();
}

function download(blob, suffix, title) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${title.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_")}${suffix}`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function wav(buffer) {
  const channels = buffer.numberOfChannels;
  const pcm = new ArrayBuffer(44 + buffer.length * channels * 2);
  const view = new DataView(pcm);
  const text = (offset, value) => Array.from(value).forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, pcm.byteLength - 8, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, buffer.sampleRate, true);
  view.setUint32(28, buffer.sampleRate * channels * 2, true);
  view.setUint16(32, channels * 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, pcm.byteLength - 44, true);
  const channelData = Array.from({length: channels}, (_, channel) => buffer.getChannelData(channel));
  let offset = 44;
  for (let i = 0; i < buffer.length; i++) {
    for (const channel of channelData) {
      const sample = Math.max(-1, Math.min(1, channel[i]));
      view.setInt16(offset, sample * (sample < 0 ? 32768 : 32767), true);
      offset += 2;
    }
  }
  return new Blob([pcm], {type: "audio/wav"});
}

async function exportMinus() {
  const title = song.title;
  const rate = openAudio().sampleRate;
  const ctx = new OfflineAudioContext(2, Math.ceil(duration * rate), rate);
  const master = ctx.createGain();
  master.gain.value = .78;
  master.connect(ctx.destination);
  playSources(ctx, master, 0, 0, gains(true));
  download(wav(await ctx.startRendering()), " - минус.wav", title);
}

function availableVideoFormat() {
  if (!window.MediaRecorder || !HTMLCanvasElement.prototype.captureStream) return null;
  const formats = [
    ["video/mp4;codecs=avc1.42001f,mp4a.40.2", "mp4"],
    ["video/mp4", "mp4"],
    ["video/webm;codecs=vp9,opus", "webm"],
    ["video/webm;codecs=vp8,opus", "webm"],
  ];
  return formats.find(([type]) => MediaRecorder.isTypeSupported(type));
}

async function exportVideo(format, capture = download) {
  if (!format) throw new Error("Экспорт видео доступен в актуальном Chrome или Edge.");
  const [mime, extension] = format;
  const title = song.title;
  const context = openAudio();
  const video = document.createElement("canvas");
  video.width = 1280;
  video.height = 720;
  const paint = makePainter(video);
  paint(title, lines, 0);
  const picture = video.captureStream(30);
  const audioOut = context.createMediaStreamDestination();
  const master = context.createGain();
  master.gain.value = .78;
  master.connect(audioOut);
  const stream = new MediaStream([...picture.getVideoTracks(), ...audioOut.stream.getAudioTracks()]);
  const progress = get("export-progress");
  let frame;
  try {
    await context.resume();
    const recorder = new MediaRecorder(stream, {mimeType: mime, videoBitsPerSecond: 2200000, audioBitsPerSecond: 192000});
    const chunks = [];
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    const complete = new Promise((resolve, reject) => {
      recorder.onstop = () => resolve(new Blob(chunks, {type: recorder.mimeType || mime}));
      recorder.onerror = () => reject(new Error("Браузер прервал запись видео."));
    });
    recorder.start(1000);
    const at = context.currentTime + .12;
    const {active} = playSources(context, master, 0, at, gains(true));
    let finished = false;
    const update = () => {
      if (finished) return;
      const seconds = Math.max(0, context.currentTime - at);
      paint(title, lines, seconds);
      progress.value = Math.min(1, seconds / duration);
      if (seconds >= duration + .10 && recorder.state === "recording") {
        recorder.stop();
        return;
      }
      frame = requestAnimationFrame(update);
    };
    const end = setTimeout(() => {
      if (recorder.state === "recording") recorder.stop();
    }, (duration + .5) * 1000);
    try {
      update();
      const blob = await complete;
      if (!blob.size) throw new Error("Получился пустой файл. Попробуй в Chrome или Edge.");
      capture(blob, ` - караоке.${extension}`, title);
    } finally {
      finished = true;
      clearTimeout(end);
      if (recorder.state !== "inactive") recorder.stop();
      for (const source of active) {
        source.stop();
        source.disconnect();
      }
    }
  } finally {
    if (frame !== undefined) cancelAnimationFrame(frame);
    master.disconnect();
    for (const track of stream.getTracks()) track.stop();
  }
}

async function doExport(video) {
  if (!song || exporting) return;
  const status = get("export-status");
  const progress = get("export-progress");
  const format = video ? availableVideoFormat() : null;
  exporting = true;
  if (video) stop();
  readyControls();
  progress.hidden = !video || !format;
  progress.value = 0;
  status.textContent = video && format ?
    `Запись ${format[1].toUpperCase()} занимает время песни. Держи окно пульта открытым.` :
    "Готовим файл…";
  try {
    if (video) await exportVideo(format);
    else await exportMinus();
    status.textContent = "Файл отправлен в загрузки браузера.";
  } catch (failure) {
    status.textContent = failure.message;
  } finally {
    progress.hidden = true;
    exporting = false;
    readyControls();
  }
}

get("connect").onclick = () => get("key-dialog").showModal();
get("key-close").onclick = () => get("key-dialog").close();
get("key-form").onsubmit = async event => {
  event.preventDefault();
  try {
    await post("/api/key", {openrouter: get("router-key").value, disband: get("disband-key").value});
    get("router-key").value = "";
    get("disband-key").value = "";
    get("key-error").textContent = "";
    get("key-dialog").close();
    error("");
    await refresh();
  } catch (failure) { get("key-error").textContent = failure.message; }
};
get("files").onchange = event => {
  const files = [...event.target.files];
  event.target.value = "";
  addFiles(files).catch(failure => error(failure.message));
};
const drop = get("drop");
drop.ondragover = event => { event.preventDefault(); drop.classList.add("drag"); };
drop.ondragleave = () => drop.classList.remove("drag");
drop.ondrop = event => {
  event.preventDefault();
  drop.classList.remove("drag");
  addFiles([...event.dataTransfer.files]).catch(failure => error(failure.message));
};
get("stage-open").onclick = () => {
  if (!window.open("/stage", "karaoke-stage", "popup,width=960,height=600")) {
    error("Разреши всплывающее окно, чтобы открыть экран зала.");
  }
};
get("demo").onclick = async () => {
  if (exporting) return;
  try {
    const {id} = await post("/api/demo", {});
    await refresh();
    await selectSong(id);
  } catch (failure) { error(failure.message); }
};
get("play").onclick = () => {
  if (take) stop();
  else start().catch(failure => error(failure.message));
};
get("instrumental").onclick = () => setVoice(controls.get("vocals").mute.getAttribute("aria-pressed") !== "true");
get("seek").oninput = () => {
  const resume = Boolean(take);
  stop();
  pausedAt = Number(get("seek").value);
  state();
  if (resume) start().catch(failure => error(failure.message));
};
get("video").onclick = () => void doExport(true);
get("minus").onclick = () => void doExport(false);
get("save-words").onclick = async () => {
  if (!song || exporting) return;
  try {
    const target = song.id;
    const words = get("words").value.split("\n").filter(row => row.trim()).map(row => {
      const [start, end, ...text] = row.split("|");
      if (!start?.trim() || !end?.trim() || !text.join("|").trim()) throw new Error("Проверь формат строк в редакторе.");
      return {start: start.trim().replace(",", "."), end: end.trim().replace(",", "."), text: text.join("|").trim()};
    });
    const updated = await post(`/api/songs/${target}/words`, {words});
    if (song?.id !== target) return;
    song = updated;
    lines = groupWords(song.words);
    fillEditor();
    readyControls();
    state();
    error("Слова сохранены.");
  } catch (failure) { error(failure.message); }
};

function frame() {
  let time = currentTime();
  if (take && time >= duration) {
    stop();
    time = duration;
  }
  const active = song?.id || "";
  if (take || time !== lastPosition || active !== frame.song || lines !== frame.lines) {
    render(song?.title, lines, time);
    get("seek").value = time;
    get("elapsed").value = showTime(time);
    lastPosition = time;
    frame.song = active;
    frame.lines = lines;
  }
  requestAnimationFrame(frame);
}
mountFaders();
readyControls();
requestAnimationFrame(frame);
refresh().catch(failure => error(failure.message));
setInterval(() => { refresh().catch(failure => error(failure.message)); }, 2200);
