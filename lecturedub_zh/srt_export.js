// Pure time and text rules shared by offline editing and the Node tests.
function subtitleStamp(ms, full = false) {
  const t = Math.floor(ms / 1000), h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60;
  const pad = (v, size = 2) => String(v).padStart(size, "0");
  return (h || full ? pad(h) + ":" : "") + pad(m) + ":" + pad(t % 60)
         + (full ? "," + pad(ms % 1000, 3) : "");
}
function parseStamp(value) {
  if (Number.isSafeInteger(value) && value >= 0) return value;
  const m = /^(\d+):([0-5]\d):([0-5]\d)[,.](\d{1,3})$/.exec(String(value).trim());
  if (!m) return NaN;
  const ms = ((+m[1] * 60 + +m[2]) * 60 + +m[3]) * 1000 + +m[4].padEnd(3, "0");
  return Number.isSafeInteger(ms) ? ms : NaN;
}
function cueTime(rows, i, duration) {
  const a = parseStamp(rows[i].a), b = parseStamp(rows[i].b);
  function invalid(message) {
    const err = Error("第 " + (i + 1) + " 句" + message);
    err.index = i;
    throw err;
  }
  if (!Number.isFinite(a) || !Number.isFinite(b)) invalid("时间格式应为 00:00:00,000");
  if (b > duration || b <= a) invalid("起止时间超出视频或顺序错误");
  if (b - a < 150) invalid("可配音时段不足 150 毫秒");
  if (i && parseStamp(rows[i-1].b) > a) invalid("和上一句重叠");
  if (i+1 < rows.length && b > parseStamp(rows[i+1].a)) invalid("和下一句重叠");
  return {a, b};
}
function listeningRange(rows, index, duration, context) {
  const current = cueTime(rows, index, duration);
  let {a, b} = current, first = index, last = index;
  // Neighbours follow the source clock, even when the sidebar is filtered.
  if (context) {
    for (const i of [index-1, index+1]) {
      if (!rows[i]) continue;
      let near;
      try { near = cueTime(rows, i, duration); }
      catch { continue; } // Do not play an invalid neighbouring edit.
      if (i < index && a - near.b <= 1350) { a = near.a; first = i; }
      if (i > index && near.a - b <= 1350) { b = near.b; last = i; }
    }
  }
  return {a, b, first, last};
}
function buildSrt(rows, edits, duration = Number.MAX_SAFE_INTEGER) {
  if (!rows.length || rows.length !== edits.length) throw Error("字幕条数不符");
  return rows.map((_, i) => {
    const {a, b} = cueTime(rows, i, duration);
    const line = edits[i].replace(/[\r\n]+/g, " ").trim();
    if (!/[\p{L}\p{N}]/u.test(line) || line.includes("-->")) {
      const err = Error("第 " + (i + 1) + " 句缺少有效文字或含有时间箭头");
      err.index = i;
      throw err;
    }
    return [String(i + 1), subtitleStamp(a, true) + " --> " + subtitleStamp(b, true),
            line, ""].join("\n");
  }).join("\n");
}
if (typeof module !== "undefined") module.exports = {subtitleStamp, parseStamp, cueTime, listeningRange, buildSrt};
