using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using Microsoft.Win32;

namespace LectureDub;

public partial class MainWindow
{
    private readonly List<(Project Project, string State, string? Stop)> queue = [];
    private bool exitPending;
    private readonly Stopwatch elapsed = new();
    private CancellationTokenSource? stopSource, deliverySource;
    private string? runningStage;
    private double sampledPeak;

    private void Generate(object sender, RoutedEventArgs e) =>
        Schedule(active?.State is "failed" or "interrupted" ? active.Stop : null);
    private void TranslateOnly(object sender, RoutedEventArgs e) => Schedule("translate");
    private void AlignOnly(object sender, RoutedEventArgs e) => Schedule("align");
    private void RenderAll(object sender, RoutedEventArgs e) => Schedule(null);

    private async void Schedule(string? stop) => await Guard(async () =>
    {
        if (active is not { IsRunning: false, NeedsRecovery: false } p || !Ready) return;
        int waiting = queue.FindIndex(item => item.Project == p);
        if (waiting >= 0)
        {
            var previous = queue[waiting];
            string? goal = p.Stop;
            p.State = previous.State;
            p.Stop = previous.Stop;
            try { workspace.Save(p); }
            catch
            {
                p.State = "queued";
                p.Stop = goal;
                throw;
            }
            queue.RemoveAt(waiting);
            if (document == null && File.Exists(Path.Combine(p.Output, "job.json"))) await SelectProject(p);
            UpdateElapsed();
            Status.Text = "已取消排队，原任务状态已恢复";
            return;
        }
        if (!await SaveChanges()) return;
        Enqueue(p, stop);
    });

    private void Enqueue(Project project, string? stop)
    {
        if (project.IsBusy) return;
        var previous = (project, project.State, project.Stop);
        project.Stop = stop;
        project.State = "queued";
        try { workspace.Save(project); }
        catch
        {
            project.State = previous.State;
            project.Stop = previous.Stop;
            throw;
        }
        queue.Add(previous);
        UpdateElapsed();
        if (running == null) _ = ProcessQueue();
        UpdateControls();
    }

    private void UpdateElapsed()
    {
        if (running == null) return;
        string queued = queue.Count > 0 ? $"    ·    排队 {queue.Count}" : "";
        RunTime.Text = $"已用 {Format.Clock(elapsed.ElapsedMilliseconds)}" +
            (sampledPeak > 0 ? $"    ·    峰值 {sampledPeak:0} MiB" : "") + queued;
    }

    private void ShowProgress(Project project, EngineEvent ev)
    {
        if (project != running || project.State == "stopping") return;
        if (ev.Event == "stage")
        {
            Progress.IsIndeterminate = true;
            runningStage = ev.Label + (ev.Device == "cuda" ? "   ·   GPU" : ev.Device == "cpu" ? "   ·   CPU" : "");
            RunStage.Text = runningStage;
        }
        if (ev.Event == "progress" && ev.Total > 0)
        {
            Progress.IsIndeterminate = false;
            Progress.Value = 100d * ev.Current / ev.Total;
            RunStage.Text = $"{runningStage}    {ev.Current} / {ev.Total}    {Progress.Value:0}%";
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
            var project = running = queue[0].Project;
            queue.RemoveAt(0);
            project.Error = project.ErrorKind = null;
            project.State = "running";
            RunName.Text = project.Name;
            RunName.ToolTip = project.Input;
            RunCard.Visibility = Visibility.Visible;
            RunStage.Text = runningStage = "正在核对输入文件…";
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
                    project.Position = current?.Value.Start ?? playback?.Position ?? project.Position;
                    Status.Text = "正在本地生成。可以切换到其他任务继续校对。";
                }
                workspace.Save(project);
                UpdateControls();
                var progress = new Progress<EngineEvent>(ev => ShowProgress(project, ev));
                var result = await engine.Run(project, progress, stopSource.Token);
                if (closing) return;
                project.State = result.Stage;
                project.Revision = result.Revision;
                if (active == project)
                {
                    // The operator can browse this transcript or scrub the source while a job runs.
                    project.Position = current?.Value.Start ?? playback?.Position ?? project.Position;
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
                Warn(project.Error, project.ErrorKind);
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

    private void StopDelivery(object sender, RoutedEventArgs e)
    {
        CancelDelivery.IsEnabled = false;
        Status.Text = "正在取消并清理本次未发布的副本…";
        deliverySource?.Cancel();
    }

    private async void Export(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (!CanExport || active == null || document == null) return;
        var p = active;
        var dest = Dialogs.Delivery(this, p, rows.Count(r => r.NeedsReview));
        if (dest == null) return;
        using var cancel = new CancellationTokenSource();
        deliverySource = cancel;
        CancelDelivery.IsEnabled = true;
        CancelDelivery.Visibility = Visibility.Visible;
        Status.Text = "正在校验成片、字幕及导出副本…";
        var progress = new Progress<EngineEvent>(ev =>
        {
            if (deliverySource != cancel || cancel.IsCancellationRequested) return;
            Activity.IsIndeterminate = ev.Total <= 0;
            if (ev.Total > 0) Activity.Value = 100d * ev.Current / ev.Total;
            Status.Text = ev.Total > 0 ? $"{ev.Label}    ·    已复制 {Activity.Value:0}%" : ev.Label;
        });
        try
        {
            await engine.Request<JsonElement>(new
            {
                op = "deliver",
                p.Output,
                document.Revision,
                destination = dest.Value.Folder,
                voice = dest.Value.Voice
            }, progress, cancel.Token);
        }
        finally
        {
            deliverySource = null;
            CancelDelivery.Visibility = Visibility.Collapsed;
        }
        p.LastExport = dest.Value.Folder;
        try { workspace.Save(p); }
        catch (Exception ex)
        {
            Inform("文件已导出，任务库记录未更新", p.LastExport + "\n" + ex.Message);
            return;
        }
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
        if (checkingEngine) return;
        var panel = new EnvironmentDialog(engine, workspace, health, Storage, running == null) { Owner = this };
        panel.ShowDialog();
        if (panel.Storage != Storage)
        {
            preferences = preferences with { Storage = panel.Storage };
            if (!unreadableSettings) workspace.Settings = preferences;
        }
        if (panel.Verified != null || health == null) await RefreshHealth(panel.Verified);
        if (Ready && active == null && projects.Count > 0) await SelectProject(projects[0]);
    });
}
