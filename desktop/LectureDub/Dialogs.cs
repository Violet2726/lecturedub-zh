using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Documents;
using System.Windows.Shell;
using System.Windows.Media;
using System.Windows.Media.Animation;
using Microsoft.Win32;

namespace LectureDub;

/// <summary>Common shell for short, keyboard-accessible tasks. All panels scroll on smaller displays.</summary>
internal class Dialogs : Window
{
    protected StackPanel Body { get; private set; } = new();
    protected readonly StackPanel Actions = new() { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBox alertText;
    private readonly Border alert;
    protected readonly Button Accept, Back;

    public Dialogs(string title, string accept, int width = 565, string icon = "Info")
    {
        Title = title + "   ·   LectureDub";
        Style = (Style)FindResource("WindowStyle");
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ShowInTaskbar = false;
        ResizeMode = ResizeMode.NoResize;
        SizeToContent = SizeToContent.Height;
        Width = Math.Min(width, SystemParameters.WorkArea.Width - 24);
        MaxHeight = Math.Min(850, SystemParameters.WorkArea.Height - 28);
        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 59, ResizeBorderThickness = new Thickness(), GlassFrameThickness = new Thickness(1),
            UseAeroCaptionButtons = false
        });
        var frame = new DockPanel();
        var heading = new DockPanel { Margin = new Thickness(24, 0, 16, 0), Height = 62 };
        var close = new Button
        {
            Style = (Style)FindResource("ActionIcon"), ToolTip = "关闭    Esc", Content = FindResource("Icon.Close"),
            FontSize = 15, VerticalAlignment = VerticalAlignment.Center
        };
        WindowChrome.SetIsHitTestVisibleInChrome(close, true);
        close.Click += (_, _) => Close();
        DockPanel.SetDock(close, Dock.Right);
        heading.Children.Add(close);
        string tint = icon == "Warn" ? "Amber" : icon == "Check" ? "Success" : "Accent";
        heading.Children.Add(Symbol(icon, 20, tint));
        var label = Text(title, "Text", 17, true);
        label.VerticalAlignment = VerticalAlignment.Center;
        label.Margin = new Thickness(11, 0, 0, 0);
        heading.Children.Add(label);
        DockPanel.SetDock(heading, Dock.Top);
        frame.Children.Add(heading);

