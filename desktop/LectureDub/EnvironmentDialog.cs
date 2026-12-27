using Microsoft.Win32;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;

namespace LectureDub;

internal sealed class EnvironmentDialog : Dialogs
{
    private readonly Engine engine;
    private readonly Workspace workspace;
    private readonly TextBlock summary, message;
    private readonly ProgressBar progress = new() { IsIndeterminate = true, Margin = new Thickness(0,12,0,10), Visibility=Visibility.Collapsed };
    private readonly StackPanel tools = new() { Orientation = Orientation.Horizontal, Margin = new Thickness(-8,8,0,0) };
    private bool processing;
    private readonly Button stop;
    private Process? installer;
    private bool cancelled;
    public string Storage { get; private set; }
    public Health? Verified { get; private set; }

    public EnvironmentDialog(Engine engine, Workspace workspace, Health? status, string storage, bool available)
        : base("本地引擎与存储", "完成",645)
    {
        this.engine = engine;
        this.workspace = workspace;
        Storage = storage;
        summary = Add("", "Text", 15, true);
        Add("分离 HTDemucs    ·    识别 Whisper large-v2 INT8\n翻译 Hy-MT3 Q8    ·    配音 VoxCPM2 Q8", "Sub", 13);
        Add("Windows x64 版使用本地 NVIDIA CUDA，推理无需登录或联网。","Muted",13);
        Section("资源管理");
        Add("离线导入请选择完整资源目录。仅点击“联网准备”时，安装器才会从清单中的公开来源下载。下载和解压共建议预留 30 GB。","Sub",13);
        var offline = ActionButton("导入离线资源");
        var online = ActionButton("联网准备");
        var verify = ActionButton("完整校验");
        tools.Children.Add(offline);
        tools.Children.Add(online);
        tools.Children.Add(verify);
        Body.Children.Add(tools);
        tools.IsEnabled = available;
        Body.Children.Add(progress);
        message = Add("","Muted",12);
        message.MaxHeight=92;
        message.TextTrimming = TextTrimming.CharacterEllipsis;
        ShowHealth(status);
        if (!available) message.Text = "正在生成，请在任务结束后校验或修复运行库。";
        Section("任务存储");
        var root = FileField("新任务目录","",storage,true);
        Add("新位置只影响后续导入。现有任务、原片和人工稿件保持原位。","Muted",12);
        Add("引擎目录    " + workspace.Runtime,"Muted",12);
        stop = ActionButton("停止下载");
        stop.Visibility=Visibility.Collapsed;
        Actions.Children.Insert(0,stop);
        stop.Click += (_,_) =>
        {
            if (installer is { HasExited: false })
            {
                cancelled=true;
                try { installer.Kill(true); }
                catch (InvalidOperationException) { }
            }
        };
        Accept.Click += (_, _) =>
        {
            var dest=root.Text.Trim();
            try
            {
                if (!Workspace.IsLocal(dest) ||
                    Path.GetRelativePath(workspace.Runtime, dest).Split(Path.DirectorySeparatorChar)[0] is not ".." &&
                    Path.GetPathRoot(dest)?.Equals(Path.GetPathRoot(workspace.Runtime),StringComparison.OrdinalIgnoreCase) == true)
                    throw new IOException("请使用引擎目录以外的本地磁盘目录。");
                Directory.CreateDirectory(dest);
                Storage = Path.GetFullPath(dest);
                DialogResult=true;
            }
            catch(Exception ex){ ShowError(ex.Message); }
        };
        verify.Click += async (_,_) => await PrepareAsync(null,false);
        offline.Click += async (_,_) =>
        {
            var pick = new OpenFolderDialog { Title = "选择含 models、windows 和 wheelhouse 的离线资源文件夹" };
            if (pick.ShowDialog(this) != true) return;
            if (!Workspace.IsLocal(pick.FolderName)) { ShowError("请选择本地磁盘上的离线包。"); return; }
            await PrepareAsync(pick.FolderName,false);
        };
        online.Click += async (_,_) =>
        {
            if (MessageBox.Show(this,"将联网下载约 11 GB 的固定版本依赖与权重，校验后安装。本地课程或录音不会上传。\n已完整下载的资源将复用。",
                "联网准备引擎",MessageBoxButton.OKCancel,MessageBoxImage.Information,MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
            await PrepareAsync(Path.Combine(workspace.Root,"Resources"),true);
        };
        Closing += (_,e) => e.Cancel=processing;
    }

    private void ShowHealth(Health? health)
    {
        if (health == null) { summary.Text = "尚未检测到引擎"; return; }
        string gpu = health.Device;
        if (health.FreeMib is long free) gpu += $"    ·    空闲 {free:N0} MiB";
        summary.Text = $"LectureDub  {health.Version}    /    {gpu}";
        message.Text = health.Missing.Length == 0 ? "模型与本地组件已就绪" :
            "待准备    " + string.Join("、",health.Missing.Take(5)) +
            (health.Missing.Length > 5 ? $" 等 {health.Missing.Length} 项" : "");
        message.ToolTip = string.Join("\n", health.Missing);
    }

    private async Task PrepareAsync(string? source, bool online)
    {
        if (processing) return;
        processing = true;
        cancelled = false;
        Accept.IsEnabled = Back.IsEnabled = tools.IsEnabled = false;
        progress.Visibility = Visibility.Visible;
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
                using var tree = ChildProcesses.Attach(proc);
                string detail = "";
                var errors = proc.StandardError.ReadToEndAsync();
                stop.Visibility = online ? Visibility.Visible : Visibility.Collapsed;
                while (await proc.StandardOutput.ReadLineAsync() is { } line)
                {
                    if (line.StartsWith("核验资源", StringComparison.Ordinal)) stop.Visibility=Visibility.Collapsed;
                    if (!string.IsNullOrWhiteSpace(line))
                    {
                        detail=line;
                        message.Text = line.Length < 150 ? line : line[..150]+"…";
                    }
                }
                await proc.WaitForExitAsync();
                var error = await errors;
                installer = null;
                if (cancelled) { message.Text="下载已停止，可稍后继续。"; return; }
                if (proc.ExitCode != 0)
                {
                    string log = string.IsNullOrWhiteSpace(error) ? detail : error.Trim();
                    throw new IOException(log.Length < 380 ? log : log[^380..]);
                }
            }
            message.Text = "正在核对模型与运行库摘要…";
            var result = await engine.Request<Health>(new { op="health", verify=true });
            Verified = result;
            ShowHealth(result);
            if (result.Missing.Length == 0) message.Text="已核对模型和关键运行库，资源完整。";
        }
        catch (Exception ex) { ShowError(ex.Message); message.Text = "准备未完成。请检查磁盘空间和资源目录。"; }
        finally
        {
            installer=null;
            progress.Visibility=stop.Visibility=Visibility.Collapsed;
            Accept.IsEnabled = Back.IsEnabled = tools.IsEnabled = true;
            processing=false;
        }
    }
}
