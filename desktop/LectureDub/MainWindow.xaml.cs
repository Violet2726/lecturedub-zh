using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;

namespace LectureDub;

public partial class MainWindow : Window
{
    private readonly Workspace workspace;
    private readonly Engine engine;
    private readonly ObservableCollection<Project> projects = [];
    private readonly DispatcherTimer draftTimer = new() { Interval = TimeSpan.FromMilliseconds(450) };
    private readonly DispatcherTimer elapsedTimer = new() { Interval = TimeSpan.FromSeconds(1) };
    private Preferences preferences;
    private readonly bool unreadableSettings;
    private Project? active, running;
    private Document? document;
    private Health? health;
    private Playback? playback;
    private FileStream? sourceLease;
    private bool busy, initialized, closing, binding, checkingEngine;

    internal MainWindow(Workspace workspace, Engine engine)
    {
        this.workspace = workspace;
        queue = new GenerationQueue(workspace);
        this.engine = engine;
        try { preferences = workspace.Settings; }
        catch (Exception ex) when (ex is IOException or JsonException or InvalidDataException or UnauthorizedAccessException)
        {
            preferences = new();
            unreadableSettings = true;
        }
        Palette.Apply(preferences.Light);
        App.ApplyFont(preferences.SystemFont);
        InitializeComponent();
        RestoreWidth();
        SetReadingSize(preferences.ReadingSize);
        LabelAppearance();
        SystemParameters.StaticPropertyChanged += AccessibilityChanged;
        Width = Math.Min(Width, SystemParameters.WorkArea.Width - 16);
        Height = Math.Min(Height, SystemParameters.WorkArea.Height - 16);
        StateChanged += (_, _) =>
        {
            bool large = WindowState == WindowState.Maximized;
            Frame.Margin = new Thickness(large ? 7 : 0);
            MaxButton.Content = large ? "\uE923" : "\uE922";
        };
        Projects.ItemsSource = projects;
        Transcript.SizeChanged += (_, _) => { LayoutSearch(); UpdateCounts(); LayoutOverlay(); };
        ViewingPane.SizeChanged += (_, _) => UpdateViewingPane();
        Welcome.SizeChanged += (_, _) => LayoutWelcome();
        WavePanel.SizeChanged += (_, _) => LayoutTrack();
        EditorPanel.SizeChanged += (_, _) => LayoutReading();
        ProjectArea.SizeChanged += (_, e) => { if (e.HeightChanged) LayoutWave(); };
        Banner.SizeChanged += (_, e) => { if (e.HeightChanged) LayoutWave(); };
        Chinese.SizeChanged += (_, _) => LayoutTranslation();
        PreviewMouseDown += (_, _) =>
        {
            if (overlayOpen && !RailPanel.IsMouseOver && !LibraryButton.IsMouseOver) DismissLibrary();
        };
        draftTimer.Tick += CheckpointDraft;
        elapsedTimer.Tick += (_, _) => UpdateElapsed();
        Track.Seek += SeekTo;
        Track.ScrubStarted += () => playback?.Pause();
        Track.SetBoundary += ApplyBoundary;
        Track.ZoomChanged += span => FitButton.Content = span == null ? "全片" : span < 60000
            ? $"{span / 1000d:0.#} 秒" : Format.Clock(span.Value);
    }

    private static Visibility ShowIf(bool value) => value ? Visibility.Visible : Visibility.Collapsed;
    private Brush BrushAt(string name) => (Brush)FindResource(name);
    private bool Ready => health is { Missing.Length: 0 };
    private string Storage => preferences.Storage ?? workspace.DefaultStorage;
    private bool Editable => active is { IsBusy: false } && !busy && document != null;
    private bool CanHear => active?.HasAudio(document) == true && !Dirty;
    private bool CanExport => CanHear && document?.Stage == "mux" && !TimePending;

