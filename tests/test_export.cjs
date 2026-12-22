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
console.log("SRT export tests passed.");
