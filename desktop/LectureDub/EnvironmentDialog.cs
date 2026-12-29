using Microsoft.Win32;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace LectureDub;

internal sealed class EnvironmentDialog : Dialogs
{
    private readonly Engine engine;
    private readonly Workspace workspace;
    private readonly TextBlock summary, message;
    private readonly Button showMissing, offline;
    private readonly TextBox missing;
    private readonly ProgressBar progress = new() { IsIndeterminate = true, Margin = new Thickness(0, 12, 0, 10), Visibility = Visibility.Collapsed };
    private readonly StackPanel tools = new() { Orientation = Orientation.Horizontal, Margin = new Thickness(-8, 8, 0, 0) };
    private bool processing;
    private readonly Button stop;
    private Process? installer;
    private bool cancelled;
    private CancellationTokenSource? verification;
    public string Storage { get; private set; }
    public bool InstallationAttempted { get; private set; }
    public Health? Verified { get; private set; }

    public EnvironmentDialog(Engine engine, Workspace workspace, Health? status, string storage, bool available)
        : base("本地引擎与存储", "完成", 645, "Gear")
    {
        this.engine = engine;
        this.workspace = workspace;
        Storage = storage;
        summary = Text("", "Sub", 13);
        message = Text("", "Sub", 15, true);
        message.MaxHeight = 72;
        System.Windows.Automation.AutomationProperties.SetLiveSetting(message, System.Windows.Automation.AutomationLiveSetting.Polite);
        message.TextTrimming = TextTrimming.CharacterEllipsis;
        PanelFor(new StackPanel
        {
            Children =
            {
                message, progress, summary,
                Text("HTDemucs    ·    Whisper large-v2 INT8    ·    Hy-MT3 Q8    ·    VoxCPM2 Q8", "Muted", 13)
            }
        });
        showMissing = ActionButton("查看缺失项", "Flat");
        showMissing.Margin = new Thickness(0, 8, 0, 0);
        showMissing.HorizontalAlignment = HorizontalAlignment.Left;
        showMissing.Foreground = (Brush)FindResource("Amber");
        missing = new TextBox
        {
            Visibility = Visibility.Collapsed, IsReadOnly = true, TextWrapping = TextWrapping.Wrap,
            MaxHeight = 125, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, FontSize = 12
        };
        System.Windows.Automation.AutomationProperties.SetName(missing, "缺少的引擎资源");
        showMissing.Click += (_, _) =>
        {
            missing.Visibility = missing.Visibility == Visibility.Visible ? Visibility.Collapsed : Visibility.Visible;
            showMissing.Content = missing.Visibility == Visibility.Visible ? "收起缺失项" : "查看缺失项";
        };
        Body.Children.Add(showMissing);
        Body.Children.Add(missing);
        Section("引擎资源");
        Add(status is { Missing.Length: 0 }
            ? "完整校验会读取本机文件。若校验未通过，可重新导入离线资源。"
            : "请选择含 models、windows、wheelhouse 和 .tools 的离线资源目录。", "Sub", 13);
        string location = workspace.Runtime;
        string free = "";
        try
        {
            location = workspace.RuntimeLocation;
            var drive = new DriveInfo(Path.GetPathRoot(location)!);
            free = $"    ·    可用 {drive.AvailableFreeSpace / 1073741824d:N1} GiB";
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException)
        {
            free = "    ·    无法读取磁盘信息";
        }
        var storagePath = Add("引擎目录    " + location + free, "Muted", 13);
        storagePath.ToolTip = workspace.Runtime;
        if (status is not { Missing.Length: 0 })
            Add("首次安装建议预留 30 GB。仅点击联网准备并确认后才会下载。", "Muted", 12);
        offline = ActionButton("导入离线资源");
        var online = ActionButton("联网准备");
        var verify = ActionButton("完整校验");
        tools.Children.Add(offline);
        tools.Children.Add(verify);
        tools.Children.Add(online);
        Body.Children.Add(tools);
        tools.IsEnabled = available;
        ShowHealth(status);
        if (!available) message.Text = "正在生成，任务结束后可校验或修复引擎。";
        Section("任务存储");
        var root = FileField("新任务目录", null, storage);
        Add("新位置只影响后续导入。现有任务、原片和人工稿件保持原位。", "Muted", 12);
        stop = ActionButton("停止下载");
        stop.Visibility = Visibility.Collapsed;
        Actions.Children.Insert(0, stop);
        stop.Click += (_, _) =>
        {
            if (verification != null)
            {
                stop.IsEnabled = false;
                message.Text = "正在取消校验…";
                verification.Cancel();
            }
            else if (installer is { HasExited: false })
            {
                cancelled = true;
                try { installer.Kill(true); }
                catch (InvalidOperationException) { }
                catch (System.ComponentModel.Win32Exception ex)
                {
                    cancelled = false;
                    ShowError("无法停止下载。" + ex.Message);
                }
            }
        };
        Accept.Click += (_, _) =>
        {
            var dest = PathValue(root);
            try
            {
                if (!workspace.CanStoreJobs(dest))
                    throw new IOException("请使用引擎目录以外的本地磁盘目录。");
                Directory.CreateDirectory(dest);
                Storage = Path.GetFullPath(dest);
                DialogResult = true;
            }
            catch (Exception ex) { ShowError(ex.Message, root); }
        };
        verify.Click += async (_, _) => await PrepareAsync(null, false);
        offline.Click += async (_, _) =>
        {
            var pick = new OpenFolderDialog { Title = "选择含 models、windows 和 wheelhouse 的离线资源文件夹" };
            if (pick.ShowDialog(this) != true) return;
            if (!Workspace.IsLocal(pick.FolderName)) { ShowError("请选择本地磁盘上的离线包。"); return; }
            await PrepareAsync(pick.FolderName, false);
        };
        online.Click += async (_, _) =>
        {
            if (!Notice(this, "联网准备引擎", "将下载约 11 GB 的依赖与权重，校验后安装。已完整下载的资源会复用。\n\n本地课程和录音不会上传。",
                "开始下载")) return;
            await PrepareAsync(Path.Combine(workspace.Root, "Resources"), true);
        };
        Closing += (_, e) => e.Cancel = processing;
    }

