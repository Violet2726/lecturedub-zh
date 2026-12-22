# 样例来源与许可

两段样例来自 Harvard University 的 [CS50’s Introduction to Programming with Python，Lecture 0](https://cs50.harvard.edu/python/weeks/0/)，讲者 David J. Malan。使用课程提供的 [720p MP4 下载](https://cdn.cs50.net/python/2022/x/lectures/0/lecture0-720p.mp4)。[课程许可说明](https://cs50.harvard.edu/python/license/) 允许非商业改编，原片和本次剪辑、中文字幕及配音成片均按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 使用。

| 输入 | 原片区间 | 内容 |
| --- | --- | --- |
| `one-minute.mp4` | 609.500 至 669.500 秒 | 无观众发言的连续讲授。内容是编程用的文本编辑器。 |
| `ten-minutes.mp4` | 2.250 至 602.250 秒 | 保留约 22 秒片头音乐，其后连续讲授，到首次观众提问前截止。 |

所做改动包括裁切、重编码为 1280×720、24 fps、分离背景、自动识别英文、机器翻译、用原片声音作参考合成普通话、更换声音、在底部加入中文和英文字幕。中文声音由 AI 生成，讲者没有录制这些中文台词。本地非商业实验，无官方背书。请勿将样例用于商业、代言或冒充。若需公开发布含合成音色的视频，还应另行确认适用的声音、肖像等权利。

[官方英文字幕](https://cdn.cs50.net/python/2022/x/lectures/0/lang/en/lecture0.srt) 仅用于选段、比对和评估。推理时的英文来自视频音轨。两段互不重叠，均未拼接或循环。

## 使用

已有两个 MP4 时，直接从项目根目录运行以下命令。只需保留输入素材和当前版本的任务目录。

```bash
./dub examples/one-minute.mp4 -o jobs/test-60
./dub examples/ten-minutes.mp4 -o jobs/test-600
```

各自的任务目录里包含 `dubbed.mp4`、`zh.srt`、`en.srt` 和 `review.html`。详细用法与独立验收步骤见 [项目说明](../README.md) 和 [实测记录](../BENCHMARKS.md)。

## 重新准备素材

已有 `examples/*.mp4` 时无需执行。以下辅助命令会联网，按字节区间获取原片中所需的部分，再用本地 FFmpeg 裁切。

```bash
.venv/bin/python scripts/sample.py --download
```

如原站版本或时间轴发生变化，脚本将因校验不一致而停止。`work/downloads/cs50-raw.mp4` 是只填充了部分字节区间的临时稀疏文件，不能当整部原片播放。

正式输入最初用 libx264 裁切，改进后的准备脚本默认优先使用 NVDEC 和 NVENC，兼容性不足时回到 libx264。要用相同的软件编码方式，传入 `--encoder cpu`。已有文件默认保留，可用 `--output work/alternate-inputs` 指定新目录。不同编码器产生的文件哈希会不同，重试配音时不要混用已有任务目录。
