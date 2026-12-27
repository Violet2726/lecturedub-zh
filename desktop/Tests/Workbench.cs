using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using LectureDub;
using LibVLCSharp.Shared;

// An opt-in test on a real local lecture, without starting a model or editing the job.
// Only the catalog and scratch drafts live in the private test directory.
static partial class Program
{
    private static void TestAppearance(Application app)
    {
        var body = (FontFamily)app.FindResource("Body");
        FormattedText Layout(string text, Typeface face, double dpi = 1.25) =>
            new(text, System.Globalization.CultureInfo.InvariantCulture, FlowDirection.LeftToRight, face,
                14, Brushes.Black, null, TextFormattingMode.Ideal, dpi);
        foreach (var weight in new[] { FontWeights.Normal, FontWeights.Medium, FontWeights.SemiBold })
        {
            var face = new Typeface(body, FontStyles.Normal, weight, FontStretches.Normal);
            var output = new DrawingGroup();
            using (var dc = output.Open()) dc.DrawText(Layout("LectureDub 123", face), new Point());
            Drawing run = output;
            while (run is DrawingGroup group) run = group.Children.First();
            var glyph = ((GlyphRunDrawing)run).GlyphRun.GlyphTypeface;
            Console.WriteLine($"UI {weight}  {glyph.FontUri}   {glyph.Weight}  {glyph.StyleSimulations}");
            Require(glyph.FontUri.Scheme == "pack" && glyph.FontUri.AbsolutePath.Contains("Geist-", StringComparison.OrdinalIgnoreCase)
                && glyph.Weight == weight && glyph.StyleSimulations == StyleSimulations.None, "private font " + weight);
        }
        var mono = App.Face("Mono");
        foreach (double dpi in new[] { 1, 1.25, 1.5, 2 })
            Require(Math.Abs(Layout("11:11.111", mono, dpi).Width - Layout("08:28.467", mono, dpi).Width) < .01,
                $"fixed transport clock at {dpi * 100}%");
        static double Luminance(Brush brush)
        {
            static double Linear(double x) => x <= .04045 ? x / 12.92 : Math.Pow((x + .055) / 1.055, 2.4);
            var c = ((SolidColorBrush)brush).Color;
            return .2126 * Linear(c.R / 255d) + .7152 * Linear(c.G / 255d) + .0722 * Linear(c.B / 255d);
        }
        foreach (bool light in new[] { true, false })
        {
            Palette.Apply(light);
            double Contrast(string ink, string surface)
            {
                double a = Luminance(ink == "White" ? Brushes.White : (Brush)app.FindResource(ink));
                double b = Luminance((Brush)app.FindResource(surface));
                return (Math.Max(a, b) + .05) / (Math.Min(a, b) + .05);
            }
            foreach (var pair in new[] { ("Text", "Panel"), ("Sub", "Panel"), ("Muted", "Selection"), ("Accent", "Selection"),
                ("Amber", "Caution"), ("White", "Brand"), ("MatchInk", "Match"), ("Sub", "Clip") })
                Require(Contrast(pair.Item1, pair.Item2) >= 4.5, $"text contrast {pair} light={light}");
            Require(Contrast("Wave", "Rail") >= 3 && Contrast("Playhead", "Rail") >= 3 &&
                Contrast("ActiveLine", "Selection") >= 3, $"timeline contrast light={light}");
        }
    }

