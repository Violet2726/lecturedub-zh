# LectureDub ZH · Windows 工作站

将单人英文讲解转成普通话配音视频。双语校对、预听和导出均在本机完成。只处理有权使用的片源、字幕和声音，交付时请标明中文配音由 AI 合成。

## 下载与校验

从 [GitHub Releases](https://github.com/Violet2726/lecturedub-zh/releases/latest) 下载 `-win-x64-Setup.exe` 及同一版本的 `.exe.sha256`。无需 GitHub 账号。发布页另附 `.exe.build.json`，记录安装程序、应用程序集、工具和源码输入的摘要。不要混用不同构建的校验文件。

以下下载与部署命令用已发布的 0.13.0 举例，版本号应与所下载的文件一致。在下载目录用 PowerShell 检查完整性。已安装 GitHub CLI 的用户还可用第二组命令核对 [GitHub 构建来源证明](https://docs.github.com/en/actions/concepts/security/artifact-attestations)。安装器没有 Authenticode 签名，Windows 可能显示未知发布者。

```powershell
$exe = '.\LectureDub-ZH-0.13.0-win-x64-Setup.exe'
$expected = ((Get-Content -Raw "$exe.sha256") -split '\s+')[0]
if ((Get-FileHash -Algorithm SHA256 $exe).Hash -ne $expected) { throw '文件校验失败' }

gh attestation verify $exe --repo Violet2726/lecturedub-zh --source-ref refs/heads/main --signer-workflow Violet2726/lecturedub-zh/.github/workflows/release.yml
```

**批量部署**　[GitHub Packages](https://github.com/users/Violet2726/packages?repo_name=lecturedub-zh) 的 `LectureDub.ZH.Windows` 将同一安装程序及两个校验文件放在 `tools` 目录。还原包不会运行安装程序。已配置 [GitHub NuGet 凭据](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-nuget-registry) 的部署机可运行下列命令。离线环境也可从发布页下载 `.nupkg`，将 `-Source` 改为本地包目录。

```powershell
nuget install LectureDub.ZH.Windows -Version 0.13.0 -Source https://nuget.pkg.github.com/Violet2726/index.json -OutputDirectory .\packages -NonInteractive
```

## 安装和升级

以下恢复与核验行为对应 0.14.0 源码。正式发布版本以下载页的标签和构建证明为准。

1. 退出正在运行的工作站，运行下载的 x64 安装程序，从开始菜单打开 **LectureDub ZH**。已在 Windows 11 x64 上验证。按当前用户安装，内含 .NET 10、WPF、LibVLC、Python 3.12 和引擎代码，无需 WSL、系统 Python 或管理员权限。
2. **首次使用** 时点 **准备引擎 → 导入离线资源**，选择同时包含 `models`、`windows`、`wheelhouse` 和 `.tools/fonts` 的父目录。只在需要下载时点 **联网准备**。下载及展开建议在系统盘预留 30 GB，另为视频任务留足空间。生成依赖本机 NVIDIA CUDA 和可用的显卡驱动。
3. **已有安装** 时直接运行新安装包。程序在同一磁盘展开后切换版本，保留模型、任务与校订。若提示文件被占用，关闭应用和打开程序目录的其他工具后重试。点左下角的引擎状态可校验模型与关键运行库、设置新任务目录。启动时按发行清单检查模型与原生依赖的存在和长度。完整校验读取文件内容。每轮首次加载模型前核对相应权重，持有只读共享句柄期间才复用已成功的校验。已有工作稿读完即可校对，生成需等引擎就绪。中途取消完整校验不会得到通过结论。

升级前请备份工作稿。首次安装在程序目录就位后被打断时，重新运行安装包会核对目录和当前用户登记的配对标记。程序目录若缺少登记信息，先把目录完整另存，确认原件安全后再安装。卸载时遇到占用会保留重试入口。运行库修复若中断，再次导入离线包会先检查并恢复被中断的切换。若提示备份缺失、记录损坏或目标已改变，请保留报错中的目录和安装记录，先备份再处理。

安装或修复资源会核对文件内容，在包含大量小文件的磁盘上可能需要几分钟。无法证明可以移除的原运行库保留在 `Runtime\work\previous-runtime-*`，被替换的模型保留在 `Runtime\work\previous-models-*`。请在确认新环境正常且旧目录没有私人文件后再处理这些副本。新环境会登记完整目录摘要，之后的完整校验也会检查 Python 文件。

## 布置工作区

- 左边看视频和波形，右边读双语稿、修订当前句。拖动分隔条调整两栏比例和下方区域高度，双击还原。窗口较矮时，修订区移到播放器下面，右边整栏用于阅读。Ctrl+T 可在有足够空间时展开时间轴。正常退出时保存分栏和时间轴偏好。
- 按 **F8** 收起修订区，看更多上下文。听原声、听配音、连听与核对仍然可用。稿件标题旁的编号标明正在校对哪一句。按 **F2** 回到该句并选中译文，或按 F8 还原。阅读状态只对当前任务生效。
- 点左上角 **任务库** 或按 Ctrl+B 查看其他任务。多个任务时可按文件名或路径查找，Enter 打开第一项，Esc 清空搜索。窄窗口或大字号下，任务库临时占用右侧稿件位置，画面保持原位。再次按 Esc 或点关闭返回。点击顶部的任务名称可查看详情、重新载入工作稿或定位原片。
- 右下角的太阳或月亮切换深浅外观。播放控制区保持深色。双语稿右上角的 **Aa** 可切换 **工作站排版** 和 **Windows 排版**。前者按字形平滑笔画并使用灰阶边缘，后者沿用系统字体与文字平滑设置。中文校对字号可选 14、16、18 或 20，英文和行距随之调整。外观、字体与字号在正常关闭后保存。导出字幕的样式、文字和时码保持不变。
- 窄栏将序号与时间排在文字上方。高度不足时从 **复核 · 读稿** 查看复核依据。鼠标停在省略的英文上可以阅读完整内容。
- 播放中滚离当前句可以独立阅读，点筛选栏里的 **回到播放位置** 重新跟随，不打断播放。点击播放器时间或按 Ctrl+G，输入如 `01:23.450` 或 `01:02:03` 的时间。Enter 定位，Esc 取消。
- 播放器时间旁的序号表示画面对应的句子，**译文** 旁的序号表示校对对象。连听、输入或独立阅读时两者可能不同。单句试听结束后显示 **句尾**，停在该句内的画面，时码保留实际停止点。继续播放从停止点开始。
- 暂停定位时按需取一帧，快速切句只保留最后一次请求。原片片头可能是黑场，可点 **从头播放原片**。加载时的封面只用于提示。若本地 FFmpeg 暂不可用，底部会提醒当前为近似画面，可以播放确认。
- 播放进度条负责全片定位。拖动时显示目标时间，松手后寻帧，按 Esc 放弃。原片和配音可在同一时间点切换。没有双语稿时可先预览原片，译稿就绪后打开编辑区和时间轴。

## 做完一节课

1. **选择视频** 或拖入一个或多个本地文件。单片会显示缩略图、时长、画幅、编码和语言标记。多音轨素材同时显示选中的音轨序号，总数包括解说等辅助轨。优先选择普通讲解中的英语轨，再按默认、原始标记及文件顺序选择。语言来自容器标记，请用原声回听核对。可指定 UTF-8 英文 SRT/VTT 和中文定稿。将单个文件拖入相应输入框，或粘贴资源管理器复制的路径。未编辑时文件名显示在前，悬停查看完整路径。使用中文定稿时跳过翻译。已有画面字幕可选择保留原画面。参考音、术语表、人声分离和背景音量在 **更多设置** 中。
2. **选择处理目标**。要自动完成处理可点 **生成成片**。专业内容建议点 **先校对译稿**。预听模式把原画面和未混音的普通话人声封装到同一 MKV，约需一份原视频加每分钟 5.8 MB 的额外空间。仅导入会先建立任务记录，稍后再生成。
3. **校对关键句**。在待复核列表或按 F4 查看提示。机器提示是抽查线索，请结合上下文判断语义、术语与真实听感。在译文区修改字幕和时间。点英文旁的铅笔，修订与本句时间相交的原文。点 **读稿与回听** 对照配音读稿和机器回听转写。回听用于检查读法，语义仍须对照英文原稿。按 Ctrl+R 只改读法。勾选 **连听上下句** 比较原声与配音。
4. **保存并更新**。Ctrl+S 写入工作稿。修改前的字幕留在任务目录 `edits`。指定读稿保存在 `spoken.json`，与字幕内容和时段绑定。修改文字或时间后要重新确认读法。原读稿保留，可选 **恢复自动读稿**。改动使旧版预听和交付失效。更新时复用可验证的录音，字幕画面改变时仍需重新编码视频。
5. **导出交付**。**成片就绪** 表示已有可交付版本。人工进度可在双语稿上方和导出窗口查看，点 **已核对** 筛选已确认的句子。剩余复核提示供判断，可以先返回试听或直接导出。按 Ctrl+E，在当前任务目录外新建交付文件夹。导出物包括配音 MP4、中英 SRT、可选的 48 kHz 普通话干声 WAV 和 `delivery.json` 校验清单。可以取消导出。校验通过后才发布新文件夹，不会覆盖已有交付。清单列出生成版本、稿件修订和各文件摘要。可在任务菜单内再次打开上次的交付目录。

## 快捷操作

| 目的 | 操作 |
| --- | --- |
| 导入、任务库、切换焦点 | Ctrl+O、Ctrl+B、F6 或 Shift+F6 |
| 连续阅读 | F8 收起或还原修订区。F2 从阅读直接进入当前句译文 |
| 校对字号 | 在双语稿或编辑区按住 Ctrl 滚动滚轮，或按 Ctrl 加减号。Ctrl+0 还原为 16 |
| 查找 | Ctrl+F 搜双语、读稿、回听、提示或 `#9`。输入不移动播放头。Enter 或 F3 跳入结果，按住 Shift 反向定位。查找范围为当前筛选。跨筛选定位到其他句时保留关键词 |
| 选句、编辑、核对 | Alt+↑ / ↓，F2 编辑译文，Ctrl+Enter 核对并继续，已核对的句子会直接跳过。点击 **已核对** 可撤销本句标记。F4 去下一处待复核 |
| 撤销与重做 | Ctrl+Z / Ctrl+Y 跨句操作未保存校订。保存、重新加载或切换任务后重新开始记录 |
| 听原声、听配音、循环 | Ctrl+1、Ctrl+2、L，双击字幕试听当前音轨。试听中暂停再继续会保留句尾。主动跳转退出当前循环 |
| 看板书或代码 | F11 放大预览并暂时收起任务库和时间轴，Esc 返回。原片下方为双语工作稿各保留两行，带双语压字的成片不重复显示 |
| 查看时间轴 | Ctrl+T 收展。底部细条总览全片。悬停看时码，点击定位，滚轮缩放，Shift+滚轮横移，Z 聚焦本句。点击缩放按钮之间的可见时长查看全片 |
| 调整时间 | 拖动波形选中范围的两端，松手确认，Esc 放弃。刻度和文字片段可直接点击定位。时间轴内 ← / → 定位，时间框内 ↑ / ↓ 微调 100 ms，按住 Shift 分别改为 1 秒和 10 ms。输入框外用 I / O 设定起止点 |
| 查看全部快捷键 | F1 |

点击顶部任务名或底部的 **任务详情** 查看文件位置和当前载入版本的阶段耗时。条形长度按耗时最长的阶段归一化。RTF 为该次耗时除以原片时长，复用缓存后的结果不代表全自动首跑速度。显存峰值包含同一显卡上的其他程序。

## 停止、恢复与维护

- 生成队列依次使用计算资源。开始状态保存失败时保留排队任务，解除文件占用后可以取消排队再启动。媒体工具连续 10 分钟无有效进展、推理阶段连续 30 分钟无进度时会停止，长任务有实际进展时会续期。可在另一个任务中校对。**取消排队** 恢复该任务入队前的状态。**停止并保留进度** 保留已经完成的片段。重开后点 **继续生成**，仍以选定的译稿、预听或成片为目标。
- 一次生成失败或停止，不会把未提交的稿件或视频当作完成版本。工作稿、读稿和设置仍与旧成片一致时，可以继续导出已验证的版本。若刚刚停止，系统可能仍在释放文件锁，稍后重试即可。遇到冲突请备份整个任务目录，保留 `job.json`、`runs`、`.cache` 和 `edits`，不要只复制或删除其中一部分。
- 如果提示稿件来源缺失或损坏，先还原匹配的完整备份。只有工作稿可用时，保留原任务，核对字幕后用同一原片另建任务，按需选择 `en.srt` 作为英文原稿、`zh.srt` 作为中文定稿。指定中文定稿会跳过翻译，不会自动按新的英文改写旧译文。
- 编辑中的草稿自动保存在本机。任务记录、草稿或偏好在外部修改后，原窗口会拒绝直接覆盖。切换任务或退出时，可将本窗口尚未保存的改稿单独另存为 SRT。重启时按版本恢复当前句和草稿。外部稿件变化时选择 **重新载入**，冲突草稿另存为 SRT，按提示的路径比对两份内容。草稿损坏时默认保留原件，暂停生成和交付。可选 **备份并载入**，将原文件保留为 `Drafts` 下的 `.invalid.json`，打开上次保存的工作稿。若选择取消，文件原位不动。还原文件后点 **重新载入**。
- 打开时核对原片内容摘要，使用期间共享只读打开原片。要移动它，请先切换任务或关闭工作站。如果原片已移动，重新定位同一份文件。可通过 **打开已有任务** 选择含 `job.json` 的 Windows 任务目录。生成失败时参阅窗口提示和任务详情。
- 在 **本地引擎与存储** 查看引擎所在目录和磁盘空间。若运行库通过目录联接存放在其他本地磁盘，保留联接及目标目录。新任务应选在运行库以外。
- 安装目录为 `%LOCALAPPDATA%\Programs\LectureDub-ZH`。数据目录为 `%LOCALAPPDATA%\LectureDub-ZH`，其中 `Jobs`、`Library`、`Drafts`、`Runtime` 分别用于默认任务、任务库、草稿与推理资源。新任务位置可更改，已有任务不移动。备份时保留原片、选用的字幕、参考音、术语表、完整任务目录、任务库和草稿。移除任务记录和卸载应用均保留任务文件。程序和运行库目录内请勿存放私人文件。
- 推理入口禁用模型下载和遥测，阻止 Python 的 IPv4、IPv6 套接字并限制 FFmpeg 输入协议。此保护不能替代系统级隔离。请在本地磁盘使用可信文件。原稿、参考音、缩略图和审核材料可能含私人信息，勿直接发布工作目录。

## 核对已安装的引擎

需要排查问题时，可以在 PowerShell 中使用随包解释器。以下变量只用于当前 PowerShell 会话。第一条验收命令使用内置对照句，后两条读取指定的完整任务并在任务内写入验收结果。请先关闭正在生成的任务并把示例路径换为本机任务目录。

```powershell
$program = Join-Path $env:LOCALAPPDATA 'Programs\LectureDub-ZH'
$runtime = Join-Path $env:LOCALAPPDATA 'LectureDub-ZH\Runtime'
$python = Join-Path $program 'python\python.exe'
$job = 'D:\Courses\Jobs\example'
& {
    $previous = $env:LECTUREDUB_ZH_HOME, $env:PYTHONPATH
    try {
        $env:LECTUREDUB_ZH_HOME = $runtime
        $env:PYTHONPATH = Join-Path $runtime 'packages'
        & $python -s -B -X utf8 "$program\engine\scripts\verify_translation.py" --device cuda
        & $python -s -B -X utf8 "$program\engine\scripts\verify.py" $job
        & $python -s -B -X utf8 "$program\engine\scripts\verify_mix.py" $job
    } finally {
        $env:LECTUREDUB_ZH_HOME, $env:PYTHONPATH = $previous
    }
}
```

对照句衡量固定候选间的相对偏好。`verification.json` 记录画面、语音和时序证据，`mix-check.json` 记录解码成片后的回听差异。比对其中的生成版本及视频摘要，避免将旧验收记录用于新成片。结果不能证明语义完全准确或听感自然。

## 构建与验证

**发布流程**　维护者在 GitHub Actions 手动运行 [Windows distribution](https://github.com/Violet2726/lecturedub-zh/actions/workflows/release.yml)。选择 `main` 构建，勾选 `draft` 后才创建新草稿。流程使用干净的 Windows 主机打包，从本地 NuGet 源还原并安装，验证程序集、引擎及播放器，并在独立作业中生成构建来源证明。

检查同一提交的两项 CI、发行文件、对应第三方源码和许可。将标签 `v<版本>` 指向通过验证的提交，核对发行说明和摘要后手动发布。再对该标签运行相同工作流，会核验 Release 和来源证明，将同一 `.nupkg` 推送至 GitHub Packages，随后还原比对。普通代码推送不会创建公开发行版。

在 Windows x64 安装 global.json 指定的 .NET SDK 10.0.405、Windows SDK（含 mt.exe）和 Python 3.12。在仓库根目录执行 `python -X utf8 desktop/build.py`，从锁文件获取并核对工具，预编译控制进程加载的模块，验证发布目录中的播放器并生成插件索引，运行桌面基础测试，在 `dist` 输出安装程序、SHA-256 和构建输入清单。应用内联网准备的资源保存到数据目录 `Resources`，也可用 `python -I -X utf8 scripts/windows.py D:\LectureDub\Runtime --download D:\LectureDub\Resources --pack-only` 生成独立的离线包。请遵守各资源的使用许可。

以下命令使用已安装的 Windows 引擎和本地项目。验收也可设置进程环境变量 `LECTUREDUB_TEST_HOME`，指向含独立 `Runtime` 的测试目录。仅桌面测试程序读取这个变量。将每条命令的参数换成实际路径，输出目录请各自新建。不要把个人媒体、工作日志或截图提交到仓库。

```powershell
dotnet restore desktop/Tests --locked-mode
dotnet run --project desktop/Tests -c Release --no-restore
dotnet run --project desktop/Tests -c Release --no-restore -- "安装目录" "已完成的任务目录" "播放验收目录"
dotnet run --project desktop/Tests -c Release --no-restore -- --workbench "安装目录" "长课任务目录" "测量目录"
dotnet run --project desktop/Tests -c Release --no-restore -- --workflow "安装目录" "短片成片任务目录" "流程验收目录"
```

- 无参数时验证通信协议、队列、原片保护、任务数据、禁用列表的主题背景、界面字体来源与字重、四档缩放的灰阶字缘、等宽时码和关键配色对比度。
- 播放验收覆盖缺少引擎时的入口、完整资源校验、定位、音轨切换、草稿与重启恢复。资源校验读取锁定模型文件，耗时取决于磁盘。播放器会交替打开原片和配音 36 次，逐次检查当前文件、位置、原声与配音所选的实际轨道、画面计数和时钟。每次预听至少推进 450 毫秒。预热 4 次后记录回到原片暂停位置时的进程句柄数，检查持续增长并独占只读打开已切出的配音文件。验收时请关闭其他正在使用该成片的窗口。
- 比较启动耗时时，在同一台机器上先为各自测试程序生成和安装包同样的插件索引。构建测试程序后，在 `desktop/Tests/bin/Release/net10.0-windows/win-x64` 下执行 `.\LectureDub.Tests.exe --check-player .\libvlc\win-x64`。
- 长课测量使用已生成双语稿的任务，输出 `metrics.json` 和多种宽度的工作台画面。分别记录大跨度滚动、连续小步滚动、选句、查找、编辑和缩放时间轴的耗时。操作计时到 WPF 调度器空闲，另记同步事件耗时。小步滚动后还会检查实际排版的行是否覆盖列表。单独记录稿件可编辑、播放器准备好和引擎检查结束的时点。连续播放期间记录进程 CPU、工作集、播放器帧计数和字幕跟随情况。检查阅读、修订与放大预览之间的切换，以及减少动效时的进度反馈。
- 流程验收使用临时任务库，借用短片的中英字幕和原片，检查弹窗与焦点、空筛选恢复、暂停首帧、试听定格、快速切句、导入、停止、继续、排队、文件被占用后的恢复重试、保存和交付。请使用可直接播放、已生成普通话成片的完整本地任务。
- `python -X utf8 desktop/Tests/installer.py` 使用锁定的 NSIS 编译器，在临时目录、独立的当前用户注册项及私有快捷方式路径验证安装、回滚和卸载。编译器不在本地构建缓存时会联网获取。
- 工作区图像按实际 DPI 从 WPF 控件渲染。原生子窗口内的视频由 LibVLC 实际解码，再按控件位置合成。它们不能验证桌面窗口遮挡、系统菜单和显示器切换行为。

界面内嵌 [Inter 4.1](https://github.com/rsms/inter/releases/tag/v4.1) 的三档原始静态字重，按 SIL OFL 1.1 分发，见安装目录 `Fonts/Inter-OFL.txt`。工作站排版的中文优先使用本机 Noto Sans SC，其次为微软雅黑。Windows 排版使用当前用户的消息字体。两种排版的时间码都使用 Cascadia Mono 或 Consolas。列表和译文编辑框使用常规字重，双语阅读行高按对应字号的 1.5 倍向上取整。无需手动安装界面字体。成片字幕使用单独的渲染资源。

播放器采用 [LibVLCSharp 3.10.2](https://www.nuget.org/packages/LibVLCSharp.WPF/3.10.2) 和 [VideoLAN.LibVLC.Windows 3.0.24](https://www.nuget.org/packages/VideoLAN.LibVLC.Windows/3.0.24)，按 LGPL-2.1-or-later 动态加载，许可见 LGPL-2.1.txt。可替换为接口兼容的动态库。涉及的源代码见 [LibVLCSharp 3.10.2](https://github.com/videolan/libvlcsharp/tree/3082c09ca955131c705fc4767fde03e9c4a14999)、[VLC 3.0.24](https://download.videolan.org/pub/videolan/vlc/3.0.24/vlc-3.0.24.tar.xz) 和 [打包脚本](https://code.videolan.org/videolan/libvlc-nuget)。.NET 与 Python 随附各自许可。推理组件和模型见 MODELS.md。对外分发前须另行审阅适用许可、对应源码提供义务和代码签名。
