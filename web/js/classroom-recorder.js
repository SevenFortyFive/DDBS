/**
 * Classroom demo recorder: drives the live application through a scripted tour
 * and captures the tab into one 1920×1080 film strip.
 *
 * The captured tab is composited into a fixed 16:9 frame, so the finished film
 * always opens with a chapter bar at the top left and a caption line at the
 * bottom, no matter how the browser window was sized. The chapter bar lives in
 * the top layer, so it stays on top while a modal dialog is open.
 */
import { CHAPTER_SECONDS, runClassroomDemo } from './classroom-demo-script.js';

const one = (selector) => document.querySelector(selector);

const FRAME = { width: 1920, height: 1080, bar: 88, foot: 88 };
const STAGE = {
  x: 0,
  y: FRAME.bar,
  width: FRAME.width,
  height: FRAME.height - FRAME.bar - FRAME.foot,
};
const COLORS = {
  band: '#0f1724',
  line: 'rgba(255,255,255,0.12)',
  title: '#ffffff',
  meta: '#a9b8cc',
  accent: '#f59e0b',
  accentSoft: 'rgba(245,158,11,0.18)',
};
const FONT = '"Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif';
const TOTAL_SECONDS = CHAPTER_SECONDS.reduce((sum, seconds) => sum + seconds, 0);
const BITS_PER_SECOND = 9_000_000;

/* -- overlay: chapter bar, caption, pointer ------------------------------- */

const style = document.createElement('style');
style.textContent = `
  .rec-panel { position: fixed; inset: 16px 18px auto auto; z-index: 2147483646; width: 360px;
    padding: 16px 18px; border-radius: 12px; color: #e5edf7; background: #18283ff2;
    font: 14px/1.55 ${FONT}; box-shadow: 0 8px 30px #0006; backdrop-filter: blur(6px) }
  .rec-panel strong { display: block; font-size: 15px; letter-spacing: .02em }
  .rec-panel small { display: block; margin: 2px 0 10px; color: #9db0c9 }
  .rec-panel .rec-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px }
  .rec-panel button, .rec-panel a { padding: 7px 13px; border: 0; border-radius: 6px; cursor: pointer;
    font: 13px/1.4 ${FONT}; color: #172b49; background: #e8eef7; text-decoration: none }
  .rec-panel button[data-primary] { background: #f0b429; color: #241a05; font-weight: 700 }
  .rec-panel button:disabled { opacity: .45; cursor: default }
  .rec-panel .rec-meter { height: 3px; margin-top: 10px; border-radius: 2px; background: #ffffff22; overflow: hidden }
  .rec-panel .rec-meter i { display: block; height: 100%; width: 0; background: #f0b429; transition: width .2s linear }
  .rec-panel .rec-warn { color: #fca5a5 }
  .rec-hidden { display: none !important }
  body.rec-no-cursor, body.rec-no-cursor * { cursor: none !important }

  .rec-overlay:popover-open { border: 0; padding: 0; margin: 0; position: fixed; inset: 0;
    width: 100vw; height: 100vh; max-width: none; max-height: none; background: transparent;
    color: #fff; pointer-events: none; overflow: hidden }

  .rec-chapter { position: fixed; left: 0; top: 0; display: flex; align-items: center; gap: 14px;
    height: 60px; padding: 0 26px 0 20px; color: #fff; background: #0f1724f5;
    border-right: 4px solid #f59e0b; border-bottom-right-radius: 12px;
    font: 700 20px/1 ${FONT}; box-shadow: 0 8px 22px #0000004d }
  .rec-chapter b { color: #f59e0b; font-size: 17px; letter-spacing: .08em }

  .rec-caption { position: fixed; left: 50%; bottom: 28px; transform: translateX(-50%);
    max-width: min(1180px, 88vw); padding: 12px 24px; border-radius: 10px; color: #fff;
    background: #0f1724f2; box-shadow: 0 8px 24px #00000059;
    font: 700 21px/1.5 ${FONT}; text-align: center }

  .rec-pointer { position: absolute; left: 0; top: 0; width: 26px; height: 34px;
    filter: drop-shadow(0 2px 3px #0b1524aa); transition: transform .62s cubic-bezier(.3,.7,.3,1);
    opacity: .95 }
  .rec-pointer.is-pressing { scale: .92 }
  .rec-focus { position: absolute; border: 2.5px solid #f0b429; border-radius: 8px;
    box-shadow: 0 0 0 3px #ffffffcc, 0 0 22px #f0b42955; transition: all .3s ease }
  .rec-ring { position: absolute; width: 26px; height: 26px; border: 3px solid #f0b429; border-radius: 50%;
    animation: rec-click .55s ease-out forwards }
  @keyframes rec-click { from { transform: translate(-50%,-50%) scale(.3); opacity: .95 }
    to { transform: translate(-50%,-50%) scale(1.9); opacity: 0 } }
`;
document.head.append(style);

