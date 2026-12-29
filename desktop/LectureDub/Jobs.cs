using System.Diagnostics;
using System.IO;
using System.Windows;
using Microsoft.Win32;

namespace LectureDub;

// Persist a transition before changing queue membership. A failed write must leave
// the retry goal, displayed state and actual pending work in agreement.
internal sealed class GenerationQueue(Workspace store)
{
    private readonly List<(Project Project, string State, string? Stop)> pending = [];
    public int Count => pending.Count;

    private void Transition(Project project, string state, string? stop)
    {
        var prior = (project.State, project.Stop);
        project.Stop = stop;
        project.State = state;
        try { store.Save(project); }
        catch
        {
            project.Stop = prior.Stop;
            project.State = prior.State;
            throw;
        }
    }

    public bool Enqueue(Project project, string? stop)
    {
        if (project.IsBusy || project.NeedsRecovery || project.HasDraft) return false;
        var previous = (project, project.State, project.Stop);
        Transition(project, "queued", stop);
        pending.Add(previous);
        return true;
    }

    public bool Withdraw(Project project)
    {
        int i = pending.FindIndex(item => item.Project == project);
        if (i < 0) return false;
        var prior = pending[i];
        Transition(project, prior.State, prior.Stop);
        pending.RemoveAt(i);
        return true;
    }

    public Project Take()
    {
        var project = pending[0].Project;
        var error = (project.Error, project.ErrorKind);
        project.Error = project.ErrorKind = null;
        try { Transition(project, "running", project.Stop); }
        catch
        {
            (project.Error, project.ErrorKind) = error;
            throw;
        }
        pending.RemoveAt(0);
        return project;
    }
}

public partial class MainWindow
{
    private readonly GenerationQueue queue;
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
        if (queue.Withdraw(p))
        {
            if (document == null && File.Exists(Path.Combine(p.Output, "job.json"))) await SelectProject(p);
            UpdateElapsed();
            Status.Text = "已取消排队，原任务状态已恢复";
            if (running == null && queue.Count > 0) _ = ProcessQueue();
            return;
        }
        if (!await SaveChanges()) return;
        Enqueue(p, stop);
    });

    private void Enqueue(Project project, string? stop)
    {
        if (!queue.Enqueue(project, stop)) return;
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
            Project project;
            try { project = running = queue.Take(); }
            catch (Exception ex)
            {
                Report(ex);
                Status.Text = "未能保存开始状态，队列已暂停。解除占用后可取消排队再启动。";
                UpdateControls();
                return;
            }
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
                    project.Position = ReviewPosition;
                    Status.Text = "正在本地生成。可以切换到其他任务继续校对。";
                }
                UpdateControls();
                var progress = new Progress<EngineEvent>(ev => ShowProgress(project, ev));
                var result = await engine.Run(project, progress, stopSource.Token);
                if (closing) return;
                project.State = result.Stage;
                project.Revision = result.Revision;
                if (active == project)
                {
                    // The operator can browse this transcript or scrub the source while a job runs.
                    project.Position = ReviewPosition;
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
            catch (Exception ex)
            {
                bool stopped = ex is OperationCanceledException;
                project.ErrorKind = (ex as EngineException)?.Kind;
                project.Error = !stopped ? ex.Message :
                    stopSource.IsCancellationRequested ? null : "生成意外中断。继续后将复用已校验的片段。";
                // Keep editing disabled until the engine has recovered a possible
                // interrupted switch and checked the previous edition again.
                if (active == project && project.Revision != null && !exitPending && !closing)
                {
                    try
                    {
                        var recovered = await engine.Open(project);
                        if (active == project && !closing) Bind(recovered);
                    }
                    catch (Exception open)
                    {
                        project.OpenError = open.Message;
                        project.ErrorKind = (open as EngineException)?.Kind;
                        if (active == project && !closing) Bind(null);
                    }
                }
                project.State = stopped ? "interrupted" : "failed";
            }
            finally
            {
                stopSource.Dispose();
                stopSource = null;
                elapsedTimer.Stop();
                elapsed.Stop();
            }
            if (closing) return;
            if (active == project && project.State is "interrupted" or "failed")
                Status.Text = CanExport ? "本次未完成，仍可导出上次核验通过的成片" :
                    project.State == "interrupted" ? "任务可继续" : "生成未完成。请查看任务详情。";
            string? issue = active == project ? project.OpenError ?? project.Error : null;
            string? storageDetail = null;
            try { workspace.Save(project); }
            catch (Exception ex)
            {
                string action = ex is RecordChanged ? "记录已在外部更改，请重新打开工作站核对。" :
                    "请检查文件占用、写入权限和磁盘空间。";
                string message = $"未能更新“{project.Name}”的任务库状态。{action}";
                issue = issue == null ? message : message + "\n" + issue;
                storageDetail = ex.Message;
                Status.Text = "任务库状态未保存";
            }
            if (issue != null)
            {
                Warn(issue, active == project ? project.ErrorKind : null);
                if (storageDetail != null) Warning.ToolTip = issue + "\n" + storageDetail;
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
        var dest = Dialogs.Delivery(this, p, rows);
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
            await engine.Deliver(p, document, dest.Value.Folder, dest.Value.Voice, progress, cancel.Token);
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
        panel.Present();
        if (panel.Storage != Storage)
        {
            var changed = preferences with { Storage = panel.Storage };
            if (!unreadableSettings) workspace.Settings = changed;
            preferences = changed;
        }
        if (panel.Verified != null || panel.InstallationAttempted || health == null) await RefreshHealth(panel.Verified);
        if (Ready && active == null && projects.Count > 0) await SelectProject(projects[0]);
    });
}