    private static async Task Workbench(Workspace store, string install, string job, string output)
    {
        Directory.CreateDirectory(output);
        var engine = new Engine(new Workspace(Workspace.Home), Path.GetFullPath(install));
        var session = Stopwatch.StartNew();
        var stats = new Dictionary<string, object>();
        void Record(string key, object value)
        {
            stats.Add(key, value);
            Console.WriteLine($"{key}  {JsonSerializer.Serialize(value)}");
            File.WriteAllBytes(Path.Combine(output, "metrics.json"), JsonSerializer.SerializeToUtf8Bytes(stats, Format.Json));
        }
        using var header = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(job, "job.json")));
        var source = header.RootElement.GetProperty("input").GetString()!;
        var media = await engine.Request<MediaInfo>(new { op = "probe", input = source });
        Record("probe_ms", session.ElapsedMilliseconds);
        store.Settings = new Preferences(Volume: 0);
        var project = new Project { Input = source, Output = Path.GetFullPath(job), Media = media };
        store.Save(project);
        var timer = Stopwatch.StartNew();
        var win = new MainWindow(store, engine) { ShowActivated = false, Width = 1480, Height = 960 };
        win.Show();
        await Wait(() => win.Lines.Items.Count > 1 && win.Projects.IsEnabled, "opened a real transcript");
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Record("startup_to_editor_ms", timer.ElapsedMilliseconds);
        var player = win.Video.MediaPlayer ?? throw new InvalidOperationException("Missing player");
        await Wait(() => player.State == VLCState.Paused && player.VoutCount > 0, "source decoder ready");
        Record("startup_to_video_ms", timer.ElapsedMilliseconds);
        Record("dpi", VisualTreeHelper.GetDpi(win).PixelsPerDip);
        var total = win.Lines.Items.Count;
        Record("lines", total);
        Record("duration_ms", media.Duration);
        Record("working_set_mib", Environment.WorkingSet / 1048576);
        var watch = Stopwatch.StartNew();
        var doc = await engine.Open(project);
        Record("open_ms", watch.ElapsedMilliseconds);
        Require(doc.Lines.Length == total, "complete work document");
        Record("flags", doc.Lines.Count(line => line.Notes.Length > 0));
        async Task Sample(string key, int count, Action<int> action)
        {
            var samples = new List<double>();
            var synchronous = new List<double>();
            for (int i = 0; i < count; i++)
            {
                var start = Stopwatch.GetTimestamp();
                action(i);
                synchronous.Add(Stopwatch.GetElapsedTime(start).TotalMilliseconds);
                await Dispatcher.Yield(DispatcherPriority.ContextIdle);
                samples.Add(Math.Round(Stopwatch.GetElapsedTime(start).TotalMilliseconds, 2));
            }
            samples.Sort();
            synchronous.Sort();
            double Median(List<double> sorted) =>
                Math.Round((sorted[(count - 1) / 2] + sorted[count / 2]) / 2, 2);
            Record(key, new
            {
                count,
                median = Median(samples),
                p95 = samples[(int)Math.Ceiling(count * .95) - 1],
                max = samples[^1],
                handler_median = Median(synchronous)
            });
        }
        static T? Child<T>(DependencyObject obj) where T : DependencyObject
        {
            for (int i = 0; i < VisualTreeHelper.GetChildrenCount(obj); i++)
            {
                var child = VisualTreeHelper.GetChild(obj, i);
                if (child is T target) return target;
                if (Child<T>(child) is T nested) return nested;
            }
            return null;
        }
        var scroll = Child<ScrollViewer>(win.Lines) ?? throw new InvalidOperationException("Missing transcript scroll region");
        await Sample("scroll_ms", 24, i => scroll.ScrollToVerticalOffset((i + 1) * scroll.ScrollableHeight / 25));
        await Sample("jump_ms", 20, i => win.Lines.SelectedIndex = (int)((long)(i + 1) * (total - 1) / 21));
        win.Lines.SelectedIndex = total / 2;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        var before = win.PlayTime.Text;
        var queries = new[] { "a", "ar", "ari", "arit", "arith", "arithm", "arithme", "arithmet", "arithmetic", "", "区", "区间", "", "probability", "the", "" };
        await Sample("search_input_ms", queries.Length, i => win.Find.Text = queries[i]);
        await Task.Delay(350);
        Record("search_changed_playhead", win.PlayTime.Text != before);
        Require(win.PlayTime.Text == before, "find without a seek");
        win.Find.Clear();
        win.Lines.SelectedIndex = total / 2;
        var initial = win.Chinese.Text;
        await Sample("edit_ms", 30, i => win.Chinese.Text = initial + new string('文', i + 1));
        win.Chinese.Text = initial;
        await Sample("timeline_zoom_ms", 24, i => win.Track.Zoom(i % 2 == 0 ? 2 : .5));
        int middle = win.Lines.SelectedIndex;
        win.Chinese.Text = initial + "甲";
        win.Lines.SelectedIndex = middle + 1;
        var other = win.Chinese.Text;
        win.Chinese.Text = other + "乙";
        win.UndoEdit.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(win.Chinese.Text == other, "undo second sentence");
        win.UndoEdit.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(win.Lines.SelectedIndex == middle && win.Chinese.Text == initial, "undo returns to first sentence");
        win.RedoEdit.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(win.Chinese.Text == initial + "甲", "redo selected sentence");
        win.UndoEdit.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        int index = Array.FindIndex(doc.Lines, l => l.Notes.Length != 0 && l.End - l.Start > 2400);
        if (index < 0) index = total / 2;
        win.Lines.SelectedIndex = index;
        var row = doc.Lines[index];
        Require(Math.Abs(win.SeekBar.Value - row.Start) < 1, "source position and seek bar agree");
        var target = Math.Max(0, row.Start - media.VideoShiftUs / 1000);
        await Wait(() => Math.Abs(player.Time - target) < 200, "paused seek on original lecture");
        async Task Picture(string name)
        {
            win.PlayButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            await Wait(() => player.State == VLCState.Playing && player.Time > target + 250, "AV clock advances");
            await Capture(win.WindowState == WindowState.Maximized ? win : win.Frame, output, name, win);
        }
        await Picture("review");
        if (win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem) is ListBoxItem visible)
        {
            double top = visible.TranslatePoint(new Point(), win.Lines).Y;
            Record("context_dip", new { top, below = win.Lines.ActualHeight - top - visible.ActualHeight });
        }
        int selectedIndex = win.Lines.SelectedIndex;
        var previousTime = win.PlayTime.Text;
        var background = win.Frame.Background;
        Click(win.AppearanceButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(Palette.IsLight && win.Frame.Background != background && win.PlayTime.Text == previousTime &&
            win.Lines.SelectedIndex == selectedIndex && win.Video.MediaPlayer == player,
            "appearance change keeps the current frame and selection");
        await Picture("light");
        Click(win.AppearanceButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(!Palette.IsLight, "dark workspace restored");
        Require(win.Banner.Visibility != Visibility.Visible, "no false autosave warning after undo");
        win.VoiceTab.IsChecked = true;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Picture("evidence");
        win.TextTab.IsChecked = true;
        foreach (var (width, height) in new[] { (1200, 760), (1024, 680), (840, 560) })
        {
            win.Width = width;
            win.Height = height;
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            await Picture($"width-{width}");
        }
        win.Find.Text = "the";
        Click(win.WaveToggle);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Find.ActualWidth >= 135 && win.Chinese.ActualHeight >= 40 &&
            win.Track.IsVisible && win.Screen.ActualHeight >= 78, "compact search and timeline remain usable");
        await Picture("compact-search");
        Click(win.WaveToggle);
        win.Width = 1480; win.Height = 960;
        Click(win.WaveToggle);
        win.Find.Text = doc.Lines[index].English.Split(' ', StringSplitOptions.RemoveEmptyEntries).OrderByDescending(word => word.Length).FirstOrDefault() ?? "#" + (index + 1);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Picture("search");
        Click(win.LibraryButton);
        Click(win.AppearanceButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Picture("library");
        Click(win.LibraryButton);
        Click(win.AppearanceButton);
        win.Find.Clear();
        void Position(string phase)
        {
            var activeRow = win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem) as ListBoxItem;
            Console.WriteLine($"{phase}   {win.Lines.ActualWidth:F1} x {win.Lines.ActualHeight:F1}   " +
                $"selected={activeRow?.TranslatePoint(new Point(), win.Lines).Y:F1} h={activeRow?.ActualHeight:F1}  offset={scroll.VerticalOffset:F1}");
        }
        Position("before maximize");
        win.WindowState = WindowState.Maximized;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Position("layout complete");
        await Picture("maximized");
        Position("maximized");
        var selected = win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem) as ListBoxItem;
        Require(selected != null && (selected.ActualHeight > win.Lines.ActualHeight ||
            selected.TranslatePoint(new Point(), win.Lines).Y is double y &&
            y >= -1 && y + selected.ActualHeight <= win.Lines.ActualHeight + 1),
            "selected line remains fully visible when maximizing");
        win.WindowState = WindowState.Normal;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Picture("focus");
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        win.SeekBar.Value = doc.Lines[total - 2].Start;
        Require(win.Lines.SelectedIndex == total - 2, "seeking through the player selects the timed caption");
        string draft = win.Chinese.Text + "（草稿）";
        win.Chinese.Text = draft;
        await Task.Delay(850);
        Record("draft_bytes", new DirectoryInfo(Path.Combine(store.Root, "Drafts")).GetFiles("*.json").Sum(f => f.Length));
        win.Close();
        timer.Restart();
        var reopen = new MainWindow(store, engine) { ShowActivated = false, Width = 840, Height = 560 };
        reopen.Show();
        await Wait(() => reopen.Lines.Items.Count == total && reopen.SaveButton.IsEnabled, "recoverable draft");
        Record("restore_ms", timer.ElapsedMilliseconds);
        Require(!reopen.BrandName.IsVisible && reopen.PlayButton.IsVisible && reopen.Chinese.IsVisible,
            "reopening in a compact window fits the project controls");
        Require(reopen.Chinese.Text == draft, "selected sentence restored with its draft");
        reopen.UndoLine.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(!reopen.SaveButton.IsEnabled && store.GetDraft(project) == null, "revert clears just this draft");
        reopen.Close();
        Require(!reopen.IsVisible, "can close an unchanged project");
        using var process = Process.GetCurrentProcess();
        Record("peak_process_mib", process.PeakWorkingSet64 / 1048576);
        var after = await engine.Open(project);
        Require(doc.Revision == after.Revision, "unchanged real job");
    }
}