const overlay = document.createElement('div');
overlay.className = 'rec-overlay';
overlay.setAttribute('popover', 'manual');
overlay.setAttribute('aria-hidden', 'true');
overlay.innerHTML = `<div class="rec-chapter rec-hidden"><b></b><span></span></div>
  <div class="rec-caption rec-hidden"></div>
  <div class="rec-focus" hidden></div>
  <svg class="rec-pointer" viewBox="0 0 32 40" aria-hidden="true">
    <path d="M3 2 L27 22 L16 23 L21 35 L15 38 L10 26 L3 33 Z" fill="#123a8c" stroke="#fff" stroke-width="2.6"
      stroke-linejoin="round"/></svg>`;
document.body.append(overlay);

const chapterChip = overlay.querySelector('.rec-chapter');
const captionLine = overlay.querySelector('.rec-caption');
const pointer = overlay.querySelector('.rec-pointer');
const focusFrame = overlay.querySelector('.rec-focus');

/** Keep the overlay at the top of the top layer, above any modal dialog. */
function raiseOverlay() {
  if (!overlay.matches(':popover-open')) return;
  overlay.hidePopover();
  overlay.showPopover();
}

/* -- control panel -------------------------------------------------------- */

const panel = document.createElement('section');
panel.className = 'rec-panel';
panel.innerHTML = `<strong>课堂演示 · ${Math.floor(TOTAL_SECONDS / 60)} 分 ${String(TOTAL_SECONDS % 60).padStart(2, '0')} 秒</strong>
  <small class="rec-status">正在检查演示环境…</small>
  <div class="rec-actions">
    <button type="button" data-primary data-record>录制成片</button>
    <button type="button" data-preview>预演</button>
  </div>
  <div class="rec-meter"><i></i></div>`;
document.body.append(panel);
const [recordButton, previewButton] = panel.querySelectorAll('button');
const statusLine = panel.querySelector('.rec-status');
const meter = panel.querySelector('.rec-meter i');

/* -- 16:9 compositor ------------------------------------------------------ */

function roundRect(ctx, x, y, width, height, radius) {
  const r = Math.min(radius, height / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + width, y, x + width, y + height, r);
  ctx.arcTo(x + width, y + height, x, y + height, r);
  ctx.arcTo(x, y + height, x, y, r);
  ctx.arcTo(x, y, x + width, y, r);
  ctx.closePath();
}

/** Trim `text` with an ellipsis so it fits `maxWidth` pixels. */
function ellipsize(ctx, text, maxWidth) {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let trimmed = text;
  while (trimmed.length > 1 && ctx.measureText(`${trimmed}…`).width > maxWidth) {
    trimmed = trimmed.slice(0, -1);
  }
  return `${trimmed}…`;
}

/** Break a caption into at most two lines that fit the frame. */
function wrapCaption(ctx, text, maxWidth, maxLines = 2) {
  const lines = [];
  let line = '';
  for (const char of text) {
    if (ctx.measureText(line + char).width > maxWidth && line) {
      lines.push(line);
      line = char.trim();
    } else {
      line += char;
    }
  }
  if (line) lines.push(line);
  if (lines.length > maxLines) {
    const kept = lines.slice(0, maxLines);
    kept[maxLines - 1] = ellipsize(ctx, `${kept[maxLines - 1]}${lines.slice(maxLines).join('')}`, maxWidth);
    return kept;
  }
  return lines;
}

