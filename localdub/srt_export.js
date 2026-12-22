// Pure formatter shared by the offline review page and its regression tests.
function subtitleStamp(ms, full = false) {
  const t = Math.floor(ms / 1000), h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60;
  const pad = (v, size = 2) => String(v).padStart(size, "0");
  return (h || full ? pad(h) + ":" : "") + pad(m) + ":" + pad(t % 60)
         + (full ? "," + pad(ms % 1000, 3) : "");
}
function buildSrt(rows, edits) {
  if (!rows.length || rows.length !== edits.length) throw Error("字幕条数不符");
  return rows.map((row, i) => {
    const line = edits[i].replace(/[\r\n]+/g, " ").trim();
    if (!line || line.includes("-->")) throw Error("字幕第 " + (i + 1) + " 条无效");
    return [String(i + 1), subtitleStamp(row.a, true) + " --> " + subtitleStamp(row.b, true),
            line, ""].join("\n");
  }).join("\n");
}
if (typeof module !== "undefined") module.exports = {subtitleStamp, buildSrt};
