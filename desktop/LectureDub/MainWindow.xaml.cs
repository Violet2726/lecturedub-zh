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
    private Preferences preferences = new();
    private Project? active, running;
    private Document? document;
    private Health? health;
    private Playback? playback;
    private bool busy, initialized, closing, binding;

    internal MainWindow(Workspace workspace, Engine engine)
    {
        this.workspace = workspace;
        this.engine = engine;
        InitializeComponent();
        Width = Math.Min(Width, SystemParameters.WorkArea.Width - 16);
        Height = Math.Min(Height, SystemParameters.WorkArea.Height - 16);
        StateChanged += (_,_) =>
        {
            bool large = WindowState == WindowState.Maximized;
            Frame.Margin = new Thickness(large ? 7 : 0);
            MaxButton.Content = large ? "\uE923" : "\uE922";
        };
        Projects.ItemsSource = projects;
        draftTimer.Tick += (_,_) => SaveDraft();
        elapsedTimer.Tick += (_,_) => UpdateElapsed();
        Track.Seek += SeekTo;
        Track.ZoomChanged += zoom => FitButton.Content = zoom < 1.01 ? "全片" : $"{zoom:0.#}×";
    }

    private static Visibility ShowIf(bool value) => value ? Visibility.Visible : Visibility.Collapsed;
    private Brush BrushAt(string name) => (Brush)FindResource(name);
    private bool Ready => health is { Missing.Length: 0 };
    private string Storage => preferences.Storage ?? workspace.DefaultStorage;
    private bool Editable => active is { IsBusy: false } && !busy && document != null;
    private bool CanHear => active?.State is "mux" or "align" && document?.Stage == active.State && !Dirty;
    private bool CanExport => CanHear && active?.State == "mux" && !TimePending;

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        await Guard(async () =>
        {
            var errors = new List<string>();
            try { preferences = workspace.Settings; }
            catch (Exception ex) when (ex is IOException or JsonException or InvalidDataException)
            {
                errors.Add("设置无法读取。已恢复默认显示。");
            }
            Sound.Value = Math.Clamp(preferences.Volume, 0, 100);
            var catalog = await Task.Run(() => workspace.Load(errors));
            foreach (var p in catalog) projects.Add(p);
            initialized = true;
            var first = projects.FirstOrDefault(p => p.Id == preferences.Last) ?? projects.FirstOrDefault();
            if (first == null) await RefreshHealth();
            else await Task.WhenAll(RefreshHealth(), SelectProject(first));
            if (errors.Count > 0) Inform("部分记录未能打开", string.Join("\n",errors));
        });
    }

    private async Task RefreshHealth(Health? verified = null)
    {
        Status.Text = "正在检查本地引擎…";
        try
        {
            health = verified ?? await engine.Request<Health>(new { op = "health" });
            EngineIndicator.Fill = BrushAt(Ready ? "Accent" : "Amber");
            EngineLabel.Text = Ready ? "本地引擎就绪" : "需要准备资源";
            DeviceLabel.Text = health.Device.Replace("NVIDIA GeForce ", "").Replace(" Laptop GPU", "");
            DeviceLabel.ToolTip = health.Device;
            WelcomeTitle.Text = Ready ? "开始一段新配音" : "准备本地配音引擎";
            WelcomeInfo.Text = Ready ? "拖入英文讲解视频，生成普通话配音和双语字幕。\n可先校对译稿，再生成声音与成片。" :
                "首次使用请从本地资源包导入推理库和模型。\n也可选择联网下载，准备完成后即可离线使用。";
            WelcomeButton.Content = Ready ? "选择视频" : "准备引擎";
            if (active == null || verified != null || !Ready)
                Status.Text = Ready ? (verified != null ? "本地资源校验通过" : "本地离线处理") : "缺少资源，请打开引擎设置。";
            UpdateControls();
        }
        catch
        {
            health = null;
            EngineIndicator.Fill = BrushAt("Coral");
            EngineLabel.Text = "引擎不可用";
            throw;
        }
    }

    private async Task Guard(Func<Task> action)
    {
        if (busy || closing) return;
        busy = true;
        UpdateControls();
        try { await action(); }
        catch (OperationCanceledException) { Status.Text = "已取消操作"; }
        catch (Exception ex) { Report(ex); }
        finally { busy = false; UpdateControls(); }
    }

    private void Report(Exception ex)
    {
        string message = ex switch
        {
            EngineException { Kind: "conflict" } => "检测到版本冲突。请核对两份稿件。" + ex.Message,
            UnauthorizedAccessException => "没有写入权限，请选择可写的本地目录。" + ex.Message,
            _ => ex.Message
        };
        if (active == null) Inform("操作未完成", message);
        else Warn(message);
        Status.Text = "操作未完成";
    }

    private void Warn(string? message)
    {
        Warning.Text = message;
        Warning.ToolTip = message;
        Banner.Visibility = ShowIf(!string.IsNullOrWhiteSpace(message));
    }

    private void Inform(string title, string body) =>
        MessageBox.Show(this, body, title, MessageBoxButton.OK, MessageBoxImage.Information);

    private bool Confirm(string title, string body) =>
        MessageBox.Show(this, body, title, MessageBoxButton.OKCancel, MessageBoxImage.Question,
            MessageBoxResult.Cancel) == MessageBoxResult.OK;

    private void UpdateControls()
    {
        if (ImportButton == null) return;
        TaskCount.Text = projects.Count.ToString();
        NoProjects.Visibility = ShowIf(projects.Count == 0);
        ImportButton.IsEnabled = !busy && Ready;
        Projects.IsEnabled = !busy;
        WelcomeButton.IsEnabled = !busy;
        Welcome.Visibility = ShowIf(active == null);
        ProjectArea.Visibility = ShowIf(active != null);
        if (active == null) return;
        SaveButton.IsEnabled = Editable && (Dirty || TimePending);
        ExportButton.IsEnabled = CanExport && !busy;
        GenerateButton.IsEnabled = !busy && Ready && !active.IsRunning;
        ModeButton.IsEnabled = GenerateButton.IsEnabled && !active.IsBusy;
        SettingsButton.IsEnabled = !busy && !active.IsBusy;
        DetailsButton.IsEnabled = !busy;
        Inspector.IsEnabled = Editable;
        GenerateLabel.Text = active.State switch
        {
            "queued" => "取消排队",
            "running" => "生成中",
            "stopping" => "停止中",
            "failed" or "interrupted" => "继续生成",
            _ when Dirty || active.State is "edited" => "更新成片",
            _ when running != null => "加入队列",
            _ => "生成成片"
        };
        Dubbed.IsEnabled = CanHear;
        Dubbed.Content = document?.Stage == "align" ? "中文人声" : "中文配音";
        PlayDub.IsEnabled = CanHear;
        EmptyAction.IsEnabled = !busy && !active.IsBusy && Ready;
        MediaDetails.Text = $"{active.Status}    ·    {Format.Clock(active.Media.Duration)}    ·    " +
            $"{active.Media.Width} × {active.Media.Height}    ·    {active.Media.Codec.ToUpperInvariant()}";
        MetricsText.Text = document?.Seconds is double sec
            ? $"上次用时 {sec:0.0} 秒    ·    RTF {sec * 1000 / active.Media.Duration:0.00}" +
              (document.PeakMib is double peak ? $"    ·    峰值 {peak:0} MiB" : "") : "";
        RefreshCounts();
    }

    private async void ProjectSelected(object sender, SelectionChangedEventArgs e)
    {
        if (!initialized || busy || Projects.SelectedItem is not Project p || p == active) return;
        await Guard(() => SelectProject(p));
    }

    private async Task SelectProject(Project? project)
    {
        if (active != null)
        {
            if (TimePending && !ReadTime() || !SaveDraft()) { Projects.SelectedItem = active; return; }
            active.Position = current?.Value.Start ?? playback?.Position ?? 0;
            workspace.Save(active);
        }
        SetExpanded(false);
        playback?.Close();
        active = project;
        Projects.SelectedItem = project;
        if (project != null) Projects.ScrollIntoView(project);
        Warn(null);
        Bind(null);
        if (project == null)
        {
            Status.Text = "本地离线处理";
            return;
        }
        project.LastOpened = DateTime.Now;
        if (preferences.Last != project.Id)
        {
            preferences = preferences with { Last = project.Id };
            workspace.Settings = preferences;
        }
        TitleText.Text = project.Name;
        TitleText.ToolTip = project.Input;
        TotalTime.Text = "/ " + project.Duration;
        Find.Clear();
        AllTab.IsChecked = true;
        if (!project.IsBusy && Directory.Exists(Path.Combine(project.Output, "runs")))
        {
            Status.Text = "正在核对稿件与成片…";
            try
            {
                var doc = await engine.Open(project);
                if (active != project) return;
                if (project.State is not ("failed" or "interrupted" or "edited") && !project.IsBusy)
                    project.State = doc.Stage;
                Bind(doc);
            }
            catch (Exception ex) { Warn(ex.Message); }
        }
        if (!string.IsNullOrEmpty(project.Error)) Warn(project.Error);
        if (document == null)
        {
            workspace.Save(project);
            ShowPreview(false, project.Position);
            RefreshCounts();
        }
        Status.Text = project.IsBusy ? "任务执行期间，本项目暂时只读" :
            Dirty ? "已恢复未保存的本地草稿" : "本地工作稿已载入";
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
        e.Handled = true;
    }

    private async void OnDrop(object sender, DragEventArgs e)
    {
        if (!busy && Ready && e.Data.GetData(DataFormats.FileDrop) is string[] files)
            await AddFiles(files);
    }

    private Task AddFiles(string[] files) => Guard(async () =>
    {
        var dialog = new ProjectDialog(files, null) { Owner = this };
        if (dialog.ShowDialog() != true) return;
        var added = new List<Project>();
        var errors = new List<string>();
        foreach (var source in files.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            try
            {
                if (!Workspace.IsLocal(source)) throw new InvalidDataException("请选择本机磁盘上的文件。");
                Status.Text = $"读取素材 {added.Count + errors.Count + 1} / {files.Length}    {Path.GetFileName(source)}";
                var media = await engine.Request<MediaInfo>(new { op = "probe", input = source });
                string output = Path.Combine(Storage, Guid.NewGuid().ToString("N")[..16]);
                var project = new Project { Input = source, Output = output, Media = media, Options = dialog.Options };
                workspace.Save(project);
                projects.Insert(0, project);
                added.Add(project);
            }
            catch (Exception ex) { errors.Add($"{Path.GetFileName(source)}   {ex.Message}"); }
        }
        if (added.Count != 0)
        {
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
        if (!Workspace.IsLocal(info.Input)) throw new InvalidDataException("只支持本地 Windows 任务。其他片源请用导入功能。");
        var doc = await engine.Open(new Project { Input = info.Input, Output = folder, Media = info.Media });
        var restored = new Project { Input = info.Input, Output = folder, Media = info.Media,
            Options = doc.Options, State = doc.Stage, Revision = doc.Revision };
        workspace.Save(restored);
        projects.Insert(0, restored);
        await SelectProject(restored);
    });

    private sealed record JobInfo(string Input, MediaInfo Media);

    private async void Configure(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active is not { IsBusy: false } p) return;
        var edit = new ProjectDialog([p.Input], p.Options, Directory.Exists(p.Output)) { Owner = this };
        if (edit.ShowDialog() != true || edit.Options == p.Options) return;
        p.Options = edit.Options;
        if (document != null)
        {
            p.State = "edited";
            ShowPreview(false, playback?.Position ?? 0);
        }
        workspace.Save(p);
        Status.Text = "已保存生成设置，更新成片后生效";
        await Task.CompletedTask;
    });

    private void Reveal(object sender, RoutedEventArgs e)
    {
        if (active != null) RevealFolder(active.Output);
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
        if (!File.Exists(Path.Combine(p.Output, "job.json"))) { Warn("首次生成后才能校验和重新定位原片。"); return; }
        if (picker.ShowDialog(this) != true || !Workspace.IsLocal(picker.FileName)) return;
        await engine.Request<MediaInfo>(new { op = "probe", input = picker.FileName, p.Output });
        p.Input = picker.FileName;
        p.RefreshName();
        workspace.Save(p);
        await SelectProject(p);
    });

    private async void Forget(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active is not { IsBusy: false } p) return;
        if (Dirty) { Warn("请先保存或还原校订，避免丢失草稿。"); return; }
        if (!Confirm("从任务库移除", $"仅移除“{p.Name}”的任务库记录。原片、字幕和工作目录会保留。\n{p.Output}")) return;
        var other = projects.FirstOrDefault(item => item != p);
        await SelectProject(other);
        workspace.Forget(p);
        projects.Remove(p);
    });

    private void ShowMenu(object sender, RoutedEventArgs e)
    {
        if (sender is not Button { ContextMenu: { } menu } button) return;
        menu.PlacementTarget = button;
        menu.Placement = PlacementMode.Bottom;
        menu.IsOpen = true;
    }

    private void Dismiss(object sender, RoutedEventArgs e) => Warn(null);
    private void Minimize(object sender, RoutedEventArgs e) => WindowState = WindowState.Minimized;
    private void Maximize(object sender, RoutedEventArgs e) =>
        WindowState = WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;
    private void CloseWindow(object sender, RoutedEventArgs e) => Close();

    private void OnSizeChanged(object sender, SizeChangedEventArgs e)
    {
        if (RailWidth == null || TimelineHeight == null || EnglishText == null) return;
        PreviewHeight.Height = new GridLength(ActualHeight < 790 ? .78 : 1.07, GridUnitType.Star);
        EnglishText.MaxHeight = ActualHeight < 790 ? 23 : ActualHeight < 900 ? 44 : 75;
        RailWidth.Width = new GridLength(ActualWidth < 1100 ? 175 : ActualWidth < 1350 ? 204 : 234);
        TimelineHeight.Height = new GridLength(ActualHeight < 790 ? 94 : 133);
        HeaderHeight.Height = new GridLength(ActualHeight < 790 ? 62 : 74);
        FindBox.MaxWidth = ActualWidth < 1200 ? 160 : 225;
        TotalTime.Visibility = Sound.Visibility = ShowIf(ActualWidth >= 1250);
    }

    private void OnClosing(object? sender, CancelEventArgs e)
    {
        if (!initialized || closing) return;
        if (busy) { e.Cancel = true; Status.Text = "当前操作完成后即可退出"; return; }
        if (TimePending && !ReadTime()) { e.Cancel = true; return; }
        if (running != null)
        {
            e.Cancel = true;
            if (exitPending || !Confirm("停止并退出","当前生成会停止，已完成的音频会保留。下次打开可继续本次任务。")) return;
            if (!SaveDraft()) return;
            exitPending = true;
            StopTask(this,new RoutedEventArgs());
            Status.Text = "正在保留已完成的片段，随后退出…";
            return;
        }
        if (!SaveDraft()) { e.Cancel = true; return; }
        try
        {
            if (active != null)
            {
                active.Position = current?.Value.Start ?? playback?.Position ?? 0;
                workspace.Save(active);
            }
            workspace.Settings = preferences with { Last = active?.Id, Volume = (int)Sound.Value };
        }
        catch (Exception ex) { Report(ex); e.Cancel = true; return; }
        closing = true;
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        elapsedTimer.Stop();
        draftTimer.Stop();
        playback?.Dispose();
    }
}
