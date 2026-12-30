using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation.Peers;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Input;
using System.Windows.Threading;
using LectureDub;
using LibVLCSharp.Shared;

// An opt-in test on a real local lecture, without starting a model or editing the job.
// Only the catalog and scratch drafts live in the private test directory.
static partial class Program
{
    private static void TestAppearance(Application app)
    {
        var body = (FontFamily)app.FindResource("StudioFont");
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
            Require(glyph.FontUri.Scheme == "pack" && glyph.FontUri.AbsolutePath.Contains("Inter-", StringComparison.OrdinalIgnoreCase)
                && glyph.Weight == weight && glyph.StyleSimulations == StyleSimulations.None, "private font " + weight);
        }
        // The self-contained WPF runtime must actually draw graded, neutral
        // edges. A future change to Ideal + Aliased must not ship bilevel text.
        App.ApplyFont(false);
        foreach (double scale in new[] { 1, 1.25, 1.5, 1.75, 2 })
        {
            var sample = new ContentControl
            {
                Style = (Style)app.FindResource("Typography"), FontSize = 16, Foreground = Brushes.Black,
                Content = new TextBlock { Text = "Aa 译文 01:23", Background = Brushes.White }
            };
            var size = new Size(160, 32);
            sample.Measure(size); // Create the template before propagating the target DPI.
            VisualTreeHelper.SetRootDpi(sample, new DpiScale(scale, scale));
            Require(VisualTreeHelper.GetDpi((TextBlock)sample.Content).PixelsPerDip == scale, "text probe DPI");
            sample.Measure(size);
            sample.Arrange(new Rect(size));
            sample.UpdateLayout();
            var image = new RenderTargetBitmap((int)(size.Width * scale), (int)(size.Height * scale),
                96 * scale, 96 * scale, PixelFormats.Pbgra32);
            image.Render(sample);
            var pixels = new int[image.PixelWidth * image.PixelHeight];
            image.CopyPixels(pixels, image.PixelWidth * 4, 0);
            // Software compositing may round edge alpha to 254 even over white.
            var ink = pixels.Select(p => p & 0xffffff).Distinct().ToArray();
            Require(ink.Any(rgb => rgb is > 0x101010 and < 0xefefef) &&
                ink.All(rgb => (rgb & 255) * 0x010101 == rgb),
                $"antialiased grayscale text at {scale * 100}% ({ink.Length} levels)");
        }
        Palette.Apply(false);
        foreach (double scale in new[] { 1, 1.25, 1.5, 1.75, 2 })
        {
            int[] LinesOf(string text, double width)
            {
                var row = new ReviewRow(new Line(1, 0, 2200, "", text, text, [], [], [], new Listen(null, false, false),
                    null, null, null, null, null, "sample", false), false);
                var view = new SentenceView { DataContext = row };
                System.Windows.Documents.TextElement.SetFontSize(view, 16);
                VisualTreeHelper.SetRootDpi(view, new DpiScale(scale, scale));
                view.Measure(new Size(width, 180));
                view.Arrange(new Rect(0, 0, width, view.DesiredSize.Height));
                static IEnumerable<GlyphRun> Runs(Drawing drawing)
                {
                    if (drawing is GlyphRunDrawing glyph) yield return glyph.GlyphRun;
                    if (drawing is DrawingGroup group)
                        foreach (var part in group.Children.SelectMany(Runs)) yield return part;
                }
                var glyphs = Runs(VisualTreeHelper.GetDrawing(view)).Where(g => g.FontRenderingEmSize == 16).ToArray();
                view.DataContext = null;
                Require(new string(glyphs.SelectMany(g => g.Characters).ToArray()) == text, "preserve wrapped text");
                return glyphs.GroupBy(g => g.BaselineOrigin.Y).Select(g => g.Sum(x => x.Characters.Count)).ToArray();
            }
            int[] lengths = LinesOf("在这个窗口中同时校对两种语言的课程字幕。", 394);
            Require(lengths.Length == 2 && lengths.Min() > 2, $"no orphan at {scale * 100}% ({string.Join(",", lengths)})");
            Require(LinesOf("确认输入文件的内容之后，逐句核对中英文。", 394) is [12, 8],
                $"prefer a clause boundary at {scale * 100}%");
            string token = new('M', 22);
            double width = 106 + new FormattedText(token, System.Globalization.CultureInfo.InvariantCulture,
                FlowDirection.LeftToRight, App.Body, 16, Brushes.Black, scale).Width;
            int[] pair = LinesOf(token + "值。", width);
            Require(pair is [22, 2], $"whole identifier at {scale * 100}% ({string.Join(",", pair)})");
        }
        var list = new ListBox { Style = (Style)app.FindResource(typeof(ListBox)), IsEnabled = false };
        list.ApplyTemplate();
        Require(VisualTreeHelper.GetChild(list, 0) is Border border && border.Background == list.Background &&
            ScrollViewer.GetCanContentScroll(list) && VirtualizingPanel.GetIsVirtualizing(list),
            "disabled list uses the theme background with content scrolling");
        var mono = App.Face("Mono");
        foreach (double dpi in new[] { 1, 1.25, 1.5, 1.75, 2 })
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
                ("SourceInk", "Panel"), ("SourceInk", "Selection"), ("SourceInk", "Match"),
                ("OnBrand", "Brand"), ("OnCommand", "Command"), ("Muted", "Raised"),
                ("Amber", "Caution"), ("White", "Brand"), ("Sub", "Match"), ("Text", "Match"), ("Sub", "Clip"),
                ("Text", "Field"), ("Muted", "Rail"), ("Muted", "Key"), ("Accent", "Field"), ("Sub", "Selection"),
                ("Info", "Selection"), ("Success", "Selection"), ("Coral", "Selection"), ("Amber", "Selection"),
                ("PlayerText", "Player"), ("PlayerText", "PlayerActive"), ("PlayerAccent", "Player") })
                Require(Contrast(pair.Item1, pair.Item2) >= 4.5, $"text contrast {pair} light={light}");
            Require(Contrast("PlayerTrack", "Player") >= 3 && Contrast("PlayerAccent", "PlayerTrack") >= 3 &&
                Contrast("PlayerActive", "PlayerTray") >= 3, $"transport contrast light={light}");
            Require(Contrast("Wave", "Rail") >= 3 && Contrast("Playhead", "Rail") >= 3 &&
                Contrast("ActiveWave", "SignalBed") >= 3 && Contrast("Signal", "SignalBed") >= 3 &&
                Contrast("Playhead", "SignalBed") >= 3 &&
                Contrast("ActiveLine", "Selection") >= 3 && Contrast("Playhead", "Selection") >= 3 &&
                Contrast(light ? "Rail" : "Playhead", "Brand") >= 3, $"timeline contrast light={light}");
            Require(Contrast("Focus", "Field") >= 3 && Contrast("Focus", "Panel") >= 3 &&
                Contrast("InputEdge", "Field") >= 3 && Contrast("InputEdge", "Panel") >= 3,
                $"focus and field contrast light={light}");
        }
    }

    private static void Press(FrameworkElement target, Key key)
    {
        foreach (var type in new[] { Keyboard.PreviewKeyDownEvent, Keyboard.KeyDownEvent, Keyboard.KeyUpEvent })
        {
            var args = new KeyEventArgs(Keyboard.PrimaryDevice, PresentationSource.FromVisual(target), Environment.TickCount, key)
                { RoutedEvent = type };
            target.RaiseEvent(args);
            if (type == Keyboard.PreviewKeyDownEvent && args.Handled) break;
        }
    }

    private static async Task Workbench(Workspace store, string install, string job, string output)
    {
        Directory.CreateDirectory(output);
        var engine = InstalledEngine(install);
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
        Record("checking_at_editor", !win.EngineButton.IsEnabled);
        Require(win.Chinese.IsEnabled && (win.EngineButton.IsEnabled ||
            !win.ImportButton.IsEnabled && !win.GenerateButton.IsEnabled), "no inference while the engine is being checked");
        var player = CurrentPlayer(win) ?? throw new InvalidOperationException("Missing player");
        await Wait(() => player.State == VLCState.Paused && player.VoutCount > 0, "source decoder ready");
        Record("startup_to_video_ms", timer.ElapsedMilliseconds);
        await Wait(() => win.EngineButton.IsEnabled, "independent engine check settled");
        Record("startup_to_controls_ms", timer.ElapsedMilliseconds);
        Record("dpi", VisualTreeHelper.GetDpi(win).PixelsPerDip);
        Require(!win.SaveButton.IsEnabled && win.SaveLabel.Foreground == win.FindResource("Disabled"),
            "disabled state reaches composed button text");
        Require(win.Sound.Value == 0 && win.MuteButton.Content == win.FindResource("Icon.Mute"), "restored silent player");
        Click(win.MuteButton);
        Require(win.Sound.Value > 0 && win.MuteButton.Content == win.FindResource("Icon.Speaker"), "restore preview volume");
        Click(win.MuteButton);
        Require(win.Sound.Value == 0 && win.MuteButton.Content == win.FindResource("Icon.Mute"), "silence preview");
        var total = win.Lines.Items.Count;
        static bool Typography(DependencyObject target, TextRenderingMode mode) =>
            TextOptions.GetTextFormattingMode(target) == TextFormattingMode.Ideal &&
            TextOptions.GetTextRenderingMode(target) == mode;
        Require(new DependencyObject[] { win, win.Lines, win.Chinese, win.Status, win.Track, win.PlayTime }
            .All(control => Typography(control, TextRenderingMode.Aliased)),
            "font-directed grayscale requires Ideal metrics on every surface");
        Require(TextOptions.GetTextHintingMode(win) == TextHintingMode.Fixed && win.UseLayoutRounding &&
            win.SnapsToDevicePixels && win.Chinese.FontWeight == FontWeights.Normal &&
            TextBlock.GetLineHeight(win.Chinese) == SentenceView.Leading(win.Chinese.FontSize),
            "static aligned text and consistent editor leading");
        Require(win.JumpButton.ActualHeight >= 24 && win.SeekBar.ActualHeight >= 23 &&
            win.JumpButton.IsAncestorOf(win.PreviewInfo), "one full-size target for the timecode and preview label");
        var unnamed = Controls<Control>(win).Where(c => c.IsVisible && c.IsEnabled &&
            c is Button or RadioButton or CheckBox or Slider or TextBox &&
            string.IsNullOrWhiteSpace(UIElementAutomationPeer.CreatePeerForElement(c)?.GetName()))
            .Select(c => c.Name + " " + c.ToolTip).ToArray();
        Require(unnamed.Length == 0, "accessible names for visible actions: " + string.Join(", ", unnamed));
        Require(UIElementAutomationPeer.CreatePeerForElement(win.Track) is { } cursor &&
            !string.IsNullOrWhiteSpace(cursor.GetName()) && cursor.GetPattern(PatternInterface.RangeValue) != null,
            "timeline exposes an accessible position");
        var range = (System.Windows.Automation.Provider.IRangeValueProvider)
            UIElementAutomationPeer.CreatePeerForElement(win.Track)!.GetPattern(PatternInterface.RangeValue)!;
        double savedPosition = range.Value;
        range.SetValue(350);
        Require(range.Maximum == media.Duration && range.SmallChange == 100 && win.SeekBar.Value == 350,
            "accessible seek and preview use the same clock");
        range.SetValue(savedPosition);
        Record("lines", total);
        Record("duration_ms", media.Duration);
        Record("working_set_mib", Environment.WorkingSet / 1048576);
        var watch = Stopwatch.StartNew();
        var doc = await engine.Open(project);
        Record("open_ms", watch.ElapsedMilliseconds);
        Require(doc.Lines.Length == total, "complete work document");
        Record("flags", doc.Lines.Count(line => line.Notes.Length > 0));
        async Task Sample(string key, int count, Action<int> action, Action? check = null)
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
                check?.Invoke();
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
        Record("workbench_mib", Environment.WorkingSet / 1048576);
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
            await Capture(win, output, name, win);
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
            win.Lines.SelectedIndex == selectedIndex && CurrentPlayer(win) == player,
            "appearance change keeps the current frame and selection");
        await Picture("light");
        async Task ChooseSize(int size)
        {
            var entry = win.ReviewSizeButton.ContextMenu!.Items.OfType<MenuItem>().Single(item => item.Tag?.ToString() == size.ToString());
            entry.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            var container = (ListBoxItem)win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem);
            Require(entry.IsChecked && win.Chinese.FontSize == size && win.EnglishText.FontSize == size - 2 &&
                System.Windows.Documents.TextElement.GetFontSize(Child<SentenceView>(container)!) == size,
                "transcript and editor size " + size);
        }
        double videoHeight = win.Screen.ActualHeight;
        var pausedClock = win.PlayTime.Text;
        await ChooseSize(14);
        double compactHeight = ((ListBoxItem)win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem)).ActualHeight;
        await ChooseSize(20);
        double largeHeight = ((ListBoxItem)win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem)).ActualHeight;
        Require(largeHeight > compactHeight && win.Screen.ActualHeight == videoHeight &&
            win.PlayTime.Text == pausedClock && win.Lines.SelectedIndex == selectedIndex, "reading size reflows text only");
        await Picture("large");
        double manuscript = win.Lines.ActualHeight;
        double waveHeight = win.WavePanel.ActualHeight;
        var selected = win.Lines.SelectedItem;
        var position = win.SeekBar.Value;
        Press(win.Lines, Key.F8);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Record("reading_space", new { videoHeight, reading = win.Screen.ActualHeight,
            waveHeight, wave = win.WavePanel.ActualHeight });
        Require(win.Lines.ActualHeight > manuscript && win.Screen.ActualHeight > videoHeight &&
            win.WavePanel.ActualHeight == waveHeight && CurrentPlayer(win) == player &&
            Math.Abs(win.ViewingPane.TranslatePoint(new Point(0, win.ViewingPane.ActualHeight), win.WavePanel).Y) <= 2 &&
            win.Lines.SelectedItem == selected && win.SeekBar.Value == position && !win.Chinese.IsVisible &&
            win.MarkButton.IsVisible && win.PlaySource.IsVisible &&
            win.TotalText.Text.StartsWith("#" + ((ReviewRow)selected).Number + " / "),
            "reading gives the freed space to the same video and preserves the timeline and review actions");
        Press(win.Lines, Key.F2);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Chinese.IsVisible && win.Chinese.Text == ((ReviewRow)selected).Chinese &&
            win.Lines.ActualHeight == manuscript && win.SeekBar.Value == position &&
            win.Screen.ActualHeight == videoHeight && win.WavePanel.ActualHeight == waveHeight &&
            win.TotalText.Text == total + " 句", "edit the same sentence and restore the exact monitor geometry");
        win.Lines.Focus();
        Click(win.ReviewSizeButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        var sizeMenu = win.ReviewSizeButton.ContextMenu!;
        Require(sizeMenu.IsOpen && sizeMenu.Items.OfType<MenuItem>().Count(item => item.Tag != null && item.IsChecked) == 1 &&
            win.StudioType.IsChecked && !win.WindowsType.IsChecked && Typography(sizeMenu, TextRenderingMode.Aliased),
            "font menu marks exactly one size");
        await Capture(sizeMenu, output, "font-menu");
        sizeMenu.IsOpen = false;
        pausedClock = win.PlayTime.Text;
        win.WindowsType.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.WindowsType.IsChecked && !win.StudioType.IsChecked && win.Chinese.FontFamily.Equals(SystemFonts.MessageFontFamily)
            && Typography(win, TextRenderingMode.Auto) && Typography(win.Chinese, TextRenderingMode.Auto)
            && win.PlayTime.Text == pausedClock && win.Lines.SelectedIndex == selectedIndex, "native type preserves cue and clock");
        await Picture("system-type");
        win.StudioType.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Chinese.FontFamily.Equals(win.FindResource("StudioFont")) &&
            Typography(win.Chinese, TextRenderingMode.Aliased), "return to bundled typography");
        Record("windows_type", SystemFonts.MessageFontFamily.Source);
        win.Width = win.MinWidth; win.Height = win.MinHeight;
        var split = win.TranscriptWidth.Width;
        win.TranscriptWidth.Width = new GridLength(434);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.PlayTime.TranslatePoint(new Point(win.PlayTime.ActualWidth, 0), win.PlayButton).X <= 0,
            "clock fits beside the play control");
        Require(win.Chinese.ActualWidth >= 230 && win.Chinese.IsVisible && win.MarkButton.IsVisible,
            "large editor fits the narrowest preview pane");
        bool Fits(FrameworkElement element, FrameworkElement parent)
        {
            var origin = element.TranslatePoint(new Point(), parent);
            return element.IsVisible && origin.X >= -1 && origin.Y >= -1 &&
                origin.X + element.ActualWidth <= parent.ActualWidth + 1 &&
                origin.Y + element.ActualHeight <= parent.ActualHeight + 1;
        }
        Require(Fits(win.Context, win.Frame) && Fits(win.ExpandButton, win.Frame) &&
            Fits(win.FromTime, win.EditorPanel) && Fits(win.ToTime, win.EditorPanel) && Fits(win.TimeRow, win.EditorPanel),
            "time inputs, listening and preview controls inside minimum bounds");
        bool SelectionVisible()
        {
            if (win.Lines.ItemContainerGenerator.ContainerFromItem(win.Lines.SelectedItem) is not ListBoxItem cell)
                return false;
            double y = cell.TranslatePoint(new Point(), win.Lines).Y, end = y + cell.ActualHeight;
            if (cell.ActualHeight > win.Lines.ActualHeight) return y < win.Lines.ActualHeight && end > 0;
            return y >= -1 && end <= win.Lines.ActualHeight + 1;
        }
        Require(SelectionVisible(), "large selected sentence remains visible after shrinking");
        void CheckWidth()
        {
            var cells = Child<VirtualizingStackPanel>(win.Lines)!.Children.OfType<ListBoxItem>()
                .Where(c => c.IsVisible && c.ActualHeight > 0).ToArray();
            Require(cells.Length > 0 && cells.All(c => c.ActualWidth <= win.Lines.ActualWidth + 1 &&
                c.ActualWidth >= win.Lines.ActualWidth - 20), "wrapped paragraphs fit the viewport");
            Require(win.Context.TranslatePoint(new Point(win.Context.ActualWidth, 0), win.ReadingToggle).X <= 0 &&
                Fits(win.MarkButton, win.EditorPanel), "review commands do not collide");
        }
        CheckWidth();
        Require(win.Chinese.ViewportHeight >= TextBlock.GetLineHeight(win.Chinese) * 2,
            "two whole translation lines at the minimum window size");
        await Picture("minimum");
        var sourceLine = (ReviewRow)win.Lines.SelectedItem;
        var visual = Child<SentenceView>((ListBoxItem)win.Lines.ItemContainerGenerator.ContainerFromItem(sourceLine))!;
        double beforeHit = visual.ActualHeight;
        win.Find.Text = string.IsNullOrWhiteSpace(sourceLine.English) ? sourceLine.Chinese : sourceLine.English;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        var marks = VisualTreeHelper.GetDrawing(visual).Children.OfType<GeometryDrawing>()
            .Where(g => g.Brush == win.FindResource("Match")).Select(g => g.Bounds.Top).Distinct().Count();
        Record("highlight_lines", marks);
        Require(marks > 0 && visual.ActualHeight == beforeHit, "highlights preserve wrapped line layout");
        await Picture("wrap");
        win.Find.Clear();
        win.TranscriptWidth.Width = split;
        win.Width = 1480; win.Height = 960;
        await ChooseSize(16);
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
            CheckWidth();
            await Picture($"width-{width}");
        }
        win.Find.Text = "the";
        Click(win.WaveToggle);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Find.ActualWidth >= 135 && win.Chinese.ActualHeight >= 40 &&
            win.Track.IsVisible && win.Screen.ActualHeight >= 78, "compact search and timeline remain usable");
        Require(Fits(win.TimeRow, win.EditorPanel) && Fits(win.Chinese, win.EditorPanel), "timing visible next to compact search");
        double shortList = win.Lines.ActualHeight, shortVideo = win.Screen.ActualHeight;
        var readingTarget = win.Lines.SelectedItem;
        var readingClock = win.SeekBar.Value;
        double shortWave = win.WavePanel.ActualHeight;
        win.Lines.Focus();
        Press(win.Lines, Key.F8);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Lines.ActualHeight >= shortList + shortWave &&
            win.WavePanel.ActualHeight == shortWave && win.Screen.ActualHeight >= shortVideo &&
            Grid.GetColumn(win.WavePanel) == Grid.GetColumn(win.ViewingPane) &&
            Math.Abs(win.ViewingPane.TranslatePoint(new Point(0, win.ViewingPane.ActualHeight), win.WavePanel).Y) <= 2 &&
            win.Lines.SelectedItem == readingTarget && win.SeekBar.Value == readingClock &&
            CurrentPlayer(win) == player, "compact reading keeps the waveform with the picture and frees the manuscript");
        Press(win.Lines, Key.F2);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Lines.ActualHeight == shortList && win.Screen.ActualHeight == shortVideo &&
            win.WavePanel.ActualHeight == shortWave && win.Find.Text == "the" &&
            win.Lines.SelectedItem == readingTarget && win.SeekBar.Value == readingClock,
            "compact editing after reading restores layout and search");
        win.Lines.Focus();
        double transcriptWidth = win.Transcript.ActualWidth, viewWidth = win.ViewingPane.ActualWidth;
        Click(win.LibraryButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.RailPanel.IsVisible && !win.Transcript.IsEnabled && win.RailWidth.ActualWidth == 0 &&
            Math.Abs(win.RailPanel.ActualWidth - transcriptWidth) < 2 && win.ViewingPane.ActualWidth == viewWidth &&
            win.RailPanel.TranslatePoint(new Point(0, win.RailPanel.ActualHeight), win.WavePanel).Y <= 1,
            "compact library covers the transcript only and preserves media width");
        Click(win.CloseLibrary);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(!win.RailPanel.IsVisible && win.Transcript.IsEnabled && win.Find.Text == "the",
            "library dismissal restores the search");
        await Picture("compact-search");
        scroll.ScrollToVerticalOffset(scroll.ScrollableHeight);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        if (!SelectionVisible())
        {
            Require(win.FollowButton.IsVisible && !win.FollowLabel.IsVisible &&
                win.FollowButton.TranslatePoint(new Point(0, win.FollowButton.ActualHeight), win.Lines).Y <= 0 &&
                win.DoneTab.TranslatePoint(new Point(win.DoneTab.ActualWidth, 0), win.FollowButton).X <= 0,
                "compact follow control clears the filters and the last caption");
            await Capture(win.Transcript, output, "compact-follow");
            Click(win.FollowButton);
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            Require(SelectionVisible(), "compact follow returns to the playing line");
        }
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
        Require(SelectionVisible(), "selected line remains fully visible when maximizing");
        win.WindowState = WindowState.Normal;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        int parked = win.Lines.SelectedIndex;
        scroll.ScrollToVerticalOffset(parked > total / 2 ? 0 : scroll.ScrollableHeight);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(!SelectionVisible(), "reading another part of the transcript");
        win.Width -= 88;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Lines.SelectedIndex == parked && !SelectionVisible(), "resizing preserves an independent scroll");
        Require(win.FollowButton.IsVisible, "a way back to the playing sentence");
        Require(win.FollowLabel.IsVisible &&
            win.FollowButton.TranslatePoint(new Point(0, win.FollowButton.ActualHeight), win.Lines).Y <= 0,
            "follow action cannot obscure the last sentence");
        win.Find.Text = "the";
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.FollowButton.IsVisible && Fits(win.FollowButton, win.TranscriptHeader) &&
            win.Find.ActualWidth >= 135 && win.Lines.SelectedIndex == parked,
            "the detached transcript still has room to search");
        win.Find.Clear();
        win.SeekBar.Value = doc.Lines[parked].End - 350;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        int pageAway = parked > total / 2 ? 0 : 1;
        scroll.ScrollToVerticalOffset(pageAway * scroll.ScrollableHeight);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Click(win.PlayButton);
        await Wait(() => win.SeekBar.Value > doc.Lines[parked + 1].Start + 150, "player crossed a cue boundary");
        Require(!SelectionVisible() && win.FollowButton.IsVisible && win.Lines.SelectedIndex == parked,
            "continuous playback respects reading ahead");
        await Capture(win.Transcript, output, "detached");
        Click(win.FollowButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(SelectionVisible() && !win.FollowButton.IsVisible && player.State == VLCState.Playing &&
            win.Lines.SelectedIndex > parked, "resume following without seeking or pausing");
        Click(win.PlayButton);
        win.Width += 88;
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Picture("focus");
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        // Follow a continuous native playback interval without snapshot requests.
        int interval = Math.Min(12000, media.Duration / 2);
        int offset = Math.Min(row.Start, Math.Max(0, media.Duration - interval - 1500));
        win.SeekBar.Value = offset;
        Click(win.PlayButton);
        await Wait(() => player.State == VLCState.Playing && win.SeekBar.Value > offset + 450, "continuous playback");
        using (var playing = player.Media!)
        using (var client = Process.GetCurrentProcess())
        {
            var begin = playing.Statistics;
            var cpu = client.TotalProcessorTime;
            double start = win.SeekBar.Value;
            var timeline = win.Lines.Items.Cast<ReviewRow>().ToArray();
            var followed = new HashSet<int>();
            int samples = 0, differences = 0;
            var wall = Stopwatch.StartNew();
            while (wall.ElapsedMilliseconds < interval && player.State == VLCState.Playing)
            {
                await Task.Delay(50);
                samples++;
                int ms = (int)win.SeekBar.Value;
                int at = ReviewRow.At(timeline, ms);
                if (win.PlayTime.Text != Format.Clock(ms, true) || at >= 0 && at != win.Lines.SelectedIndex)
                    differences++;
                followed.Add(win.Lines.SelectedIndex);
            }
            double elapsed = wall.Elapsed.TotalMilliseconds;
            var end = playing.Statistics;
            Record("playback", new
            {
                seconds = Math.Round(elapsed / 1000, 2),
                advanced_ms = win.SeekBar.Value - start, samples, differences, selected = followed.Count,
                displayed = end.DisplayedPictures - begin.DisplayedPictures,
                lost = end.LostPictures - begin.LostPictures,
                cpu_pct = Math.Round((client.TotalProcessorTime - cpu).TotalMilliseconds * 100 /
                    (elapsed * Environment.ProcessorCount), 2),
                working_set_mib = Environment.WorkingSet / 1048576
            });
            Require(win.SeekBar.Value > start && differences == 0, "selection follows the visible clock through playback");
        }
        Click(win.PlayButton);
        await Wait(() => player.State == VLCState.Paused, "pause after following the transcript");
        double parkedTime = win.SeekBar.Value;
        Click(win.JumpButton);
        win.JumpTime.Text = "99:99";
        Press(win.JumpTime, Key.Enter);
        Require(win.JumpTime.IsVisible && win.JumpHint.IsOpen && win.SeekBar.Value == parkedTime,
            "invalid jump cannot move playback");
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        await Capture(win.JumpHint, output, "jump-warning");
        Press(win.JumpTime, Key.Escape);
        Require(!win.JumpTime.IsVisible && !win.JumpHint.IsOpen && win.SeekBar.Value == parkedTime, "escape cancels time entry");
        Click(win.JumpButton);
        int jump = row.Start + 275;
        win.JumpTime.Text = Format.Clock(jump, true);
        Press(win.JumpTime, Key.Enter);
        await Wait(() => player.State == VLCState.Paused && Math.Abs(player.Time + media.VideoShiftUs / 1000 - jump) < 200,
            "paused decoder lands at requested time");
        Require(!win.JumpTime.IsVisible && win.SeekBar.Value == jump && win.Lines.SelectedIndex == index,
            "time jump keeps the interior offset");

        Click(win.LibraryButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.RailPanel.IsVisible && win.WavePanel.IsVisible, "project and wave visible before focus");
        Click(win.ExpandButton);
        Require(!win.RailPanel.IsVisible && !win.WavePanel.IsVisible && win.ExitPreview.IsVisible, "focus hides both tools");
        win.Width = 902;
        win.Height = 650;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        var lengths = doc.Lines.OrderBy(line => line.Chinese.Length + line.English.Length).ToArray();
        var shortest = lengths.FirstOrDefault(line => line.End - line.Start > 1600) ?? lengths.First();
        var longest = lengths.LastOrDefault(line => line.End - line.Start > 1600) ?? lengths.Last();
        double screen = win.Screen.ActualHeight;
        foreach (var (line, label) in new[] { (shortest, "short"), (longest, "lengthy") })
        {
            win.SeekBar.Value = line.Start;
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            Require(win.LiveChinese.Text == line.Chinese && win.LiveEnglish.Text == line.English &&
                win.Screen.ActualHeight == screen, "stable focus layout " + label);
            Record("focus_" + label, new { line.Index, video_height = screen, captions = win.LiveCaptions.ActualHeight });
            if (line.End - line.Start > 1600)
            {
                await Wait(() => Math.Abs(player.Time + media.VideoShiftUs / 1000 - line.Start) < 300, "focus seek");
                Click(win.PlayButton);
                await Wait(() => player.State == VLCState.Playing && win.SeekBar.Value > line.Start + 220, "focus decoded");
                await Capture(win, output, label, win);
            }
        }
        win.Width = 1480;
        win.Height = 960;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Click(win.ExitPreview);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.WavePanel.IsVisible && win.RailPanel.IsVisible, "exit restores project and wave");
        Click(win.LibraryButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        // Exercise short scrolls separately from jumps across the whole lecture.
        // Check realized coverage after each layout, including recycled variable-height rows.
        var panel = Child<VirtualizingStackPanel>(win.Lines) ?? throw new InvalidOperationException("Missing virtualized list");
        scroll.ScrollToVerticalOffset(0);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        int gaps = 0;
        await Sample("step_scroll_ms", 48, i => scroll.ScrollToVerticalOffset((i + 1) * 72), () =>
        {
            if (scroll.ScrollableHeight <= 0) return;
            var visible = panel.Children.OfType<ListBoxItem>().Where(item => item.IsVisible && item.ActualHeight > 0)
                .Select(item => (Y: item.TranslatePoint(new Point(), win.Lines).Y, Height: item.ActualHeight))
                .OrderBy(v => v.Y);
            double bottom = 0;
            foreach (var item in visible)
            {
                if (item.Y > bottom + 2) break;
                bottom = Math.Max(bottom, item.Y + item.Height);
            }
            if (bottom < win.Lines.ActualHeight - 2) gaps++;
        });
        Require(gaps == 0, "realized rows cover the transcript after short scrolls");

        // A fractional context rectangle can never settle on a rounded
        // viewport. Count actual routed requests, independent of CPU speed.
        win.Width = 1230; win.Height = 700;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        int brings = 0, maximumBrings = 0;
        RequestBringIntoViewEventHandler observe = (_, _) => brings++;
        win.Lines.AddHandler(FrameworkElement.RequestBringIntoViewEvent, observe, true);
        for (int i = 1; i <= 12; i++)
        {
            brings = 0;
            win.Lines.SelectedIndex = i * (total - 1) / 13;
            await Dispatcher.Yield(DispatcherPriority.ContextIdle);
            maximumBrings = Math.Max(maximumBrings, brings);
            Require(SelectionVisible(), "small viewport keeps the requested sentence visible");
        }
        win.Lines.RemoveHandler(FrameworkElement.RequestBringIntoViewEvent, observe);
        Record("max_bring_requests", maximumBrings);
        Require(maximumBrings is > 0 and < 32, "context reveal converges without repeated fractional scrolls");
        win.Width = 1480; win.Height = 960;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Click(win.FollowButton);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        double startWidth = win.Transcript.ActualWidth, startHeight = win.EditorPanel.ActualHeight;
        Press(win.TranscriptSplit, Key.Left);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.Transcript.ActualWidth < startWidth, "left arrow moves manuscript divider left");
        Press(win.TranscriptSplit, Key.Right);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Press(win.TranscriptSplit, Key.Right);
        Press(win.EditorSplit, Key.Up);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        double widthSet = win.Transcript.ActualWidth, heightSet = win.EditorPanel.ActualHeight;
        Require(widthSet > startWidth && heightSet > startHeight, "splitters accept keyboard adjustment");
        Require(Math.Abs(win.WavePanel.TranslatePoint(new Point(0, win.WavePanel.ActualHeight), win.EditorPanel).Y) <= 2,
            "wave and editor stay adjacent after a splitter adjustment");
        win.TextTab.IsChecked = true;
        win.Lines.Focus();
        Press(win.Lines, Key.F6);
        Require(win.PlayButton.IsKeyboardFocused &&
            win.PlayButton.Template.FindName("PlayFocus", win.PlayButton) is System.Windows.Shapes.Ellipse { Stroke: not null },
            "F6 moves from transcript to visible player focus");
        Press(win.PlayButton, Key.F6);
        Require(win.Chinese.IsKeyboardFocusWithin, "F6 reaches the translation field");
        Press(win.Chinese, Key.F6);
        Require(win.Track.IsKeyboardFocused, "F6 reaches the waveform");
        Click(win.WaveToggle);
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(win.WaveToggle.IsKeyboardFocused, "hiding the focused timeline keeps a visible keyboard target");
        win.Height = 520;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(!win.WavePanel.IsVisible && Fits(win.Chinese, win.Frame) && Fits(win.Screen, win.Frame),
            "custom editor height adapts to limited space");
        win.Height = 960;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(Math.Abs(win.EditorPanel.ActualHeight - heightSet) <= 1, "height restored after temporary constraint");

        var bar = win.Activity;
        bar.IsIndeterminate = true;
        bar.Visibility = Visibility.Visible;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        var fill = (Border)bar.Template.FindName("PART_Indicator", bar);
        Require(fill.HasAnimatedProperties == Palette.Motion, "activity respects system motion");
        Application.Current.Resources["Motion"] = false;
        // RemoveStoryboard detaches its clock on the next timing tick, which
        // may be later than the current dispatcher's idle notification.
        await Wait(() => !fill.HasAnimatedProperties, "progress animation clock removed", 1);
        Require(fill.RenderTransform.Value.M11 < 1 && fill.RenderTransformOrigin.X == .5,
            "motion off displays a stationary segment for unknown progress");
        bar.IsIndeterminate = false;
        bar.Value = 25;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(fill.RenderTransform.Value.IsIdentity && Math.Abs(fill.ActualWidth - bar.ActualWidth / 4) < 1,
            "measured progress has its true width");
        bar.Visibility = Visibility.Collapsed;
        Application.Current.Resources["Motion"] = Palette.Motion;

        int inspection = Array.FindIndex(doc.Lines, l => l.TranslationChecks.Any(e => e.Level == "review"));
        if (inspection >= 0)
        {
            win.Lines.SelectedIndex = inspection;
            Click(win.EvidenceBox);
            string pendingEvidence = win.EvidenceText.Text;
            await win.ReviewLine();
            win.Lines.SelectedIndex = inspection;
            Require(win.EvidenceSummary.Text.Contains("已核对") && !win.EvidenceText.Text.Contains("待确认") &&
                doc.Lines[inspection].TranslationChecks.All(e => win.EvidenceText.Text.Contains(e.Message)),
                "confirmed sentences retain the original finding without a second pending request");
            await win.ReviewLine(toggle: true);
            Require(win.EvidenceText.Text == pendingEvidence, "unmarking restores the pending finding");
            win.TextTab.IsChecked = true;
        }
        var penultimate = doc.Lines[total - 2];
        win.DoneTab.IsChecked = true;
        win.Find.Text = "the";
        int point = penultimate.Start + Math.Min(317, (penultimate.End - penultimate.Start) / 2);
        win.SeekBar.Value = point;
        Require(win.Lines.SelectedIndex == total - 2 && win.AllTab.IsChecked == true && win.Find.Text == "the" &&
            win.SeekBar.Value == point, "seek outside a filter keeps both the search query and exact media position");
        win.Find.Clear();
        string draft = win.Chinese.Text + "（草稿）";
        var checkpoint = Stopwatch.StartNew();
        string draftPath = Path.Combine(store.Root, "Drafts", project.Id + ".json");
        int changes = 0;
        while (checkpoint.ElapsedMilliseconds < 5000 && !File.Exists(draftPath))
        {
            win.Chinese.Text = draft + ++changes;
            await Task.Delay(80);
        }
        Record("continuous_input_ms", checkpoint.ElapsedMilliseconds);
        var auto = Workspace.Read<Draft>(draftPath);
        Require(changes > 1 && auto != null && auto.Revision == doc.Revision &&
            auto.Cues[total - 2].Text.StartsWith(draft, StringComparison.Ordinal),
            "continuous typing checkpoints without waiting for an idle gap");
        Require(Workspace.Read<Project>(Path.Combine(store.Root, "Library", project.Id + ".json"))?.Position == point,
            "a crash can reopen the active sentence before a normal close");
        win.Chinese.Text = draft;
        await ChooseSize(18);
        Require(win.Chinese.Text == draft && win.SaveButton.IsEnabled, "reading size preserves unsaved input");
        win.WindowsType.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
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
        Require(reopen.Chinese.FontSize == 18, "reading size survives restart");
        Require(reopen.WindowsType.IsChecked && reopen.Chinese.FontFamily.Equals(SystemFonts.MessageFontFamily),
            "Windows type survives restart");
        Require(reopen.Chinese.Text == draft, "selected sentence restored with its draft");
        Require(reopen.SeekBar.Value == point && reopen.PlayTime.Text == Format.Clock(point, true),
            "reopen at the saved offset inside a sentence");
        reopen.Width = 1480; reopen.Height = 960;
        await Dispatcher.Yield(DispatcherPriority.ContextIdle);
        Require(!reopen.WavePanel.IsVisible && Math.Abs(reopen.Transcript.ActualWidth - widthSet) <= 1 &&
            Math.Abs(reopen.EditorPanel.ActualHeight - heightSet) <= 1, "panel preferences survive compact restart");
        reopen.UndoLine.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(!reopen.SaveButton.IsEnabled && store.GetDraft(project) == null &&
            reopen.Projects.SelectedItem is Project { HasDraft: false } restored &&
            reopen.ProjectStatus.Text == restored.Status, "revert clears the draft and restores task status");
        reopen.Close();
        Require(!reopen.IsVisible, "can close an unchanged project");
        using var process = Process.GetCurrentProcess();
        Record("peak_process_mib", process.PeakWorkingSet64 / 1048576);
        var after = await engine.Open(project);
        Require(doc.Revision == after.Revision, "unchanged real job");
    }
}