    private void AccessibilityChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(SystemParameters.ClientAreaAnimation) or nameof(SystemParameters.HighContrast))
            ApplyAppearance();
    }

    private void LayoutWelcome()
    {
        bool narrow = Welcome.ActualWidth < 840 || SystemParameters.HighContrast;
        ExampleArt.Visibility = ShowIf(!narrow);
        Grid.SetColumnSpan(WelcomeText, narrow ? 2 : 1);
        WelcomeText.HorizontalAlignment = narrow ? HorizontalAlignment.Center : HorizontalAlignment.Left;
    }

    private void LabelAppearance()
    {
        AppearanceButton.Content = FindResource(Palette.IsLight ? "Icon.Moon" : "Icon.Sun");
        AppearanceButton.ToolTip = Palette.IsLight ? "切换为深色" : "切换为浅色";
    }

    private void ToggleAppearance(object sender, RoutedEventArgs e)
    {
        preferences = preferences with { Light = !Palette.IsLight };
        ApplyAppearance();
    }

    private void ApplyAppearance()
    {
        Palette.Apply(preferences.Light);
        LabelAppearance();
        EngineIndicator.Fill = BrushAt(checkingEngine ? "Muted" : Ready ? "Success" : health == null ? "Coral" : "Amber");
        LayoutRail();
        UpdateControls();
        Track.InvalidateVisual();
        PendingArt.InvalidateVisual();
        LayoutWelcome();
        WelcomeArt.InvalidateVisual();
        ShowHitNumber();
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        Task check = Task.CompletedTask;
        await Guard(async () =>
        {
            var errors = new List<string>();
            if (unreadableSettings) errors.Add($"设置无法读取，已保留原文件。本次使用默认设置，偏好更改仅在本次运行生效。\n{Path.Combine(workspace.Root, "preferences.json")}");
            Sound.Value = Math.Clamp(preferences.Volume, 0, 100);
            var catalog = await Task.Run(() => workspace.Load(errors));
            foreach (var p in catalog) projects.Add(p);
            initialized = true;
            LayoutRail();
            var first = projects.FirstOrDefault(p => p.Id == preferences.Last) ?? projects.FirstOrDefault();
            // A GPU probe may finish after the working document. Editing and
            // playback need the document, while generation also needs the probe.
            check = RefreshHealth();
            if (first != null) await SelectProject(first);
            if (errors.Count > 0) Inform("部分本地记录需要检查", string.Join("\n", errors));
        });
        try { await check; }
        catch (Exception ex) { if (!closing) Report(ex); }
    }

    private async Task RefreshHealth(Health? verified = null)
    {
        checkingEngine = true;
        Status.Text = "正在检查本地引擎…";
        try
        {
            health = verified ?? await engine.Request<Health>(new { op = "health" });
            if (closing) return;
            EngineIndicator.Fill = BrushAt(Ready ? "Success" : "Amber");
            EngineLabel.Text = Ready ? "本地资源就绪" : "需要准备资源";
            EngineButton.ToolTip = Ready && health.Verification == "quick"
                ? "本地资源快速检查通过。点击可完整校验文件或调整存储位置。"
                : "本地引擎、离线资源与任务存储";
            DeviceLabel.Text = health.Device.Replace("NVIDIA GeForce ", "").Replace(" Laptop GPU", "");
            DeviceLabel.ToolTip = health.Device;
            WelcomeTitle.Text = Ready ? "导入英文课程" : "准备本地配音引擎";
            ImportKey.Visibility = ShowIf(Ready);
            WelcomeInfo.Text = Ready ? "拖入一个或多个本地视频。可先校对双语稿，\n也可以直接生成普通话配音视频。" :
                "导入已有的离线资源包，或选择联网准备。\n已有任务可以直接打开校对。";
            WelcomeAction.Text = Ready ? "选择视频" : "准备引擎";
            WelcomeIcon.Content = FindResource(Ready ? "Icon.Plus" : "Icon.Settings");
            WelcomeButton.ToolTip = Ready ? "选择一个或多个视频   Ctrl+O" : "配置本机模型与推理环境";
            WelcomeFoot.Text = Ready ? "MP4、MKV、MOV、WebM 等" : "建议预留 30 GB 空间";
            if (active == null || verified != null || !Ready)
                Status.Text = Ready ? (verified != null ? "本地资源校验通过" : "本地离线处理") : "请在引擎设置中准备或修复本地资源。";
        }
        catch
        {
            if (closing) return;
            health = null;
            EngineIndicator.Fill = BrushAt("Coral");
            EngineLabel.Text = "引擎不可用";
            WelcomeTitle.Text = "工作站需要修复";
            WelcomeInfo.Text = "请检查本地引擎或重新安装应用。原片和工作稿保留在任务目录。";
            WelcomeAction.Text = "检查引擎";
            WelcomeFoot.Text = "请核对安装版本";
            ImportKey.Visibility = Visibility.Collapsed;
            WelcomeIcon.Content = FindResource("Icon.Settings");
            WelcomeButton.ToolTip = EngineButton.ToolTip = "查看本地引擎与存储";
            DeviceLabel.Text = "";
            throw;
        }
        finally
        {
            checkingEngine = false;
            if (!closing) UpdateControls();
        }
    }

    private async Task Guard(Func<Task> action)
    {
        if (busy || closing) return;
        var focus = Keyboard.FocusedElement as UIElement;
        var project = active;
        busy = true;
        Activity.IsIndeterminate = true;
        Activity.Visibility = Visibility.Visible;
        UpdateControls();
        try { await action(); }
        catch (OperationCanceledException) { Status.Text = "已取消操作"; }
        catch (Exception ex) { Report(ex); }
        finally
        {
            Activity.Visibility = Visibility.Collapsed;
            busy = false;
            UpdateControls();
            // Re-enabling the owner of a modal dialog does not restore focus
            // to controls that were temporarily disabled by this operation.
            if (active == project && focus is { IsVisible: true, IsEnabled: true } &&
                GetWindow(focus) == this && (Keyboard.FocusedElement == null || Keyboard.FocusedElement == this))
                focus.Focus();
        }
    }

    private void Report(Exception ex)
    {
        string message = ex switch
        {
            EngineException { Kind: "gpu_memory" } => "显存不足，请关闭占用显卡的应用后继续。" + ex.Message,
            UnauthorizedAccessException => "没有写入权限，请选择可写的本地目录。" + ex.Message,
            _ => ex.Message
        };
        if (active == null) Inform("操作未完成", message);
        else Warn(message, (ex as EngineException)?.Kind);
        Status.Text = "操作未完成";
    }

    private RoutedEventHandler? remedy;

    private void Warn(string? message, string? kind = null)
    {
        (string? label, RoutedEventHandler? action) = kind switch
        {
            "draft" => ("打开草稿目录", (_, _) => RevealFolder(workspace.Drafts)),
            "source" => ("定位原片", Relink),
            "conflict" or "cache" => ("重新载入", Reload),
            "dependency" or "device" or "gpu_memory" => ("检查引擎", EnvironmentMenu),
            "input" or "preview" when active != null && !File.Exists(active.Input) &&
                File.Exists(Path.Combine(active.Output, "job.json")) => ("定位原片", Relink),
            "input" => ("生成设置", Configure),
            "disk_full" or "permission" or "io" => ("任务目录", Reveal),
            _ => ((string?)null, (RoutedEventHandler?)null)
        };
        remedy = action;
        RecoveryButton.Content = label;
        RecoveryButton.Visibility = ShowIf(action != null);
        Warning.Text = message;
        Warning.ToolTip = message;
        Banner.Visibility = ShowIf(!string.IsNullOrWhiteSpace(message));
        LayoutWave();
    }

    private void Recover(object sender, RoutedEventArgs e) => remedy?.Invoke(sender, e);

    private void Inform(string title, string body) =>
        Dialogs.Notice(this, title, body);

    private bool Confirm(string title, string body) =>
        Dialogs.Notice(this, title, body, title);

    private void UpdateControls()
    {
        if (ImportButton == null) return;
        LayoutWave();
        UpdateLibrary();
        ImportButton.IsEnabled = NewButton.IsEnabled = !busy && Ready;
        AttachButton.IsEnabled = WelcomeOpen.IsEnabled = !busy;
        OpenJobFolder.IsEnabled = active != null && !busy;
        TaskButton.IsEnabled = !busy;
        Projects.IsEnabled = TaskFind.IsEnabled = !busy;
        EngineButton.IsEnabled = WelcomeButton.IsEnabled = !busy && !checkingEngine;
        Welcome.Visibility = ShowIf(active == null);
        ProjectArea.Visibility = ProjectHeader.Visibility = DetailsButton.Visibility = ShowIf(active != null);
        HeaderActions.Visibility = ShowIf(!expanded && active != null);
        if (active == null) return;
        LastDelivery.IsEnabled = active.LastExport != null;
        RecoveryButton.IsEnabled = !busy && !active.IsBusy;
        bool pending = Dirty || TimePending;
        SaveButton.IsEnabled = Editable && pending;
        ExportButton.IsEnabled = CanExport && !busy;
        GenerateButton.IsEnabled = !busy && Ready && !active.IsRunning && !active.NeedsRecovery;
        GenerateIcon.Content = FindResource(active.State == "queued" ? "Icon.Close" : "Icon.Spark");
        GenerateButton.ToolTip = active.NeedsRecovery ? "先恢复工作稿，再生成" :
            checkingEngine ? "正在检查本地引擎" : !Ready ? "点击左下角的引擎状态准备本地资源" : active.State switch
            {
                "queued" => "移出队列，恢复排队前的状态",
                "running" => "生成中，可在进度栏停止并保留进度",
                "stopping" => "正在停止，已完成的片段将保留",
                "failed" or "interrupted" => "按上次的处理目标继续，复用已完成的片段",
                _ => "生成成片，自动复用可用片段"
            };
        ModeButton.IsEnabled = GenerateButton.IsEnabled && !active.IsBusy;
        SettingsButton.IsEnabled = !busy && !active.IsBusy;
        JumpButton.IsEnabled = !busy;
        DetailsButton.IsEnabled = !busy;
        Inspector.IsEnabled = EvidenceBox.IsEnabled = Editable;
        Track.CanEdit = Editable && current != null;
        UpdateHistory();
        GenerateLabel.Text = active.NeedsRecovery ? "生成成片" : active.State switch
        {
            "queued" => "取消排队",
            "running" => "生成中",
            "stopping" => "停止中",
            "failed" or "interrupted" => "继续生成",
            _ when pending || active.State is "edited" => "更新成片",
            _ when running != null => "加入队列",
            "mux" => "重新生成",
            _ => "生成成片"
        };
        Dubbed.IsEnabled = CanHear;
        Dubbed.Content = document?.Stage == "align" ? "人声" : "配音";
        Dubbed.ToolTip = CanHear ? (document?.Stage == "align" ? "预听未混音的中文人声" : "切换到中文成片")
            : "生成配音预览或成片后可用";
        bool primary = !CanExport && Ready && !active.IsBusy && !active.NeedsRecovery;
        GenerateGroup.Background = BrushAt(primary ? "Command" : "Raised");
        GenerateGroup.BorderBrush = BrushAt(primary ? "Command" : "Edge");
        GenerateButton.Foreground = BrushAt(!GenerateButton.IsEnabled ? "Disabled" : primary ? "OnCommand" : "Text");
        ModeButton.Foreground = ModeButton.IsEnabled ? GenerateButton.Foreground : BrushAt("Disabled");
        ExportButton.Style = (Style)FindResource(CanExport ? "Delivery" : typeof(Button));
        PlayDub.IsEnabled = CanHear;
        PlayDub.ToolTip = CanHear ? "听本句配音   Ctrl+2" : Dirty || active.State == "edited" ?
            "保存校订并更新配音后可试听" : "生成配音预览或成片后可试听";
        EmptyAction.IsEnabled = rows.Count > 0 || !busy && !active.IsBusy && !checkingEngine;
        ProjectStatus.Text = pending ? "校订中" : active.Status;
        ProjectFlag.Visibility = ShowIf(!expanded && ActualWidth >= 1120 && !active.IsBusy);
        ExportButton.ToolTip = CanExport ? "校验并导出成片与字幕   Ctrl+E" : active.NeedsRecovery ?
            "恢复工作稿后才能导出" : pending || active.State == "edited" ?
            "保存校订并更新成片后即可导出" : "生成成片后即可导出";
        ProjectStatus.Foreground = BrushAt(active.NeedsRecovery ? "Coral" : pending || active.State is "edited" or "interrupted" ? "Amber" :
            active.IsBusy ? "Info" : active.State == "failed" ? "Coral" : active.State == "ready" ? "Muted" : "Success");
        Original.ToolTip = active.Media.AudioStreams > 1 ? active.Media.AudioSummary : "切换至原片，保留播放位置";
        MediaDetails.Text = $"{Format.Clock(active.Media.Duration)}    ·    " +
            $"{active.Media.Width} × {active.Media.Height}    ·    {active.Media.Codec.ToUpperInvariant()}";
        DetailsButton.ToolTip = document?.RunSummary ?? "查看任务详情和各阶段用时";
        RefreshCounts();
    }

    private void UpdateLibrary()
    {
        bool filtering = TaskFind.Text.Length > 0;
        LibrarySearch.Visibility = ShowIf(projects.Count > 1 || filtering);
        TaskHint.Visibility = ShowIf(!filtering);
        ClearTaskFind.Visibility = ShowIf(filtering);
        TaskCount.Text = filtering ? $"{Projects.Items.Count} / {projects.Count}" : projects.Count.ToString();
        NoProjects.Visibility = ShowIf(Projects.Items.Count == 0);
        NoProjects.Text = filtering ? "没有匹配的任务" : "拖入视频，或打开已有任务";
    }

    private void FindProject(object sender, TextChangedEventArgs e)
    {
        if (!initialized) return;
        string query = TaskFind.Text.Trim();
        // A search changes the library view only. Selection may disappear
        // temporarily without closing the current document or its draft.
        Projects.Items.Filter = query.Length == 0 ? null :
            item => ((Project)item).Input.Contains(query, StringComparison.OrdinalIgnoreCase);
        if (active != null && Projects.Items.Contains(active)) Projects.SelectedItem = active;
        UpdateLibrary();
    }

    private void ClearProjectQuery(object sender, RoutedEventArgs e)
    {
        TaskFind.Clear();
        TaskFind.Focus();
    }

    private void OpenFirstResult()
    {
        if (Projects.Items.Count == 0) return;
        var first = (Project)Projects.Items[0];
        if (first != active) Projects.SelectedItem = first;
        else
        {
            DismissLibrary();
            if (Lines.IsVisible && Lines.HasItems) Lines.Focus();
            else PlayButton.Focus();
        }
    }

    private async void ProjectSelected(object sender, SelectionChangedEventArgs e)
    {
        if (!initialized || busy || Projects.SelectedItem is not Project p || p == active) return;
        await Guard(() => SelectProject(p));
    }

    private async Task SelectProject(Project? project, Document? opened = null)
    {
        TaskFind.Clear();
        if (active != null)
        {
            if (TimePending && !ReadTime() || !SaveDraft(leaving: true)) { Projects.SelectedItem = active; return; }
            active.Position = ReviewPosition;
            try { workspace.Save(active); }
            catch { Projects.SelectedItem = active; throw; }
        }
        DismissLibrary();
        SetExpanded(false);
        playback?.Close();
        sourceLease?.Dispose();
        sourceLease = null;
        if (active != project) SetReading(false);
        active = project;
        InputTracks.ItemsSource = project?.Media.AudioStreams > 1 ? project.Media.TrackLabels() : null;
        PreparePreview();
        Projects.SelectedItem = project;
        if (project != null) Projects.ScrollIntoView(project);
        Warn(null);
        Bind(null);
        if (project == null)
        {
            playback?.Dispose();
            playback = null;
            Status.Text = "本地离线处理";
            return;
        }
        project.LastOpened = DateTime.Now;
        project.OpenError = null;
        TitleText.Text = project.Name;
        TaskButton.ToolTip = project.Input;
        TotalTime.Text = "/ " + project.Duration;
        Find.Clear();
        AllTab.IsChecked = true;
        bool existing = project.Revision != null || project.HasDraft ||
            project.State is "translate" or "align" or "edited" or "mux";
        try
        {
            bool load = !project.IsBusy && Directory.Exists(Path.Combine(project.Output, "runs"));
            sourceLease = await project.HoldSource(load && opened == null);
            if (opened != null || load)
            {
                Status.Text = "正在核对稿件与成片…";
                var doc = opened ?? await engine.Open(project);
                if (active != project) return;
                if (project.State is not ("failed" or "interrupted")) project.State = project.Edition(doc);
                Bind(doc);
            }
            else if (existing && !project.IsBusy)
                throw new IOException($"未找到任务的运行记录。请检查磁盘或还原工作目录。{project.Output}");
        }
        catch (EngineException ex) when (ex.Kind == "cache" && !existing && project.State is "interrupted" or "failed")
        {
            // The first run may stop between creating runs/ and committing its configuration.
            Warn(ex.Message);
        }
        catch (Exception ex)
        {
            sourceLease?.Dispose();
            sourceLease = null;
            project.OpenError = ex.Message;
            Bind(null);
            if (project.HasDraft && ex is InvalidDataException)
                Warn("本地草稿无法读取，原文件未更改。可在草稿目录检查文件后重新载入。", "draft");
            else Warn(project.OpenError, (ex as EngineException)?.Kind);
        }
        if (!project.NeedsRecovery && !string.IsNullOrEmpty(project.Error)) Warn(project.Error, project.ErrorKind);
        if (document == null)
        {
            workspace.Save(project);
            if (sourceLease != null) ShowPreview(false, project.Position);
            else
            {
                PreviewPoster.Source = null;
                PreviewLoading.Visibility = Visibility.Collapsed;
                Video.Visibility = Visibility.Hidden;
            }
            RefreshCounts();
        }
        Status.Text = project.NeedsRecovery ? "工作稿未载入，生成和交付已暂停" :
            project.IsBusy ? "任务执行期间，本项目暂时只读" :
            document == null ? project.State switch
            {
                "ready" => "素材已导入，可选择生成方式",
                "interrupted" => "任务可继续",
                _ => "请检查上方提示或任务详情"
            } :
            Dirty ? "已恢复未保存的本地草稿" : "本地工作稿已载入";
        if (preferences.Last != project.Id)
        {
            preferences = preferences with { Last = project.Id };
            if (!unreadableSettings) workspace.Settings = preferences;
        }
    }

    private async void WelcomeClick(object sender, RoutedEventArgs e)
    {
        if (!Ready) { EnvironmentMenu(sender, e); return; }
        await PickFiles();
    }

    private async void Import(object sender, RoutedEventArgs e) => await PickFiles();

    private async Task PickFiles()
    {
        if (!Ready || busy) return;
        var pick = new OpenFileDialog { Title = "选择本地英文讲解视频", Multiselect = true, Filter = Dialogs.VideoTypes };
        if (pick.ShowDialog(this) == true) await AddFiles(pick.FileNames);
    }

    private void OnDragOver(object sender, DragEventArgs e)
    {
        e.Effects = !busy && Ready && e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None;
        DropHint.Visibility = ShowIf(e.Effects == DragDropEffects.Copy);
        e.Handled = true;
    }

    private void OnDragLeave(object sender, DragEventArgs e) => DropHint.Visibility = Visibility.Collapsed;

    private async void OnDrop(object sender, DragEventArgs e)
    {
        DropHint.Visibility = Visibility.Collapsed;
        if (!busy && Ready && e.Data.GetData(DataFormats.FileDrop) is string[] files)
            await AddFiles(files);
    }

    internal Task AddFiles(string[] files) => Guard(async () =>
    {
        files = files.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        if (files.Length == 0) return;
        MediaInfo? preview = null;
        var prior = Status.Text;
        if (files.Length == 1)
        {
            if (!Workspace.IsLocal(files[0])) throw new InvalidDataException("请选择本机磁盘上的文件。");
            Status.Text = "正在读取素材信息和预览画面…";
            preview = await engine.Request<MediaInfo>(new { op = "probe", input = files[0] });
        }
        Status.Text = prior;
        var dialog = new ProjectDialog(files, preview) { Owner = this };
        if (dialog.Present() != true) return;
        var added = new List<Project>();
        var errors = new List<string>();
        foreach (var source in files)
        {
            try
            {
                if (!Workspace.IsLocal(source)) throw new InvalidDataException("请选择本机磁盘上的文件。");
                Status.Text = $"读取素材 {added.Count + errors.Count + 1} / {files.Length}    {Path.GetFileName(source)}";
                var media = preview ?? await engine.Request<MediaInfo>(new { op = "probe", input = source });
                string output = Path.Combine(Storage, Guid.NewGuid().ToString("N")[..16]);
                var project = new Project { Input = source, Output = output,
                    Media = media.SelectAudio(dialog.Options.AudioTrack), Options = dialog.Options };
                workspace.Save(project);
                projects.Insert(0, project);
                added.Add(project);
            }
            catch (Exception ex) { errors.Add($"{Path.GetFileName(source)}   {ex.Message}"); }
        }
        if (added.Count != 0)
        {
            LayoutRail();
            await SelectProject(added[0]);
            if (dialog.Generate)
                foreach (var p in added) Enqueue(p, dialog.Stop);
        }
        if (errors.Count > 0) Inform("部分素材未导入", string.Join("\n", errors));
    });

    private async void Attach(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        var picker = new OpenFolderDialog { Title = "选择含 job.json 的本地工作站任务目录" };
        if (picker.ShowDialog(this) != true) return;
        var folder = Path.GetFullPath(picker.FolderName);
        if (!Workspace.IsLocal(folder)) throw new InvalidDataException("请选择本机磁盘上的任务目录。");
        var known = projects.FirstOrDefault(p => string.Equals(p.Output, folder, StringComparison.OrdinalIgnoreCase));
        if (known != null) { await SelectProject(known); return; }
        var info = Workspace.Read<JobInfo>(Path.Combine(folder, "job.json"))
            ?? throw new InvalidDataException("目录里没有 job.json 记录。");
        if (info.Media is not { Valid: true }) throw new InvalidDataException("任务记录缺少有效的视频信息，请检查 job.json。");
        if (!Workspace.IsLocal(info.Input)) throw new InvalidDataException("只支持本地 Windows 任务。其他片源请用导入功能。");
        var doc = await engine.Open(new Project { Input = info.Input, Output = folder, Media = info.Media });
        var restored = new Project
        {
            Input = info.Input,
            Output = folder,
            Media = doc.Media,
            Options = doc.Options,
            State = doc.Stage,
            Revision = doc.Revision
        };
        workspace.Save(restored);
        projects.Insert(0, restored);
        LayoutRail();
        await SelectProject(restored, doc);
    });

    private sealed record JobInfo(string Input, MediaInfo Media);

    private async void Configure(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active is not { IsBusy: false } p) return;
        var edit = new ProjectDialog([p.Input], p.Media, p.Options, File.Exists(Path.Combine(p.Output, "job.json"))) { Owner = this };
        if (edit.Present() != true || edit.Options == p.Options) return;
        ApplyOptions(p, edit.Options);
        await Task.CompletedTask;
    });

    private void ChooseTrack(object sender, SelectionChangedEventArgs e)
    {
        if (binding || busy || !InputTracks.IsVisible || active is not { State: "ready", NeedsRecovery: false } p ||
            InputTracks.SelectedIndex < 0 || InputTracks.SelectedIndex == p.Media.AudioOrdinal) return;
        try
        {
            if (File.Exists(Path.Combine(p.Output, "job.json")))
                throw new EngineException("conflict", "任务已经开始，请重新载入后核对音轨。");
            bool resume = playback?.Playing == true;
            Warn(null);
            ApplyOptions(p, p.Options with { AudioTrack = InputTracks.SelectedIndex + 1 });
            if (resume) playback?.Play();
            UpdateControls();
        }
        catch (Exception ex)
        {
            InputTracks.SelectedIndex = p.Media.AudioOrdinal;
            Report(ex);
        }
    }

    private void ApplyOptions(Project p, Options options)
    {
        var original = (p.Options, p.State, p.Media);
        p.Media = p.Media.SelectAudio(options.AudioTrack);
        p.Options = options;
        if (document != null) p.State = p.Edition(document);
        try { workspace.Save(p); }
        catch
        {
            (p.Options, p.State, p.Media) = original;
            throw;
        }
        if (p.Media.AudioOrdinal != original.Media.AudioOrdinal)
        {
            ShowPreview(false, playback?.Position ?? 0);
            Status.Text = $"已选定讲解音轨    ·    {p.Media.AudioSummary}";
            return;
        }
        if (!CanHear && Dubbed.IsChecked == true) ShowPreview(false, playback?.Position ?? 0);
        Status.Text = CanHear ? "已恢复当前版本的生成设置" : "已保存生成设置，下次生成时生效";
    }

    private void Reveal(object sender, RoutedEventArgs e)
    {
        if (active != null) RevealFolder(active.Output);
    }

    private void RevealDelivery(object sender, RoutedEventArgs e)
    {
        if (active?.LastExport is not { } folder || !Workspace.IsLocal(folder) || !Directory.Exists(folder))
        {
            Warn("未找到上次交付目录，请检查是否已移动。");
            return;
        }
        RevealFolder(folder);
    }

    private void RevealFolder(string path)
    {
        if (!Directory.Exists(path)) { Status.Text = "任务目录将在首次生成时创建"; return; }
        try { Process.Start(new ProcessStartInfo(path) { UseShellExecute = true }); }
        catch (Exception ex) { Report(ex); }
    }

    private async void Reload(object sender, RoutedEventArgs e)
    {
        if (active is not { IsBusy: false }) return;
        await Guard(() => SelectProject(active));
    }

    private async void Relink(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active is not { IsBusy: false } p) return;
        var picker = new OpenFileDialog { Filter = Dialogs.VideoTypes, Title = "重新定位同一份原片" };
        bool created = File.Exists(Path.Combine(p.Output, "job.json"));
        if (!created && p.Media.SourceSha256 == null) { Warn("任务没有原片摘要，请重新导入。"); return; }
        if (picker.ShowDialog(this) != true || !Workspace.IsLocal(picker.FileName)) return;
        var media = await engine.Request<MediaInfo>(new { op = "probe", input = picker.FileName, output = created ? p.Output : null });
        if (p.Media.SourceSha256 is string known && media.SourceSha256 != known)
            throw new EngineException("source", "文件与导入时不同，请选择同一份原片。");
        string previous = p.Input;
        p.Input = picker.FileName;
        try { workspace.Save(p); }
        catch { p.Input = previous; throw; }
        p.RefreshName();
        await SelectProject(p);
    });

    private async void Forget(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active is not { IsBusy: false } p) return;
        if (TimePending || Dirty || p.HasDraft) { Warn("请先保存或还原校订，避免丢失草稿。"); return; }
        if (!Confirm("从任务库移除", $"仅移除“{p.Name}”的任务库记录。原片、字幕和工作目录会保留。\n{p.Output}")) return;
        var other = projects.FirstOrDefault(item => item != p);
        await SelectProject(other);
        if (active == p) return;
        workspace.Forget(p);
        projects.Remove(p);
        LayoutRail();
    });

    private void UpdateTaskMenu(object sender, RoutedEventArgs e)
    {
        JobLocation.IsEnabled = active != null && Directory.Exists(active.Output);
        ReopenTask.IsEnabled = RemoveTask.IsEnabled = active is { IsBusy: false };
        LocateSource.IsEnabled = ReopenTask.IsEnabled && active != null &&
            (active.Media.SourceSha256 != null || File.Exists(Path.Combine(active.Output, "job.json")));
    }

    private void ShowMenu(object sender, RoutedEventArgs e)
    {
        if (sender is not Button { ContextMenu: { } menu } button) return;
        menu.PlacementTarget = button;
        menu.Placement = PlacementMode.Custom;
        menu.CustomPopupPlacementCallback = (popup, anchor, _) =>
        {
            double x = anchor.Width - popup.Width;
            if (button == TaskButton) x /= 2;
            return [new(new Point(x, anchor.Height + 6), PopupPrimaryAxis.Horizontal),
                new(new Point(x, -popup.Height - 6), PopupPrimaryAxis.Horizontal)];
        };
        menu.IsOpen = true;
    }

    private void Dismiss(object sender, RoutedEventArgs e) => Warn(null);
    private void Minimize(object sender, RoutedEventArgs e) => WindowState = WindowState.Minimized;
    private void Maximize(object sender, RoutedEventArgs e) =>
        WindowState = WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;
    private void CloseWindow(object sender, RoutedEventArgs e) => Close();

    private bool overlayOpen;
    // Reserve a readable column and a viable monitor before docking the library.
    private bool Narrow => ActualWidth - LibraryWidth < Math.Max(960, (108 + 22 * preferences.ReadingSize) / .515);
    private double LibraryWidth => Math.Clamp(ActualWidth * .16, 224, 264);

    private void ToggleLibrary(object sender, RoutedEventArgs e)
    {
        if (expanded)
        {
            SetExpanded(false);
            if (RailPanel.IsVisible) return;
        }
        if (Narrow) overlayOpen = !overlayOpen;
        else preferences = preferences with { Library = RailPanel.Visibility != Visibility.Visible };
        LayoutRail();
        if (TaskFind.IsVisible) { TaskFind.Focus(); TaskFind.SelectAll(); }
        else if (Projects.IsVisible) Projects.Focus();
        else LibraryButton.Focus();
    }

    private void LayoutRail()
    {
        if (RailPanel == null) return;
        if (!Narrow) overlayOpen = false;
        bool show = !expanded && (Narrow ? overlayOpen : preferences.Library ?? (ActualWidth >= 1370 && projects.Count > 1));
        double width = LibraryWidth;
        RailPanel.Visibility = ShowIf(show);
        if (!show && TaskFind.Text.Length > 0) TaskFind.Clear();
        RailWidth.Width = new GridLength(show && !Narrow ? width : 0);
        Transcript.IsEnabled = EditorSplit.IsEnabled = TranscriptSplit.IsEnabled = !overlayOpen;
        CloseLibrary.Visibility = ShowIf(overlayOpen);
        if (overlayOpen) LayoutOverlay();
        else
        {
            RailPanel.Margin = default;
            RailPanel.Width = width;
        }
        BrandName.Visibility = ShowIf(ActualWidth >= 1030 || projects.Count == 0);
        LibraryButton.Visibility = ShowIf(!expanded);
        NewButton.Visibility = ShowIf(!expanded && !show && projects.Count > 0);
        LibraryButton.Background = show ? BrushAt("Raised") : Brushes.Transparent;
    }

    private void LayoutOverlay()
    {
        if (!overlayOpen) return;
        // The library can cover the text surface but not the native video HWND.
        RailPanel.Width = Transcript.ActualWidth > 0 ? Transcript.ActualWidth : 320;
        RailPanel.Margin = new Thickness(0, 0, 0, Transcript.Margin.Bottom);
    }

    private void DismissLibrary()
    {
        if (!overlayOpen) return;
        overlayOpen = false;
        LayoutRail();
    }

    private void ToggleWave(object sender, RoutedEventArgs e)
    {
        preferences = preferences with { Timeline = WavePanel.Visibility != Visibility.Visible };
        LayoutWave();
    }

    // Keep the reading column proportional. The editor needs enough room for a
    // known number of text lines, so its preferred height is in logical pixels.
    private void RestoreWidth()
    {
        double part = preferences.TranscriptShare is > 0 and < 1 ? preferences.TranscriptShare.Value : .515;
        TranscriptWidth.Width = new GridLength(part, GridUnitType.Star);
        PreviewWidth.Width = new GridLength(1 - part, GridUnitType.Star);
    }

    private void RememberSplit(object sender, RoutedEventArgs e)
    {
        if (e is DragCompletedEventArgs { Canceled: true } ||
            e is KeyEventArgs { Key: not (Key.Left or Key.Right or Key.Up or Key.Down) }) return;
        if (sender == TranscriptSplit)
        {
            double share = TranscriptWidth.Width.Value / (TranscriptWidth.Width.Value + PreviewWidth.Width.Value);
            preferences = preferences with { TranscriptShare = share };
        }
        else preferences = preferences with { EditorHeight = InspectorHeight.Height.Value };
    }

    private void ResetSplit(object sender, MouseButtonEventArgs e)
    {
        if (e.ChangedButton != MouseButton.Left) return;
        if (sender == TranscriptSplit)
        {
            preferences = preferences with { TranscriptShare = null };
            RestoreWidth();
        }
        else
        {
            preferences = preferences with { EditorHeight = null };
            LayoutWave();
        }
        e.Handled = true;
    }

    private void LayoutWave()
    {
        // WorkPanes can report its previous minimum while the window is shrinking.
        // Constrain the split to the space its parent actually has, before clipping.
        WaveToggle.Visibility = ShowIf(!expanded && active != null && rows.Count > 0);
        double room = ProjectArea.ActualHeight - (Banner.IsVisible ? Banner.ActualHeight : 0);
        if (room <= 0) return;
        bool fits = !expanded && rows.Count > 0 && room >= 440;
        bool folded = reading && !expanded && rows.Count > 0;
        bool stacked = room < 652 && !folded;
        bool visible = fits && (preferences.Timeline ?? room >= 526);
        double wave = !visible ? 0 : room < 652 ? 136 : Math.Clamp(room * .185, 144, 196);
        double below = stacked ? 0 : wave;
        PreviewHeight.MinHeight = Math.Clamp(room - below - 224, 132, 264) + below;
        InspectorHeight.MaxHeight = Math.Max(176, room - PreviewHeight.MinHeight - 1);
        InspectorHeight.MinHeight = Math.Min(210, InspectorHeight.MaxHeight);
        double standard = Math.Clamp(room * .28, 216, 292);
        InspectorHeight.Height = new GridLength(Math.Clamp(preferences.EditorHeight ?? standard,
            InspectorHeight.MinHeight, InspectorHeight.MaxHeight));
        WaveToggle.IsEnabled = fits;
        WaveToggle.ToolTip = !fits ? "增大窗口高度即可显示时间轴" : visible ? "收起时间轴   Ctrl+T" : "显示时间轴   Ctrl+T";
        WaveToggle.SetResourceReference(ForegroundProperty, !fits ? "Disabled" : visible ? "Accent" : "Muted");
        const double strip = 56;
        EditorPanel.VerticalAlignment = folded ? VerticalAlignment.Bottom : VerticalAlignment.Stretch;
        EditorPanel.Height = folded ? strip : double.NaN;
        EditorPanel.BorderThickness = new Thickness(0, folded ? 1 : 0, 0, 0);
        EditorSplit.Visibility = ShowIf(!expanded && rows.Count > 0 && !folded);
        Grid.SetRowSpan(ViewingPane, expanded || rows.Count == 0 || folded ? 3 : 1);
        ViewingPane.Margin = new Thickness(0, 0, 0, below + (folded ? strip : 0));
        // In a short window the waveform borrows space from the manuscript
        // only while editing. Folding the editor frees enough room under the picture.
        if (!visible && WavePanel.IsKeyboardFocusWithin)
            (WaveToggle.IsVisible && fits ? WaveToggle : PlayButton).Focus();
        WavePanel.Visibility = ShowIf(visible);
        Grid.SetColumn(WavePanel, stacked ? 0 : 2);
        Grid.SetRowSpan(WavePanel, stacked || folded ? 3 : 1);
        WavePanel.Height = wave;
        WavePanel.Margin = new Thickness(0, 0, 0, below > 0 && folded ? strip : 0);
        Transcript.Margin = new Thickness(0, 0, 0, stacked ? wave : 0);
        LayoutOverlay();
    }

    private void OnSizeChanged(object sender, SizeChangedEventArgs e)
    {
        if (RailWidth == null || EnglishText == null) return;
        LayoutRail();
        bool tight = ActualWidth < 940;

        ImportLabel.Visibility = ShowIf(ActualWidth >= 1130);
        LibraryLabel.Visibility = ShowIf(ActualWidth >= 950);
        SaveLabel.Visibility = ShowIf(ActualWidth >= 1350);
        ProjectFlag.Visibility = ShowIf(!expanded && ActualWidth >= 1120 && active?.IsBusy != true);
        MediaDetails.Visibility = ShowIf(ActualWidth >= 1260);
        DeviceLabel.Visibility = ShowIf(ActualWidth >= 1200);
        DetailsLabel.Visibility = ShowIf(!tight);
        UpdateViewingPane();
    }

    private void UpdateViewingPane()
    {
        if (Sound == null || ViewingPane == null) return;
        double width = ViewingPane.ActualWidth;
        double height = ViewingPane.ActualHeight;
        bool hours = active?.Media.Duration >= 3600000;
        double inset = expanded ? 0 : width < 490 || height < 290 ? 8 : width < 730 || height < 460 ? 12 : 16;
        VideoPanel.Padding = new Thickness(inset, inset, inset, 0);
        double bar = height < 310 ? 58 : height < 480 ? 66 : 72;
        TransportHeight.Height = new GridLength(bar);
        SeekBar.Height = bar == 58 ? 16 : 24;
        TransportBar.Margin = new Thickness(0, bar == 58 ? 13 : 20, 0, bar == 58 ? 1 : 4);
        double available = width - inset * 2;
        bool tight = available < 490;
        double segment = available < 408 ? 2 : tight ? 6 : 10;
        Original.Padding = Dubbed.Padding = new Thickness(segment, 4, segment, 4);
        ClockGroup.Orientation = available < (hours ? 888 : 750) ? Orientation.Vertical : Orientation.Horizontal;
        JumpButton.Margin = new Thickness(tight ? 1 : 11, 0, 0, 0);
        PreviewInfo.Margin = new Thickness(ClockGroup.Orientation == Orientation.Vertical ? 0 : 10, 0, 0, 0);
        PlayTime.FontSize = tight ? hours ? 11 : 12 : 14;
        Sound.Visibility = ShowIf(available >= 586);
        TotalTime.Visibility = ShowIf(available >= (hours ? 755 : 660));
        PrevCueButton.Visibility = NextCueButton.Visibility = ShowIf(available >= (hours ? 575 : 526) && rows.Count > 0);
    }

    private void LayoutTrack()
    {
        double width = WavePanel.ActualWidth;
        bool shortTrack = WavePanel.ActualHeight < 186;
        double side = width < 485 ? 10 : width < 620 ? 14 : 20;
        WavePanel.Padding = new Thickness(side, shortTrack ? 0 : 6, side, shortTrack ? 4 : 8);
        Track.Margin = new Thickness(0, shortTrack ? 0 : 8, 0, 0);
        FocusCueLabel.Visibility = ShowIf(width >= 484);
        WaveLegend.Visibility = ShowIf(width >= 585);
    }

    private void OnClosing(object? sender, CancelEventArgs e)
    {
        if (closing) return;
        if (busy) { e.Cancel = true; Status.Text = "当前操作完成后即可退出"; return; }
        if (!initialized) return;
        if (TimePending && !ReadTime()) { e.Cancel = true; return; }
        if (running != null)
        {
            e.Cancel = true;
            if (exitPending || !Confirm("停止并退出", "当前生成会停止，已完成的音频会保留。下次打开可继续本次任务。")) return;
            if (!SaveDraft(leaving: true)) return;
            if (running == null) { Dispatcher.InvokeAsync(Close); return; }
            exitPending = true;
            StopTask(this, new RoutedEventArgs());
            Status.Text = "正在保留已完成的片段，随后退出…";
            return;
        }
        if (!SaveDraft(leaving: true)) { e.Cancel = true; return; }
        try
        {
            if (active != null)
            {
                active.Position = ReviewPosition;
                workspace.Save(active);
            }
            if (!unreadableSettings) workspace.Settings = preferences with { Last = active?.Id, Volume = (int)Sound.Value };
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            if (!Confirm("未能保存任务状态或偏好", ex.Message + "\n工作稿和草稿单独保存。保留磁盘上的记录并退出？"))
            {
                e.Cancel = true;
                return;
            }
        }
        catch (Exception ex) { Report(ex); e.Cancel = true; return; }
        closing = true;
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        SystemParameters.StaticPropertyChanged -= AccessibilityChanged;
        elapsedTimer.Stop();
        draftTimer.Stop();
        CancelFrame();
        playback?.Dispose();
        sourceLease?.Dispose();
    }
}
