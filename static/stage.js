import {clock, enterFullscreen, groupWords, makePainter, request} from "./shared.js";

const render = makePainter(document.querySelector("#stage-canvas"));
const channel = new BroadcastChannel("karaoke-stage");
let wanted = "";
let song;
let lines = [];
let position = null;

async function loadTrack(key, songId) {
  if (!songId) {
    song = null;
    lines = [];
    return;
  }
  try {
    const info = await request(`/api/songs/${songId}`);
    if (key !== wanted) return;
    song = info;
    lines = groupWords(info.words);
  } catch {
    if (key === wanted) wanted = "";
  }
}

channel.onmessage = ({data}) => {
  if (data.type !== "state") return;
  position = data;
  const key = data.id ? `${data.id}/${data.version || 0}` : "";
  if (key !== wanted) {
    wanted = key;
    void loadTrack(key, data.id);
  }
};
channel.postMessage({type: "hello"});

function frame() {
  const drift = position?.playing ? Math.max(0, (clock() - position.sent) / 1000) : 0;
  const time = Math.min(position?.duration || 0, (position?.time || 0) + drift);
  render(song?.id === position?.id ? song?.title : "", lines, time);
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

document.querySelector("#fullscreen").addEventListener("click", () => {
  enterFullscreen().catch(() => {});
});
