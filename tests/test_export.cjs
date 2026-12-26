const assert = require("node:assert/strict");
const {subtitleStamp, buildSrt} = require("../lecturedub_zh/srt_export.js");
assert.equal(subtitleStamp(61020, true), "00:01:01,020");
assert.equal(subtitleStamp(3600123, true), "01:00:00,123");
assert.equal(subtitleStamp(30030), "00:30");
const rows = [{a: 120, b: 3850}, {a: 4250, b: 6350}];
const edits = ["这是第一句。", "第二句\n已经修改。"];
assert.equal(buildSrt(rows, edits),
  "1\n00:00:00,120 --> 00:00:03,850\n这是第一句。\n\n2\n00:00:04,250 --> 00:00:06,350\n第二句 已经修改。\n");
assert.throws(() => buildSrt(rows, ["A"]));
assert.throws(() => buildSrt(rows, ["A", "   "]));
assert.throws(() => buildSrt(rows, ["-->", "B"]));
const {parseStamp, cueTime} = require("../lecturedub_zh/srt_export.js");
assert.equal(parseStamp("02:01:03.7"), 7263700);
assert.equal(parseStamp("00:59:59,001"), 3599001);
for (const value of ["1:70:00,0", "00:00:99", "-1", "", 1.5, Infinity, "00:00:01,1000"]) {
  assert(Number.isNaN(parseStamp(value)));
}
const timed = [{a:"00:00:00,025", b:"00:00:02.7"}, {a:2700, b:4000}];
assert.deepEqual(cueTime(timed, 0, 4000), {a:25, b:2700});
assert.match(buildSrt(timed, edits, 4000), /00:00:00,025 --> 00:00:02,700/);
assert.throws(() => buildSrt(timed, edits, 3999), err => err.index === 1);
assert.throws(() => buildSrt([{a:0,b:2701},timed[1]], edits, 4000), /重叠/);
assert.throws(() => buildSrt([{a:10,b:159}], ["好"]), /150/);
assert.throws(() => buildSrt([{a:10,b:160}], ["。。。"]), /有效文字/);
assert.throws(() => buildSrt([{a:"0.00",b:500}], ["好"]), /时间格式/);
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync(require.resolve("../lecturedub_zh/review.html"), "utf8");
const formatter = fs.readFileSync(require.resolve("../lecturedub_zh/srt_export.js"), "utf8");
const script = html.match(/<script>([\s\S]+?)<\/script>/)[1];
assert(script.includes("/*LECTUREDUB_ZH_FORMAT*/"));
new vm.Script(script.replace("/*LECTUREDUB_ZH_FORMAT*/", () => formatter));
console.log("SRT exports and offline review script passed.");