    private void ShowHealth(Health? health)
    {
        missing.Visibility = Visibility.Collapsed;
        showMissing.Visibility = health is { Missing.Length: > 0 } ? Visibility.Visible : Visibility.Collapsed;
        showMissing.Content = "查看缺失项";
        bool ready = health is { Missing.Length: 0 };
        offline.SetResourceReference(StyleProperty, ready ? typeof(Button) : "Primary");
        Accept.SetResourceReference(StyleProperty, ready ? "Primary" : typeof(Button));
        if (health == null) { message.Text = "尚未检测到引擎"; return; }
        string gpu = health.Device;
        if (health.FreeMib is long free) gpu += $"    ·    空闲 {free:N0} MiB";
        summary.Text = $"LectureDub {health.Version}    ·    {gpu}";
        message.Foreground = (Brush)FindResource(!ready ? "Amber" : health.Verification == "quick" ? "Text" : "Success");
        message.Text = !ready ? health.Models.Length == 0 ? "请先准备本地引擎资源" :
            $"有 {health.Missing.Length} 项资源缺失或需要修复" : health.Verification switch
        {
            "tree" => "完整校验通过    ·    模型、字体和运行库目录均已核对",
            "files" => "已核对模型、字体和原生组件    ·    未登记完整目录摘要",
            _ => "本地资源已检测到    ·    快速检查"
        };
        missing.Text = string.Join(Environment.NewLine, health.Missing);
    }

