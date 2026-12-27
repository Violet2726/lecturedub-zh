using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Threading;
using LectureDub;

// Runs the actual dialogs, local project store, queue, worker and delivery in a
// temporary workspace. The completed input job only supplies media and subtitles.
static partial class Program
{
    private static IEnumerable<T> Controls<T>(DependencyObject parent) where T : DependencyObject
    {
        foreach (object child in LogicalTreeHelper.GetChildren(parent))
        {
            if (child is not DependencyObject obj) continue;
            if (obj is T control) yield return control;
            foreach (var nested in Controls<T>(obj)) yield return nested;
        }
    }

    private static async Task<Dialogs> Panel(string title)
    {
        Dialogs? Find() => Application.Current.Windows.OfType<Dialogs>().FirstOrDefault(
            d => d.IsVisible && d.Title.StartsWith(title, StringComparison.Ordinal));
        await Wait(() => Find() != null, title);
        await Dispatcher.Yield(DispatcherPriority.Loaded);
        return Find()!;
    }

    private static TextBox Field(Dialogs panel, string name) =>
        Controls<TextBox>(panel).Single(c => AutomationProperties.GetName(c) == name);
    private static void Click(Button button) => button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    private static void Accept(Dialogs panel) => Click(Controls<Button>(panel).Single(b => b.IsDefault));

