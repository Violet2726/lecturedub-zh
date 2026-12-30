using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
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
        var engine = InstalledEngine(install);
        var media = await engine.Request<MediaInfo>(new { op = "probe", input = path });
        var completed = new Project { Input = path, Output = Path.GetFullPath(job), Media = media, State = "mux" };
        var original = await engine.Open(completed);
        Require(original.Stage == "mux", "a preexisting verified delivery");
        completed.Options = original.Options;
        store.Save(completed);
        var alternatePath = Path.Combine(completed.Output, "dubbed.mp4");
        var alternate = new Project
        {
            Input = alternatePath, Output = Path.Combine(store.Root, "alternate"), State = "running",
            Media = await engine.Request<MediaInfo>(new { op = "probe", input = alternatePath })
        };
        Directory.CreateDirectory(Path.Combine(alternate.Output, "runs"));
        store.Save(alternate);
        store.Settings = new Preferences(Last: completed.Id, Volume: 0);
        var win = new MainWindow(store, engine) { ShowActivated = false, Width = 1340, Height = 878 };
        win.Show();
        await Wait(() => win.ExportButton.IsEnabled && win.ImportButton.IsEnabled, "open before import");
        await Wait(() => !win.PreviewLoading.IsVisible && !win.Video.IsVisible &&
            win.PreviewPoster.Source != null && win.PreviewPoster.Source != completed.Poster, "paused opening frame from media");
        var priorFrame = win.PreviewPoster.Source;
        win.SeekBar.Value = original.Lines[1].Start + 1;
        Require(win.PreviewInfo.Text == "定位 #002" && win.PreviewPoster.Source == priorFrame,
            "pending target is not advertised as a decoded second cue");
        await Wait(() => win.PreviewInfo.Text == "成片 #002" && win.PreviewPoster.Source != null &&
            win.PreviewPoster.Source != priorFrame && !win.PreviewLoading.IsVisible, "label and new still agree");
        win.DoneTab.IsChecked = true;
        Require(win.EmptyList.IsVisible, "empty approval filter");
        win.AllTab.IsChecked = true;
        Require(win.Lines.SelectedIndex == 1 && win.SeekBar.Value == original.Lines[1].Start + 1,
            "leaving empty results preserves the reading position");
        Click(win.LibraryButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.TaskFind.IsVisible, "multi-project search visible");
        var chrome = (Border)System.Windows.Media.VisualTreeHelper.GetChild(win.Projects, 0);
        foreach (var action in new[] { (win.SettingsButton, "生成设置"), (win.ExportButton, "导出成片") })
        {
            _ = win.Dispatcher.InvokeAsync(() => Click(action.Item1));
            var modal = await Panel(action.Item2);
            Require(!win.Projects.IsEnabled && chrome.Background == win.Projects.Background &&
                ScrollViewer.GetCanContentScroll(win.Projects), "disabled list keeps themed chrome " + action.Item2);
            modal.Close();
            await Wait(() => win.Projects.IsEnabled, "library restored " + action.Item2);
            Require(win.TaskFind.IsKeyboardFocusWithin, "task search focus survives " + action.Item2);
        }
        string entryText = win.Chinese.Text;
        var entryTime = win.PlayTime.Text;
        win.TaskFind.Text = "no matching project";
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.NoProjects.IsVisible && win.Chinese.Text == entryText && win.PlayTime.Text == entryTime &&
            win.ExportButton.IsEnabled, "empty library search does not unload the editor");
        await Capture(win.RailPanel, output, "library-empty");
        win.Chinese.Text = entryText + "（校订）";
        win.TaskFind.Text = "DUBBED";
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Projects.Items.Count == 1 && win.Chinese.Text == entryText + "（校订）" && win.SaveButton.IsEnabled,
            "library search preserves a pending edit");
        Press(win.TaskFind, System.Windows.Input.Key.Enter);
        await Wait(() => win.Projects.IsEnabled && win.TitleText.Text == alternate.Name &&
            win.TaskFind.Text.Length == 0 && !win.ExportButton.IsEnabled, "explicit switch opens found task");
        Require(win.Projects.SelectedItem is Project { State: "interrupted", NeedsRecovery: false } &&
            win.GenerateButton.IsEnabled && win.EmptyAction.Content?.ToString() == "继续生成",
            "a first run stopped before its configuration is resumable");
        win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
        await Wait(() => win.Projects.IsEnabled && win.Chinese.Text == entryText + "（校订）",
            "returning to a filtered task restores its draft");
        Click(win.UndoLine);
        await Wait(() => win.ExportButton.IsEnabled && win.Chinese.Text == entryText, "verified project restored after lookup");
        Click(win.PlayButton);
        await Wait(() => CurrentPlayer(win)?.State == LibVLCSharp.Shared.VLCState.Playing, "library playback");
        await Capture(win, output, "library-tasks", win);
        Click(win.LibraryButton);
        // Identical language labels do not identify a lecturer. Test both the
        // interactive choice and the read-only state after a job has started.
        var multi = media with { AudioStreams = 2, AudioOrdinal = 0, AudioLanguage = "eng",
            AudioTracks = [new("eng", "Room", true, false, true), new("eng", "Lecturer", false, false, false)] };
        var sourceOptions = new ProjectDialog([path], multi) { Owner = win };
        _ = win.Dispatcher.InvokeAsync(() => sourceOptions.Present());
        await Panel("导入视频");
        var audio = Controls<ListBox>(sourceOptions).Single();
        Require(audio.SelectedIndex == 0 && audio.Items.Count == 2, "multi-track recommendation");
        audio.SelectedIndex = 1;
        Accept(sourceOptions);
        await Wait(() => !sourceOptions.IsVisible, "accepted source audio");
        var chosen = sourceOptions.Options.AudioTrack;
        var settings = new ProjectDialog([path], multi.SelectAudio(chosen), sourceOptions.Options, true) { Owner = win };
        Require(chosen == 2 && !Controls<ListBox>(settings).Any(), "chosen source is fixed for an existing project");
        settings.Close();
        Task import = win.AddFiles([path]);
        var dialog = (ProjectDialog)await Panel("导入视频");
        var modes = Controls<RadioButton>(dialog).Where(r => r.GroupName == "mode").ToArray();
        Require(modes.Length == 4 && modes[0].IsChecked == true, "four import modes");
        foreach (var (index, stage) in new[] { (0, (string?)null), (1, "translate"), (2, "align"), (3, null) })
        {
            modes[index].IsChecked = true;
            Require(dialog.Stop == stage && dialog.Generate == (index != 3), "mode " + index);
        }
        var english = Field(dialog, "英文原稿");
        var chinese = Field(dialog, "中文定稿");
        english.Text = "\"" + Path.Combine(job, "en.srt") + "\"";
        chinese.Text = path;
        Accept(dialog);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(dialog.IsVisible && chinese.Text == path && chinese.SelectedText == path && english.Text.StartsWith('"'),
            "wrong subtitle type stays editable without losing the other field");
        Require(chinese.HorizontalOffset + chinese.ViewportWidth >= chinese.ExtentWidth - 1, "invalid extension remains visible");
        var clear = Controls<Button>(dialog).Single(b => b.ToolTip?.ToString() == "清空中文定稿");
        await Capture(dialog, output, "input-error");
        Click(clear);
        Require(chinese.Text.Length == 0 && english.Text.StartsWith('"'), "clear just one optional path");
        chinese.Text = Path.Combine(job, "zh.srt");
        Click(Controls<Button>(dialog).Single(b => AutomationProperties.GetName(b) == "更多设置"));
        var dry = Controls<CheckBox>(dialog).Single(c => c.Content?.ToString()?.Contains("纯干声") == true);
        dry.Focus();
        dry.IsChecked = true;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Capture(dialog, output, "create");
        foreach (var name in new[] { "en.srt", "zh.srt" })
            Require(Controls<TextBlock>(dialog).Any(t => t.IsVisible && t.ActualWidth > 65 &&
                t.Inlines.FirstInline is System.Windows.Documents.Run run && run.Text == name),
                name + " visible before a long path");
        Accept(dialog);
        await import;
        var p = (Project)win.Projects.SelectedItem;
        Require(p.Output != completed.Output && p.Options.NoSeparate && p.Options.English != null && p.Options.Chinese != null
            && !Directory.Exists(p.Output) && p.State == "ready", "import only does not start inference");

        LibVLCSharp.Shared.MediaPlayer ActivePlayer() => CurrentPlayer(win)!;
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused && ActivePlayer().VoutCount > 0,
            "source preview ready before translation");
        async Task SourcePicture(string name)
        {
            Click(win.PlayButton);
            await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Playing, "preview " + name);
            await Capture(win, output, name, win);
        }
        Require(!win.EditorPanel.IsVisible && !win.TranscriptHeader.IsVisible &&
            !win.WavePanel.IsVisible && win.EmptyAction.IsEnabled, "only useful controls before translation");
        await Wait(() => win.StartPreview.IsVisible, "first-frame action available on imported material");
        int previewTime = media.Duration / 3;
        win.SeekBar.Value = previewTime;
        await Wait(() => Math.Abs(ActivePlayer().Time - Math.Max(0, previewTime - media.VideoShiftUs / 1000)) < 200,
            "scrub before the first transcript");
        Require(!win.StartPreview.IsVisible, "the start action is not shown at an interior seek");
        await SourcePicture("ready");
        var translate = win.ModeButton.ContextMenu!.Items.OfType<MenuItem>().First();
        void RunDraft() => translate.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        var runtime = engine.StartInfo("lecturedub_zh.studio").Environment["LECTUREDUB_ZH_HOME"]!;
        using (var engineLock = new FileStream(Path.Combine(runtime, "work", "dub.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.ReadWrite))
        {
            engineLock.Lock(0, 1);
            RunDraft();
            await Wait(() => win.StopButton.IsEnabled && win.RunStage.Text.Contains("等待"), "engine occupancy is visible");
            Require(!Directory.Exists(p.Output), "waiting for the engine cannot create a project");
            Click(win.StopButton);
            await Wait(() => !p.IsBusy && win.GenerateButton.IsEnabled, "cancel while waiting for the engine");
            Require(p.State == "interrupted" && !Directory.Exists(p.Output) && p.Stop == "translate",
                "waiting task remains resumable without an attempted publication");
        }
        RunDraft();
        await Capture(win, output, "processing");
        await Wait(() => p.State == "running" && win.StopButton.IsEnabled && Directory.Exists(Path.Combine(p.Output, "runs")),
            "draft generation started");
        string metadata = Path.Combine(store.Root, "Library", p.Id + ".json");
        using (File.OpenRead(metadata))
        {
            Click(win.StopButton);
            await Wait(() => !p.IsBusy && win.GenerateButton.IsEnabled, "stop with a locked task record");
            Require(p.State == "interrupted" && Workspace.Read<Project>(metadata)?.State == "running",
                "the catalog could not record the stop");
            Console.WriteLine("Stop feedback: " + win.Status.Text + " / " + win.Warning.Text);
            Require(win.Banner.IsVisible && win.Warning.Text.Contains("任务库") && win.Warning.Text.Contains(p.Name) &&
                win.Warning.Text.Contains("占用") && win.Warning.ToolTip?.ToString()?.Length > win.Warning.Text.Length,
                "a normal stop must not hide a catalog write failure");
        }
        Click(win.EmptyAction);
        await Wait(() => p.IsRunning && win.StopButton.IsEnabled, "resume after unlocking the catalog");
        Click(win.StopButton);
        await Wait(() => !p.IsBusy && win.GenerateButton.IsEnabled, "control returned after stopping");
        Require(p.State == "interrupted", $"stop and retain progress ({p.State}, {p.Error})");
        Require(win.EmptyAction.IsEnabled && win.EmptyAction.Content?.ToString() == "继续生成", "stopped job offers resume");
        Require(Workspace.Read<Project>(metadata) is { State: "interrupted", Stop: "translate", Error: null } &&
            !win.Banner.IsVisible, "explicit stop is resumable without reporting a failure");
        await SourcePicture("stopped");
        Click(win.EmptyAction);
        await Wait(() => p.State == "running" && win.Projects.IsEnabled, "resume from controls");
        win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
        await Wait(() => win.Projects.IsEnabled && win.ExportButton.IsEnabled, "review a second job during rendering");
        if (p.State == "running")
        {
            var other = (Project)win.Projects.SelectedItem;
            RunDraft();
            Require(other.State == "queued" && win.GenerateLabel.Text == "取消排队" &&
                win.GenerateIcon.Content == win.FindResource("Icon.Close") && !win.ModeButton.IsEnabled,
                "queued action withdraws the job instead of generating");
            Click(win.GenerateButton);
            Require(other.State == "mux" && win.ExportButton.IsEnabled, "withdraw queued job with its state intact");
        }
        await Wait(() => !p.IsBusy, "queue drained");
        Require(p.State == "translate", "requested stop point survived interruption: " + p.Error);
        win.Projects.SelectedItem = p;
        await Wait(() => win.Projects.IsEnabled && win.Lines.Items.Count > 1, "imported working subtitles available");
        var restored = (ReviewRow)win.Lines.SelectedItem;
        var timeline = win.Lines.Items.Cast<ReviewRow>().ToArray();
        int expected = Array.FindIndex(timeline, line => line.Value.End > p.Position);
        Console.WriteLine($"Returned to {p.Position} ms, caption {restored.Index} ({restored.TimeRange})");
        Require(p.Position >= previewTime - 200 && restored == timeline[Math.Max(0, expected)],
            "imported transcript follows the raw preview position");
        Require(win.EditorPanel.IsVisible && win.TranscriptHeader.IsVisible && win.WavePanel.IsVisible,
            "review panels return when the transcript is usable");
        win.Lines.Focus();
        Press(win.Lines, Key.F8);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.EvidenceBox.IsVisible && !win.EditTabs.IsVisible && win.Counts.IsVisible &&
            win.EvidenceSummary.Text.Contains(restored.Number) && !restored.Reviewed, "reading keeps current checks visible");
        Click(win.EvidenceBox);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.EditScroll.IsVisible && win.VoiceTab.IsChecked == true && win.Lines.SelectedItem == restored &&
            p.Checked.Count == 0, "inspecting automatic checks never approves a sentence");
        win.TextTab.IsChecked = true;
        // Block one cache read in the newly imported test job. A failed worker
        // must not make the editor adopt its uncommitted run or lose the draft.
        var verified = await engine.Open(p);
        string extracted = Path.Combine(p.Output, ".cache", "source.flac");
        using (File.Open(extracted, FileMode.Open, FileAccess.Read, FileShare.None))
        {
            RunDraft();
            using (File.OpenRead(metadata))
            {
                await Wait(() => p.State == "failed" && win.GenerateButton.IsEnabled, "failed extraction can be retried");
                Require(p.Error != null && win.Warning.Text.Contains("任务库") && win.Warning.Text.Contains(p.Error) &&
                    win.RecoveryButton.IsVisible, "catalog errors preserve the generation failure and its recovery action");
            }
            var after = await engine.Open(p);
            Require(after.Stage == "translate" && after.Edition == verified.Edition &&
                after.Revision == verified.Revision && p.ErrorKind == "permission" && !p.NeedsRecovery &&
                win.Lines.Items.Count == timeline.Length, "failed regeneration leaves verified manuscript editable");
        }
        RunDraft();
        await Wait(() => p.State == "translate" && win.Projects.IsEnabled, "resume after releasing the cache");
        var resumed = await engine.Open(p);
        Require(resumed.Edition != verified.Edition && resumed.Revision == verified.Revision &&
            resumed.Warning == "" && p.Error == null, "only a successful retry advances the edition");

        win.Lines.SelectedIndex = 0;
        using (File.OpenRead(metadata))
        {
            await win.ReviewLine();
            Require(win.Lines.SelectedIndex == 0 && p.Checked.Count == 0 && !timeline[0].Reviewed && win.Banner.IsVisible,
                "failed approval rolls back in memory");
            win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
            Require(win.Projects.SelectedItem == p && win.TitleText.Text == p.Name,
                "failed switch keeps the editor and library in sync");
        }
        win.UpdateLayout();
        double readingX = win.ReadingToggle.TranslatePoint(new Point(), win.EditorPanel).X;
        Click(win.MarkButton);
        Click(win.MarkButton);
        win.DoneTab.IsChecked = true;
        Require(win.Lines.Items.Count == 2, "filter two reviewed sentences");
        win.Lines.SelectedIndex = 0;
        win.UpdateLayout();
        Require(win.MarkText.Text == "已核对" &&
            Math.Abs(win.ReadingToggle.TranslatePoint(new Point(), win.EditorPanel).X - readingX) <= 1,
            "review state keeps adjacent actions in place");
        await win.ReviewLine();
        Require(win.Lines.SelectedIndex == 1 && win.Lines.Items.Count == 2 && p.Checked.Count == 2,
            "review shortcut advances without revoking a previous approval");
        Click(win.MarkButton);
        Require(win.Lines.Items.Count == 1 && p.Checked.Count == 1, "explicit unmark updates the reviewed filter");
        win.AllTab.IsChecked = true;
        win.Lines.SelectedIndex = 1;
        await win.ReviewLine();
        win.Lines.SelectedIndex = 0;
        await win.ReviewLine();
        Require(win.Lines.SelectedIndex == 2 && p.Checked.Count == 2,
            "continue skips previously reviewed cues without changing them");
        win.Lines.SelectedIndex = timeline.Length - 1;
        await win.ReviewLine();
        Require(win.Lines.SelectedIndex == 2 && p.Checked.Count == 3, "continue wraps to unfinished work in this filter");
        win.Lines.SelectedIndex = timeline.Length - 1;
        Click(win.MarkButton);
        win.DoneTab.IsChecked = true;
        Click(win.Counts);
        Require(win.AllTab.IsChecked == true && win.Lines.SelectedIndex == 2 && p.Checked.Count == 2,
            "jump to outstanding work without approving or changing the search");
        win.DoneTab.IsChecked = true;
        win.Lines.SelectedIndex = 0;
        win.Track.FocusSelection();
        var zoom = win.FitButton.Content;
        string text = win.Chinese.Text + "（校订）";
        win.Chinese.Text = text;
        Require(win.EvidenceSummary.Text.Contains("待保存") && !win.PlayDub.IsEnabled &&
            win.EvidenceSummary.Text.Contains("尚未检查"), "draft is distinct from evaluated and approved text");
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
        await Capture(win, output, "conflict");
        Click(win.RecoveryButton);
        await Wait(() => win.Projects.IsEnabled && win.Chinese.Text == text, "reloaded working edition");
        var archived = Directory.GetFiles(Path.Combine(store.Root, "Drafts"), "*.srt");
        Require(archived.Length == 1 && File.ReadAllText(archived[0]).Contains(pending), "conflicting draft preserved independently");
        win.Projects.SelectedItem = win.Projects.Items.Cast<Project>().Single(item => item.Output == completed.Output);
        await Wait(() => win.Projects.IsEnabled && win.ExportButton.IsEnabled, "return to finished job");
        async Task Inspect(Button button, string title, string name)
        {
            _ = win.Dispatcher.InvokeAsync(() => Click(button));
            var panel = await Panel(title);
            await Capture(panel, output, name);
            panel.MaxHeight = 425;
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            var submit = Controls<Button>(panel).First(b => b.IsDefault);
            Require(submit.TranslatePoint(new Point(0, submit.ActualHeight), panel).Y <= panel.ActualHeight,
                "footer remains visible at reduced height " + title);
            panel.Close();
            await Wait(() => win.Projects.IsEnabled, "closed " + title);
        }
        foreach (var (button, name) in new[] { (win.TaskButton, "task-menu"), (win.ModeButton, "mode-menu") })
        {
            Click(button);
            var menu = button.ContextMenu!;
            await Wait(() => menu.IsOpen && menu.ActualWidth > 0, name);
            await Capture(menu, output, name);
            menu.IsOpen = false;
        }
        await Inspect(win.DetailsButton, "任务详情", "details");
        await Inspect(win.HelpButton, "键盘操作", "shortcuts");
        win.Lines.SelectedIndex = Array.FindIndex(original.Lines, line => line.Sources.Length > 0);
        await Inspect(win.EnglishEdit, "修订英文原稿", "english");
        win.VoiceTab.IsChecked = true;
        await Inspect(win.ReadingButton, "第 ", "reading");
        win.TextTab.IsChecked = true;
        Click(win.AppearanceButton);
        await Inspect(win.SettingsButton, "生成设置", "settings-light");
        Click(win.AppearanceButton);
        Require(win.ExportButton.IsEnabled && !win.SaveButton.IsEnabled, "inspecting dialogs left the edition intact");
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
        var audition = original.Lines.First(line => line.End - line.Start is > 1300 and < 4500);
        int stop = Math.Max(audition.End, audition.SpeechEnd ?? 0);
        win.Lines.SelectedIndex = audition.Index - 1;
        win.ToTime.Text = "00:";
        Require(win.SaveButton.IsEnabled && !win.ExportButton.IsEnabled && win.ProjectStatus.Text == "校订中",
            "pending time input cannot advertise a ready movie");
        Press(win.ToTime, System.Windows.Input.Key.F8);
        Require(win.Banner.IsVisible && win.Chinese.IsVisible && win.ToTime.Text == Format.Clock(audition.End, true),
            "invalid timing cannot disappear into reading mode");
        win.ToTime.Text = Format.Clock(audition.End - 1, true);
        Press(win.ToTime, System.Windows.Input.Key.Enter);
        Require(!win.ExportButton.IsEnabled && win.UndoEdit.IsEnabled, "changed timing needs a new edition");
        Click(win.UndoEdit);
        Require(win.ToTime.Text == Format.Clock(audition.End, true) && win.ExportButton.IsEnabled &&
            !win.SaveButton.IsEnabled && win.ProjectStatus.Text == "成片就绪", "undoing timing restores the verified edition");
        Click(win.PlayDub);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Playing &&
            win.SeekBar.Value > audition.Start + 300, "audition started");
        Require(win.PlayDub.Background == win.FindResource("Selection") && win.PlaySource.Background != win.PlayDub.Background,
            "the active listening control identifies the take");
        Click(win.PlayButton);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused, "audition paused");
        Require(win.PlayDub.Background == win.PlaySource.Background, "listening feedback clears on pause");
        Click(win.PlayButton);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Playing, "audition resumed");
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused || win.SeekBar.Value > stop + 200,
            "reached the end of the audition");
        Console.WriteLine($"Audition end {stop} ms, cursor {win.SeekBar.Value} ms, decoder {ActivePlayer().Time} ms");
        Require(ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused && win.SeekBar.Value == stop,
            "resuming a sentence preserves the stop point");
        await Wait(() => !win.Video.IsVisible && !win.PreviewLoading.IsVisible &&
            win.PreviewInfo.Text == $"句尾 #{audition.Index:000}" && win.Chinese.Text == audition.Chinese,
            "audition holds the last picture of the reviewed cue");
        Click(win.LoopButton);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Playing &&
            win.SeekBar.Value >= audition.Start + 660 && win.SeekBar.Value < stop, "repeat inside the sentence");
        await Wait(() => win.SeekBar.Value >= audition.Start && win.SeekBar.Value < audition.Start + 480,
            "repeat returns to the same start");
        Click(win.LoopButton);
        Click(win.PlayButton);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused, "repeat can be stopped");
        win.Lines.SelectedIndex = original.Lines.Length - 1;
        win.Lines.SelectedIndex = 1;
        Click(win.PlayDub);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Playing, "play after rapid selection");
        await Task.Delay(400);
        Require(win.Video.IsVisible && win.PreviewPoster.Source == null, "late still cannot cover live video");
        Click(win.PlayButton);
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused, "paused before delivery");

        _ = win.Dispatcher.InvokeAsync(() => Click(win.ExportButton));
        var cancel = await Panel("导出成片");
        var destination = Field(cancel, "保存到");
        var title = Field(cancel, "新建交付文件夹名称");
        destination.Text = completed.Output;
        title.Text = "不能覆盖";
        Accept(cancel);
        Require(cancel.IsVisible && destination.SelectedText == completed.Output, "correct an unsafe destination in place");
        destination.Text = "\"" + store.Root + "\"";
        foreach (var invalid in new[] { "CON.srt", "..", "路径/越界", "Library" })
        {
            title.Text = invalid;
            Accept(cancel);
            Require(cancel.IsVisible && title.SelectedText == invalid, "correct an invalid or occupied name: " + invalid);
        }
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
        var reviewCount = Controls<ProgressBar>(deliver).Single();
        Require(reviewCount.Maximum == original.Lines.Length && reviewCount.Value == 0 &&
            Controls<TextBlock>(deliver).Any(t => t.Text.Contains("机器提示待复核")) &&
            Controls<TextBlock>(deliver).Any(t => t.Text.Contains("人工判断")),
            "technical eligibility is separate from machine findings and human review");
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
        // Only the transient catalog and drafts change. Leave the media itself untouched.
        var catalogEntry = (Project)win.Projects.SelectedItem;
        string badDraft = Path.Combine(store.Root, "Drafts", catalogEntry.Id + ".json");
        // Recover unfinished work without applying overlapping edits to the saved edition.
        var unfinished = original.Lines.Select(l => new Cue(l.Start, l.End, l.Chinese)).ToArray();
        unfinished[0] = unfinished[0] with { End = unfinished[1].Start + 1, Text = "第一句仍待修订" };
        store.StoreDraft(catalogEntry, new Draft(original.Revision, unfinished));
        win.SeekBar.Value = original.Lines[^1].Start;
        win.ReopenTask.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        await Wait(() => win.Projects.IsEnabled && win.SaveButton.IsEnabled, "unfinished draft reopened");
        Require(win.Banner.IsVisible && win.Warning.Text.Contains("第 1 句") && win.Lines.SelectedIndex == 0 &&
            win.Chinese.Text == unfinished[0].Text && !win.ExportButton.IsEnabled && !win.PlayDub.IsEnabled &&
            store.GetDraft(catalogEntry)!.Cues.SequenceEqual(unfinished), "restore and locate the first unfinished draft edit");
        Click(win.UndoLine);
        await Wait(() => win.ExportButton.IsEnabled && !File.Exists(badDraft), "unfinished edit can be corrected");
        const string draftContent = "{\"cues\":null}";
        Directory.CreateDirectory(Path.GetDirectoryName(badDraft)!);
        File.WriteAllText(badDraft, draftContent);
        _ = win.Dispatcher.InvokeAsync(() => win.ReopenTask.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent)));
        var broken = await Panel("草稿无法读取");
        Require(Controls<Button>(broken).Single(b => b.IsDefault).Content?.ToString() == "取消",
            "default preserves an unreadable draft");
        await Capture(broken, output, "draft-question");
        broken.Close();
        await Wait(() => win.Projects.IsEnabled && win.Banner.IsVisible, "draft recovery cancelled");
        Require(File.ReadAllText(badDraft) == draftContent && catalogEntry.NeedsRecovery &&
            !win.ExportButton.IsEnabled && !win.GenerateButton.IsEnabled && !win.ModeButton.IsEnabled &&
            catalogEntry.Status == win.ProjectStatus.Text && win.EmptyAction.Content?.ToString() == "重新载入",
            "damaged draft preserved with no misleading generation commands");
        await Capture(win, output, "draft-blocked");
        _ = win.Dispatcher.InvokeAsync(() => Click(win.EmptyAction));
        var recover = await Panel("草稿无法读取");
        Click(Controls<Button>(recover).Single(b => b.Content?.ToString() == "备份并载入"));
        await Wait(() => win.ExportButton.IsEnabled && win.Dubbed.IsEnabled, "saved edition available after backup");
        var raw = Directory.GetFiles(Path.GetDirectoryName(badDraft)!, catalogEntry.Id + "-*.invalid.json").Single();
        Require(File.ReadAllText(raw) == draftContent && !catalogEntry.NeedsRecovery && win.Lines.Items.Count == original.Lines.Length,
            "original damaged bytes retained independently of recovered document");
        catalogEntry.Input = Path.Combine(store.Root, "moved.mp4");
        win.Original.IsChecked = true;
        Require(win.RecoveryButton.IsVisible && win.RecoveryButton.Content?.ToString() == "定位原片" &&
            win.ExportButton.IsEnabled, "missing source offers relink without discarding verified output");
        catalogEntry.Input = path;
        win.Dubbed.IsChecked = true;
        await Wait(() => ActivePlayer().State == LibVLCSharp.Shared.VLCState.Paused && ActivePlayer().VoutCount > 0,
            "verified video still previews after a missing source");
        // Use a private substitute with the same length and timestamp. The saved project
        // still points to the original content identity, even after the editor reopens.
        string substitute = Path.Combine(store.Root, "substitute.mp4");
        File.Copy(path, substitute);
        var date = File.GetLastWriteTimeUtc(substitute);
        using (var file = File.Open(substitute, FileMode.Open, FileAccess.ReadWrite))
        {
            file.Seek(-1,SeekOrigin.End);
            int value = file.ReadByte();
            file.Seek(-1,SeekOrigin.End);
            file.WriteByte((byte)(value ^ 1));
        }
        File.SetLastWriteTimeUtc(substitute,date);
        catalogEntry.Input = substitute;
        win.ReopenTask.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        await Wait(() => win.Projects.IsEnabled && catalogEntry.NeedsRecovery, "replaced original blocks the session");
        Require(!win.Video.IsVisible && win.PreviewPoster.Source == null && !win.GenerateButton.IsEnabled &&
            !win.ExportButton.IsEnabled && !win.Dubbed.IsEnabled && win.RecoveryButton.Content?.ToString() == "定位原片",
            "no substituted video, stale transcript or export after a failed identity check");
        catalogEntry.Input = path;
        win.ReopenTask.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        await Wait(() => win.Projects.IsEnabled && win.ExportButton.IsEnabled && !catalogEntry.NeedsRecovery,
            "correct original restores verified edition");
        await CheckInlineTracks(win, store, alternatePath);
        win.Close();
        Require((await engine.Open(completed)).Revision == original.Revision, "source job untouched");
    }

    private static async Task CheckInlineTracks(MainWindow win, Workspace store, string movie)
    {
        // A file with indistinguishable language tags. Check native stream IDs,
        // the library and the failed-write path before doing any model work.
        string file = Path.Combine(store.Root, "两条英文轨.mp4");
        var home = Environment.GetEnvironmentVariable("LECTUREDUB_TEST_HOME") ?? Workspace.Home;
        var info = new System.Diagnostics.ProcessStartInfo(Path.Combine(home, "Runtime", ".tools", "bin", "ffmpeg.exe"))
            { UseShellExecute = false, CreateNoWindow = true };
        foreach (string arg in new[] { "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-i", movie,
            "-t", "12", "-map", "0:V:0", "-map", "0:a:0", "-map", "0:a:0", "-c", "copy",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=eng", file }) info.ArgumentList.Add(arg);
        using var process = System.Diagnostics.Process.Start(info)!;
        try { await process.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(30)); }
        finally { if (!process.HasExited) process.Kill(true); }
        Require(process.ExitCode == 0, "two-track fixture");
        var import = win.AddFiles([file]);
        var settings = await Panel("导入视频");
        Controls<RadioButton>(settings).Single(b => AutomationProperties.GetName(b) == "仅导入").IsChecked = true;
        Accept(settings);
        await import;
        var project = (Project)win.Projects.SelectedItem;
        var list = Controls<ListBox>(win).SingleOrDefault(b => AutomationProperties.GetName(b) == "试听并选定讲解音轨");
        Require(list is { IsVisible: true, SelectedIndex: 0 } && project.Input == file, "audition without reopening settings");
        var player = CurrentPlayer(win)!;
        Click(win.PlayButton);
        await Wait(() => player.State == LibVLCSharp.Shared.VLCState.Playing && win.SeekBar.Value > 460, "first track plays");
        var ids = player.AudioTrackDescription.Where(t => t.Id >= 0).Select(t => t.Id).ToArray();
        string record = Path.Combine(store.Root, "Library", project.Id + ".json");
        using (File.OpenRead(record))
        {
            list!.SelectedIndex = 1;
            Require(list.SelectedIndex == 0 && project.Media.AudioOrdinal == 0 && project.Options.AudioTrack == 1 &&
                player.AudioTrack == ids[0] && win.Banner.IsVisible, "track change rolls back when the library is locked");
        }
        var anchor = win.SeekBar.Value;
        list.SelectedIndex = 1;
        await Wait(() => player.State == LibVLCSharp.Shared.VLCState.Playing && player.AudioTrack == ids[1] &&
            win.SeekBar.Value >= anchor + 360, "next track advances from the same clock");
        var saved = Workspace.Read<Project>(record)!;
        Require(saved.Options.AudioTrack == 2 && saved.Media.AudioOrdinal == 1 &&
            !Directory.Exists(project.Output), "audition stores only the project choice, without generating");
    }
}
