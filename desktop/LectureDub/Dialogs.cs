using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using Microsoft.Win32;

namespace LectureDub;

/// <summary>Common shell for short, keyboard-accessible tasks. All panels scroll on smaller displays.</summary>
internal class Dialogs : Window
{
    protected StackPanel Body { get; private set; } = new();
    protected readonly StackPanel Actions = new() { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
    protected readonly TextBlock Alert;
    protected readonly Button Accept, Back;

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(nint handle, int attribute, ref int value, int size);

    public Dialogs(string title, string accept, int width = 565)
    {
        Title = title + "   ·   LectureDub";
        Style = (Style)FindResource("WindowStyle");
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ShowInTaskbar = false;
        ResizeMode = ResizeMode.NoResize;
        SizeToContent = SizeToContent.Height;
        Width = width;
        MaxHeight = Math.Min(930, SystemParameters.WorkArea.Height - 36);
        SourceInitialized += (_, _) =>
        {
            int dark = Palette.IsLight ? 0 : 1;
            DwmSetWindowAttribute(new WindowInteropHelper(this).Handle, 20, ref dark, sizeof(int));
        };
        var frame = new DockPanel { Margin = new Thickness(24, 18, 24, 19) };
        var heading = Text(title, "Text", 21, true);
        heading.Margin = new Thickness(0, 0, 0, 16);
        DockPanel.SetDock(heading, Dock.Top);
        frame.Children.Add(heading);
        Actions.Margin = new Thickness(0, 19, 0, 0);
        DockPanel.SetDock(Actions, Dock.Bottom);
        frame.Children.Add(Actions);
        Alert = Text("", "Amber", 13);
        Alert.Visibility = Visibility.Collapsed;
        DockPanel.SetDock(Alert, Dock.Bottom);
        frame.Children.Add(Alert);
        frame.Children.Add(new ScrollViewer
        {
            Content = Body,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
        });
        Back = ActionButton("取消");
        Back.IsCancel = true;
        Accept = ActionButton(accept, "Primary");
        Accept.IsDefault = true;
        Actions.Children.Add(Back);
        Actions.Children.Add(Accept);
        Content = frame;
    }

    protected void ShowError(string? message)
    {
        Alert.Text = message;
        Alert.Visibility = string.IsNullOrWhiteSpace(message) ? Visibility.Collapsed : Visibility.Visible;
    }

    protected TextBlock Text(string text, string color = "Sub", double size = 14, bool bold = false) => new()
    {
        Text = text,
        Foreground = (Brush)FindResource(color),
        TextWrapping = TextWrapping.Wrap,
        FontSize = size,
        LineHeight = size * 1.55,
        FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
        Margin = new Thickness(0, 3, 0, 5)
    };

    protected TextBlock Add(string text, string color = "Sub", double size = 14, bool bold = false)
    {
        var item = Text(text, color, size, bold);
        Body.Children.Add(item);
        return item;
    }

    protected void Section(string label)
    {
        var t = Add(label, "Text", 14, true);
        t.Margin = new Thickness(0, 16, 0, 6);
    }

    protected Button ActionButton(string text, string? style = null)
    {
        var button = new Button { Content = text, Margin = new Thickness(8, 0, 0, 0), MinHeight = 35, MinWidth = 70 };
        if (style != null) button.Style = (Style)FindResource(style);
        return button;
    }

    protected void MoreOptions(string title, bool opened)
    {
        var button = ActionButton(title, "Flat");
        button.Margin = new Thickness(0, 10, 0, 0);
        button.HorizontalContentAlignment = HorizontalAlignment.Left;
        button.Padding = new Thickness(0, 4, 8, 4);
        Body.Children.Add(button);
        var extra = new StackPanel();
        Body.Children.Add(extra);
        Body = extra;
        void Expand(bool expand)
        {
            button.Content = (expand ? "−    " : "+    ") + title;
            extra.Visibility = expand ? Visibility.Visible : Visibility.Collapsed;
        }
        Expand(opened);
        button.Click += (_, _) =>
        {
            Expand(extra.Visibility != Visibility.Visible);
            if (extra.IsVisible) Dispatcher.InvokeAsync(extra.BringIntoView, System.Windows.Threading.DispatcherPriority.Loaded);
        };
    }

    protected TextBox FileField(string label, string filter, string? path = null, bool folder = false, string? hint = null)
    {
        var row = new DockPanel { Margin = new Thickness(0, 4, 0, 4) };
        var caption = Text(label, "Muted", 13);
        caption.Width = 85;
        caption.VerticalAlignment = VerticalAlignment.Center;
        row.Children.Add(caption);
        var button = ActionButton("浏览");
        AutomationProperties.SetName(button, "选择" + label);
        DockPanel.SetDock(button, Dock.Right);
        row.Children.Add(button);
        var field = new TextBox { Text = path ?? "", Tag = hint, FontSize = 13 };
        field.Loaded += (_, _) => field.CaretIndex = field.Text.Length;
        field.TextChanged += (_, _) => field.ToolTip = field.Text;
        field.ToolTip = path;
        AutomationProperties.SetName(field, label);
        AutomationProperties.SetHelpText(field, hint ?? label);
        button.Click += (_, _) =>
        {
            if (folder)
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
        row.Children.Add(field);
        Body.Children.Add(row);
        return field;
    }

    protected CheckBox Check(string title, bool value)
    {
        var box = new CheckBox
        {
            Content = title,
            IsChecked = value,
            Margin = new Thickness(0, 6, 0, 5),
            VerticalContentAlignment = VerticalAlignment.Center
        };
        Body.Children.Add(box);
        return box;
    }

    protected RadioButton Choice(string text, string group, bool value)
    {
        var button = new RadioButton
        {
            Content = text,
            GroupName = group,
            IsChecked = value,
            Margin = new Thickness(0, 4, 0, 4),
            Style = (Style)FindResource("Tab"),
            HorizontalAlignment = HorizontalAlignment.Left
        };
        Body.Children.Add(button);
        return button;
    }

    internal static string? Reading(Window owner, Line line)
    {
        var d = new Dialogs($"第 {line.Index} 句的读法", "保存读稿", 590) { Owner = owner };
        d.Add("画面字幕", "Muted", 13);
        d.Add(line.Chinese, "Text", 16);
        d.Section("指定朗读稿");
        var edit = new TextBox
        {
            Text = line.Spoken,
            TextWrapping = TextWrapping.Wrap,
            MinHeight = 85,
            MaxHeight = 185,
            FontSize = 16,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        AutomationProperties.SetName(edit, "指定朗读稿");
        d.Body.Children.Add(edit);
        d.Add("按实际希望听到的读音填写，例如把变量 x 写成“艾克斯”。只影响当前文字和时段的配音，不更改字幕。", "Muted", 13);
        if (line.CustomSpoken)
        {
            var reset = d.ActionButton("恢复自动读稿", "Flat");
            d.Actions.Children.Insert(0, reset);
            reset.Click += (_, _) => { edit.Text = ""; d.DialogResult = true; };
        }
        d.Accept.Click += (_, _) =>
        {
            if (string.IsNullOrWhiteSpace(edit.Text)) { d.ShowError("请填写要朗读的文字。"); return; }
            d.DialogResult = true;
        };
        d.Loaded += (_, _) => edit.Focus();
        return d.ShowDialog() == true ? edit.Text.Trim() : null;
    }

    internal static bool English(Window owner, Cue[] cues, int[] indices)
    {
        var d = new Dialogs("修订英文原稿", "保存原稿", 620) { Owner = owner };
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
                MinHeight = 60,
                MaxHeight = 160,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto
            };
            AutomationProperties.SetName(edit, $"英文原稿第 {i + 1} 句");
            fields.Add(edit);
            d.Body.Children.Add(edit);
        }
        d.Accept.Click += (_, _) =>
        {
            if (fields.Any(f => string.IsNullOrWhiteSpace(f.Text)))
            { d.ShowError("请保留每个时段的原文。"); return; }
            for (int j = 0; j < indices.Length; j++)
            {
                int i = indices[j];
                cues[i] = cues[i] with { Text = fields[j].Text.Trim() };
            }
            d.DialogResult = true;
        };
        return d.ShowDialog() == true;
    }

    internal static (string Folder, bool Voice)? Delivery(Window owner, string name, int flags, string? previous)
    {
        var d = new Dialogs("导出成片", "校验并导出", 610) { Owner = owner };
        d.Add("中文配音 MP4    /    英文 SRT    /    中文 SRT    /    校验清单", "Accent");
        if (flags > 0) d.Add($"还有 {flags} 处机器提示未核对。可先试听，也可直接导出。", "Amber", 13);
        d.Section("交付位置");
        var rootPath = Path.GetDirectoryName(previous) ?? Environment.GetFolderPath(Environment.SpecialFolder.MyVideos);
        if (!Workspace.IsLocal(rootPath) || !Directory.Exists(rootPath))
            rootPath = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var folder = d.FileField("保存到", "", rootPath, true);
        var row = new DockPanel { Margin = new Thickness(0, 4, 0, 4) };
        var label = d.Text("文件夹名", "Muted", 13);
        label.VerticalAlignment = VerticalAlignment.Center;
        label.Width = 85;
        row.Children.Add(label);
        string stem = name + " · 中文配音", suggested = stem;
        for (int n = 2; Path.Exists(Path.Combine(rootPath, suggested)); n++) suggested = $"{stem} ({n})";
        var file = new TextBox { Text = suggested, Margin = new Thickness(0, 0, 78, 0) };
        AutomationProperties.SetName(file, "新建交付文件夹名称");
        row.Children.Add(file);
        d.Body.Children.Add(row);
        var preview = d.Add("", "Muted", 12);
        void UpdateTarget()
        {
            preview.Text = Path.Join(folder.Text.Trim(), file.Text.Trim());
            preview.ToolTip = preview.Text;
        }
        file.TextChanged += (_, _) => UpdateTarget();
        folder.TextChanged += (_, _) => UpdateTarget();
        UpdateTarget();
        d.Add("将创建新文件夹并逐个校验副本。不会覆盖已有交付。", "Muted", 12);
        var voice = d.Check("附带对齐后的 48 kHz 普通话干声（WAV）", false);
        d.Add("仅在拥有相应授权时分发视频和音色。向听众说明中文配音由 AI 合成。", "Muted", 13);
        string? target = null;
        d.Accept.Click += (_, _) =>
        {
            string root = folder.Text.Trim(), title = file.Text.Trim();
            if (!Workspace.IsLocal(root) || !Directory.Exists(root) || title.Length == 0 ||
                title.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || title.EndsWith('.'))
            { d.ShowError("请指定有效的本地目录和新文件夹名称。"); return; }
            target = Path.Combine(root, title);
            if (Directory.Exists(target) || File.Exists(target))
            { d.ShowError("目标已存在，请更换名称。"); return; }
            d.DialogResult = true;
        };
        return d.ShowDialog() == true ? (target!, voice.IsChecked == true) : null;
    }

    internal static bool Delivered(Window owner, string folder)
    {
        var d = new Dialogs("成片已导出", "打开文件夹") { Owner = owner };
        d.Add("所有导出文件均已通过 SHA-256 校验。", "Accent");
        d.Add(folder);
        d.Back.Content = "完成";
        d.Accept.Click += (_, _) => d.DialogResult = true;
        return d.ShowDialog() == true;
    }

    internal static void Details(Window owner, Project p, Document? doc)
    {
        var d = new Dialogs("任务详情", "完成", 670) { Owner = owner };
        d.Add(p.Name, "Text", 16, true);
        d.Add($"原片    {p.Input}\n任务    {p.Output}", "Muted", 13);
        if (p.LastExport != null) d.Add("最近导出    " + p.LastExport, "Accent", 13);
        if (p.Error != null) d.Add($"{p.ErrorKind}  {p.Error}", "Coral");
        if (doc != null && doc.Stages.Length > 0)
        {
            d.Section($"最近运行  ·  {doc.Seconds:0.0} 秒    /    整卡峰值 {doc.PeakMib:0} MiB");
            foreach (var metric in doc.Stages)
            {
                var line = new DockPanel();
                var duration = d.Text($"{metric.Seconds:0.00} s", "Muted", 13);
                DockPanel.SetDock(duration, Dock.Right);
                line.Children.Add(duration);
                line.Children.Add(d.Text(metric.Summary ?? metric.Stage, metric.Cached == true ? "Accent" : "Sub", 13));
                d.Body.Children.Add(line);
            }
        }
        d.Add("显存数值含系统和其他程序。机器回听检查读音，语义和术语仍需结合上下文确认。", "Muted", 12);
        d.Back.Visibility = Visibility.Collapsed;
        d.Accept.Click += (_, _) => d.Close();
        d.ShowDialog();
    }

    internal static void Shortcuts(Window owner)
    {
        var d = new Dialogs("键盘操作", "完成", 460) { Owner = owner };
        foreach (var (keys, action) in new[]
        {
            ("Ctrl + O","导入媒体"), ("Ctrl + B","展开或收起任务库"), ("Ctrl + F","搜索双语、读稿、回听或 #句号"),
            ("Enter  /  F3","查找下一处，按住 Shift 反向查找"), ("F2","编辑当前译文"), ("Ctrl + R","修订本句朗读稿"), ("F4","下一处待复核"),
            ("F6  /  Shift + F6","在任务库、字幕、播放、编辑和时间轴间切换"),
            ("Ctrl + T","显示或隐藏时间轴"), ("←  /  →","时间轴内移动 100 毫秒，按住 Shift 移动 1 秒"),
            ("Alt + ↑  /  ↓","上一句或下一句"), ("空格","播放或暂停"), ("L","循环当前句"),
            ("Ctrl + 1  /  2","听原声或配音"), ("↑  /  ↓","在时间框调整 100 毫秒，按住 Shift 调整 10 毫秒"),
            ("I  /  O","用播放头设置当前句的起点或终点"), ("Z","聚焦当前句的波形"),
            ("Ctrl + Z  /  Y","跨句撤销或重做未保存的修改"),
            ("Ctrl + Enter","核对并继续"), ("Ctrl + S","保存工作稿"), ("Ctrl + E","导出成片"),
            ("F11","放大预览或返回校对"), ("Esc","退出放大、暂停或离开编辑")
        })
        {
            var row = new DockPanel();
            var key = d.Text(keys, "Accent", 13, true);
            key.Width = 150;
            row.Children.Add(key);
            row.Children.Add(d.Text(action));
            d.Body.Children.Add(row);
        }
        d.Back.Visibility = Visibility.Collapsed;
        d.Accept.Click += (_, _) => d.Close();
        d.ShowDialog();
    }

    public const string VideoTypes = "视频文件|*.mp4;*.mkv;*.mov;*.webm;*.m4v;*.avi;*.ts;*.m2ts;*.wmv;*.flv;*.mpg;*.mpeg";
}