class Compositor {
  constructor() {
    this.canvas = document.createElement('canvas');
    this.canvas.width = FRAME.width;
    this.canvas.height = FRAME.height;
    this.ctx = this.canvas.getContext('2d', { alpha: false, desynchronized: true });
    this.chapter = { number: 1, total: CHAPTER_SECONDS.length, title: '', emphasis: 0 };
    this.caption = { text: '', emphasis: 0 };
    this.progress = 0;
  }

  setChapter(number, title) {
    this.chapter = { number, total: CHAPTER_SECONDS.length, title, emphasis: 0 };
    chapterChip.querySelector('b').textContent =
      `${String(number).padStart(2, '0')} / ${String(CHAPTER_SECONDS.length).padStart(2, '0')}`;
    chapterChip.querySelector('span').textContent = title;
  }

  setCaption(text) {
    this.caption = { text, emphasis: 0 };
    captionLine.textContent = text;
  }

  setProgress(ratio) {
    this.progress = Math.max(0, Math.min(1, ratio));
  }

  draw(source, delta) {
    const ctx = this.ctx;
    ctx.fillStyle = '#0b121e';
    ctx.fillRect(0, 0, FRAME.width, FRAME.height);

    if (source && source.videoWidth) {
      const scale = Math.min(STAGE.width / source.videoWidth, STAGE.height / source.videoHeight);
      const width = source.videoWidth * scale;
      const height = source.videoHeight * scale;
      ctx.drawImage(source, STAGE.x + (STAGE.width - width) / 2,
        STAGE.y + (STAGE.height - height) / 2, width, height);
    } else {
      ctx.fillStyle = '#111c2c';
      ctx.fillRect(STAGE.x, STAGE.y, STAGE.width, STAGE.height);
    }

    this.chapter.emphasis = Math.min(1, this.chapter.emphasis + delta / 260);
    this.caption.emphasis = Math.min(1, this.caption.emphasis + delta / 220);
    this.drawBar();
    this.drawFoot();
  }

