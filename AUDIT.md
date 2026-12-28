# LectureDub ZH 0.13.0 工程审计

2026-12-28 · Windows x64 工作站和 WSL 引擎 · 基线 [0.12.0 / b283d68](https://github.com/Violet2726/lecturedub-zh/tree/b283d68) · [发行源码 b3b2fad](https://github.com/Violet2726/lecturedub-zh/tree/b3b2fad)

## 结论和适用范围

五项外部线索在基线上均能重现。最严重的共因是把“最近写入”当成“已经验证并发布”。一次被拒绝的请求、一份写到一半的字幕和一次失败的安装，都可能改变下一次读取的结果。优先保护工作稿、已验证版本和安装恢复，再处理媒体契约、跨进程确认、缓存和运行成本。

审阅范围覆盖基线 111 个跟踪文件、88 次提交的演进、依赖与资源锁、桌面安装目录和运行库。建立文件摘要和源码结构清单，按调用关系跟踪写入点、锁、进程、模型加载和播放器。重点路径通过故障注入或实机复跑检查。没有对闭源驱动或所有第三方原生代码进行逐行验证。测试只在经授权的本地素材和隔离任务中写入，不提交媒体、录音、真实稿件或个人配置。

**适用判断**　可用于有备份、可信来源素材的本地单人课程制作。试验覆盖进程退出、文件占用、恢复再中断和指定文件损坏。外部公开发行仍需处理签名、依赖公告和分发许可。离线约束、物理断电、安全隔离和主观音质的证据边界见下文。

## 架构与数据归属

```mermaid
flowchart TD
  UI["WPF 工作站 · MainWindow"] --> WS["Workspace / Project · 任务库、草稿、核对"]
  UI --> Q["GenerationQueue · 目标、排队与撤回"]
  UI --> PLAY["Playback / Transport · LibVLC 与暂停帧"]
  UI --> EDIT["Editor / Review / Timeline · 工作稿与绝对时钟"]
  Q --> P["Engine / EngineReply · 管道与 Windows 作业对象"]
  EDIT --> P
  P -->|"UTF-8 JSON v1"| S["studio · 探测、载入、保存、导出"]
  S --> C["cli · 资源锁、阶段、设备、取消"]
  L["WSL / dub"] --> C
  S --> G["project · 编辑锁、选版、恢复与提交"]
  C --> G
  C --> W["worker · 每阶段独立进程"]
  W --> M["extract / separate · 片源、分离与时钟"]
  M --> A["recognize / subtitles · 语音词或输入字幕"]
  A --> T["reference / translate · 语速、语境、术语"]
  T --> V["synthesize / quality · 配音、回听与重读"]
  V --> R["render / captions / review · 对齐、封装和证据"]
  W --> K["可再生内容缓存"]
  R --> F["runs/id/pending · 待发布的文件"]
  G --> F
  G --> J["job.json · 提交点与有效版本"]
  J --> D["复核报告、成片、可编辑双语稿"]
  D --> PLAY
  D --> X["studio.deliver · 目标盘核验和目录发布"]
  D --> Y["verify / verify_mix · 独立验收"]
  I["NSIS 安装程序"] --> UI
  B["windows.py · 资源准备和安装恢复"] --> H["运行库与权重"]
  H --> W
```

**职责检查**　发行源码中，`lecturedub_zh` 下 28 个 Python 文件的模块顶层相对导入形成 70 条去重依赖，未发现顶层循环。这个统计不覆盖函数内或按阶段动态导入。`worker` 只在运行阶段导入模型实现。`common` 被 22 个模块直接依赖，是应保持精简的基础边界。桌面端四个 `MainWindow` 分文件仍共用窗口实例，共有 18 个 `async void` 入口。队列变更、项目身份确认、消息验证和交付判断可以脱离窗口测试。媒体播放、选中行和编辑草稿的先后关系必须保留实际窗口测试。

**可见性边界**　生成持有引擎锁和项目锁，独立验收按同一顺序加锁，普通编辑只取项目锁。读者应通过项目入口取一致版本。外部程序直接访问根目录文件时仍可能看见切换中的短暂状态。目录中的普通文件可单独检查和备份。详细取舍见[设计记录](DECISIONS.md)。

| 问题 | 唯一判据 | 常见误读 |
| --- | --- | --- |
| 最近一次受理了什么 | `job.json.attempt` 及对应的 `runs/<id>/metrics.json` | `last-run.json` 只是诊断摘要，拒绝锁竞争不会新建运行 |
| 这次可以载入什么 | `current`、运行配置及阶段凭据的 `proof` | 目录时间、新增文件或最新一次失败都不能选版 |
| 人工稿能否合并 | 片源、双语稿、独立读稿摘要和来源记录，冲突时保留双方 | 条目数、序号相同不代表内容相同 |
| 哪些是已确认的历史成果 | `completed` 与历次配置、阶段凭据、文件摘要及改稿备份 | 保留证据不等于保存了每一版视频，需要留档时单独导出 |
| 能否预听和交付 | 版本、当前修订、生成设置、已核验的预览或成片、交付副本摘要 | 生成完成、人工核对完成、当前可以导出是三个判断 |
| 中断如何判定 | `pending/rollback.json`、暂存和备份与最终指针共同判定 | 临时目录存在不代表必须提交或必须删除 |

## 按风险排序的缺陷及整改

高风险可能丢失用户内容、接受错误版本或交付不完整媒体。中风险可能造成持续错误、误导、资源浪费或难以重现的故障。下表位置以基线文件和函数为主，括号内为基线行号。修复过程中新发现的风险单列。复现只在临时副本执行，命令和测试入口见下文。可查阅[基线到发行版本的源代码差异](https://github.com/Violet2726/lecturedub-zh/compare/b283d68...b3b2fad)及[发行提交的两套 CI 记录](https://github.com/Violet2726/lecturedub-zh/actions/runs/52218509753)。

| 风险 | 触发方式与影响 | 根因、处置和回归依据 |
| --- | --- | --- |
| 高 · 已修复 · 锁竞争 | 在 19 句成片任务占用 `.cache/edit.lock` 再请求生成。旧版报忙后多一条运行，载入由 `mux` 变 `edited` | `cli.py` 166–191、433–439 和 `studio.py` 38。先锁后创建，按提交指针选版。`test_busy_attempt_cannot_create_a_run_or_change_active_document` |
| 高 · 已修复 · 自动稿归属 | 首次写入 `translation.json` 期间注入异常，再更改英文。旧版沿用第一次中文并将其视作导入稿 | `translate.py` 993–1067、`recognize.py` 410–485、`subtitles.py` 382–395。英中稿和来源随同一版本提交，来源丢失拒绝猜测。`test_interrupted_origin_write_never_converts_machine_text_to_import` |
| 高 · 已修复 · 稿件单独还原 | 19 句任务副本仅有中英文工作稿，缺少可信的自动译稿基线。即使上游英文首句改变，之前仍跳过全部翻译 | `translate.translate` 移除隐式人工导入。保留原文，核对后明确指定中文定稿才可沿用。`test_existing_text_without_origin_requires_explicit_import` 和安装版实测 |
| 高 · 已修复 · 半成品覆盖 | 配音干声、成片、复核页和指标原有多个发布点。写入期间终止或恢复期间再终止 | `render.py` 315–333、526–552，`worker.py` 92–98，`review.py` 99–116。按文件暂存、先记录原件再切换、最后替换指针。`test_project.py` 穷举切换与回退的文件移动，并用 `os._exit` 真正杀掉测试子进程 |
| 高 · 已修复 · 切换与恢复缺件 | 已移动原件后，删除或损坏测试备份，回退可能再删掉仅存的新稿。安装变更表被截短也可能清除旧库 | `project.recover` 与 `windows.recover`。记录原有成员，校验恢复清单和稿件备份，遇到缺件保留现场，补回后再恢复。`test_missing_or_damaged_backup_cannot_erase_the_surviving_working_copy` |
| 高 · 已修复 · 片源替换 | 修改原片 20 字节并还原长度和写入时间，旧版普通载入仍报成片可用 | `studio.py` 38–55、400–479，`Engine.cs` 154，`Transport.cs` 137–190。载入、保存、生成及交付核对内容，活动原片只读共享。`test_replaced_source_rejected_even_at_same_size_and_date` 及桌面重新定位 |
| 高 · 已修复 · 英文音轨 | 构造 3 秒视频、3 秒中文和 1 秒英文的真实 MP4，旧版接受 | `render.py` 443–471、`scripts/verify.py` 495–505。分别判断轨道数、语言、默认轨、起点与时长。音轨时长允许差 70 ms，起点允许差 5 ms，不使用容器时长填充缺失轨。`test_two_audio_tracks_are_independent` |
| 高 · 已修复 · 成套错版 | 将自洽的错版影片和报告一起放回，或同时换掉暂存视频和缓存标签，单独核对副本哈希无法发现 | `review.manifest`、`project.commit`、`studio.deliver`。用本轮合成凭据校验文件和报告，生成、载入、独立验收、交付共享依据。`test_studio.py` 包含提交前和提交后两种错配 |
| 高 · 已修复 · 更新丢失旧库 | 运行库替换途中模拟拒绝访问且回滚也被占用，或终止安装进程。旧流程可能随临时目录清掉备份 | `scripts/windows.py` 144–204。锁内同卷准备，`installed.json` 安装编号决定回退方向，已替换的私人模型另存。`test_install.RuntimeSwitch` 和真实 18,690 文件清单 |
| 高 · 已修复 · 目录所有权 | 同名卸载程序及 DLL 被当作旧程序。卸载 DLL 被占用却报成功。联接也能把新任务放进将被替换的库 | `installer.nsi` 73–164、`Workspace.CanStoreJobs`。要求匹配注册位置，保留卸载重试入口，按实际位置检查任务和导出，避免沿联接清理。`desktop/Tests/installer.py` 与 NTFS 实测 |
| 高 · 已修复 · 原生库漏验 | 隔离环境移走 `avcodec-62.dll`，原快速与完整检查均未发现。运行记录本身不能证明检查范围完整 | `studio.health`、`offline.native_files`。从锁定的 52 个归档核对安装投影，固定 298 项。安装和完整校验读内容，启动只查存在和大小。等长损坏由完整校验发现，实际模型加载再核对锁定文件 |
| 中 · 已缓解 · 反复回听 | 在含原声的短片及 449 句长课上交替播放，32 次往返切换后进程句柄持续增长。仅暂停切换难以复现 | `Playback.Show` 和 `Close` 曾在每次切换时完全停止播放器。在单个任务内按需保留最多两个独立的显示区域，切换时解除旧输入。用 `CheckPlaybackSwitches` 核对位置、实际媒体、配音轨、画面计数、释放文件和句柄趋势。额外内存和剩余原生日志见实测 |
| 中 · 已加固 · 包时钟 | Windows CI 一次未取得原片时间戳。相同提交重跑成功，本机 600 次探测和 6 次完整媒体测试未复现。另行注入截断数据，可复现旧版跳过不完整时钟行 | `common.video_packets` 全扫明确请求包记录，校验末尾包数、行类型及顺序。预卷包计入包数，显示时间只计可见帧。原测试和 2 ms 帧偏差上限保持。首次空结果仍未查明 |
| 中 · 已修复 · 元数据异常 | 用 `N/A`、空字段、非有限数、负尺寸、无效像素比例或旋转测试，曾出现未分类异常和无效尺寸被接受 | `common.py` 281–404、`inputs.py` 86。统一可缺省数值与必填整数，缺视频时长时查尾包和末帧，单轨与多轨按不同证据处理。`test_media.MediaIntegrity` |
| 中 · 已优化 · 重复校验权重 | 一轮短片里 Whisper 三次和 VoxCPM2 两次完整读取，额外约 6.10 GB | `offline.pin_models` 和 `worker`。在 Windows 持有读共享句柄且成功核验后，本轮只复用相同内容和文件身份的结果。新任务重新核验。测试覆盖改名、写入冲突、未能加锁和释放后等长损坏 |
| 中 · 已修复 · 缓存身份 | 移动一个音频块连同其标签，改动对齐速度或屏幕框，替换解码中的参考音，损坏录音时长或限制标志 | `separate._blocks`、`render._line`、`captions._screen_text`、`reference.reference`、`synthesize.available`。绑定区间与结果，读取 WAV 时钟并校对元数据。模拟损坏只重建相关项，完整录音仍复用 |
| 中 · 已修复 · 核对状态 | 同一读稿、起止和语速下换成另一段等长音频，核对标记曾不变 | `review.annotate`、`studio.snapshot`。新核对身份绑定实际对齐音频。双句测试只改变对应行，其他行保持不变。旧报告缺少逐句音频证据，更新后须依据新录音重新核对 |
| 中 · 已修复 · 通信和取消 | 零退出但无新阶段记录、重试拾取旧错误、回复截断、重复终态、阶段与请求不同或缺少交付文件 | `cli.child`、`studio.decode_request`、`EngineReply`。子进程配置和新凭据均须核验，校验协议、长度及终态，生成与导出分别确认目标。`test_studio.Protocol`、`TestProtocol` |
| 中 · 已修复 · 队列与失效 | 入队或撤回时占用库记录，或对真实任务独占 `source.flac` 后重新生成。错误状态不应取代上一次有效成果 | `Jobs.cs`、`MainWindow.xaml.cs`、`Project.Confirm`。队列先持久化再改变成员，失败后重新取得有效文档。`Workflow.cs` 验证故障、恢复编辑及成功重试，NTFS 锁延迟释放采用有界等待 |
| 中 · 已修复 · Python 后代 | 父进程启用保护后，Windows 普通 Python 孙进程仍能创建套接字 | `offline.deny_ip`、`pyguard/sitecustomize.py`。仅在本次推理环境传播启动限制。`test_offline_grandchild_without_project_imports` 创建套接字检测，不连接外部服务 |
| 中 · 已修复 · 构建与实机差异 | Windows 默认编码不能打印中文，测试工程隐式还原，语义验收直接导入 `fcntl`，仅 Linux 跑媒体测试 | `global.json`、`desktop/build.py`、`verify_translation.py` 和 [CI](.github/workflows/ci.yml)。锁定 SDK、两份 NuGet 图和工具，记录构建材料，Windows 也跑完整 Python 媒体测试和隔离安装器测试 |
| 低 · 已修复 · 升级后残留 | 安装目录内额外生成 48 个 `.pyc`，全部来自成片回听的执行时段，升级时旧目录无法回收 | 父解释器的 `-B` 未自动传给新解释器。`offline.local_environment` 为本轮子进程设置 [PYTHONDONTWRITEBYTECODE](https://docs.python.org/3.12/using/cmdline.html#envvar-PYTHONDONTWRITEBYTECODE)。`test_worker_inherits_read_only_imports` 用真实子进程导入文件并检查无写入 |

**历史问题的归属**　[英文字幕像素失败](https://github.com/Violet2726/lecturedub-zh/actions/runs/51057756715)出现在 `b938099`。小画幅经 ASS 缩放后笔画过细，已有[修复 2b2bee6](https://github.com/Violet2726/lecturedub-zh/commit/2b2bee6eca737b0b7dcf6c0e07676ca05dd76183)按输出高度约束实际字号与描边，同时用缺失字形的反例验收。本次保持了像素验收，另行处理包时间记录不完整的问题。这两类故障使用同一媒体测试入口。

## 全域复核

| 领域 | 实际审查与验证 | 仍需注意 |
| --- | --- | --- |
| 1 架构与职责 | 审阅 `MainWindow.xaml.cs`、`Editor.cs`、`Jobs.cs`、`Transport.cs` 的共享字段和异常路径。窗口处理命令、焦点与绑定，`GenerationQueue` 处理队列事务，`Project` 判断版本与原片，`Engine` 确认进程回复，`Workspace` 管理本地持久化 | partial class 共享同一对象。选中项目、播放器回调和草稿合并仍应以窗口级测试保护，继续拆分要有可独立验证的状态边界 |
| 2 进程契约 | `UTF-8 JSON v1` 单命令、单终态。输入 16 MiB、回复每行 32 Mi 个 UTF-16 代码单元、错误尾部 1,800 字符。校验源摘要、时序、下标、选项、版本、清单和退出状态 | 超长文档会明确失败。协议与本机同版程序一起更新，未承诺第三方客户端兼容 |
| 3 生命周期 | 保存队列目标、取消、退出重启、重试，独立 Win32 作业对象收回子进程，父进程关闭输入触发检查点。普通请求 5 分钟、发送 30 秒、主动取消宽限 15 秒 | 生成和导出不设一刀切的总时限。Windows 原生调用卡住可主动停止，WSL 的永久性驱动阻塞仍需外部排查 |
| 4 数据与恢复 | 运行目录先暂存，来源、工作稿、复核和版本分工。有效音频与批注分别校验。验证同时编辑、损坏草稿、磁盘配额错误、外部改稿、时钟回拨、出错后重复恢复 | 外部工具未遵守锁时仍有检查到替换之间的竞争窗口。用户输入和 `edits` 需独立备份 |
| 5 媒体 | 既有字幕优先、非零 PTS、音视频偏移、VFR、旋转、宽高比、双音轨和像素检查。长课完整解码，检查每帧时钟以及每屏中英文像素 | 尾包信息缺失或容器自相矛盾时宁可拒绝。字幕像素存在并不证明没有挡住课程信息 |
| 6 模型与时序 | 检查 ASR 分窗和边界词、分组上下文、时长预算、术语和科学表达、参考音、TTS、回听和重读选择、绝对采样对齐。运行固定候选对照及最终混音回听 | 保持模型、量化和核心排序规则不变。评分与生成部分共享模型，无法作为独立人工真值 |
| 7 资源 | 按阶段释放模型，分离块有重叠上下文，音频时间轴分块写入。播放器、文本行、进程树、源文件租约、取消订阅和锁具备释放路径。实测 449 句和整卡显存，另取进程树样本 | 波形限制在 96 KiB，但全片 ASR 音频、文本记录与帧时间数组仍可能随时长增长。连续多日循环和驱动泄漏未排除 |
| 8 异常 | 非设备类错误不得触发设备回退。注入短写、空间不足、文件占用、缺失收据、错误退出、工作进程和控制进程终止、损坏恢复清单 | 未灌满实际系统盘，未物理断电，未制造驱动崩溃或强制真实 GPU OOM。磁盘空间预检不能预留并发写入所需空间 |
| 9 隐私与信任边界 | 拒绝直接远端输入、Windows 网络驱动器和备用数据流路径。验证目录联接和不可覆盖的旧交付。FFmpeg 对外部输入限制协议，Windows 推理路径不继承一般 Python 与模型加载参数 | 不能把 Windows 原生库、被替换的本机代码、忽略环境的解释器、间接文件引用或访问控制异常的目录视作已隔离。只处理可靠来源的素材 |
| 10 测试 | 单元、集成、边界表、每个切换位置的故障注入、进程实杀、文件占用、真实硬件及安装升级。完整 Python 组跨系统执行，WPF 用真实界面和媒体驱动 | GPU、素材、硬件播放和完整安装不进入公共 CI。单机样本不代表全部用户 |
| 11 供应链 | 独立核对归档内容与干净安装文件。SDK、NuGet、PyPI 输入和构建工具追溯到锁与摘要。安装登记、升级回退、占用后卸载重试都在隔离位置测试 | 构建机生成自己的清单。没有独立签名、隔离构建证明、全量 SBOM 或跨机逐位可复现保证 |
| 12 维护与诊断 | 将阶段指标、上次尝试、有效版本、提交证据、稿件修订和导出清单分开。日志留在本机，复现命令见[基准](BENCHMARKS.md)与[Windows 说明](desktop/README.md) | 运行记录和可再生缓存会累积。临时退出可能遗留无主临时文件。不得按目录年龄批量删除来源、修订和恢复材料 |

## 标准与工程实践对照

本次对照用于选择检查点，未开展独立认证。ISO 仅采用[公开的产品质量模型说明](https://www.iso.org/standard/25010)，没有逐条重印或声称满足付费标准全文。把质量特性转换成用户可以观察的失效条件，结合本机证据决定处置优先级。

| 依据 | 在本项目采用的判断 | 未覆盖的部分 |
| --- | --- | --- |
| [ISO/IEC 25010:2023](https://www.iso.org/standard/25010) | 功能正确性看同版媒体与字幕，性能看冷、热、增量及资源，兼容与灵活性看 WSL、Windows、旧工作稿和不同轨道，交互看恢复后能否继续编辑。可靠性看中断和回退，信息安全看访问范围与内容完整性，安全性看误交付、错误教学内容和用户原件受损，可维护性看模块边界与复测成本 | 没有把单机通过率外推到所有硬件、无障碍场景或产品安全认证 |
| [Google Engineering Practices](https://google.github.io/eng-practices/review/reviewer/looking-for.html) | 先审查设计和调用方，追到失败时的磁盘状态。按风险分次交付，恢复、回退与重复执行均有可运行测试。只抽出能独立验证的队列和业务判定 | 自动化与作者自查不能代替独立人员复核及分支保护 |
| [NIST SSDF 1.1](https://csrc.nist.gov/pubs/sp/800/218/final) | 参照 PS.2.1、PW.4.4 和 RV.3.1，发布可核对的文件摘要，核验外部组件及安装后的二进制，追查同类问题并保留回归 | 仍需明确安全响应责任、组件升级时限、私密报告与受控发布权限 |
| [SLSA 构建要求](https://slsa.dev/spec/v1.2/build-requirements) 与 [来源证明](https://slsa.dev/spec/v1.2/build-provenance) | 已锁定 SDK、软件包和 CI 操作版本，`.build.json` 记录构建工具与输入及产物的关系。查验输入与装入的 DLL | 由构建者本机产生的摘要没有独立信任根，不声称 SLSA 等级、签名证明或逐位可复现 |
| [WPF 调度](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/threading-model)、[进程管道](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.process.standardoutput) 与 [Windows 作业对象](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) | 异步读取输出、并发排空诊断流、控制台协议和窗口更新分开，进程树由内核回收。用真实进程退出和 NTFS 锁验证边界 | CPU、磁盘阻塞和原生 GPU 调用仍会影响停止延迟 |
| [FFprobe](https://ffmpeg.org/ffprobe.html)、[OpenTimelineIO](https://opentimelineio.readthedocs.io/en/latest/tutorials/time-ranges.html)、[LibVLCSharp](https://docs.videolan.me/libvlcsharp/docs/best_practices.html) | 区分容器与单轨时间，使用半开区间和绝对样本位置。独立比较帧时钟、最终混音与字幕像素。播放器回调交给界面线程调度 | 缺失或矛盾的原始时钟不能保证可恢复，音画上的教学意图仍需人工判断 |
| [Audacity 恢复](https://manual.audacityteam.org/man/recovery.html)、[事务提交原理](https://www.sqlite.org/atomiccommit.html)、[Windows 文件刷新](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-flushfilebuffers) | 以可恢复文件集合与单一提交点界定旧版和新版。对回滚自身做中断测试，保留有争议的原件。沿用本地文件组织 | 尚未验证真实掉电、控制器写缓存及非本地文件系统 |
| [Google ML Test Score](https://storage.googleapis.com/gweb-research2023-media/pubtools/4156.pdf) | 固定权重下分别看输入约束、候选事实对照、设备与缓存正确性、解码后的产品证据。保留语义评价失败样本和复核位置 | 不涉及训练体系，未给出训练管线得分。样本不足以估计长尾错误率 |

### 实施取舍

- **谁能改动项目**　拒绝竞争先于写入。按最近目录排序省去指针，但失败和时钟回拨都会改变排序。完整复制每个版本更易回滚，长视频存储成本太高。采用暂存、可重复回退的清单和最终指针。保留每版依据，需要长期持有媒体时单独导出。
- **什么时候读取完整内容**　长度和时间只用于运行中的快速变化提示。导入、重新打开、提交和交付要校验内容。对必须加载的大权重，用单次运行内的共享只读句柄换取可复用的校验结果。不能锁定时承担读取成本。
- **失败如何传播**　仅靠进程退出码无法区分空回复、陈旧凭据和未提交成功。保留一次性管道和单任务模型，无额外本地服务。交付只有在核对目标版本和文件集后才被桌面端接受。丢失回执后检查已发布目录，不自动覆盖或重发。
- **原生依赖怎么验证**　启动只读路径与大小，完整校验以受版本控制的安装投影为准。靠安装现场自行列清单可能漏掉原本就缺失的 DLL。在启动时读完所有大型模型又会让校对等不需要模型的动作等待。
- **模型错误如何处理**　来源和结构错误可以阻止覆盖。语义歧义和回听提示应保留位置与证据。未把有争议的语义判断做成强制重试，也未为单条漏报扩充关键词表。

### 播放器生命周期

[LibVLC 输入切换](https://github.com/videolan/vlc/blob/3.0.24/lib/media_player.c#L815-L841)释放上一输入，[显式停止](https://github.com/videolan/vlc/blob/3.0.24/lib/media_player.c#L982-L999)还会终止输出资源。简单复用一个播放器能改善相同规格的短片。AV1 与 H.264 来回切换时仍可能反复创建视频输出。两套视频输出共用一个窗口又可能出现旧画面遮住新画面的现象。采用独立原生子窗口，复用同一个时钟和解码库，切出即解除媒体，切换项目即移除备用区域。代价是活跃校对期间的工作集增加。

[任务栏裁剪接口](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-itaskbarlist3-setthumbnailclip)用于任务栏缩略图。[VLC Windows 输出模块](https://github.com/videolan/vlc/blob/3.0.24/modules/video_output/win32/common.c#L475-L517)会在调用失败时记录诊断。播放器关闭时还涉及[取消画面缓冲等待](https://github.com/videolan/vlc/blob/3.0.24/src/input/decoder.c#L1846-L1878)。这些路径是分析日志的依据。测试无法单独证明每条错误的库内根因，未过滤或屏蔽错误。

### 依赖与离线边界

- 检查 [NuGet 直接与传递依赖](https://learn.microsoft.com/en-us/nuget/concepts/auditing-packages) 时，所用源未报告桌面项目已知易受影响的包。另按 [PyPI 官方 JSON 接口](https://docs.pypi.org/api/json/) 查询 69 个公开的包名与版本，覆盖运行、引导、开发锁和资源清单中的 wheel。公开版本查询对带本地后缀的构建使用上游版本号，不能识别全部厂商二进制差异。
- [Pillow 13.0.0](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) 返回 1 条公告，涉及 ImageMath。项目字体路径使用 ImageFont。未发现业务直接调用相关运算。[PyTorch 2.8.0](https://pypi.org/pypi/torch/2.8.0/json) 返回 9 条未撤回记录，其中存在重复关联，不能按 9 个独立漏洞计。特别关注[不可信检查点](https://github.com/advisories/GHSA-63cw-57p8-fm3p)。实际分离路径仅使用锁定的 safetensors，并在模型加载前核对来源。Windows 控制器只在持有同一文件的只读共享句柄期间复用成功校验，新任务、未受保护或身份不同的文件必须重新校验。没有为用户开放任意检查点导入。
- **以上公告仍需跟踪。** 未确认所有间接路径都不可达。没有为消除扫描数字而改变既定量化、Torch CUDA ABI 或模型。还需对 FFmpeg、LibVLC、CUDA、绑定层及驱动单独进行版本跟踪和授权审查。开发机上的依赖检查不能替代每次发布前的重新评估。
- 模型、原片、参考音、真实字幕和诊断原文未随 Git 提交。运行记录和 HTML 校对页可能包含个人路径、文本和少量原片画面。外发时使用自选交付文件并遵守[模型和软件许可](MODELS.md)。使用本机自有或已获授权的素材与音色。

## 重现与判定

基线可用 `git show b283d68:lecturedub_zh/cli.py` 等命令查阅。复测旧版本时使用独立源树和全新的任务副本，避免让旧程序写入新版本的工作目录。回归测试所用的合成音、字幕冲突、截短音轨、占用与模拟空间不足均由测试构造，不依赖用户现有任务。

```bash
.venv/bin/python -m unittest discover -s tests -v
node tests/test_export.cjs
./install.sh --verify
.venv/bin/python scripts/test_resume.py examples/one-minute.mp4
.venv/bin/python scripts/verify.py "$JOB" --example one-minute --speaker
.venv/bin/python scripts/verify_mix.py "$JOB"
.venv/bin/python scripts/verify_translation.py --device cuda
```

`JOB` 指向独立的 CS50P 一分钟验收任务。`--example` 需要校验过的参考字幕，`--speaker` 需要单独的评估模型。其它私人素材请去掉示例选项。普通 CI 不下载课程和推理权重。Windows 的依赖准备、WPF 驱动与安装器故障注入见 [CI 文件](.github/workflows/ci.yml)和[实机验证说明](desktop/README.md)。原始命令与结果按冷启动、缓存复用和人工稿件分别解释，详见[同机测量](BENCHMARKS.md)。

### 复现高风险场景

1. **竞争与换源**　在已完成任务副本上独占 `.cache/edit.lock`，请求执行同一项目，再检查 `runs` 数量、`job.json` 和当前文档。释放锁后，在片源副本内替换等长字节并还原写入时间。目标是拒绝旧版预听与导出，恢复原片后仍能载入。测试 `test_project.ProjectIntegrity`、`desktop/Tests/Workflow.cs`。
2. **跨文件发布**　枚举原件已存在和首次引入两种情形。在每个替换点抛出退出信号，恢复时再次逐次退出，最后连续打开两次。要求要么整组旧值，要么整组新值。若改动了外部稿件或删掉必要备份，必须停在冲突并保留现场。测试另含独立进程在替换中文稿后直接退出。
3. **交付与媒体**　锁住缓存文件触发阶段失败，确认上次有效版本仍能载入。将自洽的其他成片和报告、错误音轨长度、缺失报告、损坏的对齐参数依次放入临时任务。要求拒绝异常版本，只有可再生的故障项参与重建。取消导出或磁盘空间不足不发布目标文件夹。
4. **原生运行库**　独立目录准备离线环境，按相对路径记录所有非 `work` 文件的 SHA-256。另一个测试进程在移走旧工具目录后以退出码 77 直接终止。重新调用恢复两次，比较文件集合和全部摘要，再执行完整修复并核对权重。小型自动化测试覆盖恢复再次失败、清单缺件、模型曾被替换与目标目录联接。
5. **跨进程**　向一次性管道传入错误协议版本、截断消息、无效枚举、非整数时间、错误摘要和重复终态。主控进程在有活动工作进程时被强制结束，确认无继续写入、锁可再次获取、工作稿及成片摘要不变。启动未导入项目代码的普通 Python 孙进程检查网络限制，不向外发包。

### 已知风险与后续顺序

| 优先级 | 风险和当前做法 | 下一步和退出条件 |
| --- | --- | --- |
| 对外发布前 | 安装包未签名。现有摘要与源码输入清单可以查错，无法独立证明发行者身份 | 用受控签名身份签署并验证安装器，保留依赖清单和构建来源证明，验证干净机器离线安装及上一版恢复。对外分发前完成许可核查 |
| 高 · 持续 | Python 和原生依赖仍有公开公告或未知覆盖。Windows 的进程内限制无法替代网络隔离 | 按受影响调用路径、上游修复和实际兼容性复核发行锁。若部署要求物理离线，增加受控主机的出站审计与原生子进程隔离试验，验证不会破坏 CUDA 和播放器 |
| 高 · 可靠性 | 进程中断不等于突然断电。外部写入和多卷移动不受单个项目锁完全约束 | 在可丢弃虚拟机与限额卷上演练电源中断、目录元数据回放和配额耗尽。保留可恢复版本，任何无法判别的冲突须可定位、可导出现场 |
| 中 · 时序 | [Windows 首次 CI 出现单次空扫描](https://github.com/Violet2726/lecturedub-zh/actions/runs/52209349259/attempts/1)，[同提交重跑成功](https://github.com/Violet2726/lecturedub-zh/actions/runs/52209349259/attempts/2)。补充完整性检查不能证明消除了触发因素 | 再现时按运行器镜像、流编号、退出状态、已读和报告包数排查。不得对空结果自动判定通过，不能悄悄改用容器时长 |
| 中 · 品质 | 语义对照存在持平或逆序，长课中仍有句尾留白。回听、音色向量和画面掩码不是人的质量判断 | 扩充独立讲者、口音、图表与代码材料，进行盲听和抽样人工事实核查，分别记录假阳性与漏报。只有跨样本收益稳定才调整推理策略 |
| 中 · 播放 | 在短时间反复启停时，驱动日志偶有 `avcodec_send_packet`、时间戳和任务栏缩略图诊断。启动或跳转阶段可以发生丢帧 | 保留原生日志，按文件切换、连续播放和窗口销毁分开统计。跨集显、独显和缩放环境复查。持续播放没有画面、无法解锁文件、光标错位或持续增长须单独阻断交付 |
| 中 · 规模 | 未覆盖数小时连续多任务、海量编目和反复休眠。历史与缓存保留占用空间 | 先做重复开关任务和长时间播放的句柄、内存与磁盘趋势测量。未来清理只允许删除能验证可再生且不被引用的计算产物，永不按时间猜测稿件归属 |

没有因审计改变识别、翻译、音色模型、量化、生成步数、回听阈值或字幕验收阈值。未引入数据库、常驻服务或新的生产依赖。适用范围仍是本地单人讲解视频。
