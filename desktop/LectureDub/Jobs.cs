using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using Microsoft.Win32;

namespace LectureDub;

public partial class MainWindow
{
    private readonly List<Project> queue = [];
    private bool exitPending;
    private readonly Stopwatch elapsed = new();
    private CancellationTokenSource? stopSource;
    private string? runningStage;
    private double sampledPeak;

    private void Generate(object sender, RoutedEventArgs e) =>
        Schedule(active?.State is "failed" or "interrupted" ? active.Stop : null);
    private void TranslateOnly(object sender, RoutedEventArgs e) => Schedule("translate");
    private void AlignOnly(object sender, RoutedEventArgs e) => Schedule("align");
    private void RenderAll(object sender, RoutedEventArgs e) => Schedule(null);

    private async void Schedule(string? stop) => await Guard(async () =>
    {
        if (active is not { IsRunning: false } p || !Ready) return;
        if (queue.Remove(p))
        {
            p.State = p.BeforeQueue;
            workspace.Save(p);
            Status.Text = "已取消排队。";
            return;
        }
        if (!await SaveChanges()) return;
        Enqueue(p, stop);
    });

    private void Enqueue(Project project, string? stop)
    {
        if (project.IsBusy) return;
        project.Stop = stop;
        project.Error = project.ErrorKind = null;
        project.BeforeQueue = project.State;
        project.State = "queued";
        workspace.Save(project);
        queue.Add(project);
        if (running == null) _ = ProcessQueue();
        UpdateControls();
    }

    private void UpdateElapsed()
    {
        if (running == null) return;
        string queued = queue.Count > 0 ? $"    另有 {queue.Count} 项排队" : "";
        RunTime.Text = $"已用 {Format.Clock(elapsed.ElapsedMilliseconds)}" +
            (sampledPeak > 0 ? $"    {sampledPeak:0} MiB" : "") + queued;
    }

    private void ShowProgress(Project project, EngineEvent ev)
    {
        if (project != running || project.State == "stopping") return;
        if (ev.Event == "stage")
        {
            Progress.IsIndeterminate = true;
            runningStage = ev.Label;
            RunStage.Text = ev.Label + (ev.Device == "cuda" ? "   ·   GPU" : ev.Device == "cpu" ? "   ·   CPU" : "");
        }
        if (ev.Event == "progress" && ev.Total > 0)
        {
            Progress.IsIndeterminate = false;
            Progress.Value = 100d * ev.Current / ev.Total;
            RunStage.Text = $"{runningStage}   {ev.Current} / {ev.Total}";
        }
        if (ev.Event == "completed")
        {
            sampledPeak = Math.Max(sampledPeak, ev.PeakMib ?? 0);
            if (active == project) Status.Text = ev.Summary;
        }
    }

    private async Task ProcessQueue()
    {
        while (queue.Count > 0 && !closing)
        {
            var project = running = queue[0];
            queue.RemoveAt(0);
            project.State = "running";
            RunName.Text = project.Name;
            RunName.ToolTip = project.Input;
            RunCard.Visibility = Visibility.Visible;
            RunStage.Text = "正在核对输入文件…";
            Progress.IsIndeterminate = true;
            StopButton.IsEnabled = true;
            elapsed.Restart();
            sampledPeak = 0;
            UpdateElapsed();
            elapsedTimer.Start();
            stopSource = new CancellationTokenSource();
            try
            {
                if (active == project)
                {
                    Warn(null);
                    ShowPreview(false, playback?.Position ?? 0);
                    project.Position = current?.Value.Start ?? 0;
                    Status.Text = "正在本地生成。可以切换到其他任务继续校对。";
                }
                workspace.Save(project);
                UpdateControls();
                var progress = new Progress<EngineEvent>(ev => ShowProgress(project,ev));
                var result = await engine.Run(project, progress, stopSource.Token);
                if (closing) return;
                project.State = result.Stage;
                project.Revision = result.Revision;
                if (active == project)
                {
                    Bind(result);
                    string detail = result.Stages.FirstOrDefault(m => m.Stage == "tts")?.Summary ?? "";
                    Status.Text = result.Stage switch
                    {
                        "translate" => "译稿已生成。可先修订，再生成配音。",
                        "align" => "配音预览就绪。当前为单独的中文人声。  " + detail,
                        _ => "成片已生成。  " + detail
                    };
                }
            }
            catch (OperationCanceledException)
            {
                project.State = "interrupted";
                project.Error = "任务已停止。重新生成将从已校验的片段继续。";
            }
            catch (Exception ex)
            {
                project.State = "failed";
                project.ErrorKind = (ex as EngineException)?.Kind;
                project.Error = ex.Message;
            }
            finally
            {
                stopSource.Dispose();
                stopSource = null;
                elapsedTimer.Stop();
                elapsed.Stop();
            }
            if (closing) return;
            try { workspace.Save(project); }
            catch (Exception ex) { Report(ex); }
            if (project.Error != null && active == project)
            {
                Warn(project.Error);
                Status.Text = project.State == "interrupted" ? "任务可继续" : "生成未完成。请查看任务详情。";
            }
            running = null;
            if (exitPending)
            {
                exitPending = false;
                Close();
                if (closing) return;
            }
            RunCard.Visibility = Visibility.Collapsed;
            UpdateControls();
        }
    }

    private void StopTask(object sender, RoutedEventArgs e)
    {
        if (running == null || stopSource == null) return;
        StopButton.IsEnabled = false;
        running.State = "stopping";
        RunStage.Text = "正在停止…";
        stopSource.Cancel();
        UpdateControls();
    }

    private async void Export(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (!CanExport || active == null || document == null) return;
        var p = active;
        var dest = Dialogs.Delivery(this,p.Name,rows.Count(r => r.NeedsReview),p.LastExport);
        if (dest == null) return;
        Status.Text = "正在校验成片、字幕及导出副本…";
        await engine.Request<JsonElement>(new
        {
            op = "deliver", p.Output, document.Revision, destination = dest.Value.Folder, voice = dest.Value.Voice
        });
        p.LastExport = dest.Value.Folder;
        workspace.Save(p);
        Status.Text = "导出完成    " + p.LastExport;
        Warn(null);
        if (Dialogs.Delivered(this, p.LastExport)) RevealFolder(p.LastExport);
    });

    private void ShowDetails(object sender, RoutedEventArgs e)
    {
        if (active == null) return;
        Dialogs.Details(this, active, document);
    }

    private void Shortcuts(object sender, RoutedEventArgs e) => Dialogs.Shortcuts(this);

    private async void EnvironmentMenu(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        var panel = new EnvironmentDialog(engine, workspace, health, Storage, running == null) { Owner = this };
        panel.ShowDialog();
        if (panel.Storage != Storage)
        {
            preferences = preferences with { Storage = panel.Storage };
            workspace.Settings = preferences;
        }
        await RefreshHealth(panel.Verified ?? health);
        if (Ready && active == null && projects.Count > 0) await SelectProject(projects[0]);
    });
}