    private async Task PrepareAsync(string? source, bool online)
    {
        if (processing) return;
        processing = true;
        // Cancelling a repeat check does not overturn the last completed
        // assessment. Starting an installation can change the files themselves.
        if (source != null)
        {
            InstallationAttempted = true;
            Verified = null;
        }
        cancelled = false;
        stop.IsEnabled = true;
        showMissing.IsEnabled = false;
        missing.Visibility = Visibility.Collapsed;
        showMissing.Content = "查看缺失项";
        stop.Content = "停止下载";
        Accept.IsEnabled = Back.IsEnabled = tools.IsEnabled = false;
        progress.IsIndeterminate = true;
        progress.Visibility = Visibility.Visible;
        message.Foreground = (Brush)FindResource("Accent");
        message.ToolTip = null;
        ShowError(null);
        try
        {
            if (source != null)
            {
                message.Text = "准备运行库…";
                var info = engine.StartInfo("scripts.windows");
                info.ArgumentList.Clear();
                info.Environment.Remove("PYTHONPATH");
                foreach (string arg in new[] { "-I", "-B", "-X", "utf8", "-u",
                    Path.Combine(engine.Code, "scripts", "windows.py"), workspace.Runtime,
                    online ? "--download" : "--offline", source })
                    info.ArgumentList.Add(arg);
                using var proc = Process.Start(info)!;
                installer = proc;
                using var messages = proc.StandardOutput;
                using var diagnostics = proc.StandardError;
                using var tree = ChildProcesses.Attach(proc);
                string detail = "";
                var errors = Engine.Drain(diagnostics);
                stop.Visibility = online ? Visibility.Visible : Visibility.Collapsed;
                // A slow initial download has its own cancellation and transfer
                // limits. Offline preparation must eventually release a stalled job.
                using var idle = new CancellationTokenSource();
                using var expire = idle.Token.Register(tree.Dispose);
                var limit = TimeSpan.FromMinutes(30);
                if (!online) idle.CancelAfter(limit);
                await foreach (var output in Engine.Messages(messages, idle.Token, 64 * 1024))
                {
                    string line = output.TrimEnd('\r');
                    if (line.Split(' ', 3) is ["核验资源", var step, _] &&
                        step.Split('/') is [var i, var n] && int.TryParse(i, out int current) &&
                        int.TryParse(n, out int total) && total > 0)
                    {
                        stop.Visibility = Visibility.Collapsed;
                        progress.IsIndeterminate = false;
                        progress.Value = 100d * (current - 1) / total;
                    }
                    else progress.IsIndeterminate = true;
                    if (!string.IsNullOrWhiteSpace(line))
                    {
                        detail = line;
                        message.Text = line.Length < 150 ? line : line[..150] + "…";
                    }
                    if (!stop.IsVisible) idle.CancelAfter(limit);
                }
                await proc.WaitForExitAsync(idle.Token);
                var error = await errors.WaitAsync(idle.Token);
                idle.Token.ThrowIfCancellationRequested();
                installer = null;
                if (cancelled) { message.Text = "下载已停止，可稍后继续。"; return; }
                if (proc.ExitCode != 0)
                {
                    string log = string.IsNullOrWhiteSpace(error) ? detail : error.Trim();
                    throw new IOException(log.Length < 380 ? log : log[^380..]);
                }
            }
            progress.IsIndeterminate = true;
            message.Text = "正在核对模型与运行库摘要…";
            using var cancel = new CancellationTokenSource();
            verification = cancel;
            stop.Content = "取消校验";
            stop.Visibility = Visibility.Visible;
            var updates = new Progress<EngineEvent>(ev =>
            {
                if (verification != cancel || cancel.IsCancellationRequested || ev.Total <= 0) return;
                message.Text = $"正在核对 {ev.Current}/{ev.Total}    ·    {ev.Label}";
                progress.IsIndeterminate = false;
                progress.Value = 100d * (ev.Current - 1) / ev.Total;
            });
            var result = await engine.Request<Health>(new { op = "health", verify = true }, updates, cancel.Token);
            Verified = result;
            ShowHealth(result);
        }
        catch (Exception ex) when (cancelled && ex is EngineException or IOException)
        {
            message.Text = "下载已停止，可稍后继续。";
        }
        catch (OperationCanceledException) when (installer != null)
        {
            message.Text = "资源准备长时间无进度，已停止。再次导入离线包可检查恢复记录。";
        }
        catch (OperationCanceledException) { message.Text = "已取消校验，未确认资源完整性。"; }
        catch (Exception ex) { ShowError(ex.Message); message.Text = "准备未完成。请检查磁盘空间和资源目录。"; }
        finally
        {
            installer = null;
            verification = null;
            progress.Visibility = stop.Visibility = Visibility.Collapsed;
            Accept.IsEnabled = Back.IsEnabled = tools.IsEnabled = showMissing.IsEnabled = true;
            processing = false;
        }
    }
}
