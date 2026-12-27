# LectureDub ZH · Windows 工作站

在 64 位 Windows 中翻译单人英语讲解，生成带双语字幕的普通话配音视频。工作站和引擎均在本机运行。请只使用有权处理的片源、字幕和声音，并标明 AI 配音。

## 启动与安装

1. 运行 `LectureDub-ZH-0.7.0-win-x64-Setup.exe`，从开始菜单打开 **LectureDub ZH**。应用按用户安装，内含 .NET 10、WPF、LibVLC、Python 3.12 和引擎代码，无需 WSL、系统 Python 或管理员权限。
2. 第一次使用，打开左下角 **本地引擎**。有完整资源包时点 **导入离线资源**，选择包含 `models`、`windows`、`wheelhouse`、`.tools/fonts` 的父目录。请保留这些子目录及其文件名。只在明确需要下载时点 **联网准备**。准备阶段建议在系统盘预留 30 GB，另为项目留足空间。
3. 安装核验固定模型和工具，运行阶段使用本机 NVIDIA CUDA。需要可用的显卡驱动。可在引擎面板执行 **完整校验**。资源缺失时仍可打开已有任务校对。

## 从视频到交付

- 拖入一个或多个视频，或按 Ctrl+O。已有字幕时可指定 UTF-8 英文 SRT/VTT。带有画面字幕的片源可选“不再压入双语字幕”。中文定稿会跳过翻译。
- 选择 **直接生成成片**，或 **先校对译稿**、**先预听配音**。“先预听配音”会在任务缓存中把原画面和未混音的普通话人声封装为一个 MKV，预留约一份原视频加每分钟 5.8 MB 的空间。直接生成成片不创建这份缓存。一个任务使用 GPU 时，可在其他任务中校对。停止任务保留完整片段。意外退出后在任务库点 **继续生成**。
- 在双语列表中用 Ctrl+F 按文本、读音或 `#9` 查找。输入不会移走播放头。按 Enter 或 F3 跳到下一处，按 Shift+Enter 或 Shift+F3 返回上一处。按 F4 跳到下一处机器提示。提示含否定、数量、公式、回听差异和语速等线索，仍需结合上下文确认。可勾选连听上下句，对照原声和配音。
- 按 Ctrl+B 收展任务库，双击字幕试听。按 F2 改译文，起止时间框用 ↑ / ↓ 微调 100 ms，按住 Shift 调整 10 ms。原稿旁的铅笔可修订与该句相交的英文片段。按 Ctrl+Z / Ctrl+Y 可跨句撤销或重做本次未保存的校订。保存、重载或切换项目后重新开始记录。
- 时间轴默认显示局部，底部细条总览全片。点击定位，滚轮缩放，Shift+滚轮横移。按 Z 聚焦当前句，拖动选中句边界微调时间，Esc 放弃拖动。也可以在文本框外按 I 或 O 将播放头设为起点或终点。按 F11 放大板书或代码，查看画面下方跟随播放的双语工作稿，按 Esc 返回校对。已有双语压字的成片不重复显示工作稿。按 F1 查看更多快捷键。
- 点击“读稿”旁的铅笔或按 Ctrl+R，可只修订本句的实际读法，例如拼读变量。指定内容保存在任务内的 `spoken.json`，以时段和字幕全文为准。修改时间或字幕后需要重新确认读法，原读稿仍会保留。按“恢复自动读稿”可取消。
- Ctrl+S 写入工作稿，修改前的字幕保存在任务目录 `edits`。编辑中的草稿也会自动留在本机。恢复时如发现外部稿件已变，单独保留冲突草稿。重新生成后才能预览新配音和导出。只改文字时仅重合成朗读内容变化的句子，字幕画面改变时仍须重新编码视频。
- **导出** 会检查成片和工作稿，复制并校验 MP4、英文与中文 SRT，按需导出普通话 WAV。新目录附有 `delivery.json` 摘要，不含内部运行日志。不会覆盖已有交付。

## 数据与维护

程序安装在 `%LOCALAPPDATA%\Programs\LectureDub-ZH`。工作站数据在 `%LOCALAPPDATA%\LectureDub-ZH` 下。任务默认在 `Jobs`，可更换新任务位置。任务库、草稿、引擎资源分别存放在 `Library`、`Drafts`、`Runtime`。手工备份时请同时保留片源、选用的参考音和术语表、完整任务目录及草稿。任务库移除和应用卸载均保留任务文件。运行库由安装器管理，请勿在其中存放私人文件。

Windows 推理入口禁用模型下载和遥测，阻止 Python 的 IPv4、IPv6 套接字并限制 FFmpeg 输入协议。此保护不能替代系统级隔离。只在本地固定磁盘或移动存储设备使用可信文件。原稿、参考声音、缩略图和审核资料均可能包含私人信息，勿直接发布工作目录。

## 开发与分发

在 Windows x64 安装 .NET 10 SDK、Windows SDK（含 mt.exe）和 Python 3.12 后，在仓库根目录执行 `python desktop/build.py`。工具链从锁文件下载并核对，验证发布目录中的播放器，生成插件索引并运行桌面测试，随后在 `dist` 输出安装程序和 SHA-256。另可运行 `dotnet run --project desktop/Tests -c Release -- "安装目录" "已完成的 Windows 任务目录" "测试布局输出目录"`。集成检查使用临时任务库和实际媒体，验证定位、播放、音轨切换和草稿恢复。布局记录把播放器实际解出的帧按视频控件的位置与 WPF 渲染结果合成，不是系统截屏。请为每次测试指定新的输出目录。

用 `dotnet run --project desktop/Tests -c Release -- --workbench "安装目录" "本机长课任务" "新的测量目录"` 测量已生成双语稿的真实项目。测试会在临时任务库操作校对窗口、静音预览、保存与复原临时草稿，留下逐项耗时、内存和布局图。画面和日志属于私人材料。

使用应用内 **联网准备** 时，资源包保存在数据目录 `Resources`。也可在 Windows 运行 `python -I scripts/windows.py D:\LectureDub\Runtime --download D:\LectureDub\Resources --pack-only` 准备另行导入的离线资源。仅在有权使用的设备间转移。不要把资源目录、个人媒体或含有授权限制的文件加入公开发行物。

播放器采用 [LibVLCSharp 3.10.2](https://www.nuget.org/packages/LibVLCSharp.WPF/3.10.2) 和 [VideoLAN.LibVLC.Windows 3.0.24](https://www.nuget.org/packages/VideoLAN.LibVLC.Windows/3.0.24)，按 LGPL-2.1-or-later 动态加载，许可见 LGPL-2.1.txt。相关源代码见 [LibVLCSharp](https://code.videolan.org/videolan/LibVLCSharp)、[VLC](https://code.videolan.org/videolan/vlc) 和 [打包脚本](https://code.videolan.org/videolan/libvlc-nuget)。.NET 与 Python 随附各自许可。推理组件和模型见 MODELS.md。对外分发前须另行审阅所有适用许可、对应源码提供义务和代码签名。
