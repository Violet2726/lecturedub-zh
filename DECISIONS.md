# 设计与验证依据

## 目标与数据边界

单人讲解的核心约束是保留事实和画面时序。片源、外部字幕、参考录音与用户编辑的工作稿属于输入。模型权重与运行时由校验清单固定。可再生音频和布局缓存与工作稿的来源记录分开管理。每次运行独立记录配置、阶段指标和合成选择，不上传内容。

- 片源身份由内容摘要确定。时间以第一幅有效画面为零点，音频按原始轨道起点差补静音或去掉前导内容。输入的显示顺序、可变帧间距、旋转和像素宽高比都参与媒体验证。
- 英语识别保留词时间，导入稿保留每条源字幕的时间。两者在各自已有的边界上用动态规划选择语段，校时存疑或已修正的条目独立保留。工作稿是带起止时间的可编辑文本。翻译可以一次理解连续的分句，语音合成按实际读法分块，画面字幕按宽度、语义边界、时间和遮挡独立拆屏。英文全文匹配且切分点接近版面预测时，翻页可采用识别词或原字幕的起点。中英文按半开区间交集配对。英文跨越多条中文时可能重复显示。
- 每次修改工作稿都重新检查时间顺序。重译时，优先用唯一的原文和时间范围识别原有编辑。无法确定对应关系就保留文件并报冲突。对齐报告在运行目录生成，封装成功后才发布到任务目录。验收时核对双语工作稿、时间轴和成片摘要。

## Windows 桌面

