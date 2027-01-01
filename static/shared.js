export const TRACKS = ["vocals", "drums", "bass", "guitar", "piano", "other"];

export async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options, headers: {"X-Karaoke-Client": "1", ...options.headers},
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Запрос завершился ошибкой.");
  return data;
}

export function post(url, data) {
  return request(url, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
}

export function clock() {
  return performance.timeOrigin + performance.now();
}

export function groupWords(words) {
  const lines = [];
  let line = [];
  let length = 0;
  const appendLine = () => {
    if (!line.length) return;
    lines.push({words: line, start: line[0].start, end: Math.max(...line.map(word => word.end))});
    line = [];
    length = 0;
  };
  for (const word of words) {
    const previous = line.at(-1);
    if (previous && (line.length >= 7 || length + word.text.length > 37 || word.start - previous.end > .7)) appendLine();
    line.push(word);
    length += word.text.length + 1;
    if (/[!?。]$/.test(word.text) && line.length >= 3) appendLine();
  }
  appendLine();
  for (let i = 0; i < lines.length; i++) {
    const previous = lines[i - 1];
    const next = lines[i + 1];
    const item = lines[i];
    item.show = Math.min(item.start, Math.max(item.start - 1.25, previous ? previous.end + .09 : 0));
    item.hide = next ? Math.min(item.end + 1.25, next.start) : item.end + 1.25;
    if (i && previous.hide > item.show) previous.hide = item.show;
  }
  return lines;
}

export function makePainter(canvas) {
  const ctx = canvas.getContext("2d", {alpha: false});
  const {width, height} = canvas;
  const background = ctx.createLinearGradient(0, 0, width, height);
  background.addColorStop(0, "#10172e");
  background.addColorStop(.55, "#112736");
  background.addColorStop(1, "#163943");
  const colors = {active: "#9cf3c5", base: "#e1e7f4", secondary: "#9fb4c8"};

  function renderWords(words, time, y, fontSize, base, animate) {
    let size = fontSize;
    let labelWidth;
    let gap;
    let widths;
    do {
      ctx.font = `700 ${size}px system-ui, sans-serif`;
      gap = ctx.measureText(" ").width;
      widths = words.map(word => ctx.measureText(word.text).width);
      labelWidth = widths.reduce((left, right) => left + right, 0) + gap * (words.length - 1);
      if (labelWidth <= width * .86 || size < 17) break;
      size -= 3;
    } while (true);
    ctx.textAlign = "left";
    let x = (width - labelWidth) / 2;
    for (let i = 0; i < words.length; i++) {
      const word = words[i];
      const wordWidth = widths[i];
      const fill = animate ? Math.max(0, Math.min(1, (time - word.start) / (word.end - word.start))) : 0;
      ctx.fillStyle = base;
      ctx.fillText(word.text, x, y);
      if (fill > 0) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(x - 1, y - size, wordWidth * fill + 1, size * 1.25);
        ctx.clip();
        ctx.fillStyle = colors.active;
        ctx.fillText(word.text, x, y);
        ctx.restore();
      }
      x += wordWidth + gap;
    }
  }

  return (title, lines, time) => {
    ctx.fillStyle = background;
    ctx.fillRect(0, 0, width, height);
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    if (!title) {
      ctx.fillStyle = colors.base;
      ctx.font = "650 54px system-ui, sans-serif";
      ctx.fillText("Караоке", width / 2, height / 2);
      return;
    }
    ctx.fillStyle = colors.secondary;
    ctx.font = "500 29px system-ui, sans-serif";
    ctx.fillText(title, width / 2, 79, width * .88);
    let left = 0;
    let right = lines.length;
    while (left < right) {
      const mid = (left + right) >>> 1;
      if (lines[mid].show <= time) left = mid + 1;
      else right = mid;
    }
    const current = lines[left - 1];
    const next = lines[left];
    if (current && time < current.hide) {
      if (time < current.start && current.start - time <= 1.25) {
        ctx.fillStyle = colors.active;
        ctx.fillRect(width * .45, 245, width * .1 * (1 - (current.start - time) / 1.25), 4);
      }
      renderWords(current.words, time, 354, 66, colors.base, true);
      if (next && next.show - time < 8) renderWords(next.words, time, 455, 42, colors.secondary, false);
    } else if (next && next.start - time < 6) {
      ctx.fillStyle = colors.secondary;
      ctx.font = "650 42px system-ui, sans-serif";
      ctx.fillText(String(Math.ceil(next.start - time)), width / 2, 348);
    }
  };
}

export async function enterFullscreen() {
  if (document.fullscreenElement) await document.exitFullscreen();
  else await document.body.requestFullscreen();
}