  drawBar() {
    const ctx = this.ctx;
    const { emphasis, number, total, title } = this.chapter;
    ctx.fillStyle = COLORS.band;
    ctx.fillRect(0, 0, FRAME.width, FRAME.bar);
    ctx.fillStyle = COLORS.line;
    ctx.fillRect(0, FRAME.bar - 1, FRAME.width, 1);

    ctx.textBaseline = 'middle';
    ctx.globalAlpha = 0.45 + 0.55 * emphasis;
    ctx.fillStyle = COLORS.accentSoft;
    roundRect(ctx, 38, 16, 130, 56, 8);
    ctx.fill();
    ctx.fillStyle = COLORS.accent;
    ctx.font = `700 27px ${FONT}`;
    ctx.textAlign = 'left';
    ctx.fillText(String(number).padStart(2, '0'), 54, 45);
    ctx.font = `500 16px ${FONT}`;
    ctx.fillStyle = 'rgba(245,158,11,0.70)';
    ctx.fillText(`/ ${String(total).padStart(2, '0')}`, 96, 47);

    const shift = (1 - emphasis) * -12;
    ctx.fillStyle = COLORS.title;
    ctx.font = `700 38px ${FONT}`;
    const shownTitle = ellipsize(ctx, title, 1100);
    const titleX = 190 + shift;
    ctx.fillText(shownTitle, titleX, 45);

    const dotsX = titleX + ctx.measureText(shownTitle).width + 30;
    for (let index = 0; index < total; index += 1) {
      const active = index === number - 1;
      ctx.beginPath();
      ctx.fillStyle = active ? COLORS.accent : 'rgba(255,255,255,0.24)';
      ctx.arc(dotsX + index * 20, 45, active ? 5 : 3.6, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.textAlign = 'right';
    ctx.fillStyle = COLORS.meta;
    ctx.font = `500 21px ${FONT}`;
    ctx.fillText('分布式图片向量库 · 课程设计演示', FRAME.width - 44, 45);
    ctx.textAlign = 'left';
    ctx.globalAlpha = 1;
  }

  drawFoot() {
    const ctx = this.ctx;
    const { emphasis, text } = this.caption;
    ctx.fillStyle = COLORS.band;
    ctx.fillRect(0, FRAME.height - FRAME.foot, FRAME.width, FRAME.foot);
    ctx.fillStyle = COLORS.line;
    ctx.fillRect(0, FRAME.height - FRAME.foot, FRAME.width, 1);

    if (text) {
      ctx.globalAlpha = emphasis;
      ctx.font = `700 33px ${FONT}`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = '#ffffff';
      const lines = wrapCaption(ctx, text, FRAME.width - 240);
      const lineHeight = 42;
      const startY = FRAME.height - FRAME.foot / 2 - ((lines.length - 1) * lineHeight) / 2;
      lines.forEach((line, index) => ctx.fillText(line, FRAME.width / 2, startY + index * lineHeight));
      ctx.textAlign = 'left';
      ctx.globalAlpha = 1;
    }

    ctx.fillStyle = 'rgba(255,255,255,0.10)';
    ctx.fillRect(0, FRAME.height - 5, FRAME.width, 5);
    ctx.fillStyle = COLORS.accent;
    ctx.fillRect(0, FRAME.height - 5, FRAME.width * this.progress, 5);
  }
}

/* -- viewing helpers ------------------------------------------------------ */

let paintId = 0;
let target = null;

function drawFocus() {
  if (target?.isConnected && !target.closest('[hidden]')) {
    const box = target.getBoundingClientRect();
    if (box.width && box.height && box.bottom > 0 && box.top < innerHeight) {
      Object.assign(focusFrame.style, {
        left: `${box.left - 3}px`, top: `${box.top - 3}px`,
        width: `${box.width + 6}px`, height: `${box.height + 6}px`,
      });
      focusFrame.hidden = false;
    } else {
      focusFrame.hidden = true;
    }
  } else {
    focusFrame.hidden = true;
  }
  paintId = requestAnimationFrame(drawFocus);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const toolkit = {
  running: false,
  one,
  all: (selector) => [...document.querySelectorAll(selector)],
  sleep,
};

function check() {
  if (!toolkit.running) throw new Error('录制已停止');
}

/** Wait for `test()` to return a truthy value. */
async function until(test, message, timeout = 12000) {
  const deadline = performance.now() + timeout;
  while (performance.now() < deadline) {
    check();
    const value = test();
    if (value) return value;
    await sleep(65);
  }
  throw new Error(message);
}

/** Scroll `element` into view, point at it, optionally click. */
async function point(element, { click = false, settle = 520 } = {}) {
  check();
  if (!element) throw new Error('演示脚本找不到目标元素');
  target = null;
  let box = element.getBoundingClientRect();
  for (let attempt = 0; attempt < 3; attempt += 1) {
    element.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' });
    await sleep(attempt ? 300 : settle);
    check();
    box = element.getBoundingClientRect();
    if (box.top >= 6 && box.bottom <= innerHeight - 6) break;
    window.scrollBy(0, box.top - 120);
  }
  const x = Math.min(innerWidth - 14, Math.max(10, box.left + Math.min(box.width * 0.5, 120)));
  const y = Math.min(innerHeight - 70, Math.max(10, box.top + Math.min(box.height * 0.5, 34)));
  const stack = document.elementsFromPoint(x, y);
  const reachable = stack.some((node) => node === element || element.contains(node) || node.contains(element));
  if (!box.width || !box.height || !reachable) {
    const top = stack[0]?.outerHTML?.slice(0, 70) ?? '无';
    throw new Error(`目标未完整可见：${element.outerHTML.slice(0, 70)} 被 ${top} 遮挡`);
  }
  target = element;
  pointer.style.transform = `translate(${x}px, ${y}px)`;
  await sleep(430);
  check();
  if (click) {
    const ring = document.createElement('div');
    ring.className = 'rec-ring';
    Object.assign(ring.style, { left: `${x}px`, top: `${y}px` });
    overlay.append(ring);
    setTimeout(() => ring.remove(), 600);
    pointer.classList.add('is-pressing');
    element.click();
    await sleep(170);
    pointer.classList.remove('is-pressing');
    raiseOverlay();
  }
}

/** Write a value into a form control the way a person typing would. */
async function fill(element, value) {
  check();
  if (!element) throw new Error('演示脚本找不到输入框');
  element.focus({ preventScroll: true });
  element.value = '';
  for (const char of value) {
    element.value += char;
    element.dispatchEvent(new Event('input', { bubbles: true }));
    await sleep(55);
  }
  await sleep(200);
}

/** Feed the file input a same-origin file from the bundled demo photos. */
async function attach(input, url, filename) {
  const blob = await (await fetch(url)).blob();
  const file = new File([blob], filename, { type: blob.type || 'image/jpeg' });
  const transfer = new DataTransfer();
  transfer.items.add(file);
  input.files = transfer.files;
  input.dispatchEvent(new Event('change', { bubbles: true }));
  await sleep(340);
}

/** Select one option and notify the page exactly like a user selection. */
async function choose(select, value) {
  check();
  if (![...select.options].some((option) => option.value === value)) {
    throw new Error(`当前演示库缺少「${value}」`);
  }
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
  await sleep(240);
}

let chapterClock = performance.now();

Object.assign(toolkit, {
  point,
  fill,
  attach,
  choose,
  until,
  check,
  /** Wait until `seconds` have passed since the current chapter started. */
  async beat(seconds) {
    const wait = chapterClock + seconds * 1000 - performance.now();
    if (wait > 0) await sleep(wait);
    check();
  },
  /** Start a chapter: update the bar, clear the caption, reset its clock. */
  async chapter(number, title) {
    compositor.setChapter(number, title);
    compositor.setCaption('');
    chapterClock = performance.now();
    check();
  },
  caption(text) {
    compositor.setCaption(text);
  },
});

const compositor = new Compositor();

/* -- capture -------------------------------------------------------------- */

/** Turn a granted tab stream into the video element the compositor draws. */
async function adoptStream(stream, verify) {
  const track = stream.getVideoTracks()[0];
  const handle = track.getCaptureHandle?.();
  const wrongSurface = verify && track.getSettings().displaySurface !== 'browser';
  const wrongTab = verify && handle && handle.handle !== toolkit.captureId;
  if (wrongSurface || wrongTab) {
    stream.getTracks().forEach((item) => item.stop());
    throw new Error('请在共享窗口中选择正在运行本演示的当前标签页。');
  }
  const video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  await video.play();
  return { stream, video };
}

async function openStream() {
  const stream = await navigator.mediaDevices.getDisplayMedia({
    video: { displaySurface: 'browser' },
    audio: false,
    preferCurrentTab: true,
    selfBrowserSurface: 'include',
    surfaceSwitching: 'exclude',
  });
  return adoptStream(stream, true);
}

function pickMime() {
  return [
    'video/mp4;codecs=avc1.42001E', 'video/mp4;codecs=avc1', 'video/mp4',
    'video/webm;codecs=vp9', 'video/webm',
  ].find((type) => window.MediaRecorder?.isTypeSupported?.(type)) || '';
}

async function perform(capture, provided = null) {
  if (toolkit.running) return;
  toolkit.running = true;
  toolkit.captureId = crypto.randomUUID();
  navigator.mediaDevices?.setCaptureHandleConfig?.({
    exposeOrigin: true, handle: toolkit.captureId, permittedOrigins: [location.origin],
  });

  let stream = null;
  let recorder = null;
  let source = null;
  const chunks = [];
  let finished = null;
  let frameHandle = 0;
  let wired = false;
  recordButton.disabled = true;
  previewButton.disabled = true;
  statusLine.classList.remove('rec-warn');
  statusLine.textContent = capture ? '正在等待标签页共享授权…' : '正在预演…';

  try {
    // Ask for the tab first: a media request must follow the click gesture
    // closely, before any other awaits consume the user activation.
    if (capture) {
      const opened = provided ? await adoptStream(provided, false) : await openStream();
      stream = opened.stream;
      source = opened.video;
    }

    if (one('nav [data-page=nodes]').hidden) {
      await until(() => !one('nav [data-page=nodes]').hidden, '请先登录管理员视图，再开始录制。', 6000);
    }
    await until(() => one('#case-grid .case-card'), '实拍案例尚未就绪，请稍后重试。', 15000);
    if (one('#page-search').hidden) {
      one('nav [data-page=search]').click();
      await until(() => !one('#page-search').hidden, '无法进入以图搜图页面');
    }

    panel.classList.add('rec-hidden');
    overlay.showPopover();
    document.body.classList.add('rec-no-cursor');
    target = null;
    if (capture) {
      chapterChip.classList.add('rec-hidden');
      captionLine.classList.add('rec-hidden');
    } else {
      chapterChip.classList.remove('rec-hidden');
      captionLine.classList.remove('rec-hidden');
    }
    drawFocus();

    if (capture) {
      const mimeType = pickMime();
      if (!mimeType) throw new Error('当前浏览器没有可用的视频编码器。');
      recorder = new MediaRecorder(compositor.canvas.captureStream(30), {
        mimeType, videoBitsPerSecond: BITS_PER_SECOND,
      });
      wired = true;
      finished = new Promise((resolve) => { recorder.onstop = resolve; });
      recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
      recorder.onerror = () => { throw new Error('视频编码中断'); };
      stream.getVideoTracks()[0].onended = () => { toolkit.running = false; };
    }

    let last = performance.now();
    const started = last;
    const tick = () => {
      const now = performance.now();
      compositor.setProgress((now - started) / (TOTAL_SECONDS * 1000));
      compositor.draw(source, now - last);
      last = now;
      meter.style.width = `${Math.min(100, ((now - started) / (TOTAL_SECONDS * 1000)) * 100)}%`;
      frameHandle = requestAnimationFrame(tick);
    };

    compositor.setChapter(1, '以图搜图');
    compositor.setCaption('把一张实拍照片拖进查询区，作为检索输入。');
    chapterClock = performance.now();
    const demoStart = chapterClock;
    tick();
    recorder?.start(500);

    await runClassroomDemo(toolkit);

    const remaining = demoStart + TOTAL_SECONDS * 1000 - performance.now();
    if (remaining > 0) await sleep(remaining);

    if (recorder && recorder.state === 'recording') recorder.stop();
    if (finished) await finished;

    if (capture && chunks.length) {
      const blob = new Blob(chunks, { type: recorder.mimeType });
      const extension = blob.type.includes('mp4') ? 'mp4' : 'webm';
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `classroom-demo-raw.${extension}`;
      link.textContent = `保存 ${extension.toUpperCase()}（${(blob.size / 1048576).toFixed(1)} MiB）`;
      panel.querySelector('.rec-actions').append(link);
      link.click();
      statusLine.textContent = `成片已生成 · ${(blob.size / 1048576).toFixed(1)} MiB · ${TOTAL_SECONDS} 秒 · 1920×1080`;
    } else {
      statusLine.textContent = '预演完成，可开始录制。';
    }
  } catch (error) {
    statusLine.textContent = error.message;
    statusLine.classList.add('rec-warn');
  } finally {
    cancelAnimationFrame(frameHandle);
    cancelAnimationFrame(paintId);
    target = null;
    toolkit.running = false;
    if (recorder?.state === 'recording') recorder.stop();
    stream?.getTracks().forEach((track) => track.stop());
    if (wired) await sleep(120);
    if (overlay.matches(':popover-open')) overlay.hidePopover();
    focusFrame.hidden = true;
    document.body.classList.remove('rec-no-cursor');
    panel.classList.remove('rec-hidden');
    chapterChip.classList.add('rec-hidden');
    captionLine.classList.add('rec-hidden');
    recordButton.disabled = false;
    previewButton.disabled = false;
    meter.style.width = '0';
  }
}

recordButton.onclick = () => perform(true);
previewButton.onclick = () => perform(false);

// A driver that already holds a granted tab stream can hand it over, which
// keeps unattended recordings on the same code path as a manual run.
if (new URLSearchParams(location.search).get('autocapture') === '1') {
  window.startClassroomRecording = (stream) => perform(true, stream);
}

window.addEventListener('beforeunload', (event) => {
  if (toolkit.running) {
    event.preventDefault();
    event.returnValue = '';
  }
});