    private static async Task Workflow(Workspace store, string install, string job, string output)
    {
        using var header = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(job, "job.json")));
        var path = header.RootElement.GetProperty("input").GetString()!;
        var engine = new Engine(new Workspace(Workspace.Home), Path.GetFullPath(install));
        var media = await engine.Request<MediaInfo>(new { op = "probe", input = path });
        var completed = new Project { Input = path, Output = Path.GetFullPath(job), Media = media, State = "mux" };
        var original = await engine.Open(completed);
        Require(original.Stage == "mux", "a preexisting verified delivery");
        completed.Options = original.Options;
        store.Save(completed);
        store.Settings = new Preferences(Volume: 0);
        var win = new MainWindow(store, engine) { ShowActivated = false, Width = 1340, Height = 878 };
        win.Show();
        await Wait(() => win.ExportButton.IsEnabled && win.ImportButton.IsEnabled, "open before import");
        Task import = win.AddFiles([path]);
        var dialog = (ProjectDialog)await Panel("导入视频");
        var modes = Controls<RadioButton>(dialog).Where(r => r.GroupName == "mode").ToArray();
        Require(modes.Length == 4 && modes[0].IsChecked == true, "four import modes");
        foreach (var (index, stage) in new[] { (0, (string?)null), (1, "translate"), (2, "align"), (3, null) })
        {
            modes[index].IsChecked = true;
            Require(dialog.Stop == stage && dialog.Generate == (index != 3), "mode " + index);
        }
        Field(dialog, "英文原稿").Text = Path.Combine(job, "en.srt");
        Field(dialog, "中文定稿").Text = Path.Combine(job, "zh.srt");
        Click(Controls<Button>(dialog).Single(b => b.Content is string name && name.Contains("更多设置")));
        var dry = Controls<CheckBox>(dialog).Single(c => c.Content?.ToString()?.Contains("纯干声") == true);
        dry.IsChecked = true;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Capture(dialog, output, "create");
        Accept(dialog);
        await import;
        var p = (Project)win.Projects.SelectedItem;
        Require(p.Output != completed.Output && p.Options.NoSeparate && p.Options.English != null && p.Options.Chinese != null
            && !Directory.Exists(p.Output) && p.State == "ready", "import only does not start inference");

        var translate = win.ModeButton.ContextMenu!.Items.OfType<MenuItem>().First();
        void RunDraft() => translate.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        RunDraft();
        await Capture(win.Frame, output, "processing");
        await Wait(() => p.State == "running" && win.StopButton.IsEnabled && Directory.Exists(Path.Combine(p.Output, "runs")),
            "draft generation started");
        Console.WriteLine("Stopping at " + win.RunStage.Text + " / " + p.State);
        Click(win.StopButton);
        await Wait(() => !p.IsBusy && win.GenerateButton.IsEnabled, "control returned after stopping");
        Require(p.State == "interrupted", $"stop and retain progress ({p.State}, {p.Error})");
        await Capture(win.Frame, output, "stopped");
        Click(win.GenerateButton);
        await Wait(() => p.State == "running" && win.Projects.IsEnabled, "resume from controls");
        win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
        await Wait(() => win.Projects.IsEnabled && win.ExportButton.IsEnabled, "review a second job during rendering");
        if (p.State == "running")
        {
            var other = (Project)win.Projects.SelectedItem;
            RunDraft();
            Require(other.State == "queued", "second project is queued");
            Click(win.GenerateButton);
            Require(other.State == "mux" && win.ExportButton.IsEnabled, "withdraw queued job with its state intact");
        }
        await Wait(() => !p.IsBusy, "queue drained");
        Require(p.State == "translate", "requested stop point survived interruption: " + p.Error);
        win.Projects.SelectedItem = p;
        await Wait(() => win.Projects.IsEnabled && win.Lines.Items.Count > 1, "imported working subtitles available");
        Click(win.MarkButton);
        Click(win.MarkButton);
        win.DoneTab.IsChecked = true;
        Require(win.Lines.Items.Count == 2, "filter two reviewed sentences");
        win.Lines.SelectedIndex = 0;
        win.Track.FocusSelection();
        var zoom = win.FitButton.Content;
        string text = win.Chinese.Text + "（校订）";
        win.Chinese.Text = text;
        Click(win.SaveButton);
        await Wait(() => win.Projects.IsEnabled && !win.SaveButton.IsEnabled && p.State == "edited", "committed an actual text edit");
        Require(File.ReadAllText(Path.Combine(p.Output, "zh.srt")).Contains(text) &&
            Directory.GetFiles(Path.Combine(p.Output, "edits"), "*-zh.srt").Length == 1, "working text and original backup");
        Require(Equals(zoom, win.FitButton.Content), "saving text preserves the waveform scale");
        Require(win.Chinese.Text == text && ((ReviewRow)win.Lines.SelectedItem).Index == 1,
            "saving a revised line in the reviewed filter preserves the target");
        string pending = text + "待合并";
        win.Chinese.Text = pending;
        string workText = Path.Combine(p.Output, "zh.srt");
        File.AppendAllText(workText, "\n");
        var external = File.ReadAllBytes(workText);
        Click(win.SaveButton);
        await Wait(() => win.Projects.IsEnabled && win.RecoveryButton.IsVisible, "external conflict offers recovery");
        Require(File.ReadAllBytes(workText).SequenceEqual(external), "external version not overwritten");
        await Capture(win.Frame, output, "conflict");
        Click(win.RecoveryButton);
        await Wait(() => win.Projects.IsEnabled && win.Chinese.Text == text, "reloaded working edition");
        var archived = Directory.GetFiles(Path.Combine(store.Root, "Drafts"), "*.srt");
        Require(archived.Length == 1 && File.ReadAllText(archived[0]).Contains(pending), "conflicting draft preserved independently");
        win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
        await Wait(() => win.Projects.IsEnabled && win.ExportButton.IsEnabled, "return to finished job");
        async Task ToggleTrack()
        {
            _ = win.Dispatcher.InvokeAsync(() => Click(win.SettingsButton));
            var panel = await Panel("生成设置");
            var toggle = Controls<CheckBox>(panel).Single(c => c.Content?.ToString()?.Contains("原声音轨") == true);
            toggle.IsChecked = !toggle.IsChecked;
            Accept(panel);
            await Wait(() => win.Projects.IsEnabled, "saved output settings");
        }
        await ToggleTrack();
        Require(!win.ExportButton.IsEnabled && !win.Dubbed.IsEnabled, "changed settings cannot deliver stale media");
        await ToggleTrack();
        Require(win.ExportButton.IsEnabled && win.Dubbed.IsEnabled, "restoring verified options recovers delivery");
        _ = win.Dispatcher.InvokeAsync(() => Click(win.ExportButton));
        var cancel = await Panel("导出成片");
        Field(cancel, "保存到").Text = store.Root;
        Field(cancel, "新建交付文件夹名称").Text = "已取消";
        // Small deliveries can finish between two dispatcher polls. Subscribe before
        // closing the modal and send the real command on the next dispatcher turn.
        var visible = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        void OnCancelVisible(object sender, DependencyPropertyChangedEventArgs e)
        {
            if (win.CancelDelivery.IsVisible) visible.TrySetResult();
        }
        win.CancelDelivery.IsVisibleChanged += OnCancelVisible;
        Accept(cancel);
        await visible.Task.WaitAsync(TimeSpan.FromSeconds(30));
        win.CancelDelivery.IsVisibleChanged -= OnCancelVisible;
        Require(win.CancelDelivery.IsEnabled && win.CancelDelivery.IsVisible, "export can be interrupted");
        Click(win.CancelDelivery);
        await Wait(() => win.ExportButton.IsEnabled && !win.CancelDelivery.IsVisible, "export returned control");
        Require(win.Status.Text == "已取消操作" && ((Project)win.Projects.SelectedItem).LastExport == null,
            "cancelled export reported and no delivery recorded");
        Require(!Directory.Exists(Path.Combine(store.Root, "已取消")) && !Directory.EnumerateDirectories(store.Root, ".lecturedub-*").Any(),
            "cancelled export leaves no published or staging folder");
        _ = win.Dispatcher.InvokeAsync(() => Click(win.ExportButton));
        var deliver = await Panel("导出成片");
        Field(deliver, "保存到").Text = store.Root;
        Field(deliver, "新建交付文件夹名称").Text = "验收成片";
        Controls<CheckBox>(deliver).Single().IsChecked = true;
        await Capture(deliver, output, "export");
        Accept(deliver);
        var done = await Panel("成片已导出");
        await Capture(done, output, "delivered");
        done.Close();
        var folder = Path.Combine(store.Root, "验收成片");
        using var manifest = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(folder, "delivery.json")));
        var entries = manifest.RootElement.GetProperty("sha256").EnumerateObject().ToArray();
        Require(entries.Length == 4 && manifest.RootElement.GetProperty("ai_dub").GetBoolean(), "export manifest");
        foreach (var file in entries)
        {
            using var stream = File.OpenRead(Path.Combine(folder, file.Name));
            Require(Convert.ToHexStringLower(SHA256.HashData(stream)) == file.Value.GetString(), "verified " + file.Name);
        }
        await Wait(() => win.Projects.IsEnabled, "completed dialog released");
        win.Close();
        Require((await engine.Open(completed)).Revision == original.Revision, "source job untouched");
    }
}
