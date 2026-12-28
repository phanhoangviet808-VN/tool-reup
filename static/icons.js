/* Bộ hình nét dùng chung cho 2 trang (Cắt video, Đăng TikTok).
   Trong code vẫn viết ký hiệu cho dễ đọc ("✂ Cắt bỏ đoạn"); ico() đổi ký hiệu đó thành hình lúc hiện ra. */
const ICON_PATH = {
  cut: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.1 15.9M14.5 14.5 20 20M8.1 8.1 12 12"/>',
  up: '<path d="M12 15V4M7.5 8.5 12 4l4.5 4.5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  key: '<rect x="2.5" y="6" width="19" height="12" rx="2.5"/><path d="M6.5 10h.01M10 10h.01M14 10h.01M17.5 10h.01M8 14h8"/>',
  set: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.6"/><circle cx="8" cy="17" r="2.6"/>',
  disk: '<path d="M4 13h16v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2zM4 13l2.6-7.6A2 2 0 0 1 8.5 4h7a2 2 0 0 1 1.9 1.4L20 13M16 16.500h.01"/>',
  power: '<path d="M12 3v8M6.3 7.3a8 8 0 1 0 11.4 0"/>',
  play: '<path d="M7 4.5v15l12-7.5z"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  sub: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 14.5h4M14 14.5h3M7 11h2M12 11h5"/>',
  mask: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 15h3M14 15h3M4 20 20 4"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
  user: '<circle cx="12" cy="8.5" r="4"/><path d="M4.5 20c.8-4 4-5.5 7.5-5.5s6.7 1.5 7.5 5.5"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11M4 6h1M4 12h1M4 18h1"/>',
  film: '<rect x="3" y="4.5" width="18" height="15" rx="3"/><path d="M8 4.5v15M16 4.5v15M3 9.5h5M3 14.5h5M16 9.5h5M16 14.5h5"/>',
  ok: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  wait: '<path d="M7 3.5h10M7 20.5h10M8 3.500v3c0 2.500 4 4 4 5.500s-4 3-4 5.500v3M16 3.500v3c0 2.500-4 4-4 5.500s4 3 4 5.500v3"/>',
  search: '<circle cx="10.5" cy="10.5" r="6"/><path d="m15 15 5 5"/>',
  ear: '<path d="M4 15v-3a8 8 0 0 1 16 0v3"/><rect x="3.5" y="14" width="4" height="6" rx="1.8"/><rect x="16.500" y="14" width="4" height="6" rx="1.8"/>',
  vol: '<path d="M4 9.5v5h3.5l4.5 4v-13l-4.500 4zM16 9a4.500 4.500 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/>',
  mute: '<path d="M4 9.5v5h3.5l4.5 4v-13l-4.500 4zM16 10l4.500 4.500M20.5 10 16 14.5"/>',
  save: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M5 20h14"/>',
  spark: '<path d="M12 3.5 13.900 10 20.5 12l-6.600 2L12 20.5 10.1 14 3.5 12l6.600-2z"/>',
  ret: '<path d="M19 5v6a3 3 0 0 1-3 3H5M9 10l-4 4 4 4"/>',
  pen: '<path d="m4 20 1-4.5L16 4.5a2 2 0 0 1 3 0l.5.5a2 2 0 0 1 0 3L8.500 19z"/>',
  undo: '<path d="M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3"/>',
  redo: '<path d="m16 5 4 4-4 4M20 9H10a5.5 5.5 0 0 0 0 11h3"/>',
  again: '<path d="M20 5v5h-5M19.5 10a8 8 0 1 0 .5 4"/>',
  bin: '<path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13M10 11v5M14 11v5"/>',
  next: '<path d="M5 5v14l9-7zM18 5v14"/>',
  ff: '<path d="M4 6v12l8-6zM12 6v12l8-6z"/>',
  zap: '<path d="M13 3 5 13.5h6L10 21l8.500-11H12.500z"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  warn: '<path d="M12 4 2.8 19.5h18.400zM12 10v4.500M12 17h.01"/>',
  ban: '<circle cx="12" cy="12" r="8.5"/><path d="M8 12h8"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
  clip: '<path d="m20 11-8.500 8.500a5 5 0 0 1-7-7L13 4a3.300 3.300 0 0 1 4.700 4.700L9.500 17a1.700 1.700 0 0 1-2.400-2.400L14.500 7"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
  down: '<path d="m6 9.5 6 6 6-6"/>',
  right: '<path d="m9.5 6 6 6-6 6"/>',
  left: '<path d="m14.5 6-6 6 6 6"/>',
  move: '<path d="M12 3v18M3 12h18M9.500 5.500 12 3l2.500 2.500M9.500 18.500 12 21l2.500-2.500M5.500 9.500 3 12l2.500 2.500M18.500 9.500 21 12l-2.500 2.500"/>',
  open: '<path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4"/>',
  fit: '<path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7"/>',
  pip: '<rect x="3" y="4.5" width="18" height="15" rx="3"/><rect x="12" y="11.5" width="6" height="5" rx="1" fill="currentColor"/>',
  pin: '<path d="M12 21c-4-4.500-6.500-7.500-6.500-11a6.500 6.500 0 0 1 13 0c0 3.500-2.500 6.500-6.500 11z"/><circle cx="12" cy="10" r="2.300"/>',
};
// 📁 📂 không đổi: giữ hình thư mục vàng của Windows
const ICON_OF = {
  "✂": "cut", "📤": "up", "⌨": "key", "⚙": "set", "🧹": "disk", "⏻": "power", "▶": "play", "🎙": "mic", "💬": "sub",
  "🗾": "globe", "📺": "user", "📋": "list", "🎬": "film", "✅": "ok", "⏱": "clock", "⏳": "wait", "🔎": "search", "🎧": "ear", "🔊": "vol", "🔇": "mute",
  "💾": "save", "⬇": "save", "✨": "spark", "⏎": "ret", "✏": "pen", "✍": "pen", "↺": "undo", "↶": "undo", "↷": "redo", "↻": "again", "🗑": "bin", "⏭": "next",
  "⏩": "ff", "⚡": "zap", "✕": "x", "＋": "plus", "➕": "plus", "⚠": "warn", "⛔": "ban", "ℹ": "info", "📎": "clip", "⏹": "stop", "▾": "down", "▸": "right",
  "◀": "left", "✋": "move", "↗": "open", "⤢": "fit", "📍": "pin",
};
const icon = name => `<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATH[name]}</svg>`;
const ICON_RX = new RegExp(`<[^>]*>|(${Object.keys(ICON_OF).join("|")})\\uFE0F?`, "gu");
const escI = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
// chuỗi HTML -> đổi ký hiệu thành hình; ký hiệu nằm trong thẻ (title="…") thì giữ nguyên
const ico = html => html.replace(ICON_RX, (m, c) => c ? icon(ICON_OF[c]) : m);
// chữ của người khác (tên video…): giữ nguyên ký hiệu của họ khi đi qua ico()
const escRaw = s => escI(s).replace(ICON_RX, m => [...m].map(c => `&#${c.codePointAt(0)};`).join(""));
// thay textContent cho dòng chữ có ký hiệu; chữ không đổi thì không vẽ lại
const setT = (el, s) => { s = String(s ?? ""); if (el._t !== s) { el._t = s; el.innerHTML = ico(escI(s)); } };
// đổi ký hiệu trong phần HTML viết sẵn của trang (chạy 1 lần lúc mở trang)
function icoPage() {
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), found = [];
  while (w.nextNode()) if (!w.currentNode.parentElement.closest("script, style, option, textarea") && ico(w.currentNode.data) !== w.currentNode.data) found.push(w.currentNode);
  for (const n of found) { const t = document.createElement("template"); t.innerHTML = ico(escI(n.data)); n.replaceWith(t.content); }
}