[WPF](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/overview/) 与 [.NET 10 LTS](https://dotnet.microsoft.com/en-us/platform/support/policy/dotnet-core) 负责窗口、键盘操作、任务库和草稿。播放使用 [LibVLCSharp](https://docs.videolan.me/libvlcsharp/docs/getting_started.html)。列表按需生成可见行，波形从已有的 16 kHz 音轨取平均绝对振幅，约每 20 ms 一点，总量上限 96 KiB。局部窗口和全片概览共用绝对时间，移动播放头时只更新游标。

### 校对工作区

- 参考 [Linear 的层次和工具栏](https://linear.app/now/behind-the-latest-design-refresh)与 [Descript 的文稿、画面和时间轴](https://help.descript.com/descript-tour/customize-the-editor)。双语稿独占左侧整栏。中文在上，英文在下，字号相差 2 DIP。右侧沿同一条视线布置画面、局部波形与当前句。宽稿件栏把搜索和筛选合在一行。当前句提示和整稿人工核对进度在文稿下方，切换模式时保持可用。矮窗口编辑时把波形放到文稿下方，F8 收起修订区后，同一波形回到画面下方，给文稿让出完整高度。F2 直接编辑并还原分栏。
- 参照 [Fluent 工具栏](https://fluent2.microsoft.design/components/web/react/core/toolbar/usage)与 [Spectrum 动作分组](https://react-spectrum.adobe.com/react-spectrum/ActionGroup.html)。左上组织任务与素材，右上是编辑历史、保存、生成和导出。逐句动作始终跟随编辑区，状态变化保留核对按钮宽度。任务库依据窗口、阅读字号和任务数停靠，空间不足时临时遮住左侧文稿，播放区域不移动。没有可用稿件时给原片预览更多空间。
- 深浅两套外观共用语义色。参考 [Radix 的色阶职责](https://www.radix-ui.com/colors/docs/palette-composition/understanding-the-scale) 与 [Geist 的界面色层级](https://vercel.com/geist/colors)。依照 [Fluent 对主操作的取舍](https://fluent2.microsoft.design/components/web/react/core/button/usage)，任务级强调色随生成和导出条件切换。校对目标用蓝紫底与左侧竖线标记，当前音频区间用青色，珊瑚色播放头止于字幕片段上方。按 [Fluent 语义色](https://fluent2.microsoft.design/color) 区分成片就绪、人工核对、机器提示和阻塞错误，保留文字和符号。播放器始终使用深色底。工作站图标、线条图形和音波图由本项目绘制。参照 [Fluent 图标用法](https://fluent2.microsoft.design/iconography)，图标配合文字或可访问名称表意。[高对比度](https://learn.microsoft.com/en-us/windows/apps/design/accessibility/high-contrast-themes)使用窗口文字和边框区分选中句，当前波形采用系统高亮背景和配对前景。基础测试用 [WCAG 文字](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)和[非文字](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html)的相对亮度算法检查关键色对。
- 对照 [WPF UI 按钮模板](https://github.com/lepoco/wpfui/blob/main/src/Wpf.Ui/Controls/Button/Button.xaml) 与 [Fluent 动效](https://fluent2.microsoft.design/motion)。按钮悬停只改变底色，固定文字和命中范围。[过渡仅指定目标亮度](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.animation.doubleanimation?view=windowsdesktop-10.0)，快速划过时从当前状态反向，关闭动效时移除动画。未知总量以移动短条表示，数值已知后按真实比例显示。减少动画时用静止短条，隐藏进度时停用动画。原生视频和 WPF 有[独立绘制区域](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/technology-regions-overview)，普通遮罩无法盖住画面。模态操作借鉴 [Windows Smoke 的层次](https://learn.microsoft.com/en-us/windows/apps/design/signature-experiences/materials)，用不激活的从属窗口统一压暗工作区，弹窗内容保持不透明。高对比度下采用系统文字与底色，省略遮罩和装饰插图。
- 参考 [Inter 字形和屏幕阅读设计](https://rsms.me/inter/)及 [Ant Design 的中文字号与行高](https://ant.design/docs/spec/font-cn)。校对稿、编辑区、菜单和对话框使用相同的 [WPF 私有字体](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/packaging-fonts-with-applications)与[自然字距](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.textformattingmode?view=windowsdesktop-10.0)。参考 [Fluent 字体层级](https://fluent2.microsoft.design/typography)，连续阅读和输入都使用常规字重及 1.5 倍行高。文本框按实际栏高保留整行空间，时间码优先使用等宽数字。窗口声明 PerMonitorV2，按目标窗口 DPI 排版并启用布局取整和[静态字形提示](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.texthintingmode?view=windowsdesktop-10.0)。在可能存在剪裁和透明层的控件上保留默认 [ClearTypeHint](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.renderoptions.cleartypehint?view=windowsdesktop-10.0)。也可选用 [Windows 消息字体](https://learn.microsoft.com/en-us/dotnet/api/system.windows.systemfonts.messagefontfamily?view=windowsdesktop-10.0)。切换时重排可见文本，不重建文档或播放器。时间列不足以给正文留下约 17 个汉字时移至上方。窗口重排保留选中句，播放时尊重读者主动滚离当前句的操作。调节字号或外观不改写任务，也不影响成片字幕。按[中文排版需求](https://www.w3.org/TR/clreq/)检查标点、数字和西文混排。TextLine.Draw 按实际 DPI 对齐整段起点和基线，保留字形间的自然进距与查找边界。自绘波形向 [UI Automation](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/controls/ui-automation-of-a-wpf-custom-control) 暴露毫秒范围、步长和定位。
- 文稿末行参照[中文排版的孤字处理](https://www.w3.org/TR/clreq/#adjustments_of_orphans_and_widows)和 [WebKit 对短尾行的取舍](https://webkit.org/blog/16547/better-typography-with-text-wrap-pretty/)。末尾只剩几个字符或一个短英文单词时，最多试一次更早的换行，优先选已有的中文分句标点。由 WPF 的 [WrapWithOverflow](https://learn.microsoft.com/en-us/dotnet/api/system.windows.textwrapping) 避免强拆英文。候选溢出、放不下或末行反而更长时沿用正常换行。一个 [TextRunCache](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.textformatting.textruncache) 仅用于同一段不可变文本的一次排版。编辑框由 WPF 处理光标和折行，不随列表重排插入换行符。
- 工作站排版使用随包 WPF 的 `Ideal` 和 `Aliased` 组合。自然字距走[灰阶混合](https://github.com/dotnet/dotnet/blob/70751fcf866e05a69b085a8d9e233b5da81aef80/src/wpf/src/Microsoft.DotNet.Wpf/src/WpfGfx/core/resources/glyphrunslave.cpp#L755-L769)，[按字体和字号查询 DirectWrite 的推荐方式](https://github.com/dotnet/dotnet/blob/70751fcf866e05a69b085a8d9e233b5da81aef80/src/wpf/src/Microsoft.DotNet.Wpf/src/WpfGfx/core/resources/glyphrunslave.cpp#L960-L1030)。两项必须配对。若改用 `Display` 与 `Aliased`，字缘会退化为黑白两级。Windows 排版使用 `Auto` 跟随本机文字平滑设置。应用升级运行库时，用黑字白底的实际像素和桌面原图复查两套排版。
- [Carbon 搜索](https://carbondesignsystem.com/components/search/usage/)和 [Premiere 文稿编辑](https://helpx.adobe.com/premiere/desktop/edit-projects/edit-video-using-text-based-editing/edit-transcripts-using-text-based-editing.html)区分找内容和执行操作。状态筛选决定句子范围，查找只定位和高亮。输入时保留上下文和播放头，跳转到隐藏的回听或诊断时展开详情。命中项的高亮沿用正文排版，只改变背景。人工标记和机检证据分别展示，核对完成后仍可回看原始提示。脏稿不匹配尚未更新的回听证据。F4 浏览机器提示，Shift+F4 找下一句未核对，Ctrl+Enter 确认后跳过已标记句。已核对筛选中按顺序浏览。勾号、提示和辅助功能名称共同表明人工标记。
- 参照 [Fluent 对话框布局](https://fluent2.microsoft.design/components/web/react/core/dialog/usage)、[Geist 的焦点规则](https://vercel.com/geist/modal)和 [Raycast 的命令分组](https://www.raycast.com/blog/raycast-notes)。输入和说明放在可滚动的主体里，标题与操作按钮固定。输入错误时聚焦对应字段，长路径露出文件名和扩展名，提示可复制。移除记录、联网准备、停止退出均默认聚焦取消。关闭后在原任务和焦点目标仍有效、用户未转移焦点时还原操作位置。[WPF 系统列表模板](https://github.com/dotnet/wpf/blob/main/src/Microsoft.DotNet.Wpf/src/Themes/XAML/ListBox.xaml)会在禁用时改画背景。参照 [WPF UI 的列表组件](https://github.com/lepoco/wpfui/blob/main/src/Wpf.Ui/Controls/ListBox/ListBox.xaml)将滚动容器与内容宿主放在工作站自己的模板中，继续使用 WPF 的虚拟化和键盘导航。
- 对照 [Descript 的回放导航](https://help.descript.com/descript-tour/playback-and-navigation)、[Subtitle Edit 的波形操作](https://subtitleedit.github.io/subtitleedit/reference/mouse-controls.html) 和 [Audacity 的时段选择](https://manual.audacityteam.org/man/selection_toolbar.html)。局部波形、全片概览和可输入的毫秒时间码共用一个时钟。参照 [Premiere 的时码定位](https://helpx.adobe.com/uk/premiere/desktop/edit-projects/change-clip-sequence/navigate-sequences-in-the-timeline.html)，可在播放器内输入到毫秒的目标时间。视频进度条拖动时只更新临时位置，松手后寻帧。波形按绝对采样位置聚合，水平方向拖动时保持同一缩放下的分组稳定。参考 [Screen Studio 的范围调整](https://screen.studio/guide/adding-editing-zooms) 和 [DaVinci Resolve 的修剪操作](https://www.blackmagicdesign.com/products/davinciresolve/edit)，拖柄放在区间内侧，避免与句首播放头重叠。刻度和文字区用于定位，拖动边界受邻句约束，松手后才提交。单句试听保留播放范围，暂停不会清除此范围。恢复位置时优先保留选中句内的偏移，连听或独立阅读时以校对目标为准。放大预览沿用同一播放器，为每种语言保留两行高度，换行和停顿均不改变视频区域。按照 [Windows 键盘可访问性](https://learn.microsoft.com/en-us/windows/apps/design/accessibility/keyboard-accessibility)提供跨区域焦点和直接设点。保存工作稿保留原有录音波形，打开或生成任务时重新读取。
- 连续播放使用 LibVLC。编辑选中句、播放时码和暂停画面分别表达校对对象、音频时钟与当前可见的字幕。参考 [Premiere 文稿和监视器](https://helpx.adobe.com/premiere/desktop/edit-projects/edit-video-using-text-based-editing/overview-of-text-based-editing.html) 与 [Subtitle Edit 工作区](https://subtitleedit.github.io/subtitleedit/features/main-window.html)，用对应序号让用户能核对画面，也允许连听相邻语句时继续编辑本句。
- 播放器暂停时返回的时码无法证明目标帧已经显示。载入任务、暂停定位和听完选段时，使用本地 [FFmpeg 的输入寻帧](https://ffmpeg.org/ffmpeg.html#Main-options) 取单帧。根据 [BMP 文件头](https://learn.microsoft.com/en-us/windows/win32/api/wingdi/ns-wingdi-bitmapfileheader)和请求的像素上限验证长度，再直接读入定长数组。截断、多余字节和非法长度一律拒收，拒收时先结束生产者再等待诊断管道关闭。静帧在途时用“定位”显示请求目标，图像返回后再标明画面所属句。暂停时合并 90 毫秒内的连续定位，原生播放器与静帧共用最后一个请求。立即播放会先提交目标时码。后续定位、播放、换任务和关闭使旧请求失效。失败时保留播放器近似画面并提示。试听保留完整终点，定格画面落在末句内，按名义帧间隔及字幕的厘秒精度留量。对可变帧率和极短片段，不承诺逐帧精度。
- 打开工作稿与检查引擎并行。工作稿可用后允许校对和播放，生成要等本地依赖检查通过。双语列表使用 [WPF 的虚拟化与容器回收](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/optimizing-performance-controls)。对变高的双语行，按可见区域排版，关闭[视口前后的额外预排](https://learn.microsoft.com/en-us/dotnet/api/system.windows.controls.virtualizingpanel.cachelength?view=windowsdesktop-10.0)。容器继续负责选择、键盘和辅助功能。可见句以 [WPF TextFormatter](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/advanced-text-formatting) 排版，查找时依据 [TextLine 的字形边界](https://learn.microsoft.com/en-us/dotnet/api/system.windows.media.textformatting.textline.gettextbounds?view=windowsdesktop-10.0) 绘制跨行高亮。行宽、内容、字号变化或移出视图时释放旧文本行。界面线程共享排版器，退出时释放。自动定位为目标句保留上下文。按当前显示器的物理像素向内取整，防止 [VirtualizingStackPanel.MakeVisible](https://github.com/dotnet/wpf/blob/main/src/Microsoft.DotNet.Wpf/src/PresentationFramework/System/Windows/Controls/VirtualizingStackPanel.cs#L1399-L1440) 反复追赶无法显示的小数偏移。若空间足够，将列表上缘对齐到附近的完整句子。手动滚动始终按像素移动。指针静止时，[WPF 会在布局后重新命中鼠标](https://github.com/dotnet/wpf/blob/main/src/Microsoft.DotNet.Wpf/src/PresentationCore/System/Windows/Input/MouseDevice.cs#L545-L590)。正文保留手形光标，整句底色只标识当前选择，避免滚动触发行悬停的第二次绘制。引擎响应解析与目录读取移出 [UI 线程](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/threading-model)。遵循 [LibVLCSharp 的线程约束](https://docs.videolan.me/libvlcsharp/docs/best_practices.html)，播放器状态由窗口调度，暂停后不轮询。发布时用[播放器自身的索引机制](https://github.com/videolan/vlc/blob/3.0.x/bin/cachegen.c)登记随包插件，启动时不再逐个扫描所有动态库。

### 任务、交付和升级

发布时用随包解释器预编译控制器启动时加载的标准库和引擎模块。[基于源文件散列的字节码检查](https://docs.python.org/3.12/library/py_compile.html)不依赖安装后的文件时间。调试文件名相对安装根目录。随包控制器通过 `-B` 禁止写入字节码，普通推理子进程从环境继承 [PYTHONDONTWRITEBYTECODE](https://docs.python.org/3.12/using/cmdline.html#envvar-PYTHONDONTWRITEBYTECODE)，避免验收脚本在安装目录留下不属于发行清单的文件。 [MSBuild 增量判断](https://learn.microsoft.com/en-us/visualstudio/msbuild/incremental-builds?view=visualstudio)可能沿用带 CodeView 路径的编译结果。发行时复用锁定的还原结果，编译中间目录和输出目录各用独立空目录。校验本机路径并记录应用程序集与启动程序摘要。

工作站用标准输入输出与私有 Python 进程传递有版本号的 UTF-8 JSON。请求和响应使用同一发行版本号，版本不符时在分派写操作前拒绝。单次请求上限为 16 MiB，回复逐行解码，每行最多 32 Mi 个 UTF-16 代码单元。一次请求只运行一个控制进程。进度与唯一终态分开校验，退出码、数据类型、时间顺序、版本或交付清单不一致时不确认成功。生成与命令行共用控制器、工作稿、缓存和质检逻辑。一个生成队列串行使用模型，不需要网络端口或常驻服务。停止时关闭输入管道，控制器记录中断并释放资源。[Windows 作业对象](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) 在窗口进程异常退出时回收其进程树。 读取过的标准流由调用方显式释放，窗口、安装器和静帧路径都遵守 [.NET Process.Close 的所有权规则](https://github.com/dotnet/runtime/blob/v10.0.16/src/libraries/System.Diagnostics.Process/src/System/Diagnostics/Process.cs#L831-L855)。

Windows 采用独立的 CUDA 运行目录。两个候选 llama-cpp-python 安装包在本机加载对应动态库时发生非法指令异常。工作站只提取 Python 绑定，使用对应的 [llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) 动态库按 CPU 能力加载后端。非 ASCII 模型目录在原生窄字符接口上可能打不开，私有解释器用[进程级 UTF-8 清单](https://learn.microsoft.com/en-us/windows/apps/design/globalizing/use-utf8-code-page)统一路径编码，不改系统区域设置。

任务库、偏好、草稿与冲突归档共用同目录暂存和写入刷新。由 [File.Move](https://learn.microsoft.com/en-us/dotnet/api/system.io.file.move?view=net-10.0) 发布完整文件。新归档不覆盖已有 SRT，归档完成后才清理原草稿。实例在内存中保留上次读取的内容摘要，写回、移除或归档前再次核对，避免用过期视图覆盖已变化的文件。检查与替换之间无法排斥不遵守应用锁的外部程序。排队、撤回和开始生成均在持久化成功后才改变队列成员。生成或恢复结束，由队列写入一次任务库终态。主动停止保留继续目标，意外中断保留原因。任务库写入失败单独提示，同时保留引擎诊断和对应的恢复操作。编辑版本包含片源、双语稿和独立读稿摘要。只有版本一致时才恢复草稿。[DispatcherTimer](https://learn.microsoft.com/en-us/dotnet/api/system.windows.threading.dispatchertimer?view=windowsdesktop-10.0) 等待 450 毫秒停顿，连续输入达两秒后保留已排定的写入。草稿成功后才另记有变化的校对位置。调度器繁忙和磁盘写入会增加延迟，消息以成功写入为准。工作稿未能载入时单独记录原因，暂停生成和交付，保留上次运行结果。无法读取的草稿默认原位保留，明确选择备份后才在同目录改名。首次生成在写入配置前中断且没有既有工作稿时，允许继续生成。特定读法以完整字幕和起止时间定位。新生成的校对标记还绑定读稿、对齐后的音频摘要、回听和调整证据。重建前没有逐句音频摘要的记录仍能打开，重新生成后要按新证据核对。修改使旧预听失效，完成后按生成记录和文件摘要检查交付副本，最后一次性发布新文件夹。

交付在目标盘的私有目录逐件刷新文件，写入回执，再按清单回读实际内容并复核当前版本。回读期间 Windows 以只读共享句柄排斥改写，POSIX 比对文件身份与变化时间。移动前重新核对清单与集合。NTFS 目录改名前须释放内部文件句柄，外部不协作的写入者仍有极短竞争窗口。Windows 使用不替换目标的 MoveFileExW 写穿移动，Linux 使用 RENAME_NOREPLACE 并同步父目录。移动后同步出错时提示核对已出现的目录，保留副本。磁盘清单与桌面回执使用同一份数据。安装程序与编辑器共享单实例互斥量。首次安装尚无卸载登记时，仅允许本机注册表与安装目录中同一次准备的 GUID 相符的中断安装继续。按 [NSIS 的目录移动语义](https://nsis.sourceforge.io/Docs/Chapter4.html)将程序展开在同卷临时目录，再切换目录名。旧目录已移走而新目录不能就位时尝试回滚。清理仅访问发行清单内的路径，跳过目录联接和其他重解析点。模型、任务库和草稿存放在程序目录以外。

离线资源在同卷暂存。恢复前同时验证安装回执、令牌、完整目录摘要、模型及备份，旧回执回滚，新回执核验后清理，不能判定时保留现场。模型原件与缺少可验证归属的旧目录单独保留。运行库摘要覆盖相对名称和内容，按名称排序，显式核验最多并发读取八个文件。旧目录没有完整摘要时只报告实际检查过的发布清单范围。工作站检查新目录的实际位置，防止目录联接把任务或交付物写入程序更新会替换的区域。安装器同时核对卸载程序与注册位置，卸载遇到占用时保留重试入口。

Windows 发行清单 [windows-native.json](lecturedub_zh/windows-native.json) 将已验证的归档和 Python 依赖锁关联到实际加载的 DLL、PYD 和 FFmpeg 工具。安装和完整校验读取全部列出的内容，启动先核对路径、文件类型与长度。清单从可信安装输入独立生成，不由待检机器上可删改的 `installed.json` 决定检查范围。只在维护依赖时，在 Windows x64 Python 3.12 的干净构建目录运行 `python -X utf8 -c "from desktop.build import lock_runtime; lock_runtime(r'D:\LectureDub-ZH\离线资源')"`，评审两份来源锁及新清单后再构建。安装器生成的命令行启动器带有本地路径，不属于运行推理所需的这组原生文件。

快速检查区分就绪和缺项。完整检查按回执指明范围，缺少目录摘要的安装只报告已核验的文件。资源核对不证明驱动可用或推理成功。模型内容校验按真实加载需求执行。Windows 控制器在运行期间用只读共享句柄防止模型被覆盖或改名，首次实际加载核对整份 SHA-256，后续独立工作进程仅在同一次运行、同一文件身份和同一锁定摘要下复用已确认结果。校验状态保存在控制器内存，退出即失效。无法取得句柄或运行在 WSL 时逐次核验。已全部命中内容缓存的任务无需读取模型内容。保留独立阶段进程，避免显存受限时同时驻留多个大模型。

原片和中文回听共用一个时钟与一个 LibVLC 实例。首次换片时才创建第二个显示区域。[切换媒体](https://github.com/videolan/vlc/blob/3.0.x/lib/media_player.c#L815-L841)时立即释放输入和文件句柄，同一路径重开仍重新验证、加载文件。两个显示区域各用一个原生窗口，非活动区域隐藏。每次换项目调用 [Stop](https://github.com/videolan/vlc/blob/3.0.x/lib/media_player.c#L982-L1000) 会额外[重建输出](https://github.com/videolan/vlc/blob/3.0.x/src/input/resource.c#L479-L484)。保留至多两个输出减少本机句柄和重新初始化开销，代价是更高的驻留内存。离开最后一个任务或关闭窗口时释放两个输出及 LibVLC。

### 生成版本与恢复

工作稿、发起过的尝试、当前已提交版本和最终可交付物具有不同生命周期。单机项目只有一位写入者，保留可直接编辑的 SRT 与可独立播放的成片。数据库事务仍需协调外部大文件和已有播放器。全量复制每版视频又会让长课重复执行的磁盘开销随次数增长。这里采用项目锁、暂存文件、短期回滚记录和一个提交点。流程及故障实测见[工程审计](AUDIT.md)。

1. 引擎锁在前，项目锁在后。只有拿到编辑锁才允许新建运行记录。普通读取只取项目锁，独立校验与生成按相同顺序取锁。旧项目首次选版依据完整或暂停成功的记录，新项目按明确的版本号读取，时钟回拨不会改变顺序。
2. `job.json` 的 `attempt` 记录最近一次已受理的生成。`current` 指向已提交的阶段，`completed` 指向最近一次完整成片。`last-run.json` 是便于诊断的摘要。工作稿修订由片源、英文、中文及指定读稿内容共同决定。历史运行保留配置、阶段记录及复核依据，并不为每次运行永久复制整部视频。
3. 工作进程接手前，逐项核对已复制的稿件、识别和翻译来源与受理时的输入。运行中的英文、中文、来源、对齐、预览、成片和复核文件写到 `runs/<编号>/pending/`。未变化的大文件原位复用。语音片段等可复用缓存按内容独立填充。结束时核对片源、工作稿、配置、阶段凭据与输出摘要，先写回滚清单，再将清单摘要写入 `job.json` 的 `switch`。此时有效版本不变。切换后保护已核验的目标和备份，复读片源并再检查控制文件及文件身份，通过原子替换 `job.json` 的 `current` 确认新版本。
4. 进程中断后，下次持锁进入时按指针决定回退或清理。回退可再次中断。即使首次发布没有旧文件，缺失清单或整个暂存目录也会被发现。恢复或清理完成后才可解除切换标记，再移除清单。缺失备份、来源损坏或外部改动不明确时保留文件，报告具体位置。目录锁约束使用协议的进程。资源管理器或外部编辑器能够看到切换中间态。关键文件提交前刷盘，POSIX 同步目录。未承诺控制器、电源或底层存储故障下的全部持久性。 外部修改或移走工作稿时，将能核实的上次副本保留为 previous-*.srt，将另有现场修订时无法归属的候选保留为 unpublished-*.srt。旧稿备份先写在同目录的[临时文件](https://docs.python.org/3.12/library/tempfile.html#tempfile.NamedTemporaryFile)，刷新并逐字节验证后才无覆盖发布。人工保存时，写入新稿后再次核对原稿备份、暂存内容和当前修订。生成中重新分组始终按首次原稿核对。提交和清理都检查上一份工作稿的去向，缺少独立副本时保留已校验的旧稿，位置冲突时保留现场。
5. 需要空目标的文件切换使用操作系统的无覆盖移动。部分 WSL 挂载盘不支持 `RENAME_NOREPLACE`，普通文件在同卷先创建硬链接，再解除旧名称。日志只接受摘要、文件身份和位置一起吻合的双名称中间态。不能证明是同一文件时，即使内容相同也保留两份。目录不做硬链接回退。
6. [Windows 文件锁](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-lockfileex)可能在异常退出后延迟释放。只对 Windows 锁竞争短暂重试，最多约一秒。不会删除锁文件或抢占仍在运行的项目。

控制器将上一阶段接受的控制文件摘要直接传给下一工作进程，核对工作稿、分离与参考音记录、配音选择和复核数据。音频消费者在读取前核对上游内容摘要。分离与对齐的分块清单随本轮计算留在内存，拼接时对照核验。混音复用依赖实际使用的背景音与转码原声音频的摘要。每个阶段只允许更新自己的记录。回听凭据包含实际录音摘要。模型加载与实际解码相距可能很久，逐句回听、适配时长和拼接时从同一份已验字节解码，内存按片段增长。每一份已批准的媒体都明确区分新生成和原位复用，两种路径都核对实际字节。所有被替换的文件都登记旧内容摘要。恢复按整套计划先检查、再逆序移动、再检查恢复结果，提交成功则在清除备份后才移除回滚记录。

Windows 用[嵌套作业对象](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)和末句柄关闭时终止进程树的策略。Linux 建立独立会话，使用 [setpriv](https://man7.org/linux/man-pages/man1/setpriv.1.html) 让直接媒体子进程在启动线程退出时收到 [SIGKILL](https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html)。在回收组长编号前清理存活后代，避免对已复用的编号发信号。进程退出和管道排空都受空闲期限约束。普通诊断不续期。父进程在挂接前消失、主动脱组的后代与不可中断的内核等待仍有边界。

参考 [Premiere 多通道转录](https://helpx.adobe.com/premiere/desktop/edit-projects/edit-video-using-text-based-editing/multichannel-audio-support-in-text-based-editing.html)。自动选择依次考虑普通讲解、英语、默认、原始标记与顺序。语言和标题可能有误，首次生成前可在播放器旁试听并选定一条源音轨。这个选择写入任务库并绑定生成配置，保存失败不切换。用户序号从 1 开始，FFmpeg 使用全局流号，LibVLC 使用音频序号，暂停后再确认实际轨道 ID。语言未知时使用 und。复制或转码后分别检查每条轨道。推荐项、标题等显示信息不改变画面缓存身份。

## 英文、数学和译文

词级对齐有时把整段有声内容归到一个词上，截短异常长词后才显出漏句。只对机器识别的英文查找这种空隙。以邻域能量确定人声门槛，在空隙内找低能量切点，分别独立解码两侧。如果贴着切点仍有累计至少 250 毫秒活跃声音未对上词，只给这一侧再做一次含时间标记的解码，禁用上文提示。重试仍须满足置信度、前后各两个词的唯一时序匹配、保留已有词序、每词都有声音及整体覆盖的要求。无法通过时保持原文。自动补回和未能处理的区间都会提示复听。缓存分开标识初次识别和覆盖检查，仍以手工修改的英文为准。

连续多个词同时挤在同一个时间点，可能是识别器虚构了前缀，也可能是真词失去了定位。程序只在这种情况下对邻近人声重新识别一次，不带上文提示。前后各两个词须在时间和文本上唯一匹配，只采信能重新定位的原文片段。视频切断处没有后锚点，仅在两次识别都确认到最后约 150 毫秒时裁去缺乏支持的词尾，绝不采用新补出的下文。重叠词和处理结果写入 `word_checks` 并提示复听。单独的极短词不触发此流程。

没有外部英文稿时，先找音频能量低谷。词级分句提高在数字内部及数字区间两端之间切分的代价，仍遵守停顿和时长上限。保留已存在的英文稿时也保留它的识别基线，避免改变选取音色的依据和再次导入时的冲突判断。显存允许时，以独立时间窗批量转写，再由同一模型计算词级对齐。低置信度、长重复、漏掉首尾人声或无词时间的窗口进入带邻近声音的复识别。在复识别窗口边界，按跨界词内的声波振幅绝对值累积分配归属，以免静音把短词推到相邻窗口。提供英文稿时只检查明显无人声的时段，且仅根据唯一的完整词序匹配调整时间。显式提供的双语稿保持原时轴。

数学词法分析把代码、路径、文件名和命令选项作为整体。口述表达只在作用范围明确时转成记法。表达式按优先级解释负号、乘除、幂、括号、函数、上下标和条件概率。完整的可解析算式可以直接转写，保留输入给出的等式及数值，不计算答案。遇到未知结构或有多种括号解释时保留复核证据。遇到根式时，只在单个操作数的范围明确时写入根号记法。若后面的运算也可能在根号内，保留原始表述和歧义提示。完整可解析的运算序列可提示译者按原顺序表达，不替用户补括号。字幕排版和读音检查使用同一套词法边界。

分数作为口述幂的底数时按完整操作数分组。参照 [Unicode 数学记号第 2.14 节](https://www.unicode.org/reports/tr25/)把 ¼、1⁄4 和 ¹⁄₄ 视为完整的数值操作数。只在这类词元内部做[兼容分解](https://www.unicode.org/reports/tr15/)，保留原文位置、上下标及代码。带分数的整数部分与分子独立核对，分母不能替代另一项数值。字面斜线与口述幂混用、作用范围不清时提示复核。数值与单位要在同一个边界内匹配，不能用较长数字的尾数证明另一处数值。把明确写出的 thousand、million、billion、trillion 和万、亿、万亿按十进制位移比较，区分千位逗号和列表。重复量级、口述近似和跨句配对仍需人工判断。英语年代标记与秒分别解释，例如 the 1940s 译为 1940 年代，1940 s 仍是时长。对明确的半数表达核对是否漏掉比例。修复时可将缺失的比例提示为 1/2，保留能帮助确定所指对象的上文。

通用术语可由整课的技术语境触发。单凭函数、变量、参数等跨学科词汇，不足以把 argument 或 parameter 限定为编程中的含义。这些提示要求至少三个编程类信号，用户提供的同名术语优先。分组缓存只依赖实际使用的提示。

语义组是翻译缓存的最小提交单位。缓存键覆盖各句文本与实际时长、上下文、相关术语、参考语速和后端配置。单句可参考紧邻的两条原文。连续讲解在句中达到组长上限时，下一组的分句定位和整句翻译也使用同一份前文。沿用 [Hy-MT3 的上下文翻译结构](https://huggingface.co/tencent/Hy-MT3-1.8B/blob/main/README_CN.md)，前文只进背景，不生成对应标签。完整的多句组不跨句号额外取前文。长停顿和过长历史截断上下文。上下文模板参与整稿身份和实际使用它的组身份。时长估计使用展开后的汉字、英文音节与停顿，参考样本过短或没有逐字稿时使用中性语速。

跨分句的讲解用带标记的分句译文为自然语序的整句译文定位。标签缺段、错序或夹带额外文字时整份弃用。此时逐段生成的译文若与英文都在分句标点处衔接，直接采用。否则以逐段译文为参照，再试一次整句重排。只有分句译文展开后的总朗读时间估计超过可用时长的 1.25 倍，才在生成整句译文时加入精简要求。以分句译文为参照，在整句的标点处寻找一组切分点。动态规划同时考虑内容匹配和每段相对整句的语速偏差，保留受保护的技术内容。含可直接转写内容的组按段处理，其余组只有在没有完整可用的组合时才逐段翻译。中文语序可以把宾语提前，不能任意拼接不同译法的片段。

表述完整、时长合适的上下文译文可以直接采用。原文的括号歧义保留在校对页，单凭这类提示不要求重新翻译。有风险且需比较候选时，优先考虑结构性冲突和技术信息缺失，再比较每个完整译文对同一组英文词元的条件概率。以英文原文为固定目标，逐词累计负对数概率并取平均。时间代价考虑最紧张分句的对数语速和预计长留白，限制候选间的代价差。两个选项都超时的情况下仍能比较所需调速。推理使用与翻译相同的权重，不拟合参数，不生成回译文本。这个分数只适合同源候选之间的相对比较，模型自身的偏差仍会影响结果。方法背景见 [Prism](https://aclanthology.org/2020.emnlp-main.8/) 与 [BARTScore](https://arxiv.org/abs/2106.11520)，本项目的实测与局限见 [实机验证](BENCHMARKS.md)。

同一符号在一组里可能既是向量名，又是分量名。计算时间代价时，在同等质量等级里以整组变量提及缺失最少的候选为基准。少念一次变量不会额外得到语速优势，中文的自然省略仍可凭原文条件概率胜出。检查有序分量时也留意译文是否凭空引入加减乘除。整句无法切回时间轴且另有语义风险时，若使用了自动建议的译名，允许撤下这些建议重译一次。保留用户术语、代码和技术字面量，新译文仍需通过整句检查和原有分句约束。

校对时比较显式关系、变化方向、数值和绑定的对象。调换不等式两端并反转符号可以等价。充分条件与必要条件也可能通过调换主语等价表达。显式否定、情态和排除某个值的句子分别核对，保留原文和译文证据。仅靠词面检查仍会漏掉作用域、指代、反讽或隐含的条件。

模型评分借鉴 [MEANT 对论元角色的区分](https://aclanthology.org/www.mt-archive.info/10/ACL-2011-Lo.pdf)与[对照条件概率](https://aclanthology.org/2022.acl-short.53/)。对单句自动翻译中的条件与结论、两个不同数值或方向相反的两个变化，先在两种语言里独立识别角色，再比较对应关系。同一谓语带两个数量宾语时，比较各自的宾语，避免把共有的谓语只算给最先提及的一项。分别用英文和中文作固定目标。两个方向都更支持对调且两段平均损失差都超过 ln(1.5)，才提示人工核对。该值是筛选阈值，不表示译错概率。同一模型的信号不触发自动改稿或额外生成。

只有能完整解析的等式才按符号转写。保留式前的条件、停顿中的举例限定以及式后的补充。系数与变量的乘法、式首负号和矩阵分量分别处理。矩阵可以换行次序讲解，但每行或列的标签与分量顺序应保持。共享一个单位的递增紧凑区间如 `2-3 km` 按范围读，明确的 `−` 按减法读，公式和代码仍需按上下文复核。量纲检查区分位、字节和前缀大小写，接受部分中文别名。复杂单位换算和维度推理仍需人工判断。比较短式长度时计算实际读音，避免公式掩盖缺失的解释。

向量听写要保留分量的边界。只在有向量、坐标或方程左右端等依据时，才把谓语后的相邻数词表示为有序组，连同本句明确给出的解一起传给翻译模型。检查时分别比较组内顺序和能辨认的符号归属。负号按完整数值核对，区分负数、减法和小数。连续带符号的口述可能是向量，也可能是连加减。线性代数中的 `a one and a two` 也可能指带下标的向量。两种情况都留给上下文翻译并提示对照板书，不直接转写成算式。

这一提示与中英文文本对绑定，一起写入组缓存和译稿来源凭据。改稿后只使用仍匹配的证据。导入中文稿不加载翻译模型，合译组允许分句间调整语序，均保留静态检查。载入工作站时还要对照当前版本的翻译阶段回执，来源不符时停用基于该记录的手改标记和疑点。成片能否交付单独检查。

## 语音与时间轴

[HTDemucs](https://arxiv.org/abs/2211.08553) 的四个输出是音乐分轨估计，伴奏里仍可能听见部分英文。合并分离块时，用原人声和背景中置信号的局部功率比做有增益下限的时频掩蔽。2048 点 Hann 窗，75% 重叠，跨相邻帧和频带平滑，左右声道减去同一份估计残声。保留敲击声等背景中占优的成分。此方法不能区分所有重叠声音，轻微环境声也可能随之变弱。分离块和后处理分别标识，改变掩蔽只需重新组装背景，人声、识别和参考音按原内容摘要复用。

字幕、合成读稿与回听转写各自保留。条件分句里，数字后的“时”可能听成“十”。合成前可把“当 x 小于 2 时，”读成“当 x 小于二的时候，”。指定读稿优先，回听转写不补词。

VoxCPM2 的同一轮请求共用原生会话。[audio.cpp 会话实现](https://github.com/0xShug0/audio.cpp/blob/v0.9.9/src/models/voxcpm2/session.cpp) 已缓存参考特征。按音频编码器步幅和每块帧数向上取整参考音缓冲，给 GPU 留出更多空间。录音身份绑定实际参考音内容、展开的读稿和推理配方。只改时间无需生成新的首读录音。

普通话回听不向识别器提供预期台词。CPU 和 GPU 使用相同的时间窗准入条件。音频至少 2 秒，连首尾填充能放进 16 秒且不含关键数学运算，才可尝试短窗。CPU 逐条运行，GPU 根据空闲显存安排批量编码，均独立解码。短窗只能确认读音完全相符且没有关键疑点的录音。哪怕一个音节的差异、无语音风险或解码未结束，也要按标准 30 秒窗复听。缓存保留转写原文、音高与实际使用的短窗帧数，按当前规则重新比对。规则收紧后不能继续接受的短窗证据会重新识别。独立成片检查总是对 AAC 解码后的声音按标准窗识别。同音异写、可精确换算的千倍单位及数学运算的等价口语只影响诊断，不改写显示给校对者的转写原文。运算核对包含相反数、整体取负和两个量的和、差、积、商。识别器可能把“x 平方”写成 x²。当转写确有公式、没有关键冲突、整句规范化后的带调读音相同，保留原始音节距离，不因公式展开带来的差异重读。重读须与本次原句、原时段和首读录音身份相符。达到生成上限、读音差异和关键符号错误优先于速度与音高。

对齐按绝对 48 kHz 采样点写入。先调整持续低能量的内部停顿，过长时可使用下一句前的一部分真实空隙，仍需调速时用 PyAV 在当前工作进程调用 [FFmpeg atempo](https://ffmpeg.org/ffmpeg-filters.html#atempo) 保留音高并复查输出长度。每句使用独立滤镜图，送入结束信号后读完剩余样本。不能安全放入窗口时停止并指出原句。自动布局先尝试让同一句的双语字幕都避开检测到的文字。普通底部区域没有完全空白的位置时，按页面实际显示时间估计遮挡，限制密集纹理的权重，并要求移动对本句有收益。连续讲解用动态规划权衡遮挡、字号、位移和换位频率，较长停顿后独立选位。人工布局规则优先。验收对每屏两种文字分别制作字形和描边掩模，一次解码检查成片像素。另比较原片和成片所有有效显示时间戳。

双语分栏只用于底部常规位置受阻、上方又没有通栏留白的片段。采样期间每帧都须有多行文字证据。以画面宽度的 40%、34% 和 28% 试排，检查同一句的每一行在相应帧里均能避开检测框。保留技术表达式，限制字幕落在下方 35% 的区域，最多五行。在代价中加入移到另一栏或变更栏宽的惩罚，防止字幕跟随讲者的小幅移动来回跳。参考 [BBC 字幕指南的水平定位建议](https://www.bbc.co.uk/accessibility/forproducts/guides/subtitles/)。检测到的文字框不能代表画面中的全部重要内容。

中文与背景音相加后，在 48 kHz 用峰值限幅器保留约 1.94 dB 采样余量，关闭自动增益并补偿滤镜延迟。采样峰值不能限定 AAC 解码后的真峰值，后者由 `scripts/verify.py` 在交付文件上单独测量。参见 [EBU Tech 3343 第 11 节](https://tech.ebu.ch/docs/tech/tech3343.pdf) 对有损编码余量的说明。本项目没有执行广播响度归一化。

画面身份包含片源摘要、媒体参数、渲染版本、完整 ASS 脚本与字体摘要。限幅设置只计入混音身份。只更新音轨时，可从通过完整性校验的上一版成片复制画面。原片的时钟修正只执行一次。封装期间若用户更改布局或替换已有成片，保留用户文件并停止发布。

## 运行与恢复

工作站在读取任务输入和登记尝试前等待本地推理环境的排他锁。等待可取消，最长等于阶段无进度时限。命令行和校对保存遇到占用会及时返回，排队不延长编辑锁的持有时间。

控制器只依赖标准库。锁覆盖控制器及工作进程的存活期。WSL 使用继承的 seccomp 限制 IPv4 和 IPv6 套接字。Windows 在推理解释器内阻止 Python 网络请求，普通 Python 后代进程通过本次推理私有的 [sitecustomize](https://docs.python.org/3.12/library/site.html#module-sitecustomize) 初始化相同限制。资源安装进程不继承编辑器发起的推理环境。原生组件、清空环境或使用 `-I`、`-S` 的子进程不受这层约束。[审核钩子的限制](https://docs.python.org/3.12/library/sys.html#sys.addaudithook)决定了需要严格隔离时仍应使用操作系统网络策略。阶段结束后释放模型进程，显存不足时只对可在 CPU 运行的阶段进行设备回退。配置错误、字幕冲突、磁盘故障与缓存损坏分别报告。分离块绑定源文件与采样区间，参考音提取前后核对身份。有效录音需与读稿、遍次、限制标志、音频摘要和 WAV 时钟一致。分块和录音先写入同目录临时文件，再原子替换。运行期间工作稿或片源变化会中止发布。

小结果最多捕获 32 MiB，长媒体通过流式管道消费，诊断只保留最近 8 KiB。媒体工具在输出字节或推进媒体时钟时续期，普通错误日志不算进展。工作进程通过本轮目录的时间戳报告实际进度，时间戳仅用于检测停滞。媒体、工作进程和工作站的长任务空闲上限分别是 10、30、35 分钟。取消的 15 秒退出宽限独立计时。Windows 作业对象回收子进程树，WSL 对失去响应的阶段进程组先中断、再终止。

测量区分模型加载、推理、媒体导出和独立验收。记录单调计时与系统墙钟、进程用时、最大常驻内存、主缺页、Linux 块设备读写及整卡采样值。系统页缓存、宿主机负载和温控会影响结果。单次冷目录耗时不能代表其他设备的稳定速度。验证命令、硬件、素材范围和已知反例见 [实机验证](BENCHMARKS.md)。

Linux 容器可能允许进程调度到 5 个逻辑 CPU，却只分配 4 个核的时间。按[内核的 cgroup v2 定义](https://docs.kernel.org/admin-guide/cgroup-v2.html)，沿进程所在组到可见根目录逐级取有限的 `cpu.max`，按最小配额向下取整，至少 1 线程。亲和性、通用线程上限 6、音频线程上限 4 仍生效。没有可用配额的机器沿用可见逻辑 CPU 数减半的桌面策略。这里限制的是宿主侧并行度，不改变模型、设备选择、精度或分段策略。线程数可能影响浮点归约的末位，重跑需记录 `last-run.json` 中的实际设置。