        Back = ActionButton("取消", "Flat");
        Back.IsCancel = true;
        Accept = ActionButton(accept, "Primary");
        Accept.IsDefault = true;
        Actions.Children.Add(Back);
        Actions.Children.Add(Accept);
        var footer = new Border
        {
            Child = Actions, Background = Ink("Rail"), BorderBrush = Ink("Divider"),
            BorderThickness = new Thickness(0, 1, 0, 0), Padding = new Thickness(24, 14, 24, 14)
        };
        DockPanel.SetDock(footer, Dock.Bottom);
        frame.Children.Add(footer);
        alertText = new TextBox
        {
            IsReadOnly = true, FontSize = 13, Foreground = Ink("Amber"), Background = Brushes.Transparent,
            BorderThickness = new Thickness(), Padding = new Thickness(), MinHeight = 0, MaxHeight = 86,
            TextWrapping = TextWrapping.Wrap, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Margin = new Thickness(9, 0, 0, 0)
        };
        AutomationProperties.SetName(alertText, "操作提示");
        AutomationProperties.SetLiveSetting(alertText, AutomationLiveSetting.Assertive);
        alert = new Border
        {
            Visibility = Visibility.Collapsed, Background = Ink("Caution"), CornerRadius = (CornerRadius)FindResource("PanelCorner"),
            Padding = new Thickness(12, 10, 12, 10), Margin = new Thickness(24, 0, 24, 14),
            Child = new DockPanel { Children = { Symbol("Warn", 16, "Amber"), alertText } }
        };
        DockPanel.SetDock(alert, Dock.Bottom);
        frame.Children.Add(alert);
        Body.Margin = new Thickness(24, 2, 24, 22);
        frame.Children.Add(new ScrollViewer
        {
            Focusable = false, Content = Body,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
        });
        frame.Background = Ink("Panel");
        Content = frame;
    }

    // A WPF adorner cannot cover the native video surface. Keep the window
    // containing text opaque and shade the owner with one non-activating layer.
    internal bool? Present()
    {
        if (Owner is not MainWindow main || SystemParameters.HighContrast) return ShowDialog();
        var shade = new Window
        {
            Owner = main, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            WindowStyle = WindowStyle.None, AllowsTransparency = true, ResizeMode = ResizeMode.NoResize,
            ShowInTaskbar = false, ShowActivated = false, Focusable = false, IsHitTestVisible = false,
            Width = main.ActualWidth, Height = main.ActualHeight, Background = Brushes.Black, Opacity = .42
        };
        try
        {
            shade.Show();
            if (Palette.Motion)
                shade.BeginAnimation(OpacityProperty, new DoubleAnimation(0, .42, TimeSpan.FromMilliseconds(125))
                    { DecelerationRatio = .7, FillBehavior = FillBehavior.Stop });
            return ShowDialog();
        }
        finally { shade.Close(); }
    }

    private Brush Ink(string name) => (Brush)FindResource(name);

    protected ContentControl Symbol(string name, double size, string color) => new()
    {
        Style = (Style)FindResource("Glyph"), Content = FindResource("Icon." + name),
        FontSize = size, Foreground = Ink(color)
    };

    protected static void FocusIssue(TextBox field)
    {
        field.Focus();
        field.BringIntoView();
        field.SelectAll();
        // The filename and extension are at the far end of a long absolute path.
        field.ScrollToHorizontalOffset(field.ExtentWidth);
    }

    protected void ShowError(string? message, TextBox? field = null)
    {
        if (field != null) FocusIssue(field);
        alertText.Text = message;
        alertText.ScrollToHome();
        alert.Visibility = string.IsNullOrWhiteSpace(message) ? Visibility.Collapsed : Visibility.Visible;
    }

    internal static bool Notice(Window owner, string title, string body, string? action = null)
    {
        var d = new Dialogs(title, action ?? "知道了", 498, action == null ? "Info" : "Warn") { Owner = owner };
        d.Add(body, "Sub");
        if (action == null) d.Back.Visibility = Visibility.Collapsed;
        else
        {
            d.Accept.IsDefault = false;
            d.Back.IsDefault = true;
            d.Loaded += (_, _) => d.Back.Focus();
        }
        d.Accept.Click += (_, _) => d.DialogResult = true;
        return d.Present() == true;
    }

    protected TextBlock Text(string text, string color = "Sub", double size = 14, bool bold = false) => new()
    {
        Text = text,
        Foreground = Ink(color),
        TextWrapping = TextWrapping.Wrap,
        FontSize = size,
        LineHeight = SentenceView.Leading(size),
        FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
        Margin = new Thickness(0, 3, 0, 5)
    };

    protected TextBlock Add(string text, string color = "Sub", double size = 14, bool bold = false)
    {
        var item = Text(text, color, size, bold);
        Body.Children.Add(item);
        return item;
    }

    protected void PanelFor(UIElement content) => Body.Children.Add(new Border
    {
        Background = Ink("Field"),
        CornerRadius = (CornerRadius)FindResource("PanelCorner"),
        Child = content,
        Padding = new Thickness(14, 10, 14, 10)
    });

    protected void MediaSummary(string[] files, MediaInfo? media, string? status = null, bool choosingAudio = false)
    {
        bool many = files.Length > 1;
        var source = new DockPanel();
        if (Project.Thumbnail(media?.Poster) is { } thumbnail)
        {
            source.Children.Add(new Image
            {
                Source = thumbnail,
                Width = 104,
                Height = 60,
                Stretch = Stretch.Uniform,
                Margin = new Thickness(0, 0, 14, 0)
            });
        }
        var summary = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        var name = Text(many ? $"已选择 {files.Length} 个视频" : Path.GetFileName(files[0]), "Text", 15, true);
        name.TextWrapping = TextWrapping.NoWrap;
        name.TextTrimming = TextTrimming.CharacterEllipsis;
        name.ToolTip = many ? string.Join("\n", files.Take(8)) : files[0];
        summary.Children.Add(name);
        summary.Children.Add(Text(media == null ? "每个视频独立建任务，按选择顺序处理" :
            $"{Format.Clock(media.Duration)}   ·   {media.Width} × {media.Height}   ·   {media.Codec.ToUpperInvariant()}   ·   " +
            (choosingAudio ? $"{media.AudioStreams} 条音轨" : media.AudioSummary), "Muted", 12));
        if (status != null)
        {
            var state = Text(status, status == "成片就绪" ? "Success" : "Sub", 13);
            state.Margin = new Thickness(12, 0, 0, 0);
            state.VerticalAlignment = VerticalAlignment.Center;
            DockPanel.SetDock(state, Dock.Right);
            source.Children.Add(state);
        }
        source.Children.Add(summary);
        Body.Children.Add(new Border
        {
            BorderBrush = Ink("Divider"), BorderThickness = new Thickness(0, 0, 0, 1),
            Padding = new Thickness(0, 0, 0, 14), Child = source
        });
    }

    protected void Section(string label)
    {
        var t = Add(label, "Text", 14);
        t.FontWeight = FontWeights.Medium;
        t.Margin = new Thickness(0, 17, 0, 6);
    }

    protected Button ActionButton(string text, string? style = null)
    {
        var button = new Button { Content = text, Margin = new Thickness(8, 0, 0, 0), MinHeight = 36, MinWidth = 76 };
        if (style != null) button.Style = (Style)FindResource(style);
        return button;
    }

    protected Action MoreOptions(string title, string hint, bool opened)
    {
        var toggle = ActionButton("", "Flat");
        var chevron = Symbol("Next", 13, "Sub");
        var extra = new StackPanel();
        var name = Text(title, "Text", 14, true);
        name.Margin = new Thickness(7, 0, 12, 0);
        var detail = Text(hint, "Muted", 12);
        detail.Margin = new Thickness();
        detail.VerticalAlignment = VerticalAlignment.Center;
        toggle.Content = new StackPanel { Orientation = Orientation.Horizontal, Children = { chevron, name, detail } };
        toggle.Margin = new Thickness(0, 12, 0, 1);
        toggle.Padding = new Thickness(0, 4, 8, 4);
        toggle.HorizontalContentAlignment = HorizontalAlignment.Left;
        AutomationProperties.SetName(toggle, title);
        Body.Children.Add(toggle);
        Body.Children.Add(extra);
        Body = extra;
        void Expand(bool expand)
        {
            chevron.Content = FindResource(expand ? "Icon.Down" : "Icon.Next");
            extra.Visibility = expand ? Visibility.Visible : Visibility.Collapsed;
            toggle.ToolTip = expand ? "收起" + title : "展开" + title;
        }
        Expand(opened);
        toggle.Click += (_, _) =>
        {
            Expand(extra.Visibility != Visibility.Visible);
            if (extra.IsVisible) Dispatcher.InvokeAsync(extra.BringIntoView, System.Windows.Threading.DispatcherPriority.Loaded);
        };
        return () => Expand(true);
    }

    protected static string PathValue(TextBox field)
    {
        // Explorer's "Copy as path" encloses one absolute path in double quotes.
        var text = field.Text.Trim();
        return text.Length >= 2 && text[0] == '"' && text[^1] == '"' ? text[1..^1] : text;
    }

    protected static bool MatchesFilter(string filter, string value) =>
        filter.Split('|')[1].Split(';').Any(pattern => value.EndsWith(pattern[1..], StringComparison.OrdinalIgnoreCase));

    protected TextBox FileField(string label, string? filter, string? path = null, string? hint = null, bool optional = false)
    {
        var row = new DockPanel { Margin = new Thickness(0, 5, 0, 5) };
        System.Windows.Input.KeyboardNavigation.SetTabNavigation(row, System.Windows.Input.KeyboardNavigationMode.Local);
        var caption = Text(label, "Sub", 13);
        caption.Width = 85;
        caption.VerticalAlignment = VerticalAlignment.Center;
        row.Children.Add(caption);
        var button = ActionButton("", "Flat");
        button.TabIndex = 2;
        button.MinWidth = 38;
        button.Margin = new Thickness(4, 0, 0, 0);
        button.Padding = new Thickness(4);
        button.Content = Symbol("Folder", 17, "Sub");
        button.ToolTip = "浏览" + label;
        AutomationProperties.SetName(button, "选择" + label);
        DockPanel.SetDock(button, Dock.Right);
        row.Children.Add(button);
        var field = new TextBox { Text = path ?? "", Tag = hint, FontSize = 13, MinHeight = 36, AllowDrop = true, TabIndex = 0 };
        var clear = new Button
        {
            Content = FindResource("Icon.Close"), Style = (Style)FindResource("ActionIcon"), TabIndex = 1,
            HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 4, 0), ToolTip = "清空" + label, FontSize = 13
        };
        clear.Click += (_, _) => { field.Clear(); field.Focus(); };
        AutomationProperties.SetName(field, label);
        AutomationProperties.SetHelpText(field, (hint ?? label) + "。可拖入或粘贴本地路径。");
        // Show the distinguishing part first while retaining the actual path for
        // keyboard editing, copying, assistive technology and engine requests.
        var preview = new TextBlock
        {
            FontSize = 13,
            TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center
        };
        var cover = new Border
        {
            Background = (Brush)FindResource("Field"), CornerRadius = new CornerRadius(5),
            IsHitTestVisible = false, Margin = new Thickness(1), Child = preview
        };
        void ShowPath()
        {
            string value = PathValue(field);
            bool canClear = optional && value.Length > 0;
            clear.Visibility = canClear ? Visibility.Visible : Visibility.Collapsed;
            var padding = new Thickness(10, 6, canClear ? 35 : 10, 6);
            preview.Margin = field.Padding = padding;
            field.ToolTip = value.Length == 0 ? "拖入或粘贴本地路径" : value;
            cover.Visibility = field.IsKeyboardFocusWithin || value.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
            if (cover.Visibility != Visibility.Visible) return;
            var trimmed = Path.TrimEndingDirectorySeparator(value);
            string name = Path.GetFileName(trimmed);
            preview.Inlines.Clear();
            preview.Inlines.Add(new Run(name.Length == 0 ? value : name) { FontWeight = FontWeights.SemiBold });
            if (name.Length > 0 && Path.GetDirectoryName(trimmed) is { Length: > 0 } parent)
                preview.Inlines.Add(new Run("    " + parent) { Foreground = (Brush)FindResource("Muted") });
        }
        field.IsKeyboardFocusWithinChanged += (_, _) => ShowPath();
        field.TextChanged += (_, _) => { ShowError(null); ShowPath(); };
        ShowPath();
        void DropPath(object sender, DragEventArgs e)
        {
            if (!e.Data.GetDataPresent(DataFormats.FileDrop)) return;
            e.Handled = true;
            e.Effects = DragDropEffects.None;
            if (e.Data.GetData(DataFormats.FileDrop) is not string[] { Length: 1 } paths ||
                !Workspace.IsLocal(paths[0]) || !(filter == null ? Directory.Exists(paths[0]) :
                    MatchesFilter(filter, paths[0]) && File.Exists(paths[0]))) return;
            e.Effects = DragDropEffects.Copy;
            if (e.RoutedEvent == DragDrop.PreviewDropEvent) field.Text = paths[0];
        }
        field.PreviewDragEnter += DropPath;
        field.PreviewDragOver += DropPath;
        field.PreviewDrop += DropPath;
        button.Click += (_, _) =>
        {
            if (filter == null)
            {
                var dialog = new OpenFolderDialog { Title = label };
                if (dialog.ShowDialog(this) == true) field.Text = dialog.FolderName;
            }
            else
            {
                var dialog = new OpenFileDialog { Title = label, Filter = filter };
                if (dialog.ShowDialog(this) == true) field.Text = dialog.FileName;
            }
            field.CaretIndex = field.Text.Length;
        };
        row.Children.Add(new Grid { Children = { field, cover, clear } });
        Body.Children.Add(row);
        return field;
    }

    protected CheckBox Check(string title, bool value)
    {
        var box = new CheckBox
        {
            Content = title,
            IsChecked = value,
            HorizontalAlignment = HorizontalAlignment.Left,
            Margin = new Thickness(0, 6, 0, 5),
            VerticalContentAlignment = VerticalAlignment.Center
        };
        Body.Children.Add(box);
        return box;
    }

    internal static string? Reading(Window owner, Line line)
    {
        var d = new Dialogs($"第 {line.Index} 句的读法", "保存读稿", 590, "Mic") { Owner = owner };
        d.Add("画面字幕", "Muted", 13);
        d.Add(line.Chinese, "Text", 16);
        d.Section("指定朗读稿");
        var edit = new TextBox
        {
            Text = line.Spoken,
            TextWrapping = TextWrapping.Wrap,
            VerticalContentAlignment = VerticalAlignment.Top,
            MinHeight = 78,
            MaxHeight = 185,
            FontSize = 16,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        AutomationProperties.SetName(edit, "指定朗读稿");
        d.Body.Children.Add(edit);
        d.Add("按实际读音填写，例如将变量 x 写成“艾克斯”。仅用于本句配音，字幕不变。", "Muted", 13);
        if (line.CustomSpoken)
        {
            var reset = d.ActionButton("恢复自动读稿", "Flat");
            d.Actions.Children.Insert(0, reset);
            reset.Click += (_, _) => { edit.Text = ""; d.DialogResult = true; };
        }
        d.Accept.Click += (_, _) =>
        {
            if (string.IsNullOrWhiteSpace(edit.Text)) { d.ShowError("请填写要朗读的文字。", edit); return; }
            d.DialogResult = true;
        };
        edit.TextChanged += (_, _) => d.ShowError(null);
        d.Loaded += (_, _) => edit.Focus();
        return d.Present() == true ? edit.Text.Trim() : null;
    }

    internal static bool English(Window owner, Cue[] cues, int[] indices)
    {
        var d = new Dialogs("修订英文原稿", "保存原稿", 620, "Edit") { Owner = owner };
        d.Add("仅显示与本句时间相交的原文。英文可能对应多句中文，改动会影响相关语段的自动翻译。", "Muted", 13);
        var fields = new List<TextBox>();
        foreach (int i in indices)
        {
            var c = cues[i];
            d.Section($"EN  {i + 1}      {Format.Clock(c.Start, true)}   –   {Format.Clock(c.End, true)}");
            var edit = new TextBox
            {
                Text = c.Text,
                TextWrapping = TextWrapping.Wrap,
                VerticalContentAlignment = VerticalAlignment.Top,
                MinHeight = 60,
                MaxHeight = 160,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto
            };
            AutomationProperties.SetName(edit, $"英文原稿第 {i + 1} 句");
            edit.TextChanged += (_, _) => d.ShowError(null);
            fields.Add(edit);
            d.Body.Children.Add(edit);
        }
        d.Loaded += (_, _) => fields[0].Focus();
        d.Accept.Click += (_, _) =>
        {
            if (fields.FirstOrDefault(f => string.IsNullOrWhiteSpace(f.Text)) is { } empty)
            { d.ShowError("请保留每个时段的原文。", empty); return; }
            for (int j = 0; j < indices.Length; j++)
            {
                int i = indices[j];
                cues[i] = cues[i] with { Text = fields[j].Text.Trim() };
            }
            d.DialogResult = true;
        };
        return d.Present() == true;
    }

    internal static (string Folder, bool Voice)? Delivery(Window owner, Project project, IReadOnlyList<ReviewRow> rows)
    {
        var d = new Dialogs("导出成片", "校验并导出", 626, "Export") { Owner = owner };
        d.MediaSummary([project.Input], project.Media, "成片就绪");
        int reviewed = rows.Count(r => r.Reviewed), flags = rows.Count(r => r.NeedsReview);
        var review = new DockPanel { Margin = new Thickness(0, 14, 0, 0) };
        var pending = d.Text($"机器提示待复核  {flags} 句", flags > 0 ? "Amber" : "Muted", 13);
        DockPanel.SetDock(pending, Dock.Right);
        review.Children.Add(pending);
        review.Children.Add(d.Text($"人工核对  {reviewed} / {rows.Count} 句", "Text", 13));
        d.Body.Children.Add(review);
        var progress = new ProgressBar { Maximum = rows.Count, Value = reviewed,
            Foreground = d.Ink(reviewed == rows.Count ? "Success" : "ActiveLine"), Height = 3,
            Margin = new Thickness(0, 2, 0, 6) };
        AutomationProperties.SetName(progress, "本版人工核对进度");
        d.Body.Children.Add(progress);
        d.Add(reviewed == rows.Count ? "已核对本版全部句子。导出时将校验成片和副本。" :
            "可导出当前版本。文件校验只检查完整性，译文和听感仍需人工判断。", "Muted", 12);
        d.Section("交付内容");
        var contents = new StackPanel();
        void Artifact(string icon, string label, string files)
        {
            var line = new DockPanel { LastChildFill = false, MinHeight = 32 };
            var caption = d.Text(label, "Text", 13);
            caption.Margin = new Thickness(10, 0, 0, 0);
            caption.VerticalAlignment = VerticalAlignment.Center;
            line.Children.Add(d.Symbol(icon, 16, "Muted"));
            line.Children.Add(caption);
            var paths = d.Text(files, "Sub", 12.5);
            paths.FontFamily = (FontFamily)d.FindResource("Mono");
            paths.VerticalAlignment = VerticalAlignment.Center;
            DockPanel.SetDock(paths, Dock.Right);
            line.Children.Add(paths);
            contents.Children.Add(line);
        }
        Artifact("Film", "配音视频", "dubbed.mp4");
        Artifact("Captions", "双语字幕", "zh.srt    ·    en.srt");
        Artifact("Check", "校验清单", "delivery.json    ·    SHA-256");
        d.PanelFor(contents);
        var voice = d.Check("附带对齐后的普通话干声    ·    mandarin.wav，48 kHz", false);
        d.Section("交付位置");
        var rootPath = Path.GetDirectoryName(project.LastExport) ?? Environment.GetFolderPath(Environment.SpecialFolder.MyVideos);
        if (!Workspace.IsLocal(rootPath) || !Directory.Exists(rootPath))
            rootPath = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var folder = d.FileField("保存到", null, rootPath);
        var row = new DockPanel { Margin = new Thickness(0, 4, 0, 4) };
        var label = d.Text("文件夹名", "Sub", 13);
        label.VerticalAlignment = VerticalAlignment.Center;
        label.Width = 85;
        row.Children.Add(label);
        string stem = project.Name + " · 中文配音", suggested = stem;
        for (int n = 2; Path.Exists(Path.Combine(rootPath, suggested)); n++) suggested = $"{stem} ({n})";
        var file = new TextBox { MinHeight = 36, Text = suggested, Margin = new Thickness(0, 0, 42, 0) };
        AutomationProperties.SetName(file, "新建交付文件夹名称");
        row.Children.Add(file);
        d.Body.Children.Add(row);
        var preview = d.Add("", "Muted", 12);
        preview.MaxHeight = 58;
        preview.TextTrimming = TextTrimming.CharacterEllipsis;
        void UpdateTarget()
        {
            preview.Text = Path.Join(PathValue(folder), file.Text.Trim());
            preview.ToolTip = preview.Text;
            d.ShowError(null);
        }
        file.TextChanged += (_, _) => UpdateTarget();
        folder.TextChanged += (_, _) => UpdateTarget();
        UpdateTarget();
        d.Add("将新建文件夹，不覆盖已有文件。请在授权范围内分发并注明 AI 配音。", "Muted", 12);
        string? target = null;
        d.Accept.Click += (_, _) =>
        {
            string root = PathValue(folder), title = file.Text.Trim();
            if (!Workspace.IsLocal(root) || !Directory.Exists(root))
            { d.ShowError("请选择一个已存在的本地目录。", folder); return; }
            if (!Workspace.ValidFolderName(title))
            { d.ShowError("请输入有效的新文件夹名称，避免使用路径、保留名称或结尾的句点。", file); return; }
            target = Path.GetFullPath(Path.Combine(root, title));
            if (Workspace.Within(project.Output, target))
            { d.ShowError("请选择当前任务目录之外的位置，避免交付文件与工作稿混在一起。", folder); return; }
            if (Path.Exists(target))
            { d.ShowError("目标已存在，请更换名称。", file); return; }
            d.DialogResult = true;
        };
        return d.Present() == true ? (target!, voice.IsChecked == true) : null;
    }

    internal static bool Delivered(Window owner, string folder)
    {
        var d = new Dialogs("成片已导出", "打开文件夹", icon: "Check") { Owner = owner };
        d.Add("成片和字幕已保存，交付副本的 SHA-256 校验通过。", "Success", 14, true);
        d.PanelFor(d.Location("交付目录", folder));
        d.Back.Content = "完成";
        d.Accept.Click += (_, _) => d.DialogResult = true;
        return d.Present() == true;
    }

    private void ShowReference()
    {
        Back.Visibility = Visibility.Collapsed;
        Accept.Click += (_, _) => Close();
        Accept.IsCancel = true;
        Present();
    }

    private TextBox Location(string name, string path)
    {
        var text = new TextBox
        {
            Text = path, IsReadOnly = true, TextWrapping = TextWrapping.Wrap, FontSize = 13,
            Background = Brushes.Transparent, Foreground = Ink("Sub"), BorderThickness = new Thickness(),
            Padding = new Thickness(0, 4, 0, 4), MinHeight = 0, MaxHeight = 80,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        AutomationProperties.SetName(text, name);
        return text;
    }

    internal static void Details(Window owner, Project p, Document? doc)
    {
        var d = new Dialogs("任务详情", "完成", 690, "Wave") { Owner = owner };
        d.MediaSummary([p.Input], p.Media, p.Status);
        d.ShowError(p.OpenError ?? p.Error);
        if (doc is { Stages.Length: > 0 })
        {
            d.Section("当前版本的生成记录");
            var stats = new UniformGrid { Rows = 1 };
            void Number(string label, string value)
            {
                var heading = d.Text(label, "Muted", 12);
                var amount = d.Text(value, "Text", 16, true);
                amount.Typography.NumeralAlignment = FontNumeralAlignment.Tabular;
                stats.Children.Add(new StackPanel { Children = { heading, amount } });
            }
            Number("双语稿", $"{doc.Lines.Length:N0} 句");
            if (doc.Seconds is double seconds)
            {
                Number("处理用时", $"{seconds:N1} 秒");
                if (p.Media.Duration > 0) Number("用时 / 片长", $"{seconds * 1000 / p.Media.Duration:0.00}×");
            }
            if (doc.PeakMib is double peak) Number("整卡峰值", $"{peak:N0} MiB");
            d.Body.Children.Add(stats);
            double longest = Math.Max(.001, doc.Stages.Max(m => m.Seconds));
            var stages = new StackPanel();
            foreach (var metric in doc.Stages)
            {
                var line = new DockPanel { Margin = new Thickness(0, 1, 0, 1) };
                var duration = d.Text($"{metric.Seconds:N2} s", "Sub", 12);
                duration.Typography.NumeralAlignment = FontNumeralAlignment.Tabular;
                duration.Width = 88;
                duration.TextAlignment = TextAlignment.Right;
                DockPanel.SetDock(duration, Dock.Right);
                line.Children.Add(duration);
                var bar = new Border
                {
                    Background = d.Ink("Edge"), Width = 118, Height = 5, CornerRadius = new CornerRadius(2),
                    Child = new Border
                    {
                        Background = d.Ink("ActiveLine"), Width = 118 * Math.Clamp(metric.Seconds / longest, 0, 1),
                        HorizontalAlignment = HorizontalAlignment.Left, CornerRadius = new CornerRadius(2)
                    },
                    ToolTip = "条长相对于用时最长的阶段"
                };
                DockPanel.SetDock(bar, Dock.Right);
                line.Children.Add(bar);
                line.Children.Add(d.Text(metric.Summary ?? metric.Stage, "Sub", 13));
                stages.Children.Add(line);
            }
            d.PanelFor(stages);
            d.Add("复用已生成内容会缩短用时。整卡峰值包含其他程序占用的显存。", "Muted", 12);
        }

        d.Section("文件位置");
        void PathRow(string name, string path)
        {
            var label = d.Text(name, "Muted", 13);
            label.Width = 77;
            d.Body.Children.Add(new DockPanel { Children = { label, d.Location(name, path) } });
        }
        PathRow("原片", p.Input);
        PathRow("工作目录", p.Output);
        if (p.LastExport != null) PathRow("最近交付", p.LastExport);
        d.ShowReference();
    }

    internal static void Shortcuts(Window owner)
    {
        var d = new Dialogs("键盘操作", "完成", 762, "Keyboard") { Owner = owner };
        var grid = new UniformGrid { Columns = 2, Rows = 1 };
        var left = new StackPanel { Margin = new Thickness(0, 0, 20, 0) };
        var right = new StackPanel { Margin = new Thickness(20, 0, 0, 0) };
        grid.Children.Add(left);
        grid.Children.Add(right);
        d.Body.Children.Add(grid);
        void Group(StackPanel column, string title, params (string Action, string Keys)[] rows)
        {
            var label = d.Text(title, "Text", 15, true);
            label.Margin = new Thickness(0, column.Children.Count == 0 ? 0 : 20, 0, 9);
            column.Children.Add(label);
            foreach (var (action, keys) in rows)
            {
                var key = new Border
                {
                    Background = d.Ink("Raised"), CornerRadius = new CornerRadius(5),
                    VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 0, 0, 0),
                    Child = new TextBlock
                    {
                        Text = keys, Style = (Style)d.FindResource("Keycap"), Foreground = d.Ink("Sub"),
                        Padding = new Thickness(7, 2, 7, 2), MinWidth = 24, TextAlignment = TextAlignment.Center
                    }
                };
                DockPanel.SetDock(key, Dock.Right);
                var text = d.Text(action, "Sub", 13);
                text.VerticalAlignment = VerticalAlignment.Center;
                column.Children.Add(new DockPanel { MinHeight = 30, Children = { key, text } });
            }
        }
        Group(left, "双语校对",
            ("上一句或下一句", "Alt + ↑ / ↓"), ("编辑译文", "F2"), ("收起或展开修订区", "F8"),
            ("核对并继续", "Ctrl + Enter"),
            ("下一处机器提示", "F4"), ("下一句未核对", "Shift + F4"), ("修改读稿", "Ctrl + R"), ("撤销或重做", "Ctrl + Z / Y"),
            ("保存工作稿", "Ctrl + S"), ("查找文字或 #序号", "Ctrl + F"), ("下一处匹配", "Enter / F3"),
            ("上一处匹配", "Shift + F3"));
        Group(left, "任务",
            ("导入视频", "Ctrl + O"), ("展开或收起任务库", "Ctrl + B"), ("导出成片", "Ctrl + E"));
        Group(right, "播放与时间轴",
            ("播放或暂停", "空格"), ("听原声或配音", "Ctrl + 1 / 2"), ("循环当前句", "L"),
            ("跳到指定时间", "Ctrl + G"), ("显示或隐藏时间轴", "Ctrl + T"), ("聚焦本句波形", "Z"),
            ("时间轴定位 ±100 ms", "← / →"), ("时间轴定位 ±1 秒", "Shift + ← / →"),
            ("设置起点或终点", "I / O"), ("时间框微调 ±100 ms", "↑ / ↓"), ("时间框微调 ±10 ms", "Shift + ↑ / ↓"));
        Group(right, "工作区",
            ("切换区域，按住 Shift 反向", "F6"), ("放大预览或返回", "F11"),
            ("调整字号或还原", "Ctrl + 加减号 / 0"), ("取消操作或返回校对", "Esc"));
        d.ShowReference();
    }

    public const string VideoTypes = "视频文件|*.mp4;*.mkv;*.mov;*.webm;*.m4v;*.avi;*.ts;*.m2ts;*.wmv;*.flv;*.mpg;*.mpeg";
}
